"""packaging/desktop/ffmpeg_sources.py: the source archive of the GPL ffmpeg in the macOS builds.
Offline: the pins are checked against the build server's version lists, downloads and cargo are
faked. No Qt, no audio: safe to run while PoundSad is open."""
import dataclasses
import hashlib
import io
import os
import re
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

from _util import PROJECT, check, summary

sys.path.insert(0, os.path.join(PROJECT, "packaging", "desktop"))
import fetch_ffmpeg  # noqa: E402
import ffmpeg_sources as fs  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="sb_ffsrc_"))
ALL = fs.SOURCES + (fs.BUILD_SCRIPT,)
BY_NAME = {s.name: s for s in fs.SOURCES}


def parse_versions(path: Path) -> tuple[dict, str]:
    libs, configure = {}, ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("configuration:"):
            configure = line.split(":", 1)[1].strip()
        m = re.match(r"^(\S+)\s{2,}(\S+)$", line)
        if m:
            libs[m.group(1).lower()] = m.group(2)
    return libs, configure


# ------------------------------------------------------------------ pins vs the build server
versions = {t: parse_versions(fs.VERSIONS_DIR / f"versions-{t}.txt") for t in fs.MACOS_TARGETS}
arm_libs, arm_conf = versions["macos-arm64"]
x64_libs, x64_conf = versions["macos-x64"]
check("versions files: 31 libraries each, the same for both architectures",
      len(arm_libs) == 31 and arm_libs == x64_libs, f"{len(arm_libs)} {len(x64_libs)}")
strip_prefix = lambda c: re.sub(r"--prefix=\S+ ", "", c)  # noqa: E731
check("versions files: same configure line apart from --prefix, with --enable-gpl",
      strip_prefix(arm_conf) == strip_prefix(x64_conf) and "--enable-gpl" in arm_conf)
check("versions files: they are FFmpeg " + fs.FFMPEG_VERSION,
      all(f"ffmpeg version {fs.FFMPEG_VERSION}-" in (fs.VERSIONS_DIR / f"versions-{t}.txt").read_text()
          for t in fs.MACOS_TARGETS))

missing, wrong = [], []
for lib, ver in arm_libs.items():
    src = BY_NAME.get(lib)
    if src is None:
        missing.append(lib)
    elif lib == "x264":
        # no x264 releases: pinned to a commit, the note says why
        if not (re.fullmatch(r"[0-9a-f]{40}", src.version) and ver.removesuffix(".x") in src.note):
            wrong.append(f"x264 {src.version} / {ver}")
    elif src.version != ver:
        wrong.append(f"{lib} {src.version} != {ver}")
check("every library of versions.txt has a source with its version", not missing and not wrong,
      f"missing {missing}, wrong {wrong}")

flag_names = {"mp3lame": "lame", "svtav1": "svt-av1"}
unmatched = []
for flag in re.findall(r"--enable-(\S+)", arm_conf):
    if flag in ("gray", "version3", "gpl"):
        continue
    name = flag_names.get(flag.removeprefix("lib"), flag.removeprefix("lib"))
    if name not in BY_NAME and flag not in BY_NAME:
        unmatched.append(flag)
check("every --enable-<library> of the configure line has a source", not unmatched, str(unmatched))
check("libogg is in too (libvorbis/libtheora link it), the build tools are not",
      "libogg" in BY_NAME and not {"nasm", "ninja", "cmake", "pkg-config"} & set(BY_NAME))
check("FFmpeg source = the bundled version",
      BY_NAME["ffmpeg"].version == fs.FFMPEG_VERSION
      == fetch_ffmpeg.TARGETS["macos-x64"]["version"])

bad = [s.name for s in ALL
       if not re.fullmatch(r"[0-9a-f]{64}", s.digest) or s.kind not in ("file", "tree")
       or not s.urls or not all(u.startswith("https://") for u in s.urls)]
check("every pin: a SHA-256 digest, a kind, https URLs", not bad, str(bad))
check("file names unique", len({s.file for s in ALL}) == len(ALL))
no_ver = [s.name for s in ALL if s.version not in s.urls[0] and s.version[:12] not in s.file]
check("every URL or file name carries its version or commit", not no_ver, str(no_ver))
forge = re.compile(r"github\.com/[^/]+/[^/]+/archive/|/-/archive/|bitbucket\.org/.*/get/|/archive/[0-9a-f]{40}")
mismatch = [s.name for s in ALL if bool(forge.search(s.urls[0])) != (s.kind == "tree")]
check("forge-generated archives are pinned by content, release files by SHA-256", not mismatch, str(mismatch))
check("the build script is pinned to a commit",
      re.fullmatch(r"[0-9a-f]{40}", fs.BUILD_SCRIPT.version) and fs.BUILD_SCRIPT.version in fs.BUILD_SCRIPT.urls[0])

# ------------------------------------------------------------------ fetch_ffmpeg: the pointer
check("both macOS targets name the same source archive, the Windows (LGPL) one none",
      fetch_ffmpeg.TARGETS["macos-arm64"]["source_archive"] == fetch_ffmpeg.TARGETS["macos-x64"]["source_archive"]
      == fs.ARCHIVE == f"ffmpeg-{fs.FFMPEG_VERSION}-macos-sources.tar"
      and "source_archive" not in fetch_ffmpeg.TARGETS["win-x64"])
mac = fetch_ffmpeg.third_party_text("macos-arm64", fetch_ffmpeg.TARGETS["macos-arm64"], "1.2.3")
check("THIRD_PARTY.txt (macOS, with a version) links the release's source archive",
      f"{fetch_ffmpeg.REPO_URL}/releases/download/v1.2.3/{fs.ARCHIVE}" in mac
      and "complete corresponding source" in mac)
mac = fetch_ffmpeg.third_party_text("macos-x64", fetch_ffmpeg.TARGETS["macos-x64"])
check("THIRD_PARTY.txt (macOS, no version) names the archive and the releases page",
      fs.ARCHIVE in mac and f"{fetch_ffmpeg.REPO_URL}/releases " in mac)
win = fetch_ffmpeg.third_party_text("win-x64", fetch_ffmpeg.TARGETS["win-x64"], "1.2.3")
check("THIRD_PARTY.txt (Windows) unchanged: the upstream pointer, no archive",
      fetch_ffmpeg.TARGETS["win-x64"]["source"] in win and ".tar" not in win)


# ------------------------------------------------------------------ tree_digest
def make_tar(path: Path, top: str, files: dict, mode: str) -> Path:
    with tarfile.open(path, mode) as tf:
        for name, (data, fmode) in sorted(files.items(), reverse=(mode == "w:xz")):
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size, ti.mode, ti.mtime = len(data), fmode, 12345 if mode == "w:gz" else 99
            tf.addfile(ti, io.BytesIO(data))
    return path


files = {"a.c": (b"int a;", 0o644), "sub/b.sh": (b"#!/bin/sh\n", 0o755)}
d1 = fs.tree_digest(make_tar(TMP / "t1.tar.gz", "proj-1.0", files, "w:gz"))
d2 = fs.tree_digest(make_tar(TMP / "t2.tar.xz", "owner-proj-abc123", files, "w:xz"))
check("tree_digest: same content -> same digest (other compression, order, times, top folder)", d1 == d2)
d3 = fs.tree_digest(make_tar(TMP / "t3.tar.gz", "proj-1.0", {**files, "a.c": (b"int b;", 0o644)}, "w:gz"))
d4 = fs.tree_digest(make_tar(TMP / "t4.tar.gz", "proj-1.0", {**files, "sub/b.sh": (b"#!/bin/sh\n", 0o644)}, "w:gz"))
d5 = fs.tree_digest(make_tar(TMP / "t5.tar.gz", "proj-1.0", {**files, "new.h": (b"", 0o644)}, "w:gz"))
check("tree_digest: changed content, executable bit or an extra file -> another digest",
      len({d1, d3, d4, d5}) == 4)
whole = (TMP / "t1.tar.gz").read_bytes()
for cut, what in ((8, "only the gzip trailer"), (len(whole) // 2, "half of it")):
    (TMP / "cut.tar.gz").write_bytes(whole[:-cut])
    try:
        fs.tree_digest(TMP / "cut.tar.gz")
        err = None
    except fs.BAD_DOWNLOAD as exc:
        err = type(exc).__name__
    check(f"tree_digest: an archive missing {what} raises (a retryable download error)", err, str(err))

# ------------------------------------------------------------------ fetch_source (downloads faked)
served = {}          # url -> bytes, or a list of bytes served one after the other
fetched = []


def fake_fetch_to(url, part):
    fetched.append(url)
    if url not in served:
        raise OSError("connection refused")
    data = served[url].pop(0) if isinstance(served[url], list) else served[url]
    Path(part).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


real_fetch_to, real_sleep = fetch_ffmpeg._fetch_to, fs.time.sleep
fetch_ffmpeg._fetch_to = fake_fetch_to
fs.time.sleep = lambda s: None
try:
    good = b"release tarball"
    src = fs.Source("demo", "1.0", "demo-1.0.tar.gz", hashlib.sha256(good).hexdigest(), "file",
                    ("https://a.example/demo-1.0.tar.gz", "https://b.example/demo-1.0.tar.gz",
                     "https://c.example/demo-1.0.tar.gz"))
    served = {src.urls[0]: b"an error page", src.urls[2]: good}   # b: down, c: right
    cache = TMP / "cache"
    got = fs.fetch_source(src, cache)
    check("fetch_source: a wrong file and a dead mirror are skipped, the right one is kept",
          got.read_bytes() == good and fetched.count(src.urls[0]) == 1
          and fetched.count(src.urls[1]) == fetch_ffmpeg.ATTEMPTS and fetched[-1] == src.urls[2])
    fetched.clear()
    fs.fetch_source(src, cache)
    check("fetch_source: a cached copy with the right digest is reused", fetched == [])
    served = {u: b"wrong" for u in src.urls}
    try:
        fs.fetch_source(dataclasses.replace(src, digest="0" * 64), TMP / "cache2")
        failed = False
    except SystemExit as exc:
        failed = "no download matched" in str(exc)
    check("fetch_source: no URL with the pinned digest -> stops with an error", failed)
    tgz = make_tar(TMP / "forge.tar.gz", "proj-abc", files, "w:gz").read_bytes()
    tree = fs.Source("forge", "1.0", "forge-1.0.tar.gz", d1, "tree", ("https://forge.example/x.tar.gz",))
    served = {tree.urls[0]: tgz}
    check("fetch_source: a forge archive is accepted by its content digest",
          fs.fetch_source(tree, cache).read_bytes() == tgz)
    fetched.clear()
    served = {tree.urls[0]: [tgz[:-8], tgz]}          # cut off once, then whole
    got = fs.fetch_source(tree, TMP / "cache3")
    check("fetch_source: a cut-off forge archive is downloaded again from the same URL",
          got.read_bytes() == tgz and fetched == [tree.urls[0]] * 2, str(fetched))
finally:
    fetch_ffmpeg._fetch_to, fs.time.sleep = real_fetch_to, real_sleep

# ------------------------------------------------------------------ _fetch_to: a short body
class FakeResponse(io.BytesIO):
    def __init__(self, body, length):
        super().__init__(body)
        self.headers = {"Content-Length": str(length)}


real_urlopen = fetch_ffmpeg.urllib.request.urlopen
try:
    fetch_ffmpeg.urllib.request.urlopen = lambda req, timeout=0: FakeResponse(b"x" * 50, 100)
    try:
        fetch_ffmpeg._fetch_to("https://a.example/f", TMP / "short.part")
        err = ""
    except OSError as exc:
        err = str(exc)
    check("_fetch_to: a body shorter than its Content-Length raises OSError (retried)",
          "incomplete download" in err, err)
    fetch_ffmpeg.urllib.request.urlopen = lambda req, timeout=0: FakeResponse(b"x" * 100, 100)
    check("_fetch_to: a complete body passes",
          fetch_ffmpeg._fetch_to("https://a.example/f", TMP / "full.part")
          == hashlib.sha256(b"x" * 100).hexdigest())
finally:
    fetch_ffmpeg.urllib.request.urlopen = real_urlopen

# ------------------------------------------------------------------ build (sources and cargo faked)
fake_dir = TMP / "fake"
fake_dir.mkdir()


def fake_fetch_source(src, cache):
    p = fake_dir / src.file
    p.write_bytes(f"source of {src.name} {src.version}\n".encode())
    return p


def fake_vendor(tarball, work):
    p = Path(work) / "rav1e-0.8.1-vendor.tar.xz"
    p.write_bytes(b"crates of " + Path(tarball).name.encode())
    return p


real_fetch_source, real_vendor = fs.fetch_source, fs.vendor_crates
fs.fetch_source, fs.vendor_crates = fake_fetch_source, fake_vendor
try:
    a1 = fs.build(TMP / "out1", TMP / "c")
    data1 = a1.read_bytes()
    a2 = fs.build(TMP / "out2", TMP / "c")
    check("build: the archive is byte-for-byte reproducible", data1 == a2.read_bytes())
    with tarfile.open(a1) as tf:
        names = tf.getnames()
        members = {m.name: m for m in tf.getmembers()}
        read = lambda n: tf.extractfile(f"{fs.ROOT_DIR}/{n}").read()  # noqa: E731
        readme_txt = read("README.txt").decode()
        sums = read("SHA256SUMS").decode()
        content = {n.split("/", 1)[1]: tf.extractfile(m).read()
                   for n, m in members.items() if m.isfile() and not n.endswith("/SHA256SUMS")}
    check("build: everything under one folder, fixed owner and time",
          all(n == fs.ROOT_DIR or n.startswith(fs.ROOT_DIR + "/") for n in names)
          and all(m.uid == 0 and m.gid == 0 and m.mtime == fs.MTIME and not m.uname for m in members.values()))
    expected = {"README.txt", "versions-macos-arm64.txt", "versions-macos-x64.txt",
                "rust/rav1e-0.8.1-vendor.tar.xz"} | {f"upstream/{s.file}" for s in ALL}
    check("build: README, versions files, every source and the rav1e crates",
          set(content) == expected, str(set(content) ^ expected))
    listed = dict(reversed(line.split("  ", 1)) for line in sums.splitlines())
    check("build: SHA256SUMS lists every other file with its hash",
          set(listed) == expected and all(hashlib.sha256(content[n]).hexdigest() == listed[n] for n in expected))
    check("build: versions files copied byte for byte",
          content["versions-macos-x64.txt"] == (fs.VERSIONS_DIR / "versions-macos-x64.txt").read_bytes())
    check("build: README names every source, the builds and the crates",
          all(f"upstream/{s.file}" in readme_txt for s in ALL)
          and fetch_ffmpeg.TARGETS["macos-x64"]["sha256"] in readme_txt
          and "rust/rav1e-0.8.1-vendor.tar.xz" in readme_txt and "NOT included" not in readme_txt)
    test_only = fs.build(TMP / "out3", TMP / "c", crates=False)
    with tarfile.open(test_only) as tf:
        names3 = tf.getnames()
        readme3 = tf.extractfile(f"{fs.ROOT_DIR}/README.txt").read().decode()
    check("build --no-crates: no rust/ folder, and the README says the crates are missing",
          not any("/rust" in n for n in names3) and "NOT included" in readme3)
finally:
    fs.fetch_source, fs.vendor_crates = real_fetch_source, real_vendor

path_before = os.environ.get("PATH", "")
os.environ["PATH"] = str(TMP / "empty")
try:
    fs.vendor_crates(TMP / "none.tar.gz", TMP)
    msg = ""
except SystemExit as exc:
    msg = str(exc)
finally:
    os.environ["PATH"] = path_before
check("vendor_crates without cargo: a clear error, before reading anything", "cargo not found" in msg, msg)

# vendor_crates with a fake cargo (POSIX shell script) on PATH: the real tar code runs
if os.name == "posix":
    bindir = TMP / "bin"
    bindir.mkdir()
    (bindir / "cargo").write_text(
        "#!/bin/sh\n"
        "[ \"$*\" = \"vendor --locked --versioned-dirs vendor\" ] || exit 3\n"
        "mkdir -p vendor/crate-a-1.0/src vendor/crate-b-2.0\n"
        "printf 'pub fn a() {}' > vendor/crate-a-1.0/src/lib.rs\n"
        "printf '#!/bin/sh' > vendor/crate-b-2.0/build.sh && chmod 755 vendor/crate-b-2.0/build.sh\n"
        "printf '[source.vendored-sources]\\ndirectory = \"vendor\"\\n'\n")
    (bindir / "cargo").chmod(0o755)
    rav1e = make_tar(TMP / "rav1e.tar.gz", "rav1e-0.8.1", {"Cargo.lock": (b"# lock", 0o644)}, "w:gz")
    os.environ["PATH"] = f"{bindir}{os.pathsep}{path_before}"
    try:
        outs = []
        for i in (1, 2):
            work = TMP / f"vendor{i}"
            work.mkdir()
            outs.append(fs.vendor_crates(rav1e, work))
    finally:
        os.environ["PATH"] = path_before
    check("vendor_crates: the crates archive is byte-for-byte reproducible",
          outs[0].read_bytes() == outs[1].read_bytes())
    with tarfile.open(outs[0]) as tf:
        vm = {m.name: m for m in tf.getmembers()}
        cfg = tf.extractfile("rav1e-0.8.1-vendor/CARGO-CONFIG.toml").read().decode()
    check("vendor_crates: <rav1e>-vendor/ with the crates, modes 0755/0644, fixed owner and time",
          outs[0].name == "rav1e-0.8.1-vendor.tar.xz"
          and vm["rav1e-0.8.1-vendor/crate-a-1.0/src/lib.rs"].mode == 0o644
          and vm["rav1e-0.8.1-vendor/crate-b-2.0/build.sh"].mode == 0o755
          and all(m.mtime == fs.MTIME and m.uid == 0 for m in vm.values()), str(sorted(vm)))
    check("vendor_crates: cargo's config snippet is kept", 'directory = "vendor"' in cfg, cfg)

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(summary())
