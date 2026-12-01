#!/usr/bin/env python3
"""Build the source archive of the GPL ffmpeg bundled with the macOS builds.

    python packaging/desktop/ffmpeg_sources.py --dest dist
    python packaging/desktop/ffmpeg_sources.py --list

The macOS builds ship a static GPL-3.0 ffmpeg (Martin Riedl's build server, see
fetch_ffmpeg.py). Whoever distributes GPL object code must also make its complete
corresponding source available, so every release that ships it carries
``ffmpeg-<version>-macos-sources.tar`` (desktop.yml attaches it), and THIRD_PARTY.txt in the
app points there. The archive holds:

    README.txt                  what this is and how the pieces fit together
    SHA256SUMS                  of every other file in the archive
    versions-macos-*.txt        the build server's version list and configure line per build
    upstream/                   the source of FFmpeg and of every library linked into it, as
                                downloaded from upstream (the URLs the build script uses)
    upstream/<build script>     Martin Riedl's build scripts, at the commit that made the builds
    rust/rav1e-*-vendor.tar.xz  the Rust crates rav1e is built from (cargo vendor --locked)

Both macOS builds (arm64, x86_64) come from the same sources and build scripts: one archive
covers them. The Windows build is LGPL-3.0, which builds on the GPLv3 and asks the same for its
source; it is not covered here yet (THIRD_PARTY.txt points to BtbN's build scripts).

Every download is pinned. Release tarballs by their SHA-256. Archives that a forge generates
from a git tag or commit (GitHub, GitLab, Bitbucket, Gitea) by a digest of their content
(``tree_digest``), because forges may recompress them and change the bytes. The output is
byte-for-byte reproducible from the same inputs.

To update after a new macOS pin in fetch_ffmpeg.py:
  1. download the new builds' versions.txt (build server, "Versions" link) into ffmpeg-macos/;
  2. find the build-script commit that made them (git.martin-riedl.de/ffmpeg/build-script,
     the commit before the builds' date) and its version/ files;
  3. update SOURCES (versions, URLs from script/build-*.sh, hashes) and BUILD_SCRIPT;
     ``--list`` prints the pins; tests/test_ffmpeg_sources.py checks they match versions.txt.
x264 has no releases: the build script downloads x264's master branch, and the binary does not
record the commit. Pin the master commit at the build date (x264 changes rarely; say so in
``note``).

Needs network access, and cargo for the rav1e crates. Downloads are cached (``--cache``).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fetch_ffmpeg  # noqa: E402

MACOS_TARGETS = ("macos-arm64", "macos-x64")
VERSIONS_DIR = HERE / "ffmpeg-macos"
FFMPEG_VERSION = fetch_ffmpeg.TARGETS["macos-arm64"]["version"]
ARCHIVE = fetch_ffmpeg.TARGETS["macos-arm64"]["source_archive"]       # "<name>.tar"
ROOT_DIR = ARCHIVE.removesuffix(".tar")                                # folder inside it
# Every file in the archive gets this time (the build-script commit, 2026-11-20 19:15 CET)
MTIME = 1795198507


@dataclass(frozen=True)
class Source:
    name: str            # as in versions.txt (lowercase); "ffmpeg" and "build-script" too
    version: str         # as in versions.txt, or a git commit
    file: str            # name in upstream/
    digest: str          # SHA-256 of the file ("file") or tree_digest() of it ("tree")
    kind: str            # "file" or "tree"
    urls: tuple[str, ...]
    note: str = ""


def _gh(repo: str, ref: str) -> str:
    return f"https://github.com/{repo}/archive/{ref}.tar.gz"


# Build-script commit 78d7b7d ("ffmpeg update (version 9.1)", 2026-11-20 19:15 CET); both macOS
# builds are from that evening (arm64 1795207104_9.1 at 21:38). Its version/ files match the
# builds' versions.txt for every library.
BUILD_SCRIPT_COMMIT = "78d7b7d9ff77fe8442c727636c0386a8a23b6adf"
BUILD_SCRIPT = Source(
    "build-script", BUILD_SCRIPT_COMMIT, f"martin-riedl-build-script-{BUILD_SCRIPT_COMMIT[:12]}.tar.gz",
    "f7a7f3b038d722be9899df49f85d64ce2e0ec2409ff62cc45a9b9e8e9bb93687", "tree",
    (f"https://git.martin-riedl.de/ffmpeg/build-script/archive/{BUILD_SCRIPT_COMMIT}.tar.gz",),
    "Martin Riedl's build scripts (Apache-2.0): build.sh, script/build-*.sh, version/*",
)

X264_COMMIT = "0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee"

SOURCES: tuple[Source, ...] = (
    Source("ffmpeg", "9.1", "ffmpeg-9.1.tar.bz2",
           "1ba978f21a9cdf3506a98afb6b410f62c42a7225b08952ff437204156dfe7bef", "file",
           ("https://ffmpeg.org/releases/ffmpeg-9.1.tar.bz2",)),
    Source("aom", "3.15.3", "libaom-3.15.3.tar.gz",
           "12c01dc731ed7b5a999e28120b45bf58a002ba3435a4ba2cfbc1e084a27c9c04", "file",
           ("https://storage.googleapis.com/aom-releases/libaom-3.15.3.tar.gz",)),
    Source("dav1d", "1.5.4", "dav1d-1.5.4.tar.gz",
           "1f733079b945d41d2d77288546849f9b8c95392e0548c761311fa65a446b9cde", "tree",
           ("https://code.videolan.org/videolan/dav1d/-/archive/1.5.4/dav1d-1.5.4.tar.gz",)),
    Source("fontconfig", "2.17.1", "fontconfig-2.17.1.tar.xz",
           "9f5cae93f4fffc1fbc05ae99cdfc708cd60dfd6612ffc0512827025c026fa541", "file",
           ("https://gitlab.freedesktop.org/api/v4/projects/890/packages/generic/fontconfig/"
            "2.17.1/fontconfig-2.17.1.tar.xz",)),
    Source("freetype", "2.13.0", "freetype-2.13.0.tar.gz",
           "a7aca0e532a276ea8d85bd31149f0a74c33d19c8d287116ef8f5f8357b4f1f80", "file",
           # (the build script's download.savannah.gnu.org often answers 504: mirrors first)
           ("https://download-mirror.savannah.gnu.org/releases/freetype/freetype-2.13.0.tar.gz",
            "https://download.savannah.gnu.org/releases/freetype/freetype-2.13.0.tar.gz",
            "https://downloads.sourceforge.net/project/freetype/freetype2/2.13.0/freetype-2.13.0.tar.gz")),
    Source("fribidi", "1.0.18", "fribidi-1.0.18.tar.xz",
           "1de5e8073d035388b71d0b2d452b1da1f8caeea8a7702997b401fe1b6250727f", "file",
           ("https://github.com/fribidi/fribidi/releases/download/v1.0.18/fribidi-1.0.18.tar.xz",)),
    Source("harfbuzz", "14.4.0", "harfbuzz-14.4.0.tar.xz",
           "2357ed966c6ced7bfa720b0640c0231065af01158fbea215093ffa15aed44371", "file",
           ("https://github.com/harfbuzz/harfbuzz/releases/download/14.4.0/harfbuzz-14.4.0.tar.xz",)),
    Source("lame", "4.0", "lame-4.0.tar.gz",
           "3df5124d5ad3a98312ffd7ba6a9b36230e4f8a3e66d3ce0f425e336c32d216eb", "file",
           ("https://unlimited.dl.sourceforge.net/project/lame/lame/4.0/lame-4.0.tar.gz",
            "https://downloads.sourceforge.net/project/lame/lame/4.0/lame-4.0.tar.gz")),
    Source("libass", "0.17.5", "libass-0.17.5.tar.gz",
           "caab4b993dd7be6187c55623b789ed75dddefea6e65938af134637c732fe094a", "file",
           ("https://github.com/libass/libass/releases/download/0.17.5/libass-0.17.5.tar.gz",)),
    Source("libbluray", "1.5.0", "libbluray-1.5.0.tar.xz",
           "f676408e91a5d321abf8b8d4dfdae36205c297dab5c54c3ec519639025f474a2", "file",
           ("https://download.videolan.org/pub/videolan/libbluray/1.5.0/libbluray-1.5.0.tar.xz",)),
    Source("libklvanc", "1.7.0", "libklvanc-vid.obe.1.7.0.tar.gz",
           "4ec34d0bad65e6d0fe1efd49f60e9cb30f91976fac0bb81e7115016865fac291", "tree",
           (_gh("stoth68000/libklvanc", "refs/tags/vid.obe.1.7.0"),)),
    # not in versions.txt, but linked in: libvorbis and libtheora need it
    Source("libogg", "1.3.6", "libogg-1.3.6.tar.gz",
           "83e6704730683d004d20e21b8f7f55dcb3383cdf84c0daedf30bde175f774638", "file",
           ("https://ftp.osuosl.org/pub/xiph/releases/ogg/libogg-1.3.6.tar.gz",
            "https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.gz"),
           "a dependency of libvorbis and libtheora (version from the build script)"),
    Source("libtheora", "1.2.0", "libtheora-1.2.0.tar.gz",
           "279327339903b544c28a92aeada7d0dcfd0397b59c2f368cc698ac56f515906e", "file",
           ("https://downloads.xiph.org/releases/theora/libtheora-1.2.0.tar.gz",
            "https://ftp.osuosl.org/pub/xiph/releases/theora/libtheora-1.2.0.tar.gz")),
    Source("libvmaf", "3.2.1", "vmaf-3.2.1.tar.gz",
           "d330b9511b072e18a4ebfab3c7198810f9fea6862de910a845969b0e963d9792", "tree",
           (_gh("Netflix/vmaf", "refs/tags/v3.2.1"),)),
    Source("libvorbis", "1.3.7", "libvorbis-1.3.7.tar.gz",
           "0e982409a9c3fc82ee06e08205b1355e5c6aa4c36bca58146ef399621b0ce5ab", "file",
           ("https://ftp.osuosl.org/pub/xiph/releases/vorbis/libvorbis-1.3.7.tar.gz",
            "https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.gz")),
    Source("libwebp", "1.6.0", "libwebp-1.6.0.tar.gz",
           "657414e5679f0e4ff670a49783d28ca62b8f0a07eefd284e39c620f1c1bfbb0a", "tree",
           (_gh("webmproject/libwebp", "refs/tags/v1.6.0"),)),
    Source("libxml2", "2.15.4", "libxml2-2.15.4.tar.xz",
           "98087fd181d9070724f3fbc65c7377db03038eb92bd882374daff44940138821", "file",
           ("https://download.gnome.org/sources/libxml2/2.15/libxml2-2.15.4.tar.xz",)),
    Source("openh264", "2.6.0", "openh264-2.6.0.tar.gz",
           "78c88b5cab11b84fc45962ae62d7a0b639f2cad1a5c1c5f7fc1e7893795aae3b", "tree",
           (_gh("cisco/openh264", "v2.6.0"),)),
    Source("openjpeg", "2.5.4", "openjpeg-2.5.4.tar.gz",
           "6c4b166cd17e71e927a21a357f9677122e2a623afd2c74e593a487e8d4cca96a", "tree",
           (_gh("uclouvain/openjpeg", "refs/tags/v2.5.4"),)),
    Source("openssl", "3.6.5", "openssl-3.6.5.tar.gz",
           "a2157c2830efdec3788939b00c9b0638306d3f0bbb76dc4832ee503bb397df98", "file",
           ("https://github.com/openssl/openssl/releases/download/openssl-3.6.5/openssl-3.6.5.tar.gz",)),
    Source("opus", "1.6.1", "opus-1.6.1.tar.gz",
           "6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1", "file",
           ("https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz",
            "https://ftp.osuosl.org/pub/xiph/releases/opus/opus-1.6.1.tar.gz")),
    Source("rav1e", "0.8.1", "rav1e-0.8.1.tar.gz",
           "69af1df34ed3715aea28ebec50d322db59d98c6294e9b316f17cefea4130673f", "tree",
           (_gh("xiph/rav1e", "refs/tags/v0.8.1"),),
           "Rust: its crates are in rust/ (cargo vendor --locked, from its Cargo.lock)"),
    Source("sdl", "2.32.10", "SDL2-2.32.10.tar.gz",
           "5f5993c530f084535c65a6879e9b26ad441169b3e25d789d83287040a9ca5165", "file",
           ("https://www.libsdl.org/release/SDL2-2.32.10.tar.gz",
            "https://github.com/libsdl-org/SDL/releases/download/release-2.32.10/SDL2-2.32.10.tar.gz")),
    Source("snappy", "1.2.2", "snappy-1.2.2.tar.gz",
           "67f38a165c8648c5341a543aa825006d7b188062413bb0c48924a647a4f48706", "tree",
           (_gh("google/snappy", "refs/tags/1.2.2"),)),
    Source("srt", "1.5.7", "srt-1.5.7.tar.gz",
           "3cfd280104cd3943e28397ce563b4cf9edac4613832c944ac43eac24f3017062", "tree",
           (_gh("Haivision/srt", "refs/tags/v1.5.7"),)),
    Source("svt-av1", "4.2.0", "SVT-AV1-v4.2.0.tar.gz",
           "8e719177fb17807017c1e0a935464961e25b1194514d4e1b8faf425ad29d7a60", "tree",
           ("https://gitlab.com/AOMediaCodec/SVT-AV1/-/archive/v4.2.0/SVT-AV1-v4.2.0.tar.gz",)),
    Source("vpx", "1.17.0", "libvpx-1.17.0.tar.gz",
           "1454c19d46870e994526228ff184d9c059bcc95927cf7db1df272eb3700ffe4a", "tree",
           (_gh("webmproject/libvpx", "v1.17.0"),)),
    Source("vvenc", "1.14.0", "vvenc-1.14.0.tar.gz",
           "25c960839b0749ba5c5bf4939cbe8b8dccbf26839aa73b057d815b982b2d248a", "tree",
           (_gh("fraunhoferhhi/vvenc", "refs/tags/v1.14.0"),)),
    Source("x264", X264_COMMIT, f"x264-{X264_COMMIT[:12]}.tar.gz",
           "d4c0c26bccfb2d803e1c195d839445b318c81215c2dfd3ccc9ab283cc5118fe2", "tree",
           (f"https://code.videolan.org/videolan/x264/-/archive/{X264_COMMIT}/x264-{X264_COMMIT}.tar.gz",),
           "versions.txt says 0.165.x: the build script downloads x264's master branch, whose head "
           "was this commit (2025-09-10, 'riscv64: add compile support') from then until after "
           "the builds"),
    Source("x265", "4.2", "x265-4.2.tar.gz",
           "0c22567a9683e92c067869a13efebc2cc3ce089de488e6056773691cc078f27b", "tree",
           ("https://bitbucket.org/multicoreware/x265_git/get/4.2.tar.gz",)),
    Source("zimg", "3.0.6", "zimg-release-3.0.6.tar.gz",
           "c1a6fa4f4797f96bbc4fa8d557973c2c9eaf309485e9b44ef3bbd260f2617e0d", "tree",
           (_gh("sekrit-twc/zimg", "refs/tags/release-3.0.6"),)),
    Source("zlib", "1.3.2", "zlib-1.3.2.tar.gz",
           "bb329a0a2cd0274d05519d61c667c062e06990d72e125ee2dfa8de64f0119d16", "file",
           ("https://www.zlib.net/fossils/zlib-1.3.2.tar.gz",)),
    Source("zvbi", "0.2.35", "zvbi-0.2.35.tar.bz2",
           "fc883c34111a487c4a783f91b1b2bb5610d8d8e58dcba80c7ab31e67e4765318", "file",
           ("https://sourceforge.net/projects/zapping/files/zvbi/0.2.35/zvbi-0.2.35.tar.bz2/download",
            "https://downloads.sourceforge.net/project/zapping/zvbi/0.2.35/zvbi-0.2.35.tar.bz2")),
)

# Not here, on purpose: the build tools (nasm, ninja, cmake, pkg-config: not part of the
# program), libiconv (the program uses macOS's own /usr/lib/libiconv.2.dylib) and decklink
# (not enabled). SDL is only used by ffplay, but the build server lists it, so it is included.
CRATES_OF = "rav1e"


# ------------------------------------------------------------------ digests and downloads
def tree_digest(archive: Path) -> str:
    """SHA-256 over the files inside a tar archive, independent of its compression and of the
    name of its top folder: one line per regular file or link, sorted by path,
    ``<path below the top folder>\\0<f|x|l>\\0<sha256 of the content, or the link target>``
    (x: executable). Directories and pax headers (the commit id GitHub adds) don't count.
    The compressed stream is read to its end, so a cut-off archive raises (EOFError...)."""
    entries = []
    with tarfile.open(archive) as tf:
        for m in tf:
            if not (m.isfile() or m.issym() or m.islnk()):
                continue
            path = m.name.split("/", 1)[1] if "/" in m.name else m.name
            if m.isfile():
                h = hashlib.sha256()
                fh = tf.extractfile(m)
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
                entries.append((path, "x" if m.mode & 0o111 else "f", h.hexdigest()))
            else:
                entries.append((path, "l", m.linkname))
        # past the tar end marker: the rest of the stream, so its trailer (gzip CRC and size,
        # xz/bz2 end of stream) is checked too
        while tf.fileobj.read(1 << 20):
            pass
    total = hashlib.sha256()
    for path, kind, value in sorted(entries):
        total.update(f"{path}\0{kind}\0{value}\n".encode("utf-8", "surrogateescape"))
    return total.hexdigest()


# A cut-off or damaged download: retry it (truncated archives raise EOFError or a codec error)
BAD_DOWNLOAD = fetch_ffmpeg.NETWORK_ERRORS + (tarfile.TarError, EOFError, lzma.LZMAError, zlib.error)


def digest_of(path: Path, kind: str) -> str:
    return fetch_ffmpeg.sha256_of(path) if kind == "file" else tree_digest(path)


def fetch_source(src: Source, cache: Path) -> Path:
    """Download ``src`` into ``cache`` (or reuse it), trying its URLs in order; the result must
    match its pinned digest."""
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / f"{src.digest[:16]}-{src.file}"
    if dest.is_file():
        try:
            if digest_of(dest, src.kind) == src.digest:
                print(f"cached: {src.file}", flush=True)
                return dest
        except BAD_DOWNLOAD:
            pass
    part = dest.with_name(dest.name + ".part")
    problems = []
    for url in src.urls:
        for attempt in range(1, fetch_ffmpeg.ATTEMPTS + 1):
            print(f"downloading {url}" + (f" (attempt {attempt})" if attempt > 1 else ""), flush=True)
            try:
                fetch_ffmpeg._fetch_to(url, part)
                got = digest_of(part, src.kind)
            except BAD_DOWNLOAD as exc:
                part.unlink(missing_ok=True)
                problems.append(f"{url}: {exc}")
                if attempt < fetch_ffmpeg.ATTEMPTS:
                    time.sleep(attempt * 5)
                continue
            if got == src.digest:
                os.replace(part, dest)
                return dest
            part.unlink(missing_ok=True)
            problems.append(f"{url}: {src.kind} digest {got}, expected {src.digest}")
            break   # complete (Content-Length checked) but other bytes: the next mirror
    raise SystemExit(f"{src.name} {src.version}: no download matched\n  " + "\n  ".join(problems))


# ------------------------------------------------------------------ deterministic tar
def _info(name: str, size: int = 0, mode: int = 0o644, kind: bytes = tarfile.REGTYPE) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.size, ti.mode, ti.type, ti.mtime = size, mode, kind, MTIME
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def _add_bytes(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    tf.addfile(_info(name, len(data)), io.BytesIO(data))


def _add_file(tf: tarfile.TarFile, name: str, path: Path) -> None:
    with open(path, "rb") as fh:
        tf.addfile(_info(name, path.stat().st_size), fh)


def _add_tree(tf: tarfile.TarFile, top: str, root: Path) -> None:
    """``root`` as ``top/...``: sorted, fixed times and owners, modes 0755/0644."""
    tf.addfile(_info(top + "/", mode=0o755, kind=tarfile.DIRTYPE))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = Path(dirpath).relative_to(root)
        for d in dirnames:
            p = Path(dirpath) / d
            if p.is_symlink():
                raise SystemExit(f"unexpected symlink: {p}")
            tf.addfile(_info(f"{top}/{(rel / d).as_posix()}/", mode=0o755, kind=tarfile.DIRTYPE))
        for f in sorted(filenames):
            p = Path(dirpath) / f
            name = f"{top}/{(rel / f).as_posix()}"
            if p.is_symlink():
                link = _info(name, kind=tarfile.SYMTYPE)
                link.linkname = os.readlink(p)
                tf.addfile(link)
                continue
            mode = 0o755 if os.access(p, os.X_OK) and os.name != "nt" else 0o644
            with open(p, "rb") as fh:
                tf.addfile(_info(name, p.stat().st_size, mode), fh)


# ------------------------------------------------------------------ rav1e crates
def vendor_crates(rav1e_tarball: Path, work: Path) -> Path:
    """``cargo vendor --locked`` in rav1e's source -> rust/<rav1e>-vendor.tar.xz (the crates its
    Cargo.lock names, checked against their crates.io checksums by cargo)."""
    cargo = shutil.which("cargo")
    if cargo is None:
        raise SystemExit("cargo not found: it is needed to collect rav1e's Rust crates "
                         "(or pass --no-crates for a test archive)")
    with tarfile.open(rav1e_tarball) as tf:
        top = tf.getmembers()[0].name.split("/", 1)[0]
        if sys.version_info >= (3, 12):
            tf.extractall(work, filter="data")
        else:
            tf.extractall(work)
    src = work / top
    print(f"+ cargo vendor --locked --versioned-dirs (in {top})", flush=True)
    res = subprocess.run([cargo, "vendor", "--locked", "--versioned-dirs", "vendor"], cwd=src,
                         stdout=subprocess.PIPE, text=True, check=True)
    (src / "vendor" / "CARGO-CONFIG.toml").write_text(
        "# Add this to rav1e's .cargo/config.toml to build from these crates, offline:\n"
        + res.stdout, encoding="utf-8")
    out = work / f"{top}-vendor.tar.xz"
    with tarfile.open(out, "w:xz", format=tarfile.PAX_FORMAT) as tf:
        _add_tree(tf, f"{top}-vendor", src / "vendor")
    crates = sum(1 for p in (src / "vendor").iterdir() if p.is_dir())
    print(f"{crates} crates -> {out.name} ({out.stat().st_size / 1e6:.0f} MB)", flush=True)
    return out


# ------------------------------------------------------------------ the archive
def readme(crates: str | None) -> str:
    builds = "\n".join(
        f"  {t:12} {fetch_ffmpeg.TARGETS[t]['url']}\n"
        f"  {'':12} SHA-256 {fetch_ffmpeg.TARGETS[t]['sha256']}" for t in MACOS_TARGETS)
    rows = []
    for s in SOURCES + (BUILD_SCRIPT,):
        rows.append(f"  {s.name:13} {s.version:12} upstream/{s.file}\n  {'':13} from {s.urls[0]}")
        if s.note:
            rows.append(f"  {'':13} ({s.note})")
    rust = (f"  rust/{crates}\n      the Rust crates of rav1e, from its Cargo.lock (cargo vendor --locked).\n"
            "      Unpack it in rav1e's folder as vendor/ and add vendor/CARGO-CONFIG.toml to\n"
            "      .cargo/config.toml to build rav1e offline."
            if crates else "  (test archive: the Rust crates of rav1e are NOT included)")
    return f"""Source code of the ffmpeg bundled with PoundSad for macOS
=========================================================

The macOS builds of PoundSad (https://github.com/LeoOme/PoundSad) include an unmodified static
ffmpeg {FFMPEG_VERSION} program, made by Martin Riedl's FFmpeg build server
(https://ffmpeg.martin-riedl.de). It is licensed under the GNU GPL version 3 or later
(configure --enable-gpl --enable-version3). This archive is its complete corresponding source:
FFmpeg, every library linked into it, and the scripts that built it. The GPLv3 text is in the
app, next to the ffmpeg program (ffmpeg/COPYING.GPLv3.txt), and at
https://www.gnu.org/licenses/gpl-3.0.txt. Every library keeps its own license, inside its source.

The builds (one per Mac architecture, same sources and scripts):
{builds}

Their version lists and configure lines, as published by the build server:
  versions-macos-arm64.txt, versions-macos-x64.txt

Contents (name, version, file, where it was downloaded from):
{chr(10).join(rows)}
{rust}

How it was built: build.sh in the build scripts runs script/build-<library>.sh for each
library (each downloads the version in version/<library> from the URL above), then
script/build-ffmpeg.sh, with the configure line in versions-macos-*.txt. To build without
network access, put the files from upstream/ where those scripts download them.

Not included: build tools that are not part of the program (nasm, ninja, cmake, pkg-config,
the compiler), and the macOS system libraries it uses (libSystem, libiconv, libbz2, libc++,
system frameworks).

SHA256SUMS lists the SHA-256 of every file in this archive. Files fetched from a forge's
generated archive (GitHub, GitLab, Bitbucket, Gitea) may have different bytes than a fresh
download of the same URL; their content is the same.
"""


def build(dest: Path, cache: Path, crates: bool = True) -> Path:
    """Download every source (cached) and write ``dest/<ARCHIVE>``; -> its path."""
    paths = {s.name: fetch_source(s, cache) for s in SOURCES + (BUILD_SCRIPT,)}
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / ARCHIVE
    with tempfile.TemporaryDirectory(prefix="ffsrc-") as tmp:
        work = Path(tmp)
        crates_file = vendor_crates(paths[CRATES_OF], work) if crates else None
        members: list[tuple[str, Path | bytes]] = [
            ("README.txt", readme(crates_file.name if crates_file else None).encode("utf-8"))]
        for t in MACOS_TARGETS:
            members.append((f"versions-{t}.txt", (VERSIONS_DIR / f"versions-{t}.txt").read_bytes()))
        for s in SOURCES + (BUILD_SCRIPT,):
            members.append((f"upstream/{s.file}", paths[s.name]))
        if crates_file:
            members.append((f"rust/{crates_file.name}", crates_file))
        sums = []
        for name, data in members:
            sha = hashlib.sha256(data).hexdigest() if isinstance(data, bytes) else fetch_ffmpeg.sha256_of(data)
            sums.append(f"{sha}  {name}\n")
        members.insert(1, ("SHA256SUMS", "".join(sums).encode("ascii")))
        part = out.with_name(out.name + ".part")
        with tarfile.open(part, "w", format=tarfile.PAX_FORMAT) as tf:
            tf.addfile(_info(ROOT_DIR + "/", mode=0o755, kind=tarfile.DIRTYPE))
            for d in ("rust", "upstream"):
                if any(n.startswith(d + "/") for n, _ in members):
                    tf.addfile(_info(f"{ROOT_DIR}/{d}/", mode=0o755, kind=tarfile.DIRTYPE))
            for name, data in members:
                if isinstance(data, bytes):
                    _add_bytes(tf, f"{ROOT_DIR}/{name}", data)
                else:
                    _add_file(tf, f"{ROOT_DIR}/{name}", data)
        os.replace(part, out)
    print(f"{out} ({out.stat().st_size / 1e6:.0f} MB)", flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--dest", type=Path, help="output folder")
    ap.add_argument("--cache", type=Path, default=fetch_ffmpeg.DEFAULT_CACHE / "sources",
                    help="download cache folder")
    ap.add_argument("--no-crates", action="store_true",
                    help="leave out rav1e's Rust crates (no cargo needed; for tests, not releases)")
    ap.add_argument("--list", action="store_true", help="print the pinned sources and exit")
    args = ap.parse_args(argv)
    if args.list:
        for s in SOURCES + (BUILD_SCRIPT,):
            print(f"{s.name:13} {s.version:12} {s.kind:4} {s.digest}\n{'':13} {s.urls[0]}")
        return 0
    if args.dest is None:
        ap.error("--dest is required")
    build(args.dest.resolve(), args.cache.resolve(), crates=not args.no_crates)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
