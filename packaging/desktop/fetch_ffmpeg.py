#!/usr/bin/env python3
"""Download the ffmpeg program bundled with the Windows and macOS builds.

    python packaging/desktop/fetch_ffmpeg.py --dest build/desktop/ffmpeg [--target win-x64]
    python packaging/desktop/fetch_ffmpeg.py --list

The app runs ffmpeg as a separate program (QProcess) to decode, edit, draw waveforms and
export. The installers ship one static ffmpeg build. ``poundsad.spec`` copies it to
``<bundle>/ffmpeg/``, which is where ``soundboard.platform_support.ffmpeg_exe()`` looks first.

Every download is a fixed, versioned release URL pinned to its SHA-256. Nothing floats
("latest" URLs are never used), so a build always ships the same bytes, or it fails.
To update a pin: pick the new release, put its URL and hash in ``TARGETS`` (the release pages
publish the hashes; check them with ``sha256sum``), run this script for each target, and
update the versions in packaging/desktop/README.md. A new macOS (GPL) pin also needs its
sources pinned in ffmpeg_sources.py (see there).

Output (``--dest``):
    ffmpeg(.exe)        the program (executable bit set on macOS/Linux)
    LICENSE-ffmpeg.txt  the license of this build (LGPL-3.0 or GPL-3.0 text)
    COPYING.GPLv3.txt   the GPLv3 text (the LGPLv3 builds on it, so every build needs it)
    COPYING.LGPLv3.txt  the LGPLv3 text (also the license of the bundled Qt/PySide6)
    THIRD_PARTY.txt     where the build comes from, its version, license and source code

Downloads are cached (``--cache``, default ``build/desktop/cache`` in the repository; CI caches
it). Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import platform
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = ROOT / "build" / "desktop" / "cache"
REPO_URL = "https://github.com/LeoOme/PoundSad"

# License texts, kept in packaging/desktop/licenses/ (from gnu.org; the hashes pin them). The
# LGPLv3 is "GPLv3 plus additional permissions", so an LGPL program ships both; the bundled
# Qt/PySide6 (LGPLv3) use them too (poundsad.spec also copies them to licenses/).
LICENSE_DIR = Path(__file__).resolve().parent / "licenses"
LICENSE_TEXTS = {   # file name -> (origin, sha256)
    "COPYING.GPLv3.txt": ("https://www.gnu.org/licenses/gpl-3.0.txt",
                          "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
    "COPYING.LGPLv3.txt": ("https://www.gnu.org/licenses/lgpl-3.0.txt",
                           "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118"),
}

TARGETS: dict[str, dict] = {
    # BtbN/FFmpeg-Builds: static LGPL build of the FFmpeg 9.0 release branch. The month-end
    # autobuild releases are kept for two years (README "Release Retention Policy").
    # LGPL variant: no GPL-only libraries (x264, x265...), but it has every encoder the app's
    # export uses: libmp3lame (LGPL), libvorbis and libopus (BSD), native aac/flac/pcm.
    # Configure line: --enable-version3 (LGPL-3.0), no --enable-gpl, no --enable-nonfree.
    "win-x64": {
        "url": "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-10-31-12-59/"
               "ffmpeg-n9.0.2-39-g7adfbe40dc-win64-lgpl-9.0.zip",
        "sha256": "9d37c564e0d01c18cde184a079fa6ef04d7d2783ada41da81d04165cc8f1a650",
        "member": "ffmpeg-n9.0.2-39-g7adfbe40dc-win64-lgpl-9.0/bin/ffmpeg.exe",
        "license_member": "ffmpeg-n9.0.2-39-g7adfbe40dc-win64-lgpl-9.0/LICENSE.txt",
        "exe": "ffmpeg.exe",
        "version": "n9.0.2-39-g7adfbe40dc (release/9.0 branch)",
        "license": "LGPL-3.0-or-later",
        "builder": "BtbN/FFmpeg-Builds (https://github.com/BtbN/FFmpeg-Builds), "
                   "release autobuild-2026-10-31-12-59, variant win64-lgpl-9.0",
        "source": "FFmpeg: https://github.com/FFmpeg/FFmpeg/commit/7adfbe40dc\n"
                  "  build scripts and the exact versions of every library: "
                  "https://github.com/BtbN/FFmpeg-Builds (scripts.d/)",
    },
    # Martin Riedl's FFmpeg build server: static macOS builds of FFmpeg releases, one per
    # architecture (no Homebrew/dylib dependencies; minimum macOS 12). Versioned release folders
    # stay downloadable (releases back to 7.1, January 2025, still are). These builds are
    # configured with --enable-gpl --enable-version3 (x264/x265 are in), so the binary is
    # GPL-3.0. It is a separate program the app runs, shipped next to it (aggregation): the MIT
    # app is unaffected, but the GPL text and its complete source must ship with it: every
    # release carries "source_archive" (made by ffmpeg_sources.py, attached by desktop.yml).
    "macos-arm64": {
        "url": "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip",
        "sha256": "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1",
        "member": "ffmpeg",
        "license_member": None,          # the zip holds only the program: GPLv3 text from gnu.org
        "exe": "ffmpeg",
        "version": "9.1",
        "license": "GPL-3.0-or-later",
        "builder": "Martin Riedl's FFmpeg build server (https://ffmpeg.martin-riedl.de), "
                   "macOS arm64 release build 1795207104_9.1",
        "source": "upstream: FFmpeg 9.1 https://ffmpeg.org/releases/ffmpeg-9.1.tar.bz2,\n"
                  "  build scripts https://git.martin-riedl.de/ffmpeg/build-script,\n"
                  "  library versions https://ffmpeg.martin-riedl.de/info/detail/macos/arm64/1795207104_9.1",
        "source_archive": "ffmpeg-9.1-macos-sources.tar",
    },
    "macos-x64": {
        "url": "https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/ffmpeg.zip",
        "sha256": "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e",
        "member": "ffmpeg",
        "license_member": None,
        "exe": "ffmpeg",
        "version": "9.1",
        "license": "GPL-3.0-or-later",
        "builder": "Martin Riedl's FFmpeg build server (https://ffmpeg.martin-riedl.de), "
                   "macOS x86_64 release build 1795212433_9.1",
        "source": "upstream: FFmpeg 9.1 https://ffmpeg.org/releases/ffmpeg-9.1.tar.bz2,\n"
                  "  build scripts https://git.martin-riedl.de/ffmpeg/build-script,\n"
                  "  library versions https://ffmpeg.martin-riedl.de/info/detail/macos/amd64/1795212433_9.1",
        "source_archive": "ffmpeg-9.1-macos-sources.tar",
    },
}


def host_target() -> str | None:
    """The target matching this machine, or None (Linux uses the distribution's ffmpeg)."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "win-x64" if machine in ("amd64", "x86_64") else None
    if sys.platform == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    return None


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ATTEMPTS = 4
# A dropped connection: retry. (http.client errors such as IncompleteRead are not OSErrors.)
NETWORK_ERRORS = (OSError, urllib.error.URLError, http.client.HTTPException)


def _fetch_to(url: str, part: Path) -> str:
    """Download ``url`` into ``part``; -> its SHA-256. A body shorter than its Content-Length
    (a dropped connection: ``http.client`` doesn't always notice) raises an OSError."""
    req = urllib.request.Request(url, headers={"User-Agent": "poundsad-build"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last = -1
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            out.write(chunk)
            h.update(chunk)
            done += len(chunk)
            pct = done * 100 // total if total else -1
            if pct >= 0 and pct // 10 != last:
                last = pct // 10
                print(f"  {pct:3d}%  {done / 1e6:7.1f} MB", flush=True)
    if total and done != total:
        raise OSError(f"incomplete download: {done} of {total} bytes")
    return h.hexdigest()


def download(url: str, sha256: str, cache: Path) -> Path:
    """``url`` into ``cache`` (reused when the cached copy has the right hash)."""
    cache.mkdir(parents=True, exist_ok=True)
    name = f"{sha256[:16]}-{os.path.basename(url.split('?', 1)[0])}"
    dest = cache / name
    if dest.is_file() and sha256_of(dest) == sha256:
        print(f"cached: {dest}", flush=True)
        return dest
    part = dest.with_name(dest.name + ".part")
    for attempt in range(1, ATTEMPTS + 1):
        print(f"downloading {url}" + (f" (attempt {attempt})" if attempt > 1 else ""), flush=True)
        try:
            got = _fetch_to(url, part)
            break
        except NETWORK_ERRORS as exc:                       # network hiccup: retry
            part.unlink(missing_ok=True)
            if attempt == ATTEMPTS:
                raise SystemExit(f"download failed: {url}: {exc}")
            print(f"  {exc}; retrying in {attempt * 5} s", flush=True)
            time.sleep(attempt * 5)
    if got != sha256:
        part.unlink(missing_ok=True)
        raise SystemExit(f"SHA-256 mismatch for {url}\n  expected {sha256}\n  got      {got}")
    os.replace(part, dest)
    return dest


def _write_atomic(path: Path, data: bytes, executable: bool = False) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o755 if executable else 0o644)
    os.replace(tmp, path)


def source_text(spec: dict, app_version: str | None) -> str:
    """Where the source code is: the archive attached to the release (GPL builds), then upstream."""
    archive = spec.get("source_archive")
    if not archive:
        return spec["source"]
    where = (f"{REPO_URL}/releases/download/v{app_version}/{archive}" if app_version
             else f"{REPO_URL}/releases (the release you downloaded PoundSad from)")
    return (f"The complete corresponding source code (FFmpeg, every library linked into\n"
            f"  this program, and the scripts that built it) is the file {archive},\n"
            f"  attached to the PoundSad release that ships this build:\n"
            f"  {where}\n"
            f"  {spec['source']}")


def third_party_text(target: str, spec: dict, app_version: str | None = None) -> str:
    return f"""ffmpeg bundled with PoundSad ({target})
{'=' * (len(target) + 30)}

PoundSad (MIT license) runs ffmpeg as a separate program to decode, edit, draw waveforms
and export sounds. This folder holds an unmodified static ffmpeg build.

Program:  {spec['exe']}
Version:  FFmpeg {spec['version']}
License:  {spec['license']}  (see LICENSE-ffmpeg.txt; the GPLv3 is in COPYING.GPLv3.txt)
Built by: {spec['builder']}
Download: {spec['url']}
SHA-256:  {spec['sha256']} (the archive above)

Source code:
  {source_text(spec, app_version)}

FFmpeg is a trademark of Fabrice Bellard, originator of the FFmpeg project.
FFmpeg is free software; see https://ffmpeg.org/legal.html. The licenses above give you the
right to get, change and share its source code. To replace this ffmpeg with another build, put
it in this folder with the same name, or point the SOUNDBOARD_FFMPEG environment variable at it.
"""


def fetch(target: str, dest: Path, cache: Path, app_version: str | None = None) -> Path:
    """The ffmpeg of ``target`` and its license files into ``dest``; ``app_version`` (the
    PoundSad version being built) makes THIRD_PARTY.txt link the release's source archive."""
    spec = TARGETS[target]
    archive = download(spec["url"], spec["sha256"], cache)
    texts = {}
    for name, (_origin, sha) in LICENSE_TEXTS.items():
        texts[name] = LICENSE_DIR / name
        # (compared with LF line ends: a Windows checkout may have turned them into CRLF)
        if hashlib.sha256(texts[name].read_bytes().replace(b"\r\n", b"\n")).hexdigest() != sha:
            raise SystemExit(f"{texts[name]}: unexpected SHA-256 (the license text was changed?)")
    gpl = texts["COPYING.GPLv3.txt"]
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        exe_data = zf.read(spec["member"])
        lic = zf.read(spec["license_member"]) if spec["license_member"] else gpl.read_bytes()
    exe = dest / spec["exe"]
    _write_atomic(exe, exe_data, executable=True)
    _write_atomic(dest / "LICENSE-ffmpeg.txt", lic)
    for name, path in texts.items():
        shutil.copyfile(path, dest / name)
    _write_atomic(dest / "THIRD_PARTY.txt", third_party_text(target, spec, app_version).encode("utf-8"))
    # the other target's program must not linger in a reused folder
    for other in ("ffmpeg", "ffmpeg.exe"):
        if other != spec["exe"] and (dest / other).exists():
            (dest / other).unlink()
    print(f"ffmpeg {spec['version']} ({spec['license']}) -> {exe} ({len(exe_data) / 1e6:.0f} MB)")
    return exe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--target", choices=sorted(TARGETS), default=None,
                    help="default: this machine (" + (host_target() or "none on Linux") + ")")
    ap.add_argument("--dest", type=Path, help="output folder")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="download cache folder")
    ap.add_argument("--list", action="store_true", help="print the pinned builds and exit")
    args = ap.parse_args(argv)
    if args.list:
        for name, spec in TARGETS.items():
            print(f"{name:12} FFmpeg {spec['version']}  {spec['license']}\n"
                  f"{'':12} {spec['url']}\n{'':12} sha256 {spec['sha256']}")
        return 0
    target = args.target or host_target()
    if target is None:
        ap.error("no ffmpeg build for this machine; pass --target")
    if args.dest is None:
        ap.error("--dest is required")
    fetch(target, args.dest.resolve(), args.cache.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
