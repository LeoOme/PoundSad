#!/usr/bin/env python3
"""The ``ffmpeg/`` folder of the Windows and macOS installers, from a ``build_ffmpeg.py`` build.

    python packaging/desktop/ffmpeg_bundle.py --build BUILD_DIR --dest DIR [--app-version X.Y.Z]

The app runs ffmpeg as a separate program (QProcess) to decode, edit, draw waveforms and
export. ``poundsad.spec`` copies this folder to ``<bundle>/ffmpeg/``, which is where
``soundboard.platform_support.ffmpeg_exe()`` looks first. ``build.py`` calls ``bundle()``.

The build is checked first (``build_ffmpeg.check_build``: the current pins and script, LGPL,
only system libraries). Output (``--dest``):
    ffmpeg(.exe)             the program
    BUILDINFO.txt            its versions, configure line and compiler
    LICENSE-<library>.txt    the licence of FFmpeg and of each library linked into it
    COPYING.GPLv3.txt        the GPLv3 text (the LGPLv3 builds on it)
    COPYING.LGPLv3.txt       the LGPLv3 text (also the licence of the bundled Qt/PySide6)
    COPYING.MinGW-w64-runtime.txt   (win-x64) the notices of the MinGW-w64 runtime linked in
    THIRD_PARTY.txt          what it is, its licences, and where its complete source is

Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_ffmpeg as bf  # noqa: E402

REPO_URL = "https://github.com/LeoOme/PoundSad"
TARGETS = ("win-x64", "macos-arm64", "macos-x64")     # bf.TARGETS minus linux (tests only)

# License texts, kept in packaging/desktop/licenses/ (from gnu.org; the hashes pin them). The
# LGPLv3 is "GPLv3 plus additional permissions", so an LGPL program ships both; the bundled
# Qt/PySide6 (LGPLv3) use them too (poundsad.spec also copies them to licenses/).
LICENSE_DIR = HERE / "licenses"
LICENSE_TEXTS = {   # file name -> (origin, sha256)
    "COPYING.GPLv3.txt": ("https://www.gnu.org/licenses/gpl-3.0.txt",
                          "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
    "COPYING.LGPLv3.txt": ("https://www.gnu.org/licenses/lgpl-3.0.txt",
                           "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118"),
}
# Texts only some targets need. The Windows program links the MinGW-w64 runtime's start-up code
# statically; some of its parts ask for their notices in binary copies. The text is
# COPYING.MinGW-w64-runtime/ of mingw-w64 v11.0.1 (Ubuntu 24.04's, the CI toolchain), from
# mingw-w64-v11.0.1.tar.bz2 (SHA-256 3f66bce069ee8bed7439a1a13da7cb91a5e67ea6170f21317ac7f5794625ee10).
TARGET_LICENSE_TEXTS = {
    "win-x64": {
        "COPYING.MinGW-w64-runtime.txt": (
            "https://downloads.sourceforge.net/project/mingw-w64/mingw-w64/mingw-w64-release/"
            "mingw-w64-v11.0.1.tar.bz2",
            "e9b2dc02451ea29092a1f25fa0f3c07207ed421f1807dffb0c4e6dce69dee7bd"),
    },
}
# What the compiler links into the program besides FFmpeg and the libraries (THIRD_PARTY.txt).
TOOLCHAIN_NOTE = {
    "win-x64": "the MinGW-w64 runtime's start-up code (its notices: COPYING.MinGW-w64-runtime.txt)\n"
               "  and libgcc (GPL-3.0 with the GCC Runtime Library Exception, which sets no\n"
               "  condition on the program), from the mingw-w64 cross compiler (BUILDINFO.txt).",
    "macos-arm64": "Apple clang's compiler-rt builtins (Apache-2.0 with LLVM exceptions, which\n"
                   "  need no notice in a compiled program); the macOS system libraries are linked\n"
                   "  dynamically.",
}
TOOLCHAIN_NOTE["macos-x64"] = TOOLCHAIN_NOTE["macos-arm64"]


def host_target() -> str | None:
    """The target matching this machine, or None (Linux uses the distribution's ffmpeg)."""
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return "win-x64" if machine in ("amd64", "x86_64") else None
    if sys.platform == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    return None


def source_url(app_version: str | None) -> str:
    """Where the source archive of this ffmpeg is: the PoundSad release that ships it."""
    if app_version:
        return f"{REPO_URL}/releases/download/v{app_version}/{bf.SOURCE_ARCHIVE}"
    return f"{REPO_URL}/releases (the release you downloaded PoundSad from)"


def third_party_text(target: str, app_version: str | None = None) -> str:
    exe = bf.TARGETS[target]["exe"]
    libs = "\n".join(f"  {s.name:10} {s.version:7} {s.license}  (LICENSE-{s.name}.txt)"
                     for s in bf.SOURCES)
    return f"""ffmpeg bundled with PoundSad ({target})
{'=' * (len(target) + 30)}

PoundSad (MIT license) runs ffmpeg as a separate program to decode, edit, draw waveforms
and export sounds. This folder holds {exe}, FFmpeg {bf.FFMPEG.version} built by PoundSad's
continuous integration with only what PoundSad uses, linked statically with these libraries:

{libs}

License of the program as a whole: LGPL-3.0-or-later (COPYING.LGPLv3.txt, which builds on
COPYING.GPLv3.txt). It contains no GPL-only or non-free component. BUILDINFO.txt lists the
exact sources (SHA-256), the configure line and the compiler.

Also linked in by the compiler: {TOOLCHAIN_NOTE[target]}

Source code:
  The complete corresponding source code (FFmpeg, every library above, and the script that
  built them, packaging/desktop/build_ffmpeg.py) is the file {bf.SOURCE_ARCHIVE},
  attached to the PoundSad release that ships this build:
  {source_url(app_version)}
  Its README.txt explains how to rebuild the program.

FFmpeg is a trademark of Fabrice Bellard, originator of the FFmpeg project.
FFmpeg is free software; see https://ffmpeg.org/legal.html. The licenses above give you the
right to get, change and share its source code. To replace this ffmpeg with another build, put
it in this folder with the same name, or point the SOUNDBOARD_FFMPEG environment variable at it.
"""


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def bundle(build_dir: Path, dest: Path, app_version: str | None = None,
           target: str | None = None) -> Path:
    """The build in ``build_dir`` (checked) and its licence files into ``dest`` (emptied
    first); ``app_version`` makes THIRD_PARTY.txt link that release's source archive."""
    built, exe = bf.check_build(build_dir, target)
    if built not in TARGETS:
        raise SystemExit(f"{build_dir}: a {built} build is for the tests, not for an installer")
    texts = {}
    for name, (_origin, sha) in {**LICENSE_TEXTS, **TARGET_LICENSE_TEXTS.get(built, {})}.items():
        texts[name] = (LICENSE_DIR / name).read_bytes()
        # (compared with LF line ends: a Windows checkout may have turned them into CRLF)
        if hashlib.sha256(texts[name].replace(b"\r\n", b"\n")).hexdigest() != sha:
            raise SystemExit(f"{LICENSE_DIR / name}: unexpected SHA-256 (the license text was changed?)")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    shutil.copy2(exe, dest / exe.name)
    os.chmod(dest / exe.name, 0o755)        # (an artifact download loses the executable bit)
    for f in [build_dir / "BUILDINFO.txt", *sorted(build_dir.glob("LICENSE-*.txt"))]:
        shutil.copyfile(f, dest / f.name)
    for name, data in texts.items():
        _write_atomic(dest / name, data)
    _write_atomic(dest / "THIRD_PARTY.txt", third_party_text(built, app_version).encode("utf-8"))
    print(f"ffmpeg {bf.FFMPEG.version} (LGPL-3.0-or-later, {built}) -> {dest / exe.name} "
          f"({exe.stat().st_size / 1e6:.1f} MB)", flush=True)
    return dest / exe.name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--build", type=Path, required=True, help="a build_ffmpeg.py --dest folder")
    ap.add_argument("--dest", type=Path, required=True, help="output folder (replaced)")
    ap.add_argument("--app-version", help="the PoundSad version the installer is for")
    args = ap.parse_args(argv)
    bundle(args.build.resolve(), args.dest.resolve(), args.app_version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
