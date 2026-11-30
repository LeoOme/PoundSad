"""Client of PoundSad's local import socket: hand PoundSad a file that is already on disk.

Standard library only (no Qt, no PoundSad imports beyond this file), so other programs can copy
this module as it is (MIT license), e.g. the local host of the Nagare browser extension.
The protocol is described in docs/IMPORT_PROTOCOL.md. Transport: a UNIX socket on Linux and
macOS, a per-user named pipe on Windows (``socket_path()`` says where).

Command line, handy for trying it out::

    python3 -m soundboard.import_client [--mode copy|move|link] [--name NAME] [--show] FILE...

Exit status: 0 every file was added, 1 at least one was refused, 3 PoundSad is not running.

From Python::

    from import_client import PoundSadClient, PoundSadError, PoundSadNotRunning
    try:
        with PoundSadClient() as client:
            sound = client.import_file("/home/me/Downloads/Nagare/clip.mp3", source="Nagare")
    except PoundSadNotRunning:
        ...   # PoundSad is closed: keep the file where it is, tell the user
    except PoundSadError as exc:
        ...   # refused: exc.code (stable, see the protocol) and exc.message (translated)

To stop waiting for an answer (the user cancelled), call ``client.abort()`` from another thread:
the blocked call raises ``ConnectionAbortedError`` at once, and so does any later request until
the client is closed. PoundSad still finishes a copy it has already started.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import socket
import sys
import time

PROTOCOL_VERSION = 1
SOCKET_DIR = "poundsad"
MAX_LINE = 64 * 1024              # one request or response line, newline excluded
CONNECT_TIMEOUT_S = 2.0
IMPORT_TIMEOUT_S = 300.0          # a copy of a multi-GB video may take a while


IS_WINDOWS = sys.platform == "win32"
PIPE_PREFIX = "\\\\.\\pipe\\"


def _user_tag() -> str:
    if hasattr(os, "getuid"):
        return str(os.getuid())
    name = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return "".join(c for c in name if c.isalnum() or c in "-_.")[:40] or "user"


def socket_path() -> str | None:
    """Where PoundSad listens, or None when it can't be listening.

    * Linux: ``$XDG_RUNTIME_DIR/poundsad/import.sock`` (None without a usable ``$XDG_RUNTIME_DIR``);
    * macOS: ``$TMPDIR/poundsad/import.sock`` (``$TMPDIR`` is per user, mode 0700;
      ``$XDG_RUNTIME_DIR`` wins when set);
    * Windows: the named pipe ``\\\\.\\pipe\\poundsad-import-<user name>``.

    ``SOUNDBOARD_INSTANCE_ID`` (PoundSad's test isolation) adds a suffix: ``import-<id>.sock``."""
    inst = re.sub(r"[^A-Za-z0-9_.-]", "", os.environ.get("SOUNDBOARD_INSTANCE_ID", ""))[:40]
    if IS_WINDOWS:
        return f"{PIPE_PREFIX}poundsad-import-{_user_tag()}" + (f"-{inst}" if inst else "")
    base = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not base and sys.platform == "darwin":
        base = os.environ.get("TMPDIR") or ""
    if not (base and os.path.isabs(base) and os.path.isdir(base)):
        return None
    path = os.path.join(base, SOCKET_DIR, f"import-{inst}.sock" if inst else "import.sock")
    limit = 104 if sys.platform == "darwin" else 108   # sun_path size
    return path if len(os.fsencode(path)) < limit else None


class _PipeConnection:
    """Windows named-pipe client with the small part of the socket API the client uses
    (``settimeout``, ``sendall``, ``recv``, ``shutdown``, ``close``). Reads poll
    ``PeekNamedPipe``, so timeouts and ``abort()`` from another thread work without overlapped
    I/O. ctypes only (stdlib)."""

    _GENERIC_RW = 0x80000000 | 0x40000000
    _OPEN_EXISTING = 3
    _ERROR_FILE_NOT_FOUND = 2
    _ERROR_PIPE_BUSY = 231
    _ERROR_BROKEN_PIPE = 109

    def __init__(self, path: str, timeout: float):
        import ctypes
        from ctypes import wintypes
        self._ct = ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
        k.WaitNamedPipeW.restype = wintypes.BOOL
        k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                               ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.ReadFile.restype = wintypes.BOOL
        k.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k.WriteFile.restype = wintypes.BOOL
        k.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(wintypes.DWORD)]
        k.PeekNamedPipe.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        self._k, self._w = k, wintypes
        self._timeout = timeout
        self._closed = False
        invalid = wintypes.HANDLE(-1).value
        deadline = time.monotonic() + max(0.05, timeout)
        while True:
            h = k.CreateFileW(path, self._GENERIC_RW, 0, None, self._OPEN_EXISTING, 0, None)
            if h and h != invalid:
                self._h = h
                return
            err = ctypes.get_last_error()
            if err == self._ERROR_FILE_NOT_FOUND:
                raise FileNotFoundError(err, "PoundSad's pipe does not exist", path)
            if err != self._ERROR_PIPE_BUSY or time.monotonic() > deadline:
                raise ctypes.WinError(err)
            k.WaitNamedPipeW(path, max(1, int((deadline - time.monotonic()) * 1000)))

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = timeout

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            if self._closed:
                raise ConnectionAbortedError("pipe closed")
            done = self._w.DWORD(0)
            chunk = bytes(view[:65536])
            if not self._k.WriteFile(self._h, chunk, len(chunk), self._ct.byref(done), None):
                raise self._ct.WinError(self._ct.get_last_error())
            view = view[done.value:]

    def recv(self, size: int) -> bytes:
        deadline = None if self._timeout is None else time.monotonic() + self._timeout
        avail = self._w.DWORD(0)
        while True:
            if self._closed:
                raise ConnectionAbortedError("pipe closed")
            if not self._k.PeekNamedPipe(self._h, None, 0, None, self._ct.byref(avail), None):
                err = self._ct.get_last_error()
                if err == self._ERROR_BROKEN_PIPE:
                    return b""                         # PoundSad closed the connection
                raise self._ct.WinError(err)
            if avail.value:
                break
            if deadline is not None and time.monotonic() > deadline:
                raise socket.timeout("timed out")
            time.sleep(0.01)
        buf = self._ct.create_string_buffer(min(size, avail.value))
        got = self._w.DWORD(0)
        if not self._k.ReadFile(self._h, buf, len(buf), self._ct.byref(got), None):
            err = self._ct.get_last_error()
            if err == self._ERROR_BROKEN_PIPE:
                return b""
            raise self._ct.WinError(err)
        return buf.raw[:got.value]

    def shutdown(self, _how=None) -> None:
        self._closed = True          # a recv() polling in another thread stops at once

    def close(self) -> None:
        if getattr(self, "_h", None) is not None:
            self._closed = True
            self._k.CloseHandle(self._h)
            self._h = None


class PoundSadError(Exception):
    """PoundSad refused a request: ``code`` is stable (docs/IMPORT_PROTOCOL.md), ``message`` is
    translated into PoundSad's language and can be shown to the user as it is."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class PoundSadNotRunning(PoundSadError):
    """No PoundSad is listening (closed, or too old to have the import socket)."""

    def __init__(self, message: str = "PoundSad is not running"):
        super().__init__("not_running", message)


class PoundSadClient:
    """One connection; several requests may be sent on it, one at a time."""

    def __init__(self, path: str | None = None, *, connect_timeout: float = CONNECT_TIMEOUT_S):
        self.path = path or socket_path()
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._ids = itertools.count(1)
        self._connect_timeout = connect_timeout
        self._aborted = False

    # --- connection
    def connect(self) -> "PoundSadClient":
        if self._sock is not None:
            self._raise_if_aborted()       # aborted: no more requests until close()
            return self
        self._aborted = False
        self._buf.clear()
        if not self.path:
            raise PoundSadNotRunning("no $XDG_RUNTIME_DIR: PoundSad's socket can't exist")
        if IS_WINDOWS:
            try:
                self._sock = _PipeConnection(self.path, self._connect_timeout)
            except FileNotFoundError as exc:
                raise PoundSadNotRunning() from exc
            if self._aborted:
                self.abort()
            return self
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self._connect_timeout)
        try:
            sock.connect(self.path)
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            sock.close()
            raise PoundSadNotRunning() from exc
        except OSError:
            sock.close()
            raise
        self._sock = sock
        if self._aborted:                  # abort() came while connecting: honour it
            self.abort()
        return self

    def abort(self) -> None:
        """Interrupt the request in progress; safe to call from another thread, at any time.

        The socket is shut down, so a call blocked on PoundSad's answer raises
        ``ConnectionAbortedError`` right away, and so does every later request until close() (after
        close(), connect() opens a new connection). PoundSad keeps going with a copy it already
        started: the sound is still added. Called before connect(), there is nothing to interrupt.
        """
        self._aborted = True
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass                       # not connected yet, or already closed

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def __enter__(self) -> "PoundSadClient":
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # --- requests
    def request(self, op: str, timeout: float = 10.0, **fields) -> dict:
        """Send one request and wait for its response (raises PoundSadError if ``ok`` is false)."""
        self.connect()
        rid = f"r{next(self._ids)}"
        msg = {"v": PROTOCOL_VERSION, "op": op, "id": rid}
        msg.update({k: v for k, v in fields.items() if v is not None})
        data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(data) > MAX_LINE:
            raise PoundSadError("bad_request", "request too long")
        assert self._sock is not None
        try:
            self._sock.settimeout(timeout)
            self._sock.sendall(data)
        except OSError:
            self._raise_if_aborted()
            raise
        while True:
            reply = self._read_line()
            if reply.get("id") not in (rid, None):
                continue                   # a response to an earlier request we gave up on
            if reply.get("ok") is True:
                return reply
            err = reply.get("error") if isinstance(reply.get("error"), dict) else {}
            raise PoundSadError(str(err.get("code") or "error"), str(err.get("message") or ""))

    def hello(self, client: str | None = None) -> dict:
        """Who is listening: app name and version, protocol, accepted modes and extensions."""
        return self.request("hello", client=client)

    def import_file(self, path: str, *, name: str | None = None, mode: str = "copy",
                    show: bool = False, source: str | None = None, url: str | None = None,
                    timeout: float = IMPORT_TIMEOUT_S) -> dict:
        """Add ``path`` to PoundSad's library. Returns the ``sound`` object of the response
        (``id``, ``name``, ``path``: where PoundSad keeps the file)."""
        reply = self.request("import", timeout=timeout, path=os.path.abspath(path), name=name,
                             mode=mode, show=bool(show), source=source, url=url)
        return reply.get("sound") or {}

    def _raise_if_aborted(self) -> None:
        if self._aborted:
            raise ConnectionAbortedError("request aborted")

    def _read_line(self) -> dict:
        assert self._sock is not None
        while b"\n" not in self._buf:
            if len(self._buf) > MAX_LINE:
                raise PoundSadError("bad_response", "response too long")
            try:
                chunk = self._sock.recv(65536)
            except OSError:
                self._raise_if_aborted()
                raise
            if not chunk:
                self._raise_if_aborted()
                raise ConnectionError("PoundSad closed the connection")
            self._buf.extend(chunk)
        line, _, rest = bytes(self._buf).partition(b"\n")
        self._buf[:] = rest
        try:
            reply = json.loads(line.decode("utf-8"))
        except ValueError as exc:
            raise PoundSadError("bad_response", f"not JSON: {exc}") from None
        if not isinstance(reply, dict):
            raise PoundSadError("bad_response", "not a JSON object")
        return reply


def is_running(path: str | None = None) -> bool:
    try:
        with PoundSadClient(path) as client:
            client.hello()
        return True
    except (PoundSadError, OSError):
        return False


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m soundboard.import_client",
                                 description="Add files to a running PoundSad.")
    ap.add_argument("files", nargs="+", metavar="FILE")
    ap.add_argument("--mode", choices=("copy", "move", "link"), default="copy",
                    help="copy (default) or move into PoundSad's sound folder, or link: use it in place")
    ap.add_argument("--name", help="name shown in PoundSad (only with a single file)")
    ap.add_argument("--show", action="store_true", help="bring PoundSad's window to the front")
    args = ap.parse_args(argv)
    if args.name and len(args.files) > 1:
        ap.error("--name needs a single FILE")
    rc = 0
    try:
        with PoundSadClient() as client:
            for f in args.files:
                try:
                    sound = client.import_file(f, name=args.name, mode=args.mode, show=args.show,
                                               source="import_client")
                    print(f"added: {sound.get('name')} -> {sound.get('path')}")
                except PoundSadError as exc:
                    print(f"refused: {f}: {exc.message} ({exc.code})", file=sys.stderr)
                    rc = 1
    except PoundSadNotRunning as exc:
        print(f"PoundSad is not running ({exc.message})", file=sys.stderr)
        return 3
    except OSError as exc:
        print(f"connection error: {exc}", file=sys.stderr)
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
