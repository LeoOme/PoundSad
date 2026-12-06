"""packaging/desktop/ffmpeg_sources.py and ffmpeg_bundle.py: the source archive of the LGPL ffmpeg
in the Windows/macOS installers, and the installers' ffmpeg/ folder with its licences.
Offline: downloads and builds are faked. No Qt, no audio: safe to run while PoundSad is open."""
import hashlib
import io
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from _util import PROJECT, check, summary

sys.path.insert(0, os.path.join(PROJECT, "packaging", "desktop"))
import build_ffmpeg as bf  # noqa: E402
import ffmpeg_bundle as fb  # noqa: E402
import ffmpeg_sources as fs  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="sb_ffsrc_"))
DESKTOP = Path(PROJECT) / "packaging" / "desktop"

# ------------------------------------------------------------------ the old pins are gone
check("no BtbN/Riedl pins left in the packaging",
      not (DESKTOP / "fetch_ffmpeg.py").exists() and not (DESKTOP / "ffmpeg-macos").exists()
      and not any(word in p.read_text(encoding="utf-8")
                  for p in list(DESKTOP.glob("*.py")) + list((Path(PROJECT) / ".github" / "workflows").glob("*.yml"))
                  for word in ("martin-riedl", "BtbN", "fetch_ffmpeg", "cargo vendor")))
check("archive name follows the FFmpeg pin",
      fs.ARCHIVE == f"ffmpeg-{bf.FFMPEG.version}-sources.tar" == bf.SOURCE_ARCHIVE)

# ------------------------------------------------------------------ fake tarballs and builds
fake_dir = TMP / "tarballs"
fake_dir.mkdir()


def fake_fetch(src, cache):
    p = fake_dir / src.file
    if not p.exists():
        p.write_bytes(f"tarball of {src.name} {src.version}\n".encode() * 50)
    return p


def fake_check_build(d, target=None):
    t = (d / "TARGET").read_text().strip()
    if target and target != t:
        raise SystemExit(f"{d}: a {t} build, not {target}")
    if t == "broken":
        raise SystemExit(f"{d}: built by another version of build_ffmpeg.py (rebuild it)")
    return t, d / bf.TARGETS.get(t, {"exe": "ffmpeg"})["exe"]


def make_build(name: str, target: str) -> Path:
    d = TMP / name
    d.mkdir()
    (d / "TARGET").write_text(target)
    (d / "BUILDINFO.txt").write_text(f"PoundSad's ffmpeg for {target}, built by build_ffmpeg.py\n"
                                     f"configure --enable-version3 ({target})\n")
    (d / bf.TARGETS[target]["exe"] if target in bf.TARGETS else d / "ffmpeg").write_bytes(b"\0program\0")
    for s in bf.SOURCES:
        (d / f"LICENSE-{s.name}.txt").write_text(f"licence of {s.name}\n")
    return d


real_fetch, real_check = bf.fetch, bf.check_build
bf.fetch, bf.check_build = fake_fetch, fake_check_build
win, mac = make_build("b-win", "win-x64"), make_build("b-mac", "macos-arm64")

# ------------------------------------------------------------------ source archive
out1 = fs.build(TMP / "out1", TMP / "cache", [mac, win])
out2 = fs.build(TMP / "out2", TMP / "cache", [win, mac])
check("archive: byte-for-byte reproducible (order of --buildinfo too)",
      out1.read_bytes() == out2.read_bytes())
with tarfile.open(out1) as tf:
    members = {m.name: m for m in tf.getmembers()}
    root = fs.ROOT_DIR
    files = {n.removeprefix(root + "/"): tf.extractfile(m).read() for n, m in members.items() if m.isfile()}
expected = ({"README.txt", "SHA256SUMS", "build_ffmpeg.py", "BUILDINFO-macos-arm64.txt",
             "BUILDINFO-win-x64.txt"} | {f"upstream/{s.file}" for s in bf.SOURCES})
check("archive: README, sums, script, BUILDINFO of each build, every tarball",
      set(files) == expected, sorted(set(files) ^ expected))
check("archive: one top folder", all(n == root or n.startswith(root + "/") for n in members))
check("archive: fixed times and owners, no extra modes",
      all(m.mtime == fs.MTIME and m.uid == 0 and m.gid == 0 and m.uname == "" for m in members.values())
      and members[f"{root}/build_ffmpeg.py"].mode == 0o755
      and members[f"{root}/README.txt"].mode == 0o644)
check("archive: the build script, LF line ends",
      files["build_ffmpeg.py"] == (DESKTOP / "build_ffmpeg.py").read_bytes().replace(b"\r\n", b"\n"))
check("archive: the tarballs unchanged",
      all(files[f"upstream/{s.file}"] == (fake_dir / s.file).read_bytes() for s in bf.SOURCES))
check("archive: BUILDINFO copied", b"(win-x64)" in files["BUILDINFO-win-x64.txt"])
sums = dict(line.split("  ", 1)[::-1] for line in files["SHA256SUMS"].decode().splitlines())
check("archive: SHA256SUMS covers every other file and matches",
      set(sums) == set(files) - {"SHA256SUMS"}
      and all(hashlib.sha256(files[n]).hexdigest() == h for n, h in sums.items()))
readme = files["README.txt"].decode()
check("archive: README names the licence, every source, the builds and how to rebuild",
      "LGPL version 3 or later" in readme and all(s.file in readme for s in bf.SOURCES)
      and "BUILDINFO-win-x64.txt" in readme and "--cache upstream" in readme
      and "--target win-x64" in readme)

broken = make_build("b-broken", "win-x64")
(broken / "TARGET").write_text("broken")
try:
    fs.build(TMP / "out3", TMP / "cache", [broken])
    check("archive: a stale build is refused", False)
except SystemExit as exc:
    check("archive: a stale build is refused", "rebuild" in str(exc) and not (TMP / "out3").exists())
try:
    fs.build(TMP / "out4", TMP / "cache", [win, make_build("b-win2", "win-x64")])
    check("archive: two builds of one target refused", False)
except SystemExit as exc:
    check("archive: two builds of one target refused", "two win-x64" in str(exc))
none = fs.build(TMP / "out5", TMP / "cache")
with tarfile.open(none) as tf:
    rd = tf.extractfile(f"{fs.ROOT_DIR}/README.txt").read().decode()
check("archive without builds: says so", "made without the release builds" in rd)

# the script in the archive finds the tarballs in upstream/ (plain names)
with tarfile.open(out1) as tf:
    tf.extractall(TMP / "unpacked", filter="data")
check("archive: the script's default cache is next to it there",
      "HERE / \"cache\"" in (TMP / "unpacked" / fs.ROOT_DIR / "build_ffmpeg.py").read_text())

# ------------------------------------------------------------------ the installer's ffmpeg folder
dest = TMP / "bundle"
(dest).mkdir()
(dest / "stale.txt").write_text("old")
exe = fb.bundle(win, dest, app_version="1.2.3", target="win-x64")
names = sorted(p.name for p in dest.iterdir())
want = sorted(["ffmpeg.exe", "BUILDINFO.txt", "COPYING.GPLv3.txt", "COPYING.LGPLv3.txt",
               "COPYING.MinGW-w64-runtime.txt", "THIRD_PARTY.txt"]
              + [f"LICENSE-{s.name}.txt" for s in bf.SOURCES])
check("bundle: program, BUILDINFO, every licence, MinGW notices, THIRD_PARTY; old files gone",
      names == want, names)
check("bundle: the program copied", exe == dest / "ffmpeg.exe" and exe.read_bytes() == b"\0program\0")
if os.name != "nt":
    check("bundle: executable", os.access(exe, os.X_OK))
tp = (dest / "THIRD_PARTY.txt").read_text(encoding="utf-8")
check("THIRD_PARTY: licence, libraries, the release's source archive",
      "LGPL-3.0-or-later" in tp and all(f"LICENSE-{s.name}.txt" in tp for s in bf.SOURCES)
      and f"https://github.com/LeoOme/PoundSad/releases/download/v1.2.3/{bf.SOURCE_ARCHIVE}" in tp
      and "no GPL-only or non-free" in tp
      and "MinGW-w64 runtime" in tp and "GCC Runtime Library Exception" in tp)
check("THIRD_PARTY without a version: the releases page",
      "/releases (the release you downloaded" in fb.third_party_text("macos-x64"))
check("bundle: GPL/LGPL/MinGW texts are the pinned ones",
      all(hashlib.sha256((dest / n).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == sha
          for n, (_o, sha) in {**fb.LICENSE_TEXTS, **fb.TARGET_LICENSE_TEXTS["win-x64"]}.items()))
check("every target has a toolchain note", set(fb.TOOLCHAIN_NOTE) == set(fb.TARGETS))
for case, args in (("another target", (win, TMP / "b1", None, "macos-arm64")),
                   ("a linux test build", (make_build("b-linux", "linux"), TMP / "b2", None, None))):
    try:
        fb.bundle(*args)
        check(f"bundle: {case} refused", False)
    except SystemExit:
        check(f"bundle: {case} refused", not args[1].exists())
fb.bundle(mac, TMP / "b-mac-out", None)
check("bundle: macOS program without .exe, no MinGW notices",
      (TMP / "b-mac-out" / "ffmpeg").is_file() and not (TMP / "b-mac-out" / "ffmpeg.exe").exists()
      and not (TMP / "b-mac-out" / "COPYING.MinGW-w64-runtime.txt").exists()
      and "compiler-rt" in (TMP / "b-mac-out" / "THIRD_PARTY.txt").read_text(encoding="utf-8"))
lic_dir = TMP / "lic"
shutil.copytree(fb.LICENSE_DIR, lic_dir)
(lic_dir / "COPYING.GPLv3.txt").write_bytes(b"changed")
real_dir, fb.LICENSE_DIR = fb.LICENSE_DIR, lic_dir
try:
    fb.bundle(win, TMP / "b3", None)
    check("bundle: a changed licence text refused", False)
except SystemExit as exc:
    check("bundle: a changed licence text refused", "unexpected SHA-256" in str(exc))
fb.LICENSE_DIR = real_dir

bf.fetch, bf.check_build = real_fetch, real_check
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
