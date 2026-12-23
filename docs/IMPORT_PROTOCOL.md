# PoundSad import protocol (version 1)

Other programs of the same user can hand PoundSad a file that is already on disk. PoundSad adds it
to its library, like a sound added by hand. The protocol was made for the local host of the
[Nagare](https://github.com/ilkebabbaro/nagare) browser extension, which downloads audio and video
from YouTube and Instagram, but any program can use it. Nagare uses it from version 1.1.0, through
its "Invia a PoundSad" option and button.

- Server: [`soundboard/import_server.py`](../soundboard/import_server.py).
- Reference client, standard library only: [`soundboard/import_client.py`](../soundboard/import_client.py).
  It has no dependencies (no Qt, no other PoundSad module), so a client can copy the file as it is
  (MIT license).
- Tests: [`tests/test_import_server.py`](../tests/test_import_server.py).

## Contents

- [Quick start](#quick-start)
- [Transport](#transport)
- [Messages](#messages)
- [`hello`](#hello)
- [`import`](#import)
- [Errors](#errors)
- [When PoundSad is not running](#when-poundsad-is-not-running)
- [Cancelling a request](#cancelling-a-request)
- [Versioning](#versioning)
- [Security](#security)

## Quick start

With the reference client:

```python
from import_client import PoundSadClient, PoundSadError, PoundSadNotRunning

try:
    with PoundSadClient() as client:
        sound = client.import_file("/home/me/Downloads/Nagare/Clip.mp3", source="Nagare")
        # sound == {"id": "…", "name": "Clip", "path": "/home/me/Music/soundboard/Clip.mp3"}
except PoundSadNotRunning:
    pass   # PoundSad is closed: keep the file where it is and tell the user
except PoundSadError as exc:
    print(exc.code, exc.message)   # refused: stable code + message in PoundSad's language
```

From a terminal:

```sh
python3 -m soundboard.import_client --mode copy ~/Downloads/Nagare/Clip.mp3
```

The command prints `added: …` or `refused: …`. Its exit status is 0 when every file was added,
1 when at least one was refused, and 3 when PoundSad is not running.

## Transport

| | |
|---|---|
| Socket (Linux) | UNIX stream socket at `$XDG_RUNTIME_DIR/poundsad/import.sock` |
| Socket (macOS) | UNIX stream socket at `$TMPDIR/poundsad/import.sock` (`$XDG_RUNTIME_DIR` wins when set) |
| Pipe (Windows) | named pipe `\\.\pipe\poundsad-import-<user name>` (byte mode) |
| Permissions | folder `0700`, socket `0600`; peers of another user are disconnected (`SO_PEERCRED`, `getpeereid()` on macOS). Windows: the pipe's ACL admits only the same user |
| Framing | one JSON object per line, UTF-8, ending with `\n`; at most 64 KiB per line |
| Connections | one or many; several requests may be sent on one connection |
| Lifetime | the socket exists while PoundSad runs and is removed when it quits |

- **No `$XDG_RUNTIME_DIR`** (Linux): there is no socket.
- **Windows clients** open the pipe as a file (`CreateFileW`, read/write) and exchange the same
  JSON lines; `import_client.py` does it with ctypes only. `\\.\pipe\…` names are machine
  wide, which is why the user name is part of it.
- **Test instances:** PoundSad's tests set `SOUNDBOARD_INSTANCE_ID`, and the socket is then named
  `import-<id>.sock` (Windows: `poundsad-import-<user>-<id>`). A normal session never sets it.
- **Flatpak browsers:** the client must run outside the browser sandbox. Nagare already does: its
  host runs outside the sandbox, started by the browser or, for a Flatpak browser, by systemd.

## Messages

Every request has these fields:

| Field | Type | |
|---|---|---|
| `v` | int | protocol version, `1` |
| `op` | string | `"hello"` or `"import"` |
| `id` | string or int | optional, echoed in the response |

Every response has `"v": 1` and `"ok": true|false`. A response carries the request's `id` when
the request had a valid one.

- **Order:** responses can arrive out of order. `hello` is answered at once, while an `import`
  answers when its file is in place, so match responses by `id`.
- **Empty lines** are ignored.

## `hello`

```json
{"v": 1, "op": "hello", "id": 1, "client": "nagare/1.0.0"}
```

```json
{"v": 1, "ok": true, "op": "hello", "id": 1, "app": "PoundSad", "app_version": "0.5.0",
 "protocol": 1, "ops": ["hello", "import"], "modes": ["copy", "move", "link"],
 "extensions": [".3gp", ".aac", "…", ".wmv"], "max_bytes": 4294967296, "max_line": 65536}
```

`client` is optional and informative. `extensions` lists the file types PoundSad accepts: audio
files and video files. For a video, only its audio track is played.

## `import`

```json
{"v": 1, "op": "import", "id": "j3f2", "path": "/home/me/Downloads/Nagare/Clip.webm",
 "mode": "copy", "name": "Clip", "source": "Nagare", "show": false,
 "url": "https://www.youtube.com/watch?v=…"}
```

| Field | Required | |
|---|---|---|
| `path` | yes | **absolute** path of a regular, non-empty file with a supported extension, at most `max_bytes` (4 GiB) |
| `mode` | no | `"copy"` (default), `"move"` or `"link"`, see below |
| `name` | no | name shown in PoundSad (control characters removed, at most 120 characters); default: the file name without its extension |
| `source` | no | short name of the sending app (at most 40 characters), shown in PoundSad's notice: "Added from Nagare: Clip" |
| `show` | no | `true` brings PoundSad's window to the front; default `false` (the sound is only selected and a notice appears) |
| `url` | no | where the file came from; accepted and currently not stored |

Unknown fields are ignored.

| Mode | What happens |
|---|---|
| `copy` | The file is copied into PoundSad's sound folder (Settings → Downloads, by default `~/Music/soundboard`). The original stays where it is. |
| `move` | The file is moved there: renamed on the same filesystem, copied and then deleted otherwise. The original is deleted only after the sound has been added. |
| `link` | Nothing is copied: the sound uses the file where it is. If the file is later moved or deleted, the sound stops working. |

- **File already in the sound folder:** it is used in place, whatever the mode.
- **Name clashes:** PoundSad never overwrites a file. A clashing name becomes `Clip (2).webm`.
- **Copies** are written to a `.part` file first and renamed when complete.

Success:

```json
{"v": 1, "ok": true, "op": "import", "id": "j3f2",
 "sound": {"id": "5f0c…", "name": "Clip", "path": "/home/me/Music/soundboard/Clip.webm"}}
```

`sound.path` is where PoundSad keeps the file.

Copies run in PoundSad's background thread, one at a time, and the response comes when the copy
is done. A multi-GB video may take a while, so use a generous read timeout. The reference client
waits 300 s.

## Errors

```json
{"v": 1, "ok": false, "id": "j3f2", "error": {"code": "not_found", "message": "File non trovato: /…"}}
```

`message` is translated into PoundSad's language and can be shown to the user as it is. `code`
is stable:

| Code | Meaning |
|---|---|
| `bad_request` | not JSON, not an object, a missing/invalid field, a relative path, a line over 64 KiB (PoundSad then closes the connection) |
| `unsupported_version` | `v` is not `1` |
| `unknown_op` | `op` is not `hello` or `import` |
| `not_found` | the file does not exist |
| `not_a_file` | the path is a folder or another non-regular file |
| `unsupported_type` | the extension is not one of `extensions` |
| `empty_file` | the file is empty |
| `too_large` | the file is larger than `max_bytes` |
| `permission_denied` | PoundSad can't read the file or write the sound folder |
| `no_space` | disk full while copying |
| `io_error` | another read/write error, or the library refused the file |
| `busy` | 32 imports are already waiting; try again shortly |
| `shutting_down` | PoundSad is quitting |

A refused import never leaves a partial or orphan file in the sound folder. With `move`, the
original stays where it is.

## When PoundSad is not running

The socket is missing, or the connection is refused. The reference client raises
`PoundSadNotRunning`. Recommended behaviour: keep the file where it is and tell the user that
PoundSad is closed.

A client may instead start PoundSad and retry `hello` for up to about 15 s. Start it through its
menu entry, in a scope of its own:

```sh
systemd-run --user --scope --quiet -- \
    gio launch "${XDG_DATA_HOME:-$HOME/.local/share}/applications/soundboard.desktop"
```

If that entry doesn't exist, treat PoundSad as closed: an AppImage has no menu entry, or one with
another name (Gear Lever chooses it).

The scope matters. Nagare's host for Flatpak browsers runs in a `nagare-host@.service` unit, and
when that unit ends, systemd stops every process left in it. A PoundSad started as a plain child
of the host would be closed together with it.

## Cancelling a request

The reference client is blocking. To stop waiting for an answer, for example when the user cancels
a send, call `client.abort()` from another thread. The blocked call then raises
`ConnectionAbortedError` (an `OSError`) at once.

- **Later requests:** every request on that client fails the same way until `close()`. That makes
  a cancel that lands between two files of a batch stop the batch too.
- **After `close()`:** the client connects again, and works normally.
- **The copy already started:** PoundSad finishes it and adds the sound. Only the answer is lost.
- **A file still waiting in PoundSad's queue:** if the client removes it after cancelling (Nagare
  does), the import fails when its turn comes. PoundSad shows no error for it, because the client
  that sent it is gone, and leaves no file behind.
- **No request in progress:** called before `connect()`, `abort()` does nothing.

A client written from scratch gets the same effect with `shutdown(SHUT_RDWR)` on its socket.

## Versioning

- Version 1 is this document.
- **Compatible additions** (new optional fields, new `op`s, new error codes) keep `v: 1`. Clients
  ignore fields they don't know and treat an unknown error `code` like `io_error`.
- **Incompatible changes** use a new version. A server that does not speak the client's version
  answers `unsupported_version`.
- Call `hello` to see what the running PoundSad supports.

## Security

- **Same user only:** the socket is reachable only by processes of the same user, and every
  connection's peer uid is checked.
- **Files PoundSad accepts:** only files the user could already add by hand. The file must be a
  regular file with a supported extension, and PoundSad must be able to read it.
- **Writes:** PoundSad writes only inside its own sound folder, through `.part` files, without
  overwriting existing files.
- **Deletions:** a file is deleted only with `move`, and only after a successful import.
- **Private source folders:** a client may send a file from a folder only it uses. Nagare sends a
  hard link in `~/.cache/nagare/work/poundsad-XXXX/` (mode `0700`) and removes it right after the
  answer, so nothing can swap the file while PoundSad copies it. PoundSad runs as the same user, so
  it can read there. If PoundSad is ever distributed in a sandbox (Flatpak), it will need read
  access to those folders.
- **No network access:** `url` is never fetched.
