# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec of PoundSad for Windows and macOS (also builds on Linux, for a local check).

    pyinstaller --noconfirm --clean packaging/desktop/poundsad.spec

Usually run by ``packaging/desktop/build.py``. One folder build (``onedir``), no console:
    Windows  dist/PoundSad/PoundSad.exe       + dist/PoundSad/_internal/ (= sys._MEIPASS)
    macOS    dist/PoundSad.app                 (sys._MEIPASS = Contents/Frameworks)
    Linux    dist/PoundSad/PoundSad            (sanity build only; Linux ships .deb/.rpm/Arch)

Inside the bundle (relative to sys._MEIPASS):
    soundboard/locales/<lang>/*.json   UI translations (the app finds them next to i18n.py)
    data/soundboard.svg                app icon source
    ffmpeg/ffmpeg(.exe) + licenses     where platform_support.ffmpeg_exe() looks first
    licenses/                          PoundSad (MIT), Qt/PySide6 (LGPLv3), Python (PSF)

Environment:
    POUNDSAD_FFMPEG_DIR   folder made by ffmpeg_bundle.py (ffmpeg program + license files).
                          Unset: no ffmpeg is bundled (the app then needs one on PATH).
    POUNDSAD_ICON_DIR     folder made by make_icons.py; unset: icons are rendered into workpath
    POUNDSAD_TARGET_ARCH  macOS only: arm64 / x86_64 (default: the running Python's arch)
    POUNDSAD_BUILD_NUMBER macOS CFBundleVersion (default: the version itself)

Identifiers shared with the app: soundboard/platform_support.py (MAC_BUNDLE_ID, URL_SCHEME).
"""
import os
import re
import sys
from importlib import metadata
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]  # noqa: F821 (SPECPATH: set by PyInstaller)
HERE = ROOT / "packaging" / "desktop"
sys.path.insert(0, str(HERE))

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

APP_NAME = "PoundSad"
MAC_BUNDLE_ID = "io.github.leoome.poundsad"      # = platform_support.MAC_BUNDLE_ID
URL_SCHEME = "soundpad"                          # = platform_support.URL_SCHEME
MAC_MIN_SYSTEM = "14.0"   # PySide6 6.12 macOS wheels: macosx_14_0_universal2
# Finder "Open With" / drop on the Dock icon for audio files (rank Alternate: never the
# default app). The app adds the files it gets as QFileOpenEvent to the library (app.py).
MAC_DECLARE_AUDIO_DOCUMENTS = True


def _version() -> str:
    text = (ROOT / "soundboard" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text)[1]


VERSION = _version()
WORKPATH = Path(globals().get("workpath") or (ROOT / "build" / "desktop" / "pyinstaller"))


# ------------------------------------------------------------------ inputs
def _icons() -> dict:
    icon_dir = os.environ.get("POUNDSAD_ICON_DIR")
    if icon_dir:
        d = Path(icon_dir)
        paths = {"ico": d / "poundsad.ico", "icns": d / "poundsad.icns"}
        missing = [str(p) for p in paths.values() if not p.is_file()]
        if missing:
            raise SystemExit(f"POUNDSAD_ICON_DIR: missing {', '.join(missing)} (run make_icons.py)")
        return paths
    import make_icons   # packaging/desktop/make_icons.py (PySide6 only)

    return make_icons.make_icons(WORKPATH / "icons")


def _ffmpeg() -> tuple[list, list]:
    """(binaries, datas) for the bundled ffmpeg in ``ffmpeg/``."""
    src = os.environ.get("POUNDSAD_FFMPEG_DIR")
    if not src:
        print("WARNING: POUNDSAD_FFMPEG_DIR not set: no ffmpeg bundled", file=sys.stderr)
        return [], []
    d = Path(src)
    exe = d / ("ffmpeg.exe" if IS_WIN else "ffmpeg")
    if not exe.is_file():
        raise SystemExit(f"POUNDSAD_FFMPEG_DIR: {exe} not found (run ffmpeg_bundle.py)")
    datas = [(str(p), "ffmpeg") for p in sorted(d.glob("*.txt"))]
    return [(str(exe), "ffmpeg")], datas


def _dist_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "?"


def _licenses() -> list:
    """licenses/: PoundSad's MIT license, the LGPLv3/GPLv3 texts (Qt and PySide6 are LGPLv3;
    their wheels carry no license file) and a THIRD_PARTY.txt naming every bundled component."""
    out = [(str(ROOT / "LICENSE"), "licenses")]
    out += [(str(HERE / "licenses" / n), "licenses") for n in ("COPYING.LGPLv3.txt", "COPYING.GPLv3.txt")]
    py_license = None
    for cand in (Path(sys.base_prefix) / "LICENSE.txt",     # python.org Windows installs
                 Path(sys.base_prefix) / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "LICENSE.txt"):
        if cand.is_file():
            py_license = cand
            out.append((str(cand), "licenses/Python"))
            break
    pyside = _dist_version("PySide6_Essentials")
    text = f"""PoundSad {VERSION}: third-party components
==========================================

PoundSad itself: MIT License (LICENSE).

Qt {pyside} and PySide6 {pyside} / Shiboken6 {_dist_version("shiboken6")}
  The Qt Company Ltd. and other contributors. LGPL-3.0-only (COPYING.LGPLv3.txt, which builds
  on COPYING.GPLv3.txt). Unmodified official PyPI wheels (PySide6-Essentials, PySide6-Addons),
  bundled as shared libraries that can be replaced.
  Source: https://download.qt.io/official_releases/QtForPython/ and https://code.qt.io/

FFmpeg libraries used by Qt Multimedia (shipped inside the PySide6-Addons wheel)
  LGPL-2.1-or-later. Source: https://ffmpeg.org/ (see https://doc.qt.io/qt-6/qtmultimedia-attribution-ffmpeg.html)

ffmpeg program (ffmpeg/ folder): see ffmpeg/THIRD_PARTY.txt for version, license and source.

Python {sys.version.split()[0]}: PSF License Agreement ({"Python/LICENSE.txt" if py_license else "https://docs.python.org/3/license.html"}).

PyInstaller {_dist_version("pyinstaller")} bootloader: GPL-2.0-or-later with the PyInstaller exception, which
  allows distributing it with any program. https://pyinstaller.org/
"""
    third = WORKPATH / "THIRD_PARTY.txt"
    third.parent.mkdir(parents=True, exist_ok=True)
    third.write_text(text, encoding="utf-8")
    out.append((str(third), "licenses"))
    return out


ICONS = _icons()
FF_BINARIES, FF_DATAS = _ffmpeg()

datas = [(str(p), str(p.parent.relative_to(ROOT)))
         for p in sorted((ROOT / "soundboard" / "locales").rglob("*.json"))]
datas += [(str(ROOT / "data" / "soundboard.svg"), "data")]
datas += FF_DATAS + _licenses()

# Lazily or conditionally imported modules (platform branches) are all collected; the
# Linux-only ones (pipewire_router, hotkeys/QtDBus) are small and simply never imported.
hiddenimports = collect_submodules("soundboard")

# Qt modules the app never uses (it imports QtCore, QtGui, QtWidgets, QtMultimedia, QtNetwork,
# and QtDBus on Linux; SVG goes through the image format/icon engine plugins). Excluding them
# keeps PyInstaller from following them and from collecting their Qt libraries and plugins.
QT_EXCLUDES = [
    "Qt3DAnimation", "Qt3DCore", "Qt3DExtras", "Qt3DInput", "Qt3DLogic", "Qt3DRender",
    "QtAxContainer", "QtBluetooth", "QtCanvasPainter", "QtCharts", "QtConcurrent",
    "QtDataVisualization", "QtDesigner", "QtGraphs", "QtGraphsWidgets", "QtHelp", "QtHttpServer",
    "QtLocation", "QtMultimediaWidgets", "QtNetworkAuth", "QtNfc", "QtOpenGL", "QtOpenGLWidgets",
    "QtPdf", "QtPdfWidgets", "QtPositioning", "QtPrintSupport", "QtQml", "QtQuick", "QtQuick3D",
    "QtQuickControls2", "QtQuickTest", "QtQuickWidgets", "QtRemoteObjects", "QtScxml",
    "QtSensors", "QtSerialBus", "QtSerialPort", "QtSpatialAudio", "QtSql", "QtStateMachine",
    "QtSvgWidgets", "QtTest", "QtTextToSpeech", "QtUiTools", "QtWebChannel", "QtWebEngineCore",
    "QtWebEngineQuick", "QtWebEngineWidgets", "QtWebSockets", "QtWebView", "QtXml",
]
excludes = [f"PySide6.{m}" for m in QT_EXCLUDES]
excludes += ["tkinter", "_tkinter", "unittest", "pydoc", "pydoc_data", "test", "idlelib",
             "lib2to3", "PySide6.scripts"]
# QtDBus is kept on every system: soundboard.hotkeys imports it at module level and the
# module is collected above; the library is ~1 MB.

a = Analysis(  # noqa: F821
    [str(HERE / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=FF_BINARIES,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,     # keep asserts and docstrings: the app is tested unoptimized
)


# ------------------------------------------------------------------ trimming
# Qt plugins that would pull unused Qt libraries (virtual keyboard, Pdf) or that a desktop
# app never loads, and Qt translations other than Italian (the UI is it/en).
_DROP = re.compile(
    r"(^|[/\\])(lib)?("
    r"qtvirtualkeyboardplugin|qpdf"                    # virtual keyboard (QML), PDF image plugin
    r"|qtuiotouchplugin|qwebgl|qvnc|qeglfs|qlinuxfb|qminimalegl|qvkkhrdisplay"
    r"|qgtk3|gstreamermediaplugin|qevdev"              # Linux build: like packaging/stage.py
    r")[^/\\]*$", re.I)
# Qt libraries that only the dropped plugins load (PyInstaller collected them as their
# dependencies): Linux libQt6Pdf.so.6, Windows Qt6Pdf.dll, macOS QtPdf.framework/...
# Qt6Qml/Qt6Quick stay: the FFmpeg media backend of Qt Multimedia links them.
_DROP_QT_LIBS = re.compile(
    r"(^|[/\\])(lib)?Qt6?(VirtualKeyboard|VirtualKeyboardQml|Pdf|EglFSDeviceIntegration"
    r"|EglFsKmsSupport)([.\\/]|$)")
_TRANSLATION = re.compile(r"(^|[/\\])translations[/\\][^/\\]+\.qm$", re.I)
_KEEP_TRANSLATION = re.compile(r"(^|[/\\])(qt|qtbase|qtmultimedia)_it\.qm$", re.I)


def _keep(entry) -> bool:
    dest = entry[0]
    if _DROP.search(dest) or _DROP_QT_LIBS.search(dest):
        return False
    if _TRANSLATION.search(dest) and not _KEEP_TRANSLATION.search(dest):
        return False
    return True


a.binaries = [e for e in a.binaries if _keep(e)]
a.datas = [e for e in a.datas if _keep(e)]

pyz = PYZ(a.pure)  # noqa: F821


# ------------------------------------------------------------------ Windows version resource
def _win_version_info():
    from PyInstaller.utils.win32 import versioninfo as vi

    nums = [int(x) for x in re.findall(r"\d+", VERSION)[:4]]
    nums += [0] * (4 - len(nums))
    strings = [
        vi.StringStruct("CompanyName", "PoundSad"),
        vi.StringStruct("FileDescription", "PoundSad soundboard"),
        vi.StringStruct("FileVersion", VERSION),
        vi.StringStruct("InternalName", APP_NAME),
        vi.StringStruct("LegalCopyright", "MIT License"),
        vi.StringStruct("OriginalFilename", f"{APP_NAME}.exe"),
        vi.StringStruct("ProductName", APP_NAME),
        vi.StringStruct("ProductVersion", VERSION),
    ]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=tuple(nums), prodvers=tuple(nums)),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", strings)]),
              vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])])],
    )


exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                      # UPX breaks Qt DLLs and triggers antivirus false positives
    console=False,                  # GUI app: no console window (windowed)
    disable_windowed_traceback=False,
    argv_emulation=False,           # macOS: Qt gets the soundpad:// URL as a QFileOpenEvent
    target_arch=os.environ.get("POUNDSAD_TARGET_ARCH") or None,
    codesign_identity=None,         # macOS signing: macos/build_dmg.sh (ad-hoc here)
    entitlements_file=None,
    icon=str(ICONS["ico"]) if IS_WIN else (str(ICONS["icns"]) if IS_MAC else None),
    version=_win_version_info() if IS_WIN else None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

if IS_MAC:
    info_plist = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": MAC_BUNDLE_ID,
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": os.environ.get("POUNDSAD_BUILD_NUMBER") or VERSION,
        "CFBundlePackageType": "APPL",
        "CFBundleDevelopmentRegion": "en",
        "CFBundleLocalizations": ["en", "it"],
        "LSApplicationCategoryType": "public.app-category.music",
        "LSMinimumSystemVersion": MAC_MIN_SYSTEM,
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,     # follow dark mode
        "NSSupportsAutomaticGraphicsSwitching": True,
        "NSHumanReadableCopyright": "PoundSad, MIT License",
        "NSMicrophoneUsageDescription":
            "PoundSad can pass your microphone through to the virtual microphone, mixed with "
            "the sounds you play.",
        "CFBundleURLTypes": [{
            "CFBundleURLName": f"{MAC_BUNDLE_ID}.{URL_SCHEME}",
            "CFBundleURLSchemes": [URL_SCHEME],
            "CFBundleTypeRole": "Viewer",
        }],
    }
    if MAC_DECLARE_AUDIO_DOCUMENTS:
        info_plist["CFBundleDocumentTypes"] = [
            {   # everything macOS knows as audio
                "CFBundleTypeName": "Audio file",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",        # offered in "Open With", never the default
                "LSItemContentTypes": ["public.audio"],
            },
            {   # formats macOS has no audio type for (the app decodes them with ffmpeg)
                "CFBundleTypeName": "Audio file (Ogg, Opus, WebM)",
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
                "CFBundleTypeExtensions": ["ogg", "oga", "opus", "weba", "webm"],
            },
        ]
    app = BUNDLE(  # noqa: F821
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ICONS["icns"]),
        bundle_identifier=MAC_BUNDLE_ID,
        version=VERSION,
        info_plist=info_plist,
    )
