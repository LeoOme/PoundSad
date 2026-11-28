"""Local import socket (import_server.py + import_client.py, docs/IMPORT_PROTOCOL.md).

Everything runs in a private $XDG_RUNTIME_DIR with its own instance id: the socket of a PoundSad
that is open on this desktop is never touched. No audio, PipeWire or KDE involved.
"""
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading

from _util import check, make_tone, pump, summary, wait_for

TMP = tempfile.mkdtemp(prefix="sb_imp_")
RUNTIME = os.path.join(TMP, "run")
os.makedirs(RUNTIME, mode=0o700)
os.environ.update({
    "QT_QPA_PLATFORM": "offscreen",
    "XDG_RUNTIME_DIR": RUNTIME,
    "XDG_CONFIG_HOME": os.path.join(TMP, "cfg"),
    "SOUNDBOARD_INSTANCE_ID": f"test_import_{os.getpid()}",
})

from PySide6.QtWidgets import QApplication  # noqa: E402

from soundboard import import_client, import_server  # noqa: E402
from soundboard.config import Library  # noqa: E402
from soundboard.import_client import PoundSadClient, PoundSadError, PoundSadNotRunning  # noqa: E402
from soundboard.import_server import ImportServer  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


def in_thread(fn, timeout: float = 20.0):
    """Run a blocking client call while the Qt loop serves it. Returns (result, exception)."""
    box = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["e"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    wait_for(lambda: not t.is_alive(), timeout)
    return box.get("r"), box.get("e")


def raw_exchange(lines: list[bytes], expect: int, timeout: float = 10.0) -> list:
    """Send raw bytes, read ``expect`` response lines (JSON-decoded); fewer if the server closes."""
    def go():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(srv.path)
        for ln in lines:
            s.sendall(ln)
        buf, out = b"", []
        while len(out) < expect:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf and len(out) < expect:
                ln, buf = buf.split(b"\n", 1)
                out.append(json.loads(ln))
        s.close()
        return out
    r, e = in_thread(go, timeout + 5)
    if e:
        raise e
    return r


def err_code(e) -> str:
    return getattr(e, "code", repr(e))


# ------------------------------------------------------------------ socket path
path = import_client.socket_path()
check("socket path: $XDG_RUNTIME_DIR/poundsad/import-<instance>.sock",
      path == os.path.join(RUNTIME, "poundsad", f"import-test_import_{os.getpid()}.sock"), str(path))
saved = os.environ.pop("SOUNDBOARD_INSTANCE_ID")
check("socket path without an instance id: import.sock",
      import_client.socket_path() == os.path.join(RUNTIME, "poundsad", "import.sock"))
os.environ["SOUNDBOARD_INSTANCE_ID"] = saved
os.environ["XDG_RUNTIME_DIR"] = "relative/dir"
check("socket path: None without a usable $XDG_RUNTIME_DIR", import_client.socket_path() is None)
os.environ["XDG_RUNTIME_DIR"] = RUNTIME

# ------------------------------------------------------------------ not running
r, e = in_thread(lambda: PoundSadClient().connect())
check("client: PoundSadNotRunning when nothing listens", isinstance(e, PoundSadNotRunning), repr(e))
check("is_running() False when nothing listens", not import_client.is_running())
check("CLI: exit 3 when PoundSad is not running", import_client.main([os.path.join(TMP, "x.mp3")]) == 3)

# ------------------------------------------------------------------ start
lib = Library(os.path.join(TMP, "cfg", "soundboard"))
DL = os.path.join(TMP, "Musica", "soundboard")
SRC = os.path.join(TMP, "Scaricati", "Nagare")
os.makedirs(SRC)
srv = ImportServer(lib, download_dir=DL)
imported, failed = [], []
srv.imported.connect(lambda *a: imported.append(a))
srv.failed.connect(failed.append)
check("server starts listening", srv.start() and srv.is_listening())
st_dir, st_sock = os.stat(os.path.dirname(srv.path)), os.lstat(srv.path)
check("socket dir is 0700", stat.S_IMODE(st_dir.st_mode) == 0o700, oct(st_dir.st_mode))
check("socket is a socket, 0600", stat.S_ISSOCK(st_sock.st_mode) and stat.S_IMODE(st_sock.st_mode) == 0o600,
      oct(st_sock.st_mode))
check("is_running() True", in_thread(import_client.is_running)[0] is True)

# ------------------------------------------------------------------ hello
r, e = in_thread(lambda: PoundSadClient().connect().hello(client="nagare/1.0.0"))
check("hello: app, protocol 1, ops, modes",
      e is None and r["app"] == "PoundSad" and r["protocol"] == 1 and r["ops"] == ["hello", "import"]
      and r["modes"] == ["copy", "move", "link"] and r["ok"] is True, repr(r or e))
check("hello: lists the media extensions and limits",
      e is None and ".mp3" in r["extensions"] and ".mkv" in r["extensions"] and ".opus" in r["extensions"]
      and r["max_bytes"] == import_server.MAX_BYTES and r["max_line"] == 64 * 1024, repr(r or e))

# ------------------------------------------------------------------ import: copy
tone = make_tone(os.path.join(SRC, "Clip di prova [abc123].wav"), 440, 0.3)
data = open(tone, "rb").read()
r, e = in_thread(lambda: PoundSadClient().connect().import_file(tone, source="Nagare"))
check("copy: answered with the new sound", e is None and r.get("id") and r.get("name") == "Clip di prova [abc123]",
      repr(r or e))
final = (r or {}).get("path", "")
check("copy: file copied into the sound folder, source kept",
      os.path.dirname(final) == DL and os.path.isfile(tone) and open(final, "rb").read() == data
      and os.stat(final).st_ino != os.stat(tone).st_ino, final)
s = lib.get(r["id"]) if r else None
check("copy: sound in the library, pointing at the copy", s is not None and s.path == final)
check("copy: imported signal (id, name, source, show=False)",
      wait_for(lambda: imported, 2) and imported[-1] == (r["id"], r["name"], "Nagare", False), str(imported))
check("copy: no .part left", not [f for f in os.listdir(DL) if f.endswith(".part")])

r2, e = in_thread(lambda: PoundSadClient().connect().import_file(tone, name="  Secondo\x07 nome ", show=True))
check("copy again: never overwrites, '(2)' name", e is None and r2["path"].endswith("Clip di prova [abc123] (2).wav"),
      repr(r2 or e))
check("name field: control characters stripped and trimmed", e is None and r2["name"] == "Secondo nome", repr(r2))
check("show=True reaches the UI signal", imported and imported[-1][3] is True)

# ------------------------------------------------------------------ import: move / link / in place
mv = make_tone(os.path.join(SRC, "da spostare.wav"), 500, 0.2)
ino = os.stat(mv).st_ino
r, e = in_thread(lambda: PoundSadClient().connect().import_file(mv, mode="move"))
check("move (same filesystem): source gone, same inode in the sound folder",
      e is None and not os.path.exists(mv) and os.path.dirname(r["path"]) == DL and os.stat(r["path"]).st_ino == ino,
      repr(r or e))

mv2 = make_tone(os.path.join(SRC, "altro fs.wav"), 520, 0.2)
orig_link_into = ImportServer.__dict__["_link_into"]
ImportServer._link_into = staticmethod(lambda *a: None)      # as if across filesystems (EXDEV)
r, e = in_thread(lambda: PoundSadClient().connect().import_file(mv2, mode="move"))
ImportServer._link_into = orig_link_into
check("move (other filesystem): copied, then the source is removed",
      e is None and not os.path.exists(mv2) and os.path.isfile(r["path"]) and os.path.dirname(r["path"]) == DL,
      repr(r or e))

ln = make_tone(os.path.join(SRC, "sul posto.wav"), 540, 0.2)
before = sorted(os.listdir(DL))
r, e = in_thread(lambda: PoundSadClient().connect().import_file(ln, mode="link"))
check("link: used where it is, nothing copied",
      e is None and r["path"] == ln and sorted(os.listdir(DL)) == before and os.path.isfile(ln), repr(r or e))

inside = make_tone(os.path.join(DL, "gia qui.wav"), 560, 0.2)
before = sorted(os.listdir(DL))
r, e = in_thread(lambda: PoundSadClient().connect().import_file(inside, mode="move"))
check("file already in the sound folder: used in place (no copy, not deleted)",
      e is None and r["path"] == inside and sorted(os.listdir(DL)) == before, repr(r or e))

vid = os.path.join(SRC, "video.mkv")
shutil.copyfile(tone, vid)          # content doesn't matter here: only the extension is checked
r, e = in_thread(lambda: PoundSadClient().connect().import_file(vid))
check("video extension (.mkv) accepted", e is None and r["path"].endswith("video.mkv"), repr(r or e))

# ------------------------------------------------------------------ refusals
os.makedirs(os.path.join(SRC, "cartella.mp3"))
open(os.path.join(SRC, "vuoto.mp3"), "wb").close()
with open(os.path.join(SRC, "testo.txt"), "w") as f:
    f.write("x")
n_before = len(lib.sounds)
failed.clear()
for label, p, code in (("missing file", os.path.join(SRC, "manca.mp3"), "not_found"),
                       ("directory", os.path.join(SRC, "cartella.mp3"), "not_a_file"),
                       ("unsupported extension", os.path.join(SRC, "testo.txt"), "unsupported_type"),
                       ("empty file", os.path.join(SRC, "vuoto.mp3"), "empty_file")):
    r, e = in_thread(lambda p=p: PoundSadClient().connect().import_file(p))
    check(f"refused: {label} -> {code}", isinstance(e, PoundSadError) and e.code == code and e.message,
          f"{err_code(e)} {getattr(e, 'message', '')}")
check("refusals: translated message (Italian UI)",
      isinstance(e, PoundSadError) and "vuoto" in e.message.lower(), getattr(e, "message", ""))
check("refusals: nothing added, UI told about each", len(lib.sounds) == n_before
      and wait_for(lambda: len(failed) == 4, 2), str(failed))

srv.max_bytes = 10
r, e = in_thread(lambda: PoundSadClient().connect().import_file(tone))
check("refused: too large -> too_large", isinstance(e, PoundSadError) and e.code == "too_large", repr(e))
srv.max_bytes = import_server.MAX_BYTES

resp = raw_exchange([
    b'{"v":1,"op":"import","id":"a","path":"relativo/file.mp3"}\n',
    b'not json\n',
    b'[1,2]\n',
    b'{"v":2,"op":"hello","id":"b"}\n',
    b'{"v":1,"op":"delete","id":"c"}\n',
    b'{"v":1,"op":"import","id":"d","path":"/x.mp3","mode":"rename"}\n',
    b'{"v":1,"op":"import","id":"e","path":"/x.mp3","show":"yes"}\n',
    b'{"v":1,"op":"import","id":"f","path":"/x.mp3","name":5}\n',
    b'{"v":1,"op":"import","id":{"x":1},"path":"/x.mp3"}\n',
    b'\n',
    b'{"v":1,"op":"hello","id":7}\n',
], expect=10)
codes = [(x.get("id"), x["error"]["code"] if not x["ok"] else "ok") for x in resp]
check("protocol errors: codes and ids, connection stays usable",
      codes == [("a", "bad_request"), (None, "bad_request"), (None, "bad_request"),
                ("b", "unsupported_version"), ("c", "unknown_op"), ("d", "bad_request"),
                ("e", "bad_request"), ("f", "bad_request"), (None, "bad_request"), (7, "ok")], str(codes))
check("every response carries v=1", all(x.get("v") == 1 for x in resp))

resp = raw_exchange([b"x" * (64 * 1024 + 10)], expect=2)
check("line over 64 KiB: one bad_request, then the server closes",
      len(resp) == 1 and resp[0]["error"]["code"] == "bad_request", str(resp)[:200])

# several requests on one connection (pipelined): matched by id
p1 = make_tone(os.path.join(SRC, "uno.wav"), 600, 0.2)
p2 = make_tone(os.path.join(SRC, "due.wav"), 620, 0.2)
resp = raw_exchange([(json.dumps({"v": 1, "op": "import", "id": "i1", "path": p1}) + "\n").encode(),
                     (json.dumps({"v": 1, "op": "import", "id": "i2", "path": p2}) + "\n").encode()],
                    expect=2)
check("pipelined imports: both answered, by id",
      sorted((x["id"], x["ok"], x["sound"]["name"]) for x in resp) == [("i1", True, "uno"), ("i2", True, "due")],
      str(resp))

# busy
saved_max = import_server.MAX_PENDING
import_server.MAX_PENDING = 0
r, e = in_thread(lambda: PoundSadClient().connect().import_file(p1))
import_server.MAX_PENDING = saved_max
check("queue full -> busy", isinstance(e, PoundSadError) and e.code == "busy", repr(e))

# the library refuses: the copy is removed; with move the source stays
orig_add = lib.add_sound


def refuse(*a, **k):
    raise ValueError("no")


lib.add_sound = refuse
before = sorted(os.listdir(DL))
mv3 = make_tone(os.path.join(SRC, "resta.wav"), 640, 0.2)
r, e = in_thread(lambda: PoundSadClient().connect().import_file(mv3, mode="move"))
lib.add_sound = orig_add
check("library refuses: io_error, copy removed, move source kept",
      isinstance(e, PoundSadError) and e.code == "io_error" and sorted(os.listdir(DL)) == before
      and os.path.isfile(mv3), f"{e!r} {sorted(set(os.listdir(DL)) - set(before))}")

# another user's process is refused (SO_PEERCRED)
pair = socket.socketpair(socket.AF_UNIX)
check("_peer_uid reads our uid on a socketpair", import_server._peer_uid(pair[0].fileno()) == os.getuid())
for x in pair:
    x.close()
orig_peer = import_server._peer_uid
import_server._peer_uid = lambda fd: os.getuid() + 1
r, e = in_thread(lambda: PoundSadClient().connect().hello())
import_server._peer_uid = orig_peer
check("connection from another uid: closed without an answer", isinstance(e, ConnectionError), repr(e))

# cancelled copy leaves no .part
big = os.path.join(SRC, "grande.wav")
with open(big, "wb") as f:
    f.write(b"\0" * (3 * 1024 * 1024))
srv._cancel.set()
try:
    srv._copy_into(big, __import__("pathlib").Path(DL), "grande.wav")
    cancelled = False
except import_server._Cancelled:
    cancelled = True
srv._cancel.clear()
check("cancelled copy: raises and leaves no .part",
      cancelled and not [f for f in os.listdir(DL) if f.endswith(".part") or f.startswith("grande")])

# CLI against the live server
cli_src = make_tone(os.path.join(SRC, "da riga di comando.wav"), 660, 0.2)
r, e = in_thread(lambda: import_client.main(["--name", "CLI", cli_src]))
check("CLI: exit 0 and the sound is added", r == 0 and any(s.name == "CLI" for s in lib.sounds), repr(r or e))
r, e = in_thread(lambda: import_client.main([os.path.join(SRC, "testo.txt")]))
check("CLI: exit 1 when refused", r == 1, repr(r or e))

# ------------------------------------------------------------------ Nagare 1.1.0, as it really sends
# (host/nagare_host/poundsad.py): a hard link in a private 0700 work folder, removed right after the
# answer; title-based names (clip range with "·" and "–", cut at 120 with "…"); several files one
# after the other on one client; always copy / show=false / source "Nagare".
import time  # noqa: E402

WORK = os.path.join(TMP, "cache", "nagare", "work")
os.makedirs(WORK)
nag_files = [make_tone(os.path.join(SRC, "Me at the zoo [jNQXAC9IVRw] [clip 00m01s-00m05s].opus"), 700, 0.2),
             make_tone(os.path.join(SRC, "Lungo.weba"), 720, 0.2, ("-c:a", "libopus", "-f", "webm"))]
nag_names = ["Me at the zoo · 00m01s–00m05s", "T" * 119 + "…"]
client = PoundSadClient()
got = []
for f, nm in zip(nag_files, nag_names):
    private = tempfile.mkdtemp(prefix="poundsad-", dir=WORK)
    link = os.path.join(private, os.path.basename(f))
    os.link(f, link)
    r, e = in_thread(lambda link=link, nm=nm: client.import_file(link, name=nm, mode="copy", show=False,
                                                                 source="Nagare", timeout=300))
    shutil.rmtree(private)                    # Nagare removes the link as soon as we answer
    got.append((r, e))
client.close()
check("Nagare flow: both files on one client, names kept exactly",
      [e for _r, e in got] == [None, None] and [r["name"] for r, _e in got] == nag_names, repr(got))
check("Nagare flow: copies in the sound folder survive the removal of the private links",
      all(os.path.dirname(r["path"]) == DL and os.path.isfile(r["path"]) for r, _e in got)
      and os.path.basename(got[0][0]["path"]) == os.path.basename(nag_files[0]))
check(".weba (WebM audio) accepted", got[1][1] is None and got[1][0]["path"].endswith(".weba"))
check("Nagare flow: UI told 'from Nagare', window not raised",
      imported[-1][2:] == ("Nagare", False), str(imported[-1]))

# abort(): from another thread, while PoundSad copies a file
orig_copy = ImportServer.__dict__["_copy_into"]


def slow_copy(self, *a):
    time.sleep(1.5)
    return orig_copy(self, *a)


ImportServer._copy_into = slow_copy
slowf = make_tone(os.path.join(SRC, "lento.wav"), 740, 0.2)
client = PoundSadClient()
client.connect()
timer = threading.Timer(0.3, client.abort)
t0 = time.monotonic()
timer.start()
r, e = in_thread(lambda: client.import_file(slowf))
dt = time.monotonic() - t0
check("abort(): the blocked import raises ConnectionAbortedError right away",
      isinstance(e, ConnectionAbortedError) and dt < 1.2, f"{e!r} after {dt:.2f}s")
check("abort(): PoundSad still finishes the copy it started (sound added)",
      wait_for(lambda: any(snd.name == "lento" for snd in lib.sounds), 5))
r, e = in_thread(lambda: client.import_file(slowf))
check("abort(): later requests on the same client fail until close()",
      isinstance(e, ConnectionAbortedError), repr(e))
client.close()
ImportServer._copy_into = orig_copy
r, e = in_thread(lambda: client.import_file(slowf))
check("abort(): after close() the client connects again and works", e is None and r.get("id"), repr(e))
client.close()
fresh = PoundSadClient()
fresh.abort()                                  # nothing in progress: a no-op
r, e = in_thread(lambda: fresh.connect().hello())
check("abort() before connect(): nothing to interrupt, the client works", e is None and r["ok"], repr(e))
fresh.close()
c3 = PoundSadClient()
connecting = threading.Event()
orig_connect_sock = socket.socket.connect


def connect_then_abort(sock, addr):          # abort() lands while connect() is in progress
    orig_connect_sock(sock, addr)
    if addr == srv.path and not connecting.is_set():
        connecting.set()
        c3.abort()


socket.socket.connect = connect_then_abort
try:
    r, e = in_thread(lambda: c3.connect().hello())
finally:
    socket.socket.connect = orig_connect_sock
check("abort() during connect(): honoured (the request fails)", isinstance(e, ConnectionAbortedError), repr(e))
c3.close()

# ------------------------------------------------------------------ stale / live socket on start
other = ImportServer(lib, download_dir=DL)
check("second server on the same live socket: refuses to start", other.start() is False and srv.is_listening())
other.shutdown()
check("…and its shutdown leaves the live socket alone", os.path.exists(srv.path) and srv.is_listening())

# ------------------------------------------------------------------ shutdown
sock_path = srv.path
srv.shutdown()
srv.shutdown()   # idempotent
check("shutdown: socket file removed, not listening", not os.path.exists(sock_path) and not srv.is_listening())
r, e = in_thread(lambda: PoundSadClient().connect().hello())
check("after shutdown: clients see PoundSadNotRunning", isinstance(e, PoundSadNotRunning), repr(e))

stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
stale.bind(sock_path)
stale.close()                                  # leaves a dead socket file, as after a crash
srv3 = ImportServer(lib, download_dir=DL)
check("stale socket after a crash: replaced on start", srv3.start() and srv3.is_listening())
r, e = in_thread(lambda: PoundSadClient().connect().hello())
check("…and it answers", e is None and r["ok"], repr(e))

# ------------------------------------------------------------------ app wiring
from soundboard import app as sbapp  # noqa: E402


from PySide6.QtCore import QObject  # noqa: E402


class _Win(QObject):
    def __init__(self):
        super().__init__()
        self.msgs, self.selected = [], []

    def show_message(self, text, level="info"):
        self.msgs.append((level, text))

    def select_sound(self, sid):
        self.selected.append(sid)


srv3.shutdown()
win = _Win()
parts = sbapp.Components(lib, None, None, None)
parts.window = win
srv4 = sbapp._start_import_server(parts)
check("app: _start_import_server listens", srv4.is_listening())
srv4._download_dir = DL
w1 = make_tone(os.path.join(SRC, "toast.wav"), 680, 0.2)
r, e = in_thread(lambda: PoundSadClient().connect().import_file(w1, source="Nagare"))
check("app: toast 'Aggiunto da Nagare: …' and the sound is selected",
      e is None and wait_for(lambda: win.selected == [r["id"]], 2)
      and ("info", "Aggiunto da Nagare: toast") in win.msgs, f"{win.msgs} {e!r}")
r, e = in_thread(lambda: PoundSadClient().connect().import_file(os.path.join(SRC, "testo.txt")))
check("app: refusals shown as an error toast", wait_for(lambda: win.msgs and win.msgs[-1][0] == "error", 2),
      str(win.msgs))
parts.import_server = srv4
parts.shutdown = lambda: srv4.shutdown()      # only the part under test
srv4.shutdown()
check("app: shutdown removes the socket", not os.path.exists(sock_path))

lib.flush()
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
