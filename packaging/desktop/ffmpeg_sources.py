#!/usr/bin/env python3
"""Build the source archive of the LGPL ffmpeg bundled with the Windows and macOS installers.

    python packaging/desktop/ffmpeg_sources.py --dest dist [--buildinfo BUILD_DIR ...]

The installers ship ffmpeg built by build_ffmpeg.py: FFmpeg and its libraries, linked
statically, LGPL-3.0-or-later as a whole. Whoever distributes it must also make its complete
corresponding source available, so every release carries ``ffmpeg-<version>-sources.tar``
(desktop.yml attaches it) and ``ffmpeg/THIRD_PARTY.txt`` in the app points there. One archive
covers every target. It holds, in ``ffmpeg-<version>-sources/``:

    README.txt              what this is and how to rebuild the program
    SHA256SUMS              of every other file in the archive
    build_ffmpeg.py         the build script (pins, configure profile, per-target settings)
    BUILDINFO-<target>.txt  the release builds' configure line and compiler (``--buildinfo``:
                            the build_ffmpeg.py output folders; checked to be the current pins)
    upstream/               the release tarballs of FFmpeg and of every library, as published

The tarballs come from build_ffmpeg.py's pins (downloaded, or found in ``--cache``, and checked
by their SHA-256). The output is byte-for-byte reproducible from the same inputs.
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_ffmpeg as bf  # noqa: E402

SCRIPT = HERE / "build_ffmpeg.py"
ARCHIVE = bf.SOURCE_ARCHIVE                        # "ffmpeg-<version>-sources.tar"
ROOT_DIR = ARCHIVE.removesuffix(".tar")            # the folder inside it
MTIME = 1796083200                                 # every member's time: 2026-12-01 00:00 UTC


# ------------------------------------------------------------------ deterministic tar
def _info(name: str, size: int = 0, mode: int = 0o644, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.size, ti.mode, ti.type, ti.mtime = size, mode, kind, MTIME
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def _add_bytes(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    tf.addfile(_info(name, len(data), mode), io.BytesIO(data))


def _add_file(tf: tarfile.TarFile, name: str, path: Path) -> None:
    with open(path, "rb") as fh:
        tf.addfile(_info(name, path.stat().st_size), fh)


# ------------------------------------------------------------------ the archive
def readme(targets: list[str]) -> str:
    rows = "\n".join(f"  {s.name:10} {s.version:7} {s.license}\n"
                     f"  {'':10} upstream/{s.file}  (from {s.urls[0]})" for s in bf.SOURCES)
    infos = ("\n".join(f"  BUILDINFO-{t}.txt" for t in targets) if targets
             else "  (none: this archive was made without the release builds)")
    return f"""Source code of the ffmpeg bundled with PoundSad for Windows and macOS
======================================================================

The Windows and macOS installers of PoundSad (https://github.com/LeoOme/PoundSad) include an
ffmpeg {bf.FFMPEG.version} program built by PoundSad's continuous integration with
build_ffmpeg.py, from the sources below, linked statically. As a whole it is licensed under
the GNU LGPL version 3 or later (configure --enable-version3; no GPL or non-free part). The
LGPLv3 and GPLv3 texts are in the app, next to the ffmpeg program (ffmpeg/COPYING.*.txt), and
at https://www.gnu.org/licenses/. Every library keeps its own license, inside its source and
in ffmpeg/LICENSE-<library>.txt. This archive is the complete corresponding source.

Contents:
  build_ffmpeg.py   the build script: the pinned sources (SHA-256), the configure options,
                    the settings of each target, the checks of the result
{infos}
                    the configure line and compiler of each release build
{rows}

How to rebuild (Python 3.10 or later; a C toolchain, make, pkg-config, nasm on x86-64):
  win-x64       on Linux, with mingw-w64 (x86_64-w64-mingw32-gcc, win32 thread model) and a
                native gcc:
                  python3 build_ffmpeg.py --target win-x64 --dest out --cache upstream
  macos-arm64   on an Apple silicon Mac, macos-x64 on an Intel Mac, with the Xcode command
                line tools:
                  python3 build_ffmpeg.py --target macos-arm64 --dest out --cache upstream
With --cache upstream nothing is downloaded: the script finds the tarballs there and checks
their SHA-256. "python3 build_ffmpeg.py --help" lists the other options. To use your own
ffmpeg with PoundSad, replace the program in the app's ffmpeg folder, or set the
SOUNDBOARD_FFMPEG environment variable to its path.

Not included: build tools that are not part of the program (the compiler, make, nasm,
pkg-config), the operating system's own libraries it uses (on Windows the system DLLs; on
macOS libSystem and the system frameworks), and the compiler's runtime it links in: on Windows
the MinGW-w64 runtime start-up code and libgcc (mingw-w64 and GCC, versions in
BUILDINFO-win-x64.txt; sources at https://www.mingw-w64.org/ and https://gcc.gnu.org/), on
macOS Apple clang's compiler-rt builtins. The app's ffmpeg/THIRD_PARTY.txt names their licences.

SHA256SUMS lists the SHA-256 of every file in this archive.
"""


def build(dest: Path, cache: Path, buildinfo: list[Path] = ()) -> Path:
    """Fetch every pinned tarball (cached) and write ``dest/<ARCHIVE>``; -> its path.
    ``buildinfo``: build_ffmpeg.py output folders whose BUILDINFO.txt goes in too."""
    infos: dict[str, bytes] = {}
    for d in buildinfo:
        target, _exe = bf.check_build(d)
        if target in infos:
            raise SystemExit(f"two {target} builds given")
        infos[target] = (d / "BUILDINFO.txt").read_bytes()
    targets = sorted(infos)
    tarballs = {s.name: bf.fetch(s, cache) for s in bf.SOURCES}
    members: list[tuple[str, Path | bytes, int]] = [
        ("README.txt", readme(targets).encode("utf-8"), 0o644),
        ("build_ffmpeg.py", SCRIPT.read_bytes().replace(b"\r\n", b"\n"), 0o755)]
    members += [(f"BUILDINFO-{t}.txt", infos[t], 0o644) for t in targets]
    members += [(f"upstream/{s.file}", tarballs[s.name], 0o644) for s in bf.SOURCES]
    sums = "".join(f"{hashlib.sha256(data).hexdigest() if isinstance(data, bytes) else bf.sha256_of(data)}"
                   f"  {name}\n" for name, data, _mode in members)
    members.insert(1, ("SHA256SUMS", sums.encode("ascii"), 0o644))
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / ARCHIVE
    part = out.with_name(out.name + ".part")
    with tarfile.open(part, "w", format=tarfile.PAX_FORMAT) as tf:
        tf.addfile(_info(ROOT_DIR + "/", mode=0o755, kind=tarfile.DIRTYPE))
        tf.addfile(_info(f"{ROOT_DIR}/upstream/", mode=0o755, kind=tarfile.DIRTYPE))
        for name, data, mode in members:
            if isinstance(data, bytes):
                _add_bytes(tf, f"{ROOT_DIR}/{name}", data, mode)
            else:
                _add_file(tf, f"{ROOT_DIR}/{name}", data)
    os.replace(part, out)
    print(f"{out} ({out.stat().st_size / 1e6:.1f} MB; builds: {', '.join(targets) or 'none'})",
          flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--dest", type=Path, required=True, help="output folder")
    ap.add_argument("--cache", type=Path, default=bf.DEFAULT_CACHE, help="download cache folder")
    ap.add_argument("--buildinfo", type=Path, nargs="*", default=[],
                    help="build_ffmpeg.py output folders (the release builds)")
    args = ap.parse_args(argv)
    build(args.dest.resolve(), args.cache.resolve(), [p.resolve() for p in args.buildinfo])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
