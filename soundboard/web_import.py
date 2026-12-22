"""Import sounds from the web: ``soundpad://`` and ``wavelink://`` links and plain http(s) URLs.

Sites such as uwupad.me offer an add button that ends in a
``soundpad://sound/url/<http(s) url>`` link; myinstants.com has an "Add to Wave Link" button,
``wavelink://sound/load?name=<title>&url=<http(s) url>``. The URL is downloaded into the download
folder (``config.effective_download_dir``) and added to the library; a ``name`` gives the file
and the sound their name (``BRUH.mp3`` instead of the site's ``movie_1.mp3``).

Only http/https sources are ever fetched (also across redirects). Downloads are limited in size,
time (inactivity and total duration) and concurrency, written to a ``.part`` file and renamed
when complete, and never overwrite an existing file.
"""
from __future__ import annotations

import os
import re
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, unquote_plus, unquote_to_bytes, urlsplit

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import config
from .i18n import tr

MAX_BYTES = 100 * 1024 * 1024
TIMEOUT_MS = 60_000          # no data for this long -> abort
TOTAL_TIMEOUT_MS = 10 * 60_000   # whole download (redirects and retries included) -> abort
MAX_CONCURRENT = 3
MAX_REDIRECTS = 10
MAX_NAME_CHARS = 120
MAX_NAME_BYTES = 200         # UTF-8 bytes of the stem (NAME_MAX is 255 bytes; leave room for " (n).ext.part")

# uwupad answers 403 to non-browser User-Agents. No personal data in requests.
USER_AGENTS = ("Mozilla/5.0 (X11; Linux x86_64) Soundboard/1.0",
               "Mozilla/5.0 (X11; Linux x86_64)")

CONTENT_TYPE_EXTS = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/x-mp3": ".mp3", "audio/mpeg3": ".mp3",
    "audio/x-mpeg": ".mp3",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/vnd.wave": ".wav",
    "audio/ogg": ".ogg", "audio/opus": ".opus",
    "audio/flac": ".flac", "audio/x-flac": ".flac",
    "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
    "audio/webm": ".webm",
    "video/mp4": ".mp4", "video/webm": ".webm",
}
# Clearly not media: abort before writing anything.
_NON_MEDIA_TYPES = {"application/json", "application/xml", "application/xhtml+xml",
                    "application/javascript", "application/pdf"}

_SOUNDPAD_RE = re.compile(r"^soundpad:/*sound/url/(.*)$", re.IGNORECASE | re.DOTALL)
_WAVELINK_RE = re.compile(r"^wavelink:", re.IGNORECASE)
_HTTP_RE = re.compile(r"^https?://", re.IGNORECASE)
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}
_UNPORTABLE_RE = re.compile(r'[/\\:*?"<>|]')   # path separators + characters Windows refuses
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SHORT_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_REDIRECT_CODES = (301, 302, 303, 307, 308)
_CD_PARAM_RE = re.compile(r'(?:^|;)\s*([A-Za-z0-9_*.!#$&+^`|~-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)')

def _http_reason(status: int) -> str:
    """Short translated explanation of an HTTP error status ("" if none)."""
    reasons = {
        400: tr("bad request"), 401: tr("authentication required"), 403: tr("access denied"),
        404: tr("file not found"), 410: tr("file no longer available"),
        429: tr("too many requests, try again later"),
        503: tr("service unavailable"), 504: tr("the server isn't responding"),
    }
    if status in reasons:
        return reasons[status]
    return tr("server error") if status >= 500 else ""


# --- URI parsing ------------------------------------------------------------------

def _valid_http_url(url: str) -> str | None:
    if not url or _CTRL_RE.search(url) or not _HTTP_RE.match(url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return url


def parse_soundpad_uri(uri) -> str | None:
    """Return the http(s) URL to download, or None if ``uri`` is not acceptable.

    Accepts ``soundpad://sound/url/<url>`` (scheme case-insensitive) where ``<url>`` is either
    a raw http(s) URL (kept exactly as is, its own percent-encoding included) or a fully
    percent-encoded one (``https%3A%2F%2F…``, decoded exactly once). Plain http(s) URLs are
    accepted too (links dropped from a browser). Anything else (file:, javascript:, data:, …)
    is rejected.
    """
    if not isinstance(uri, str):
        return None
    uri = uri.strip()
    if not uri:
        return None
    m = _SOUNDPAD_RE.match(uri)
    inner = m.group(1).strip() if m else uri
    if not _HTTP_RE.match(inner):
        if not m:
            return None
        decoded = unquote(inner)          # fully encoded form: decode once, never twice
        if not _HTTP_RE.match(decoded):
            return None
        inner = decoded
    return _valid_http_url(inner)


def parse_web_link(uri) -> tuple[str, str | None] | None:
    """``(http(s) URL to download, suggested name or None)``, or None if ``uri`` is not acceptable.

    Accepts everything :func:`parse_soundpad_uri` accepts, plus the "Add to Wave Link" links of
    myinstants.com: ``wavelink://sound/load?name=<title>&url=<percent-encoded http(s) url>``
    (scheme case-insensitive, query decoded once). ``url`` must appear exactly once.
    """
    if isinstance(uri, str) and _WAVELINK_RE.match(uri.strip()):
        return _parse_wavelink(uri.strip())
    url = parse_soundpad_uri(uri)
    return (url, None) if url else None


def _parse_wavelink(uri: str) -> tuple[str, str | None] | None:
    if _CTRL_RE.search(uri):
        return None
    try:
        parts = urlsplit(uri)
    except ValueError:
        return None
    if parts.netloc.lower() != "sound" or parts.path.rstrip("/").lower() != "/load":
        return None
    fields = [f.partition("=") for f in parts.query.split("&") if f]
    if len(fields) > 20:
        return None
    # url: percent-decoding only ("+" stays "+": a raw URL keeps it; an encoded one has %2B).
    # name: form decoding ("+" is a space). A raw url= must not contain "&" (it ends the field).
    urls = [unquote(v) for k, _, v in fields if unquote(k) == "url"]
    if len(urls) != 1:
        return None
    url = _valid_http_url(urls[0].strip())
    if url is None:
        return None
    names = [unquote_plus(v) for k, _, v in fields if unquote(k) == "name"]
    return url, (clean_title(names[0]) if names else None)


def clean_title(title: str | None) -> str | None:
    """A name given by a link, as a sound name: no control or format characters (the
    zero-width joiner of emoji sequences is kept), spaces collapsed, at most MAX_NAME_CHARS.
    None if nothing (or only dots) is left."""
    if not title:
        return None
    text = unicodedata.normalize("NFC", str(title))
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat != "Cf" or ch == "\u200d":
            out.append(ch)
    text = " ".join("".join(out).split())[:MAX_NAME_CHARS].strip()
    return text if text.strip(".") else None


def filename_for_title(title: str, filename: str) -> str:
    """``filename`` (already chosen, with its media extension) renamed after ``title``:
    ``("BRUH", "movie_1.mp3")`` -> ``"BRUH.mp3"``. Characters that are not portable in file
    names become ``-``; a title ending in the same extension does not get it twice.
    Falls back to ``filename`` if nothing usable is left of the title."""
    ext = os.path.splitext(filename)[1]
    stem = _UNPORTABLE_RE.sub("-", title)
    if ext and stem.lower().endswith(ext.lower()):
        stem = stem[:-len(ext)]
    stem = _truncate(sanitize_filename(stem), MAX_NAME_CHARS - len(ext))
    return (stem + ext) if stem else filename


# --- file names -------------------------------------------------------------------

def _decode_rfc5987(value: str) -> str | None:
    """``UTF-8''%D0%94…`` (charset'lang'pct-encoded) -> text."""
    parts = value.split("'", 2)
    if len(parts) != 3:
        return None
    charset, _lang, encoded = parts
    try:
        return unquote_to_bytes(encoded).decode(charset.strip() or "utf-8", errors="replace")
    except (LookupError, UnicodeError):  # unknown charset, or one like "idna"/"undefined"
        return unquote_to_bytes(encoded).decode("utf-8", errors="replace")


def filename_from_content_disposition(raw: bytes | str | None) -> str | None:
    """Filename from a Content-Disposition header: ``filename*`` preferred, else ``filename``."""
    if not raw:
        return None
    if isinstance(raw, bytes):
        try:
            header = raw.decode("utf-8")
        except UnicodeDecodeError:
            header = raw.decode("latin-1")
    else:
        header = raw
    params: dict[str, str] = {}
    for m in _CD_PARAM_RE.finditer(header):
        key = m.group(1).lower()
        val = m.group(2).strip()
        if val.startswith('"') and val.endswith('"') and len(val) >= 2:
            val = re.sub(r"\\(.)", r"\1", val[1:-1])
        params.setdefault(key, val)
    if "filename*" in params:
        name = _decode_rfc5987(params["filename*"].strip('"'))
        if name and name.strip():
            return name
    name = params.get("filename")
    if name and name.strip():
        if "%" in name and re.search(r"%[0-9A-Fa-f]{2}", name):
            # some servers percent-encode the plain parameter too
            try:
                name = unquote_to_bytes(name).decode("utf-8")
            except UnicodeDecodeError:
                pass
        return name
    return None


def filename_from_url(url: QUrl) -> str | None:
    path = url.path(QUrl.ComponentFormattingOption.FullyDecoded)
    name = path.rsplit("/", 1)[-1] if path else ""
    return name or None


def sanitize_filename(name: str | None) -> str:
    """Basename only, no control characters, no leading dots, at most MAX_NAME_CHARS."""
    if not name:
        return ""
    name = unicodedata.normalize("NFC", str(name))
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = _CTRL_RE.sub("", name)
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp"))
    name = name.strip().lstrip(".").strip()
    if name in ("", ".", ".."):
        return ""
    stem, ext = os.path.splitext(name)
    if not _SHORT_EXT_RE.fullmatch(ext or ""):
        stem, ext = name, ""
    stem = _truncate(stem, MAX_NAME_CHARS - len(ext))
    if stem.split(".", 1)[0].rstrip().upper() in _WIN_RESERVED:
        stem += "_"                       # CON.mp3 is a device on Windows
    return (stem + ext) if stem else ""


def _truncate(text: str, max_chars: int) -> str:
    text = text[:max(0, max_chars)]
    while len(text.encode("utf-8")) > MAX_NAME_BYTES:
        text = text[:-1]
    return text.rstrip()


def media_ext_for_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    mime = content_type.split(";", 1)[0].strip().lower()
    ext = CONTENT_TYPE_EXTS.get(mime)
    return ext if ext and ext in config.SUPPORTED_MEDIA_EXTS else None


def choose_filename(candidates: list[str | None], content_type: str | None) -> str | None:
    """First candidate with a supported media extension, else the first usable candidate
    with an extension derived from the Content-Type. None if no supported format."""
    clean = [c for c in (sanitize_filename(c) for c in candidates) if c]
    supported = config.SUPPORTED_MEDIA_EXTS  # read at runtime
    for c in clean:
        if os.path.splitext(c)[1].lower() in supported:
            return c
    ext = media_ext_for_content_type(content_type)
    if ext is None:
        return None
    fallback = tr("sound")   # file name when the link gives none
    base = clean[0] if clean else fallback
    stem, old_ext = os.path.splitext(base)
    if not old_ext:
        stem = base
    stem = _truncate(stem, MAX_NAME_CHARS - len(ext)) or fallback
    return stem + ext


def _unique_target(directory: Path, filename: str) -> Path:
    """``name.ext``, ``name (2).ext``, … : first name with neither the file nor its .part present."""
    stem, ext = os.path.splitext(filename)
    n = 1
    while True:
        cand = directory / (filename if n == 1 else f"{stem} ({n}){ext}")
        if not cand.exists() and not _part_of(cand).exists():
            return cand
        n += 1


def _part_of(path: Path) -> Path:
    return path.with_name(path.name + ".part")


def _display_from_url(url: QUrl) -> str:
    name = sanitize_filename(filename_from_url(url))
    if name:
        stem, ext = os.path.splitext(name)
        return stem if ext.lower() in config.SUPPORTED_MEDIA_EXTS and stem else name
    return url.host() or url.toString()


def _fmt_limit(n: int) -> str:
    if n >= 1024 * 1024:
        mb = n / (1024 * 1024)
        return f"{mb:.0f} MB" if mb == int(mb) else f"{mb:.1f} MB"
    return f"{max(1, n // 1024)} KB"


# --- importer ---------------------------------------------------------------------

@dataclass
class _Job:
    origin: QUrl
    display: str
    title: str | None = None   # name given by the link (wavelink ``name=``): file + sound name
    url: QUrl = None
    ua: int = 0
    hops: int = 0
    reply: QNetworkReply | None = None
    names: list = field(default_factory=list)   # Content-Disposition names seen on redirect hops
    part: Path | None = None
    target: Path | None = None
    fh: object = None
    received: int = 0
    timed_out: bool = False
    done: bool = False
    timer: QTimer | None = None
    deadline: QTimer | None = None   # overall limit (a slow trickle keeps resetting `timer`)


class WebImporter(QObject):
    """Downloads sounds from the web into the download folder and adds them to the library."""

    started = Signal(str)          # display name
    finished = Signal(str, str)    # sound id, sound name
    failed = Signal(str)           # translated message

    def __init__(self, library, parent=None, *, max_bytes: int = MAX_BYTES,
                 timeout_ms: int = TIMEOUT_MS, max_concurrent: int = MAX_CONCURRENT,
                 total_timeout_ms: int = TOTAL_TIMEOUT_MS):
        super().__init__(parent)
        self.library = library
        self.max_bytes = int(max_bytes)
        self.timeout_ms = int(timeout_ms)
        self.total_timeout_ms = int(total_timeout_ms)
        self.max_concurrent = max(1, int(max_concurrent))
        self._nam = QNetworkAccessManager(self)
        self._queue: deque[_Job] = deque()
        self._active: list[_Job] = []

    # --- public API
    def import_url(self, url: str) -> bool:
        """Queue a ``soundpad://``, ``wavelink://`` or http(s) URL. Returns False (and emits
        ``failed``) if the link is not acceptable."""
        parsed = parse_web_link(url)
        if parsed is None:
            shown = url.strip() if isinstance(url, str) else ""
            shown = shown if len(shown) <= 80 else shown[:77] + "…"
            self.failed.emit(tr("Invalid or unsupported link: {link}\n"
                                "Only soundpad:// and wavelink:// links and http(s) links to audio "
                                "files are accepted.",
                                link=shown or tr("(empty)")))
            return False
        target, title = parsed
        origin = QUrl(target, QUrl.ParsingMode.TolerantMode)
        if not origin.isValid() or origin.scheme().lower() not in ("http", "https"):
            self.failed.emit(tr("Invalid or unsupported link."))
            return False
        job = _Job(origin=origin, display=title or _display_from_url(origin), title=title)
        self.started.emit(job.display)
        self._queue.append(job)
        self._pump()
        return True

    def active_count(self) -> int:
        return len(self._active) + len(self._queue)

    def abort_all(self) -> None:
        """Cancel everything silently (app exit) and remove partial files."""
        self._queue.clear()
        for job in list(self._active):
            self._finish(job, None, silent=True)

    # --- scheduling
    def _pump(self) -> None:
        while self._queue and len(self._active) < self.max_concurrent:
            job = self._queue.popleft()
            self._active.append(job)
            job.timer = QTimer(self)
            job.timer.setSingleShot(True)
            job.timer.setInterval(self.timeout_ms)
            job.timer.timeout.connect(lambda j=job: self._on_timeout(j))
            job.deadline = QTimer(self)
            job.deadline.setSingleShot(True)
            job.deadline.setInterval(self.total_timeout_ms)
            job.deadline.timeout.connect(lambda j=job: self._on_deadline(j))
            job.deadline.start()
            self._request(job, job.origin)

    def _request(self, job: _Job, url: QUrl) -> None:
        job.url = url
        req = QNetworkRequest(url)
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, USER_AGENTS[job.ua])
        req.setRawHeader(b"Accept", b"audio/*, video/*;q=0.9, */*;q=0.5")
        reply = self._nam.get(req)
        job.reply = reply
        reply.metaDataChanged.connect(lambda j=job, r=reply: self._guarded(self._on_meta, j, r))
        reply.readyRead.connect(lambda j=job, r=reply: self._guarded(self._on_ready, j, r))
        reply.finished.connect(lambda j=job, r=reply: self._guarded(self._on_finished, j, r))
        job.timer.start()

    # --- reply handling
    def _guarded(self, fn, job: _Job, reply: QNetworkReply) -> None:
        """An unexpected exception must end the job (and clean up), never leave it hanging."""
        try:
            fn(job, reply)
        except Exception as exc:  # pragma: no cover - defensive
            import traceback
            traceback.print_exc()
            self._finish(job, tr("«{name}»: download failed (internal error: {error}).",
                                  name=job.display, error=exc))
            if job.reply is None:
                reply.deleteLater()

    @staticmethod
    def _status(reply: QNetworkReply) -> int:
        st = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        try:
            return int(st) if st is not None else 0
        except (TypeError, ValueError):
            return 0

    def _on_timeout(self, job: _Job) -> None:
        if job.done:
            return
        job.timed_out = True
        self._finish(job, self._timeout_message(job))

    def _on_deadline(self, job: _Job) -> None:
        if job.done:
            return
        job.timed_out = True
        total_s = max(1, self.total_timeout_ms // 1000)
        if total_s >= 60:
            msg = tr("«{name}»: download failed, it took too long (over {minutes} min).",
                     name=job.display, minutes=total_s // 60)
        else:
            msg = tr("«{name}»: download failed, it took too long (over {seconds} s).",
                     name=job.display, seconds=total_s)
        self._finish(job, msg)

    def _on_meta(self, job: _Job, reply: QNetworkReply) -> None:
        if job.done or reply is not job.reply:
            return
        job.timer.start()
        status = self._status(reply)
        if not (200 <= status < 300) or job.fh is not None:
            return  # redirects and errors are handled when the reply finishes
        self._prepare_file(job, reply)

    def _prepare_file(self, job: _Job, reply: QNetworkReply) -> bool:
        """Final 2xx response: check size/type, pick the file name and open the .part file."""
        if job.fh is not None:
            return True
        length = reply.header(QNetworkRequest.KnownHeaders.ContentLengthHeader)
        try:
            length = int(length) if length is not None else None
        except (TypeError, ValueError):
            length = None
        if length is not None and length > self.max_bytes:
            self._finish(job, self._too_large(job))
            return False
        ctype = bytes(reply.rawHeader("Content-Type")).decode("latin-1").strip()
        mime = ctype.split(";", 1)[0].strip().lower()
        if mime.startswith("text/") or mime in _NON_MEDIA_TYPES:
            self._finish(job, tr("«{name}»: the link doesn't point to an audio file "
                                  "(the site answered with a web page, {mime}).",
                                  name=job.display, mime=mime))
            return False
        candidates = [filename_from_content_disposition(bytes(reply.rawHeader("Content-Disposition")))]
        candidates += list(reversed(job.names))
        candidates += [filename_from_url(job.origin), filename_from_url(job.url)]
        filename = choose_filename(candidates, ctype)
        if filename is None:
            if mime:
                self._finish(job, tr("«{name}»: unsupported format ({mime}). The link must point "
                                     "to an audio or video file.", name=job.display, mime=mime))
            else:
                self._finish(job, tr("«{name}»: unsupported format. The link must point to an "
                                     "audio or video file.", name=job.display))
            return False
        if job.title:
            filename = filename_for_title(job.title, filename)
        directory = config.effective_download_dir(self.library.settings)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            for _ in range(20):
                target = _unique_target(directory, filename)
                try:
                    job.fh = open(_part_of(target), "xb")
                except FileExistsError:
                    continue
                job.target, job.part = target, _part_of(target)
                break
            else:
                raise OSError(tr("no free file name available"))
        except OSError as exc:
            self._finish(job, tr("Couldn't save the file in {folder}: {error}",
                                  folder=directory, error=exc.strerror or exc))
            return False
        return True

    def _on_ready(self, job: _Job, reply: QNetworkReply) -> None:
        if job.done or reply is not job.reply:
            return
        job.timer.start()
        status = self._status(reply)
        data = reply.readAll()
        if not (200 <= status < 300):
            return  # body of a redirect or error page: discard
        if job.fh is None and not self._prepare_file(job, reply):
            return
        self._write(job, bytes(data))

    def _write(self, job: _Job, data: bytes) -> None:
        if not data or job.done:
            return
        job.received += len(data)
        if job.received > self.max_bytes:
            self._finish(job, self._too_large(job))
            return
        try:
            job.fh.write(data)
        except OSError as exc:
            self._finish(job, tr("Couldn't write the file: {error}", error=exc.strerror or exc))

    def _too_large(self, job: _Job) -> str:
        return tr("«{name}»: file too large (over {limit}).", name=job.display,
                  limit=_fmt_limit(self.max_bytes))

    def _timeout_message(self, job: _Job) -> str:
        return tr("«{name}»: download failed, timed out (no response for {seconds} s).",
                  name=job.display, seconds=self.timeout_ms // 1000)

    def _on_finished(self, job: _Job, reply: QNetworkReply) -> None:
        if reply is not job.reply or job.done:
            reply.deleteLater()
            return
        status = self._status(reply)
        err = reply.error()

        if status in _REDIRECT_CODES:
            cd = filename_from_content_disposition(bytes(reply.rawHeader("Content-Disposition")))
            if cd:
                job.names.append(cd)
            loc = bytes(reply.rawHeader("Location")).decode("utf-8", errors="replace").strip()
            reply.deleteLater()
            job.hops += 1
            if not loc:
                self._finish(job, tr("«{name}»: redirect without a destination.", name=job.display))
                return
            if job.hops > MAX_REDIRECTS:
                self._finish(job, tr("«{name}»: too many redirects.", name=job.display))
                return
            if loc.lower().startswith("soundpad:"):
                inner = parse_soundpad_uri(loc)
                nxt = QUrl(inner, QUrl.ParsingMode.TolerantMode) if inner else QUrl()
            else:
                nxt = job.url.resolved(QUrl(loc, QUrl.ParsingMode.TolerantMode))
            if not nxt.isValid() or nxt.scheme().lower() not in ("http", "https"):
                self._finish(job, tr("«{name}»: redirect not allowed (only http/https links "
                                      "are accepted).", name=job.display))
                return
            self._request(job, nxt)
            return

        if status == 403 and job.ua + 1 < len(USER_AGENTS) and job.fh is None:
            # some sites reject unknown User-Agents: retry the whole chain with a plain one
            reply.deleteLater()
            job.ua += 1
            job.hops = 0
            job.names.clear()
            self._request(job, job.origin)
            return

        if status >= 400:
            reason = _http_reason(status)
            if reason:
                msg = tr("«{name}»: download failed, the server answered {status} ({reason}).",
                         name=job.display, status=status, reason=reason)
            else:
                msg = tr("«{name}»: download failed, the server answered {status}.",
                         name=job.display, status=status)
            self._finish(job, msg)
            reply.deleteLater()
            return
        if err != QNetworkReply.NetworkError.NoError:
            if job.timed_out:
                msg = self._timeout_message(job)
            else:
                msg = tr("«{name}»: download failed, network error ({error}).",
                         name=job.display, error=reply.errorString())
            self._finish(job, msg)
            reply.deleteLater()
            return
        if not (200 <= status < 300):
            self._finish(job, tr("«{name}»: unexpected response from the server ({status}).",
                                  name=job.display, status=status or tr("no status")))
            reply.deleteLater()
            return

        if job.fh is None and not self._prepare_file(job, reply):
            reply.deleteLater()
            return
        self._write(job, bytes(reply.readAll()))
        reply.deleteLater()
        if job.done:
            return
        if job.received == 0:
            self._finish(job, tr("«{name}»: the downloaded file is empty.", name=job.display))
            return
        self._finish(job, None)

    # --- completion
    def _finish(self, job: _Job, error: str | None, silent: bool = False) -> None:
        """Single exit point: error=None means success (rename + add to library)."""
        if job.done:
            return
        job.done = True
        if job.timer is not None:
            job.timer.stop()
            job.timer.deleteLater()
            job.timer = None
        if job.deadline is not None:
            job.deadline.stop()
            job.deadline.deleteLater()
            job.deadline = None
        reply, job.reply = job.reply, None
        if reply is not None and reply.isRunning():
            reply.abort()
        if job.fh is not None:
            try:
                job.fh.close()
            except OSError:
                pass
            job.fh = None
        if job in self._active:
            self._active.remove(job)

        if error is not None or silent:
            self._remove(job.part)
            if error is not None and not silent:
                self.failed.emit(error)
            QTimer.singleShot(0, self._pump)
            return

        try:
            final = self._commit(job)
        except OSError as exc:
            self._remove(job.part)
            self.failed.emit(tr("Couldn't save the file: {error}", error=exc.strerror or exc))
            QTimer.singleShot(0, self._pump)
            return
        name = job.title or final.stem
        try:
            sound = self.library.add_sound(str(final), name=name)
        except (ValueError, OSError) as exc:
            self._remove(final)
            self.failed.emit(tr("«{name}»: couldn't add it to the library ({error}).",
                                name=name, error=exc))
        else:
            self.finished.emit(sound.id, sound.name)
        QTimer.singleShot(0, self._pump)

    @staticmethod
    def _commit(job: _Job) -> Path:
        """Rename the .part file to its final name, never overwriting an existing file."""
        target = job.target
        for _ in range(50):
            try:
                os.link(job.part, target)        # atomic, fails if target exists
            except FileExistsError:
                target = _unique_target(target.parent, job.target.name)
                continue
            except OSError:
                # filesystem without hard links: best effort check + rename
                if target.exists():
                    target = _unique_target(target.parent, job.target.name)
                    continue
                os.rename(job.part, target)
                return target
            os.unlink(job.part)
            return target
        raise OSError(tr("no free file name available"))

    @staticmethod
    def _remove(path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
