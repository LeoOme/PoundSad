#!/usr/bin/env python3
"""Build the PoundSad installer for this machine: Windows setup .exe or macOS .dmg.

    python packaging/desktop/build.py                 ffmpeg, icons, PyInstaller, installer
    python packaging/desktop/build.py --smoke-test    ... then start the built app once (CI)
    python packaging/desktop/build.py smoke [APP]     only the smoke test of a built app
    python packaging/desktop/build.py test-installer  install the built installer silently,
                                                      smoke-test the installed app, uninstall

Steps of a build (outputs in ``dist/``, intermediate files in ``build/desktop/``):
  1. ffmpeg            our LGPL ffmpeg for this OS/arch (build_ffmpeg.py; --ffmpeg-build: one
                       built before, e.g. CI's) + its licences (ffmpeg_bundle.py)
                       -> build/desktop/ffmpeg-<target>/
  2. make_icons.py     data/soundboard.svg -> build/desktop/icons/poundsad.ico/.icns
  3. PyInstaller       poundsad.spec -> dist/PoundSad/ (Windows, Linux) or dist/PoundSad.app
  4. installer         Windows: Inno Setup (ISCC.exe) -> dist/PoundSad-<ver>-windows-x64-setup.exe
                       macOS: macos/build_dmg.sh -> dist/PoundSad-<ver>-macos-<arch>.dmg
                       Linux: none (the Linux packages are built by packaging/build.sh)

Needs: Python >= 3.10 with PySide6-Essentials + PySide6-Addons and PyInstaller (see
packaging/desktop/README.md), Inno Setup 6 on Windows, Xcode command line tools on macOS.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import build_ffmpeg  # noqa: E402
import ffmpeg_bundle  # noqa: E402

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
APP_NAME = "PoundSad"


def version() -> str:
    text = (ROOT / "soundboard" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text)[1]


def numeric_version(v: str) -> str:
    nums = re.findall(r"\d+", v)[:4]
    return ".".join(nums + ["0"] * (4 - len(nums)))


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def step(title: str) -> None:
    print(f"\n=== {title}", flush=True)


# ------------------------------------------------------------------ build steps
def bundle_ffmpeg(build: Path, target: str | None, ffmpeg_build: Path | None) -> Path | None:
    """The ``ffmpeg/`` folder for the bundle: the ``build_ffmpeg.py`` output ``ffmpeg_build``,
    else build/desktop/ffmpeg-build-<target> (built here on macOS when missing or stale; the
    Windows one is cross-compiled on Linux, so it must come from there)."""
    target = target or ffmpeg_bundle.host_target()
    if target is None:
        print("no ffmpeg build for this system: the app will use ffmpeg from PATH")
        return None
    step(f"ffmpeg ({target})")
    if ffmpeg_build is None:
        ffmpeg_build = build / f"ffmpeg-build-{target}"
        try:
            build_ffmpeg.check_build(ffmpeg_build, target)
            print(f"reusing {ffmpeg_build}")
        except SystemExit as exc:
            if not IS_MAC or target != ffmpeg_bundle.host_target():
                raise SystemExit(f"{exc}\nno {target} ffmpeg build: pass --ffmpeg-build DIR, a "
                                 f"build_ffmpeg.py --dest folder (win-x64: built on Linux; CI: "
                                 f"the ffmpeg-build-{target} artifact), or --no-ffmpeg")
            print(f"{exc}: building it", flush=True)
            # (work tree in the temporary folder: the build refuses paths with spaces)
            build_ffmpeg.main(["--target", target, "--dest", str(ffmpeg_build)])
    dest = build / f"ffmpeg-{target}"
    # THIRD_PARTY.txt links the source archive of this version's release only in the build of
    # its tag; other builds (branches, local) may not have a release: the releases page.
    tagged = os.environ.get("GITHUB_REF_TYPE") == "tag"
    ffmpeg_bundle.bundle(ffmpeg_build, dest, app_version=version() if tagged else None,
                         target=target)
    return dest


def build_icons(build: Path) -> Path:
    step("icons")
    out = build / "icons"
    # separate process: make_icons creates a QGuiApplication
    run([sys.executable, HERE / "make_icons.py", "--out", out])
    return out


def build_bundle(build: Path, dist: Path, ffmpeg_dir: Path | None, icons: Path) -> Path:
    step("PyInstaller")
    env = dict(os.environ, POUNDSAD_ICON_DIR=str(icons))
    env.pop("POUNDSAD_FFMPEG_DIR", None)
    if ffmpeg_dir is not None:
        env["POUNDSAD_FFMPEG_DIR"] = str(ffmpeg_dir)
    for old in (dist / APP_NAME, dist / f"{APP_NAME}.app"):
        if old.exists():
            shutil.rmtree(old)
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--distpath", dist, "--workpath", build / "pyinstaller", HERE / "poundsad.spec"],
        env=env)
    bundle = dist / (f"{APP_NAME}.app" if IS_MAC else APP_NAME)
    if not bundle.exists():
        raise SystemExit(f"PyInstaller did not produce {bundle}")
    return bundle


def find_iscc() -> str:
    cands = [os.environ.get("ISCC", ""), shutil.which("iscc") or "", shutil.which("ISCC") or ""]
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base:
            cands += [os.path.join(base, d, "ISCC.exe") for d in ("Inno Setup 6", "Inno Setup 7")]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    raise SystemExit("Inno Setup not found: install it (winget install JRSoftware.InnoSetup) "
                     "or set ISCC to the path of ISCC.exe")


def build_windows_installer(bundle: Path, dist: Path, icons: Path, publisher: str) -> Path:
    step("Inno Setup")
    v = version()
    run([find_iscc(), "/Qp", f"/DAppVersion={v}", f"/DVersionNumeric={numeric_version(v)}",
         f"/DPublisher={publisher}", f"/DSourceDir={bundle}", f"/DOutputDir={dist}",
         f"/DIconFile={icons / 'poundsad.ico'}", HERE / "windows" / "poundsad.iss"])
    out = dist / f"{APP_NAME}-{v}-windows-x64-setup.exe"
    if not out.is_file():
        raise SystemExit(f"Inno Setup did not produce {out}")
    return out


def build_dmg(bundle: Path, dist: Path) -> Path:
    step("disk image")
    before = set(dist.glob("*.dmg"))
    run(["bash", HERE / "macos" / "build_dmg.sh", bundle, dist])
    made = sorted(set(dist.glob(f"{APP_NAME}-{version()}-macos-*.dmg")) | (set(dist.glob("*.dmg")) - before),
                  key=lambda p: p.stat().st_mtime)
    if not made:
        raise SystemExit("build_dmg.sh did not produce a .dmg")
    return made[-1]


# ------------------------------------------------------------------ smoke test
def app_executable(path: Path) -> Path:
    """The program inside a build: PoundSad.app -> Contents/MacOS/PoundSad, folder -> exe."""
    if path.suffix == ".app":
        return path / "Contents" / "MacOS" / APP_NAME
    if path.is_dir():
        return path / (f"{APP_NAME}.exe" if IS_WIN else APP_NAME)
    return path


def smoke_test(app: Path, timeout: float = 180, expect_ffmpeg: bool | None = None) -> None:
    """Start the frozen app with SOUNDBOARD_SMOKE_TEST=1 (soundboard.app.main: temp config,
    builds everything, runs ffmpeg -version, writes "SMOKE OK ..." and quits). The line is read
    from $SOUNDBOARD_SMOKE_TEST_OUT: a windowed Windows program has no stdout."""
    exe = app_executable(app.resolve())
    step(f"smoke test: {exe}")
    if not exe.is_file():
        raise SystemExit(f"not found: {exe}")
    bundle_root = exe.parents[1] if IS_MAC else exe.parent    # PoundSad.app/Contents | PoundSad/
    with tempfile.TemporaryDirectory(prefix="poundsad-smoke-") as tmp:
        out_file = Path(tmp) / "smoke.txt"
        env = dict(os.environ, SOUNDBOARD_SMOKE_TEST="1", SOUNDBOARD_SMOKE_TEST_OUT=str(out_file),
                   SOUNDBOARD_NO_ROUTER="1", SOUNDBOARD_NO_IMPORT_SERVER="1",
                   SOUNDBOARD_INSTANCE_ID="smoke", SOUNDBOARD_LANG="en",
                   XDG_CONFIG_HOME=str(Path(tmp) / "config"))
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        if not (IS_WIN or IS_MAC):
            env.setdefault("XDG_RUNTIME_DIR", tmp)
        t0 = time.monotonic()
        try:
            proc = subprocess.run([str(exe)], env=env, cwd=tmp, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise SystemExit(f"smoke test: no exit after {timeout:.0f} s\n{exc.stdout or ''}{exc.stderr or ''}")
        log = (proc.stdout or "") + (proc.stderr or "")
        line = out_file.read_text(encoding="utf-8").strip() if out_file.is_file() else ""
        print(log.rstrip())
        print(f"exit code {proc.returncode} after {time.monotonic() - t0:.1f} s; result: {line or '(none)'}")
        problems = []
        if proc.returncode != 0:
            problems.append(f"exit code {proc.returncode}")
        if not line.startswith("SMOKE OK"):
            problems.append("no 'SMOKE OK' line")
        if "Traceback (most recent call last)" in log:
            problems.append("Python traceback in the output")
        m = re.search(r"ffmpeg=(.+?) ffmpeg_version=", line)
        # Windows/macOS bundle ffmpeg (in an "ffmpeg" folder) unless built with --no-ffmpeg, and
        # then the app uses the one on PATH. expect_ffmpeg: what the build asked for; None (the
        # "smoke" command on an existing app): whether the bundle has one.
        if expect_ffmpeg is None:
            ff_name = "ffmpeg.exe" if IS_WIN else "ffmpeg"
            expect_ffmpeg = any(p.parent.name == "ffmpeg" for p in bundle_root.rglob(ff_name))
        if ffmpeg_bundle.host_target() is not None and not expect_ffmpeg:
            print("no bundled ffmpeg (--no-ffmpeg): the one on PATH is used")
        if ffmpeg_bundle.host_target() is not None and expect_ffmpeg:
            ff = Path(m[1]).resolve() if m else None
            if ff is None or bundle_root.resolve() not in ff.parents:
                problems.append(f"ffmpeg is not the bundled one: {m[1] if m else '?'}")
            if "ffmpeg version" not in line:
                problems.append("ffmpeg -version gave no version")
        if problems:
            raise SystemExit("smoke test FAILED: " + "; ".join(problems))
        print("smoke test passed")


# ------------------------------------------------------------------ installer test
def _win_reg_value(root, key: str, name: str):
    import winreg
    try:
        with winreg.OpenKey(root, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def test_installer_windows(dist: Path) -> None:
    import winreg
    setup = dist / f"{APP_NAME}-{version()}-windows-x64-setup.exe"
    step(f"installer test: {setup}")
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    url_cmd = r"Software\Classes\soundpad\shell\open\command"
    with tempfile.TemporaryDirectory(prefix="poundsad-inst-") as tmp:
        # long path (CI temp dirs are 8.3 short names) with a space: quoting is exercised
        target = Path(tmp).resolve() / "PoundSad app"
        log = Path(tmp) / "setup.log"
        run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
             f"/DIR={target}", "/TASKS=startatlogin,urlhandler", f"/LOG={log}"])
        exe = target / f"{APP_NAME}.exe"
        problems = []
        if not exe.is_file():
            problems.append(f"{exe} not installed")
        want = f'"{exe}"'
        run_value = _win_reg_value(winreg.HKEY_CURRENT_USER, run_key, "PoundSad") or ""
        if run_value != f"{want} --minimized":
            problems.append(f"Run value: {run_value!r}")
        cmd = _win_reg_value(winreg.HKEY_CURRENT_USER, url_cmd, "") or ""
        if cmd != f'{want} "%1"':
            problems.append(f"soundpad command: {cmd!r}")
        if _win_reg_value(winreg.HKEY_CURRENT_USER, r"Software\Classes\soundpad", "URL Protocol") is None:
            problems.append("soundpad: no 'URL Protocol' value")
        if not problems:
            smoke_test(exe)
        uninstaller = target / "unins000.exe"
        run([uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"])
        for _ in range(60):                       # the uninstaller finishes in a child process
            if not uninstaller.exists():
                break
            time.sleep(1)
        if exe.exists():
            problems.append("PoundSad.exe still there after uninstall")
        if _win_reg_value(winreg.HKEY_CURRENT_USER, run_key, "PoundSad") is not None:
            problems.append("Run value left after uninstall")
        if _win_reg_value(winreg.HKEY_CURRENT_USER, url_cmd, "") is not None:
            problems.append("soundpad handler left after uninstall")
        if problems:
            if log.is_file():
                print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
            raise SystemExit("installer test FAILED: " + "; ".join(problems))
    print("installer test passed")


def test_installer_mac(dist: Path) -> None:
    dmgs = sorted(dist.glob(f"{APP_NAME}-{version()}-macos-*.dmg"))
    if not dmgs:
        raise SystemExit(f"no {APP_NAME}-{version()}-macos-*.dmg in {dist}")
    dmg = dmgs[-1]
    step(f"disk image test: {dmg}")
    with tempfile.TemporaryDirectory(prefix="poundsad-dmg-") as tmp:
        mnt = Path(tmp) / "mnt"
        mnt.mkdir()
        run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", mnt, dmg])
        try:
            app = mnt / f"{APP_NAME}.app"
            if not (mnt / "Applications").is_symlink():
                raise SystemExit("the disk image has no Applications link")
            copy = Path(tmp) / "Applications" / f"{APP_NAME}.app"   # like a drag to Applications
            copy.parent.mkdir()
            run(["ditto", app, copy])
        finally:
            run(["hdiutil", "detach", mnt])
        run(["codesign", "--verify", "--deep", "--strict", copy])
        smoke_test(copy)
    print("disk image test passed")


# ------------------------------------------------------------------ main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="build", choices=("build", "smoke", "test-installer"))
    ap.add_argument("app", nargs="?", type=Path, help="smoke: the built app (default: from dist)")
    ap.add_argument("--dist", type=Path, default=ROOT / "dist", help="output folder (default dist/)")
    ap.add_argument("--build-dir", type=Path, default=ROOT / "build" / "desktop",
                    help="intermediate files (default build/desktop/)")
    ap.add_argument("--ffmpeg-target", choices=sorted(ffmpeg_bundle.TARGETS),
                    help="ffmpeg build to bundle (default: this machine)")
    ap.add_argument("--ffmpeg-build", type=Path,
                    help="bundle this build_ffmpeg.py --dest folder (default: build one on macOS)")
    ap.add_argument("--no-ffmpeg", action="store_true", help="bundle no ffmpeg")
    ap.add_argument("--no-installer", action="store_true", help="stop after PyInstaller")
    ap.add_argument("--smoke-test", action="store_true", help="smoke-test the built app")
    ap.add_argument("--publisher", default=os.environ.get("POUNDSAD_PUBLISHER", "PoundSad contributors"),
                    help="Windows installer publisher")
    args = ap.parse_args(argv)
    dist, build = args.dist.resolve(), args.build_dir.resolve()

    if args.command == "smoke":
        smoke_test(args.app or dist / (f"{APP_NAME}.app" if IS_MAC else APP_NAME))
        return 0
    if args.command == "test-installer":
        if IS_WIN:
            test_installer_windows(dist)
        elif IS_MAC:
            test_installer_mac(dist)
        else:
            raise SystemExit("test-installer: Windows and macOS only")
        return 0

    print(f"PoundSad {version()} on {sys.platform}, Python {sys.version.split()[0]}")
    build.mkdir(parents=True, exist_ok=True)
    dist.mkdir(parents=True, exist_ok=True)
    if args.no_ffmpeg:
        ffmpeg_dir = None
    else:
        ffmpeg_dir = bundle_ffmpeg(build, args.ffmpeg_target,
                                   args.ffmpeg_build.resolve() if args.ffmpeg_build else None)
    icons = build_icons(build)
    bundle = build_bundle(build, dist, ffmpeg_dir, icons)
    if args.smoke_test:
        smoke_test(bundle, expect_ffmpeg=ffmpeg_dir is not None)
    result = bundle
    if not args.no_installer:
        if IS_WIN:
            result = build_windows_installer(bundle, dist, icons, args.publisher)
        elif IS_MAC:
            result = build_dmg(bundle, dist)
        else:
            print("\nLinux: no installer (use packaging/build.sh for .deb/.rpm/Arch)")
    print(f"\nbuilt: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
