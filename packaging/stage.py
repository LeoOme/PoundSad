#!/usr/bin/env python3
"""Build the file tree shared by every Linux package: ``build/stage``.

    python3 packaging/stage.py

Layout (FHS):
    /usr/bin/poundsad, /usr/bin/poundsad-import     launchers (system python3, bundled PySide6)
    /usr/lib/poundsad/soundboard/                   the app
    /usr/lib/poundsad/vendor/                       PySide6 + shiboken6 (trimmed to what PoundSad uses)
    /usr/share/applications/soundboard.desktop      menu entry + soundpad:// and wavelink:// handler
    /usr/share/icons/hicolor/scalable/apps/soundboard.svg
    /usr/share/doc/poundsad/, /usr/share/licenses/poundsad/

PySide6 comes from the official wheels on PyPI (abi3: one build for every Python >= 3.10;
manylinux_2_34: glibc >= 2.34). The wheels hold the whole of Qt (~670 MB); this keeps only the
Python modules PoundSad imports, the plugins it needs, and the Qt libraries those load (closure
computed with ldd), so the packages stay around 150 MB installed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
STAGE = BUILD / "stage"
WHEELS = BUILD / "wheels"
APPDIR = STAGE / "usr/lib/poundsad"
VENDOR = APPDIR / "vendor"

PYSIDE_VERSION = "6.12.0"
WHEEL_SPECS = [f"PySide6-Essentials=={PYSIDE_VERSION}", f"PySide6-Addons=={PYSIDE_VERSION}",
               f"shiboken6=={PYSIDE_VERSION}"]
# Python bindings PoundSad imports (soundboard/**); tests (QtTest) are not packaged.
KEEP_MODULES = {"QtCore", "QtGui", "QtWidgets", "QtMultimedia", "QtNetwork", "QtDBus"}
# Plugin folders under PySide6/Qt/plugins that are kept; files inside are filtered by DROP_PLUGINS.
KEEP_PLUGIN_DIRS = {"platforms", "platformthemes", "platforminputcontexts", "wayland-decoration-client",
                    "wayland-graphics-integration-client", "wayland-shell-integration",
                    "xcbglintegrations", "imageformats", "iconengines", "multimedia", "tls",
                    "networkinformation", "generic"}
DROP_PLUGINS = re.compile(
    r"libq(eglfs|vkkhrdisplay|vnc|linuxfb|minimalegl|gtk3|gstreamermediaplugin|.*evdev.*|tuiotouch"
    r"|tvirtualkeyboardplugin|pdf)\.so"   # virtual keyboard: pulls QML/Quick; pdf: needs QtPdf
    r"|libqopensslbackend_disabled")   # (keep the openssl TLS backend: https downloads)
PYSIDE_TOP_KEEP = {"__init__.py", "_config.py", "_git_pyside_version.py", "py.typed", "support",
                   "Qt", "__pycache__"}


THIRD_PARTY = f"""PoundSad: third-party components of the Linux packages and the AppImage
=====================================================================

PoundSad itself: MIT License (../LICENSE).

Qt, PySide6 and Shiboken6 {PYSIDE_VERSION}
  The Qt Company Ltd. and other contributors. LGPL-3.0-only (COPYING.LGPLv3.txt, which builds
  on COPYING.GPLv3.txt). From the official PyPI wheels, unmodified, as shared libraries that can
  be replaced (/usr/lib/poundsad/vendor; in the AppImage, extract it with --appimage-extract).
  Source: https://download.qt.io/official_releases/QtForPython/ and
  https://download.qt.io/official_releases/qt/
  Components inside Qt: https://doc.qt.io/qt-6/licenses-used-in-qt.html

FFmpeg libraries used by Qt Multimedia (libav*, libsw*; from the PySide6-Addons wheel)
  LGPL-2.1-or-later (COPYING.LGPLv2.1.txt). Source: https://ffmpeg.org/download.html
  (see https://doc.qt.io/qt-6/qtmultimedia-attribution-ffmpeg.html)

ICU libraries (libicu*; from the PySide6-Essentials wheel)
  Unicode License v3. https://github.com/unicode-org/icu

AppImage only: the AppImage type-2 runtime (start of the file)
  MIT, with musl, libfuse (LGPL-2.1), squashfuse, zstd and zlib linked in:
  AppImage-type2-runtime-LICENSE. Source and build script:
  https://github.com/AppImage/type2-runtime/tree/20251108
"""


def version() -> str:
    text = (ROOT / "soundboard/__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text)[1]


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def fetch_wheels() -> list[Path]:
    WHEELS.mkdir(parents=True, exist_ok=True)
    have = sorted(WHEELS.glob("*.whl"))
    if len(have) < 3:
        run([sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:",
             "--platform", "manylinux_2_34_x86_64", "--python-version", "3.10",
             "--implementation", "cp", "--abi", "abi3", "-d", str(WHEELS), *WHEEL_SPECS])
        have = sorted(WHEELS.glob("*.whl"))
    return have


def install_wheels(wheels: list[Path]) -> None:
    run([sys.executable, "-m", "pip", "install", "--no-deps", "--no-compile", "--no-index",
         "--disable-pip-version-check", "--target", str(VENDOR), *map(str, wheels)])
    shutil.rmtree(VENDOR / "bin", ignore_errors=True)   # pyside6-designer & co. entry points


def _elf_files(base: Path) -> list[Path]:
    out = []
    for p in base.rglob("*"):
        if p.is_file() and not p.is_symlink():
            with open(p, "rb") as fh:
                if fh.read(4) == b"\x7fELF":
                    out.append(p)
    return out


def _ldd_closure(roots: list[Path], libdir: Path) -> set[str]:
    """Names of the files in ``libdir`` that ``roots`` load (transitively, as ldd resolves)."""
    env = dict(os.environ, LD_LIBRARY_PATH=str(libdir))
    needed: set[str] = set()
    for f in roots:
        res = subprocess.run(["ldd", str(f)], capture_output=True, text=True, env=env)
        for line in res.stdout.splitlines():
            m = re.match(r"\s*(\S+) => (.+?) \(0x[0-9a-f]+\)\s*$", line)   # paths may hold spaces
            if m and m[2].startswith(str(libdir) + "/"):
                needed.add(os.path.basename(m[2]))
    return needed


def trim_pyside() -> None:
    pyside = VENDOR / "PySide6"
    qt = pyside / "Qt"
    # 1. top level of the package: only the kept modules (+ package support files)
    for p in list(pyside.iterdir()):
        mod = p.name.split(".", 1)[0]
        if p.name in PYSIDE_TOP_KEEP or (mod in KEEP_MODULES and p.suffix in (".so", ".pyi")):
            continue
        if p.name.startswith("libpyside6."):      # libpyside6.abi3.so.6.12 (not libpyside6qml)
            continue
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    # 2. Qt folder: libs, plugins, translations only
    for p in list(qt.iterdir()):
        if p.name not in ("lib", "plugins", "translations"):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for p in list((qt / "plugins").iterdir()):
        if p.name not in KEEP_PLUGIN_DIRS:
            shutil.rmtree(p)
    for p in (qt / "plugins").rglob("*.so"):
        if DROP_PLUGINS.search(p.name):
            p.unlink()
    for p in list((qt / "translations").iterdir()):
        if not re.match(r"(qt|qtbase|qtmultimedia)_it\.qm$", p.name):   # the UI is English or Italian
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    # 3. Qt libraries: the ldd closure of the kept modules and plugins
    libdir = qt / "lib"
    roots = [p for p in _elf_files(pyside) if libdir not in p.parents]
    roots += list((VENDOR / "shiboken6").glob("*.so*"))
    keep = _ldd_closure(roots, libdir)
    keep |= _ldd_closure([libdir / k for k in keep], libdir)    # ldd is recursive; be safe
    for p in list(libdir.iterdir()):
        if p.is_dir():
            shutil.rmtree(p)
        elif p.name not in keep:
            p.unlink()
    # dangling symlinks left behind
    for p in libdir.iterdir():
        if p.is_symlink() and not p.exists():
            p.unlink()
    # 4. shiboken6: no generator/docs
    for p in (VENDOR / "shiboken6").iterdir():
        if p.is_dir() and p.name not in ("__pycache__",):
            shutil.rmtree(p)


def install_app() -> None:
    def ignore(_dir, names):
        return [n for n in names if n == "__pycache__" or n.endswith((".pyc", ".part", "~"))]
    shutil.copytree(ROOT / "soundboard", APPDIR / "soundboard", ignore=ignore)
    pkg = Path(__file__).resolve().parent / "common"
    bindir = STAGE / "usr/bin"
    bindir.mkdir(parents=True)
    for name in ("poundsad", "poundsad-import"):
        shutil.copy(pkg / name, bindir / name)
        os.chmod(bindir / name, 0o755)
    apps = STAGE / "usr/share/applications"
    apps.mkdir(parents=True)
    shutil.copy(pkg / "soundboard.desktop", apps / "soundboard.desktop")
    icons = STAGE / "usr/share/icons/hicolor/scalable/apps"
    icons.mkdir(parents=True)
    shutil.copy(ROOT / "data/soundboard.svg", icons / "soundboard.svg")
    doc = STAGE / "usr/share/doc/poundsad"
    doc.mkdir(parents=True)
    for src, dst in (("README.md", "README.md"), ("docs/IMPORT_PROTOCOL.md", "IMPORT_PROTOCOL.md"),
                     ("packaging/README.md", "PACKAGING.md")):
        shutil.copy(ROOT / src, doc / dst)
    lic = STAGE / "usr/share/licenses/poundsad"
    lic.mkdir(parents=True)
    shutil.copy(ROOT / "LICENSE", lic / "LICENSE")
    # third-party licenses (Qt/PySide6: LGPLv3, bundled unmodified as shared libraries). The
    # wheels carry no license texts, so they are added here.
    third = lic / "third-party"
    third.mkdir()
    for src in (pkg / "licenses/COPYING.LGPLv2.1.txt", pkg.parent / "desktop/licenses/COPYING.LGPLv3.txt",
                pkg.parent / "desktop/licenses/COPYING.GPLv3.txt"):
        shutil.copy(src, third / src.name)
    (third / "THIRD_PARTY.txt").write_text(THIRD_PARTY, encoding="utf-8")
    for dist in VENDOR.glob("*.dist-info"):
        for f in dist.rglob("*"):
            if f.is_file() and re.search(r"LICEN[CS]E|COPYING|NOTICE", f.name, re.I):
                shutil.copy(f, third / f"{dist.name.split('-')[0]}-{f.name}")
    for root, dirs, files in os.walk(STAGE):
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o755)
        for f in files:
            p = os.path.join(root, f)
            if not os.path.islink(p):
                os.chmod(p, 0o755 if os.access(p, os.X_OK) else 0o644)


def main() -> int:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    VENDOR.mkdir(parents=True)
    install_wheels(fetch_wheels())
    trim_pyside()
    install_app()
    (BUILD / "VERSION").write_text(version() + "\n")
    size = sum(p.stat().st_size for p in STAGE.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"staged PoundSad {version()} in {STAGE} ({size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
