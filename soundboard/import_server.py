"""Local import socket: other programs of this user hand PoundSad a file that is already on disk.

Made for the local host of the Nagare browser extension (YouTube/Instagram downloads), open to
any client. The protocol (JSON lines over a UNIX socket in ``$XDG_RUNTIME_DIR``, versioned) is
in docs/IMPORT_PROTOCOL.md; a stdlib-only client is in import_client.py.

Safety:
- the socket lives in ``$XDG_RUNTIME_DIR/poundsad`` (macOS: ``$TMPDIR/poundsad``; mode 0700, the
  socket 0600), and every connection is checked with SO_PEERCRED (macOS: getpeereid): only
  processes of this user are served. Windows: a named pipe whose ACL admits only this user
  (``QLocalServer.UserAccessOption``). Windows lets a second server create more instances of
  a pipe that is already served, so ``start()`` first probes the name and never listens on a
  live one;
- only absolute paths of regular, non-empty files with a supported media extension are accepted,
  up to ``max_bytes``; the sound folder is never overwritten (``name (2).ext``...), copies go
  through a ``.part`` file;
- copies and moves run in one worker thread (multi-GB videos don't freeze the UI); the library is
  only touched in the GUI thread; with ``move`` the source is removed only once the sound has been
  added.
"""
from __future__ import annotations

import errno
import json
import os
import queue
import socket
import stat
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from . import APP_NAME, __version__, config
from .i18n import tr
from .import_client import MAX_LINE, PROTOCOL_VERSION, socket_path
from .platform_support import IS_MACOS, IS_WINDOWS
from .web_import import _fmt_limit, _unique_target, sanitize_filename

MAX_BYTES = 4 * 1024 ** 3          # 4 GiB: only the audio is decoded, but videos can be big
MAX_PENDING = 32                   # imports waiting for the worker, all connections together
MAX_NAME_CHARS = 120
MAX_SOURCE_CHARS = 40
MODES = ("copy", "move", "link")
OPS = ("hello", "import")
_COPY_CHUNK = 1024 * 1024


class RequestError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _Cancelled(Exception):
    pass


@dataclass
class _Job:
    conn: "_Conn"
    rid: object
    path: str
    name: str | None
    mode: str
    show: bool
    source: str | None
    # filled by the worker
    final: str | None = None
    remove_after_add: str | None = None    # move: the source, deleted once the sound is added
    created: bool = False                  # final is a new file of ours (removed if adding fails)
    error: RequestError | None = None


class _Conn:
    """One client connection: line buffer, alive flag (responses may come after it closed)."""

    def __init__(self, sock: QLocalSocket):
        self.sock = sock
        self.buf = bytearray()
        self.alive = True

    def send(self, obj: dict) -> None:
        if not self.alive:
            return
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self.sock.write(data)
            self.sock.flush()
        except RuntimeError:          # the C++ object is already gone
            self.alive = False


def _peer_uid(fd: int) -> int | None:
    if IS_MACOS:
        return _peer_uid_bsd(fd)
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM, fileno=os.dup(fd))
    except OSError:
        return None
    try:
        data = s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", data)[1]
    except OSError:
        return None
    finally:
        s.close()


def _peer_uid_bsd(fd: int) -> int | None:
    """macOS has no SO_PEERCRED: libc ``getpeereid()``."""
    try:
        import ctypes
        import ctypes.util
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
        uid, gid = ctypes.c_uint32(), ctypes.c_uint32()
        if libc.getpeereid(ctypes.c_int(fd), ctypes.byref(uid), ctypes.byref(gid)) != 0:
            return None
        return int(uid.value)
    except (OSError, AttributeError):
        return None


def _own_uid() -> int | None:
    return os.getuid() if hasattr(os, "getuid") else None


def _clean_text(value, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RequestError("bad_request", tr("Invalid field «{field}»", field="name/source"))
    text = "".join(ch for ch in value if ch.isprintable()).strip()
    return text[:limit].strip() or None


def _is_within(path: str, directory: Path) -> bool:
    try:
        return os.path.realpath(os.path.dirname(path)) == os.path.realpath(directory)
    except (OSError, ValueError):
        return False


class ImportServer(QObject):
    """Listens on the import socket. Signals for the UI (the protocol answers the client)."""

    imported = Signal(str, str, str, bool)   # sound id, sound name, source (may be ""), show window
    failed = Signal(str)                      # translated message
    _job_done = Signal()                      # worker -> GUI thread (queued)

    def __init__(self, library, parent=None, *, path: str | None = None,
                 max_bytes: int = MAX_BYTES, download_dir=None):
        super().__init__(parent)
        self.library = library
        self.path = path if path is not None else socket_path()
        self.max_bytes = int(max_bytes)
        self._download_dir = download_dir      # tests; None: the library's setting
        self._server: QLocalServer | None = None
        self._conns: set[_Conn] = set()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="poundsad-import")
        self._cancel = threading.Event()
        self._results: queue.Queue[_Job] = queue.Queue()
        self._pending = 0
        self._shut = False
        self._owns_path = False                # we listen on self.path: shutdown() removes it
        self._job_done.connect(self._drain)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> bool:
        """Listen. False (and a message on stdout) when the socket can't be set up."""
        if self._shut or self._server is not None:
            return self._server is not None
        if not self.path:
            print("soundboard: no $XDG_RUNTIME_DIR: the import socket is off")
            return False
        if IS_WINDOWS and self._pipe_alive():
            print(f"soundboard: {self.path} is in use by another process: import socket off")
            return False
        if not IS_WINDOWS:   # a named pipe has no folder and disappears with its server
            try:
                self._prepare_dir(os.path.dirname(self.path))
                if not self._clear_stale(self.path):
                    print(f"soundboard: {self.path} is in use by another process: import socket off")
                    return False
            except OSError as exc:
                print(f"soundboard: import socket {self.path}: {exc}")
                return False
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        server.newConnection.connect(self._on_new_connection)
        if not server.listen(self._listen_name()):
            print(f"soundboard: cannot listen on {self.path}: {server.errorString()}")
            server.deleteLater()
            return False
        if not IS_WINDOWS:
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        self._server = server
        self._owns_path = True
        return True

    def _pipe_alive(self) -> bool:
        """Windows: does another server answer on our pipe name? (Checked by connecting.)"""
        probe = QLocalSocket()
        probe.connectToServer(self._listen_name())
        alive = probe.waitForConnected(300)
        probe.abort()
        return alive

    def _listen_name(self) -> str:
        """QLocalServer takes a pipe's bare name on Windows (it adds ``\\\\.\\pipe\\``)."""
        if IS_WINDOWS and self.path.startswith("\\\\.\\pipe\\"):
            return self.path[len("\\\\.\\pipe\\"):]
        return self.path

    def is_listening(self) -> bool:
        return self._server is not None and self._server.isListening()

    def shutdown(self) -> None:
        """Idempotent. Stops listening, aborts a copy in progress (its .part is removed), adds the
        imports that already finished (so no copied file is left out of the library)."""
        if self._shut:
            return
        self._shut = True
        server, self._server = self._server, None
        if server is not None:
            server.close()
            server.deleteLater()
        if self._owns_path and not IS_WINDOWS:   # a named pipe is gone with its server
            self._owns_path = False
            try:
                st = os.lstat(self.path)
                if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
                    os.unlink(self.path)
            except OSError:
                pass
        self._owns_path = False
        self._cancel.set()
        self._pool.shutdown(wait=True, cancel_futures=True)
        self._drain()
        for conn in list(self._conns):
            conn.alive = False
            try:
                conn.sock.abort()
            except RuntimeError:
                pass
        self._conns.clear()

    @staticmethod
    def _prepare_dir(directory: str) -> None:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise OSError(errno.EPERM, "not a directory owned by this user", directory)
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(directory, 0o700)

    @staticmethod
    def _clear_stale(path: str) -> bool:
        """Remove a socket left by a crash. False if something is still listening there."""
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return True
        if not stat.S_ISSOCK(st.st_mode):
            raise OSError(errno.EEXIST, "exists and is not a socket", path)
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(0.3)
        try:
            probe.connect(path)
            return False                      # alive: never steal it
        except OSError:
            pass
        finally:
            probe.close()
        os.unlink(path)
        return True

    # ------------------------------------------------------------------ connections
    def _on_new_connection(self) -> None:
        server = self._server
        while server is not None and server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is None:
                return
            if not IS_WINDOWS and _peer_uid(int(sock.socketDescriptor())) != _own_uid():
                sock.abort()
                sock.deleteLater()
                continue
            conn = _Conn(sock)
            self._conns.add(conn)
            sock.readyRead.connect(lambda c=conn: self._on_ready(c))
            sock.disconnected.connect(lambda c=conn: self._on_disconnected(c))
            if sock.bytesAvailable():
                self._on_ready(conn)

    def _on_disconnected(self, conn: _Conn) -> None:
        conn.alive = False
        self._conns.discard(conn)
        conn.sock.deleteLater()

    def _on_ready(self, conn: _Conn) -> None:
        if not conn.alive:
            return
        conn.buf.extend(bytes(conn.sock.readAll()))
        while b"\n" in conn.buf:
            raw, _, rest = bytes(conn.buf).partition(b"\n")
            conn.buf[:] = rest
            if raw.strip():
                self._handle_line(conn, raw)
            if not conn.alive:
                return
        if len(conn.buf) > MAX_LINE:
            conn.send(self._error(None, RequestError(
                "bad_request", tr("Request too long (over {limit})", limit=_fmt_limit(MAX_LINE)))))
            conn.alive = False
            conn.sock.disconnectFromServer()

    # ------------------------------------------------------------------ requests
    @staticmethod
    def _error(rid, err: RequestError) -> dict:
        out = {"v": PROTOCOL_VERSION, "ok": False, "error": {"code": err.code, "message": err.message}}
        if rid is not None:
            out["id"] = rid
        return out

    def _handle_line(self, conn: _Conn, raw: bytes) -> None:
        rid = None
        try:
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise RequestError("bad_request", tr("The request is not valid JSON")) from None
            if not isinstance(msg, dict):
                raise RequestError("bad_request", tr("The request is not a JSON object"))
            rid = msg.get("id")
            if rid is not None and (isinstance(rid, bool) or not isinstance(rid, (str, int))):
                rid = None
                raise RequestError("bad_request", tr("Invalid field «{field}»", field="id"))
            v = msg.get("v")
            if v != PROTOCOL_VERSION or isinstance(v, bool):
                raise RequestError("unsupported_version",
                                   tr("Unsupported protocol version: {version} (this {app} speaks {ours})",
                                      version=repr(v), app=APP_NAME, ours=PROTOCOL_VERSION))
            op = msg.get("op")
            if op == "hello":
                conn.send(self._hello(rid))
            elif op == "import":
                self._start_import(conn, rid, msg)
            else:
                raise RequestError("unknown_op", tr("Unknown operation: {op}", op=repr(op)))
        except RequestError as err:
            conn.send(self._error(rid, err))

    def _hello(self, rid) -> dict:
        out = {"v": PROTOCOL_VERSION, "ok": True, "op": "hello", "app": APP_NAME,
               "app_version": __version__, "protocol": PROTOCOL_VERSION, "ops": list(OPS),
               "modes": list(MODES), "extensions": sorted(config.SUPPORTED_MEDIA_EXTS),
               "max_bytes": self.max_bytes, "max_line": MAX_LINE}
        if rid is not None:
            out["id"] = rid
        return out

    def _start_import(self, conn: _Conn, rid, msg: dict) -> None:
        if self._shut:
            raise RequestError("shutting_down", tr("{app} is closing", app=APP_NAME))
        path = msg.get("path")
        if not isinstance(path, str) or not path or "\0" in path:
            raise RequestError("bad_request", tr("Invalid field «{field}»", field="path"))
        if not os.path.isabs(path):
            raise RequestError("bad_request", tr("The path must be absolute: {path}", path=path))
        mode = msg.get("mode", "copy")
        if mode not in MODES:
            raise RequestError("bad_request", tr("Invalid field «{field}»", field="mode"))
        show = msg.get("show", False)
        if not isinstance(show, bool):
            raise RequestError("bad_request", tr("Invalid field «{field}»", field="show"))
        name = _clean_text(msg.get("name"), MAX_NAME_CHARS)
        source = _clean_text(msg.get("source"), MAX_SOURCE_CHARS)
        if self._pending >= MAX_PENDING:
            raise RequestError("busy", tr("Too many files are waiting: try again shortly"))
        job = _Job(conn, rid, os.path.normpath(path), name, mode, show, source)
        download_dir = Path(self._download_dir) if self._download_dir is not None \
            else config.effective_download_dir(self.library.settings)
        self._pending += 1
        self._pool.submit(self._work, job, download_dir)

    # ------------------------------------------------------------------ worker thread
    def _work(self, job: _Job, download_dir: Path) -> None:
        try:
            self._place(job, download_dir)
        except RequestError as err:
            job.error = err
        except _Cancelled:
            job.error = RequestError("shutting_down", tr("{app} is closing", app=APP_NAME))
        except OSError as exc:
            job.error = self._os_error(exc, job.path)
        except Exception as exc:  # never lose the response
            job.error = RequestError("io_error", str(exc))
        self._results.put(job)
        try:
            self._job_done.emit()
        except RuntimeError:
            pass

    def _os_error(self, exc: OSError, path: str) -> RequestError:
        if exc.errno in (errno.EACCES, errno.EPERM):
            return RequestError("permission_denied", tr("Permission denied: {path}", path=path))
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            return RequestError("no_space", tr("No space left on the disk"))
        return RequestError("io_error", tr("Couldn't save the file: {error}", error=exc.strerror or exc))

    def _place(self, job: _Job, download_dir: Path) -> None:
        src = job.path
        try:
            st = os.stat(src)
        except FileNotFoundError:
            raise RequestError("not_found", tr("File not found: {path}", path=src)) from None
        if not stat.S_ISREG(st.st_mode):
            raise RequestError("not_a_file", tr("Not a regular file: {path}", path=src))
        ext = os.path.splitext(src)[1].lower()
        if ext not in config.SUPPORTED_MEDIA_EXTS:
            raise RequestError("unsupported_type", tr("Unsupported format: {ext}",
                                                      ext=ext or tr("(no extension)")))
        if st.st_size == 0:
            raise RequestError("empty_file", tr("The file is empty: {path}", path=src))
        if st.st_size > self.max_bytes:
            raise RequestError("too_large", tr("The file is too large ({size}, the limit is {limit})",
                                               size=_fmt_limit(st.st_size),
                                               limit=_fmt_limit(self.max_bytes)))
        if not os.access(src, os.R_OK):
            raise RequestError("permission_denied", tr("Permission denied: {path}", path=src))

        if job.mode == "link" or _is_within(src, download_dir):
            job.final = src                     # used in place (already in the sound folder)
            return
        os.makedirs(download_dir, exist_ok=True)
        filename = sanitize_filename(os.path.basename(src)) or (tr("sound") + ext)
        if job.mode == "move" and not os.path.islink(src):
            final = self._link_into(src, download_dir, filename)   # same filesystem: a rename
            if final is not None:
                job.final, job.created, job.remove_after_add = final, True, src
                return
        final = self._copy_into(src, download_dir, filename)
        job.final, job.created = final, True
        if job.mode == "move":
            job.remove_after_add = src
        if self._cancel.is_set():
            self._unlink(final)
            raise _Cancelled()

    @staticmethod
    def _link_into(src: str, directory: Path, filename: str) -> str | None:
        """Hard link under a free name (atomic, never overwrites). None if it needs a copy."""
        for _ in range(100):
            target = _unique_target(directory, filename)
            try:
                os.link(src, target)
                return str(target)
            except FileExistsError:
                continue
            except OSError as exc:
                # EINVAL/EACCES: Windows volumes without hard links (FAT, exFAT, network shares)
                if exc.errno in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOTSUP, errno.EOPNOTSUPP,
                                 errno.EINVAL, errno.EACCES):
                    return None
                raise
        raise OSError(errno.EEXIST, tr("no free file name available"))

    def _copy_into(self, src: str, directory: Path, filename: str) -> str:
        target = _unique_target(directory, filename)
        part = target.with_name(target.name + ".part")
        try:
            with open(src, "rb") as fin, open(part, "xb") as fout:
                while True:
                    if self._cancel.is_set():
                        raise _Cancelled()
                    chunk = fin.read(_COPY_CHUNK)
                    if not chunk:
                        break
                    fout.write(chunk)
            for _ in range(100):           # commit without overwriting (like web_import)
                try:
                    os.link(part, target)
                except FileExistsError:
                    target = _unique_target(directory, filename)
                    continue
                except OSError:
                    if target.exists():
                        target = _unique_target(directory, filename)
                        continue
                    os.rename(part, target)
                    return str(target)
                os.unlink(part)
                return str(target)
            raise OSError(errno.EEXIST, tr("no free file name available"))
        except BaseException:
            self._unlink(str(part))
            raise

    @staticmethod
    def _unlink(path: str | None) -> None:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass

    # ------------------------------------------------------------------ results (GUI thread)
    def _drain(self) -> None:
        while True:
            try:
                job = self._results.get_nowait()
            except queue.Empty:
                return
            self._pending = max(0, self._pending - 1)
            self._finish(job)

    def _finish(self, job: _Job) -> None:
        err = job.error
        sound = None
        if err is None:
            try:
                name = job.name or Path(job.path).stem or None
                sound = self.library.add_sound(job.final, name=name)
            except (ValueError, OSError) as exc:
                if job.created:
                    self._unlink(job.final)
                err = RequestError("io_error", tr("«{name}»: couldn't add it to the library ({error}).",
                                                  name=job.name or Path(job.path).stem, error=exc))
        if err is not None:
            job.conn.send(self._error(job.rid, err))
            # No error notice when the client is gone: it cancelled (Nagare removes the file it
            # handed over), so the failure is expected and nobody is waiting for it.
            if err.code != "shutting_down" and job.conn.alive:
                self.failed.emit(err.message)
            return
        if job.remove_after_add and job.remove_after_add != job.final:
            self._unlink(job.remove_after_add)
        out = {"v": PROTOCOL_VERSION, "ok": True, "op": "import",
               "sound": {"id": sound.id, "name": sound.name, "path": sound.path}}
        if job.rid is not None:
            out["id"] = job.rid
        job.conn.send(out)
        if not self._shut:
            self.imported.emit(sound.id, sound.name, job.source or "", job.show)
