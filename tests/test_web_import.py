"""Web import links: wavelink:// (myinstants "Add to Wave Link"), soundpad:// and http(s).

Parsing, file names from the link's title, a real download from a local HTTP server, and the
drag-and-drop link extraction of the main window. Offscreen, no audio: safe while PoundSad runs.
"""
import http.server
import os
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import quote

from _util import check, make_tone, summary

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QMimeData, QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from soundboard.config import Library  # noqa: E402
from soundboard.web_import import (MAX_NAME_BYTES, MAX_NAME_CHARS, WebImporter,  # noqa: E402
                                   clean_title, filename_for_title, parse_web_link)
from soundboard.ui.main_window import MainWindow  # noqa: E402

MP3 = "https://www.myinstants.com/media/sounds/movie_1.mp3"
REAL = "wavelink://sound/load?name=BRUH&url=https%3A%2F%2Fwww.myinstants.com%2Fmedia%2Fsounds%2Fmovie_1.mp3"


def wl(name, url, extra=""):
    q = (f"name={quote(name, safe='')}&" if name is not None else "") + f"url={quote(url, safe='')}"
    return f"wavelink://sound/load?{q}{extra}"


# ------------------------------------------------------------------ parsing
check("myinstants link (as on the site): mp3 URL + title", parse_web_link(REAL) == (MP3, "BRUH"))
check("scheme/host/path case-insensitive, trailing slash, spaces around",
      parse_web_link("  WaveLink://SOUND/Load/?url=" + quote(MP3, safe="") + "  ") == (MP3, None))
check("url before name, encoded title decoded once",
      parse_web_link("wavelink://sound/load?url=" + quote(MP3, safe="") + "&name=50%2525%20off")
      == (MP3, "50%25 off"))
check("raw (unencoded) http url in the query", parse_web_link(f"wavelink://sound/load?url={MP3}") == (MP3, None))
check("no name -> None title", parse_web_link(wl(None, MP3)) == (MP3, None))
check("empty/blank name -> None title", parse_web_link(wl("  ", MP3)) == (MP3, None))
check("control chars and runs of spaces in the title collapsed",
      parse_web_link(wl("a\n\tb​  c", MP3)) == (MP3, "a b c"))
for label, link in [
    ("no url", "wavelink://sound/load?name=BRUH"),
    ("empty url", "wavelink://sound/load?url="),
    ("two urls", wl("x", MP3, "&url=" + quote("https://e.org/b.mp3", safe=""))),
    ("file: url", wl("x", "file:///etc/passwd")),
    ("javascript: url", wl("x", "javascript:alert(1)")),
    ("url without host", wl("x", "https:///a.mp3")),
    ("control char in url", wl("x", "https://e.org/a\n.mp3")),
    ("raw control char in the link", REAL.replace("BRUH", "BR\x01UH")),
    ("other host", "wavelink://audio/load?url=" + quote(MP3, safe="")),
    ("other action", "wavelink://sound/play?url=" + quote(MP3, safe="")),
    ("no host", "wavelink:sound/load?url=" + quote(MP3, safe="")),
    ("too many fields", wl("x", MP3, "&a=1" * 30)),
]:
    check(f"rejected: {label}", parse_web_link(link) is None, repr(parse_web_link(link)))
check("soundpad:// still accepted (no title)",
      parse_web_link("soundpad://sound/url/" + MP3) == (MP3, None))
check("plain http(s) still accepted", parse_web_link(MP3) == (MP3, None))
check("non-string / empty rejected", parse_web_link(None) is None and parse_web_link("") is None)
check("clean_title: long title cut at MAX_NAME_CHARS", len(clean_title("x" * 500)) == MAX_NAME_CHARS)
check("'+' in the title is a space, '+' in a URL is kept (raw or %2B)",
      parse_web_link("wavelink://sound/load?name=a+b&url=https://e.org/a+b.mp3")
      == ("https://e.org/a+b.mp3", "a b")
      and parse_web_link(wl("x", "https://e.org/a+b.mp3?k=1&j=2"))
      == ("https://e.org/a+b.mp3?k=1&j=2", "x"))
check("emoji joined by ZWJ stay whole, bidi marks removed",
      clean_title("fam \U0001F468\u200d\U0001F469\u200d\U0001F467 \u202eok") == "fam \U0001F468\u200d\U0001F469\u200d\U0001F467 ok")
check("title of only dots -> no title", parse_web_link(wl("..", MP3)) == (MP3, None)
      and clean_title(" . ") is None)

# ------------------------------------------------------------------ file names
check("title replaces the site's file name", filename_for_title("BRUH", "movie_1.mp3") == "BRUH.mp3")
check("unportable characters become '-'",
      filename_for_title('AC/DC: who?*<>|"\\', "x.mp3") == "AC-DC- who-------.mp3",
      filename_for_title('AC/DC: who?*<>|"\\', "x.mp3"))
check("title already ending in the extension: not doubled",
      filename_for_title("song.MP3", "movie_1.mp3") == "song.mp3")
check("other dotted title keeps its dot", filename_for_title("v1.2 final", "a.ogg") == "v1.2 final.ogg")
check("leading dots dropped (no hidden file)", filename_for_title("..hidden", "a.mp3") == "hidden.mp3")
check("Windows device names get a '_' (CON, com1.x, Lpt9)",
      filename_for_title("CON", "a.mp3") == "CON_.mp3"
      and filename_for_title("com1.final", "a.mp3") == "com1_.final.mp3"
      and filename_for_title("Lpt9", "a.wav") == "Lpt9_.wav"
      and filename_for_title("CONSOLE", "a.mp3") == "CONSOLE.mp3")
check("nothing usable left -> the chosen file name", filename_for_title("...", "movie_1.mp3") == "movie_1.mp3")
long = filename_for_title("è" * 300, "a.mp3")
check("long title truncated by chars and UTF-8 bytes, extension kept",
      long.endswith(".mp3") and len(long) <= MAX_NAME_CHARS
      and len(long[:-4].encode()) <= MAX_NAME_BYTES, f"{len(long)} chars")

# ------------------------------------------------------------------ real download (local server)
d = tempfile.mkdtemp()
tone = open(make_tone(os.path.join(d, "tone.wav"), 440, 0.5), "rb").read()


class _Serve(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/media/sounds/movie_1.wav":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(tone)))
        self.end_headers()
        self.wfile.write(tone)

    def log_message(self, *a):
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Serve)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
src = f"http://127.0.0.1:{srv.server_address[1]}/media/sounds/movie_1.wav"
dl = os.path.join(d, "dl")
os.makedirs(dl)
lib = Library(os.path.join(d, "cfg"))
lib.update_settings(download_dir=dl)
imp = WebImporter(lib)
started, done, failed = [], [], []
imp.started.connect(started.append)
imp.finished.connect(lambda sid, name: done.append((sid, name)))
imp.failed.connect(failed.append)


def wait(n_done, n_failed=0, secs=10):
    t0 = time.monotonic()
    while (len(done) < n_done or len(failed) < n_failed) and time.monotonic() - t0 < secs:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        time.sleep(0.01)
    for _ in range(10):
        app.processEvents()


check("wavelink import accepted", imp.import_url(wl("BRUH moment", src)))
wait(1)
check("started shows the title", started == ["BRUH moment"], str(started))
check("downloaded as «BRUH moment.wav», sound named after the title",
      len(done) == 1 and done[0][1] == "BRUH moment" and sorted(os.listdir(dl)) == ["BRUH moment.wav"]
      and lib.get(done[0][0]).path == os.path.join(dl, "BRUH moment.wav") and not failed,
      f"{done} {os.listdir(dl)} {failed}")
imp.import_url(wl("BRUH moment", src))
wait(2)
check("same title again: «BRUH moment (2).wav», sound name stays the title",
      len(done) == 2 and done[1][1] == "BRUH moment" and "BRUH moment (2).wav" in os.listdir(dl),
      f"{done} {os.listdir(dl)}")
imp.import_url(wl(None, src))
wait(3)
check("no title: the site's file name, as before",
      len(done) == 3 and done[2][1] == "movie_1" and "movie_1.wav" in os.listdir(dl), f"{done}")
check("bad wavelink link: refused at once with a message naming wavelink://",
      imp.import_url("wavelink://sound/load?name=x") is False and len(failed) == 1
      and "wavelink://" in failed[0], str(failed))
imp.import_url(wl("Missing", src.replace("movie_1", "nope")))
wait(3, 2)
check("HTTP error: reported with the title, nothing left behind",
      len(failed) == 2 and "Missing" in failed[1] and not any(n.startswith("Missing") for n in os.listdir(dl)),
      f"{failed} {os.listdir(dl)}")
srv.shutdown()

# ------------------------------------------------------------------ drag and drop from a browser
win = SimpleNamespace(_web_importer=object())


def dropped(urls=None, text=None):
    md = QMimeData()
    if urls is not None:
        md.setUrls([QUrl(u) for u in urls])
    if text is not None:
        md.setText(text)
    return MainWindow._web_urls(win, md)


got = dropped(urls=[REAL])
check("dragged «Add to Wave Link» button: the wavelink link itself (keeps the title)",
      len(got) == 1 and parse_web_link(got[0]) == (MP3, "BRUH"), str(got))
check("same sound as wavelink + direct link: one download, the one with the title (any order)",
      [parse_web_link(x) for x in dropped(urls=[REAL, MP3])] == [(MP3, "BRUH")]
      and [parse_web_link(x) for x in dropped(urls=[MP3, REAL])] == [(MP3, "BRUH")])
check("wavelink link dropped as text", [parse_web_link(x) for x in dropped(text=REAL)] == [(MP3, "BRUH")])
check("local files and unsupported links ignored",
      dropped(urls=["file:///tmp/a.mp3", "wavelink://sound/load?name=x"]) == [])
check("no importer: nothing accepted",
      MainWindow._web_urls(SimpleNamespace(_web_importer=None), QMimeData()) == [])

raise SystemExit(summary())
