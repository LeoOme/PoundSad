#!/usr/bin/env python3
"""Build the minimal LGPL ffmpeg bundled with the Windows and macOS installers.

FFmpeg and the libraries it links (LAME, libogg, libvorbis, Opus, zlib) come from release
tarballs pinned by SHA-256 (``SOURCES``) and are linked statically: the program depends only on
the operating system's own libraries, and its complete corresponding source is these tarballs
plus this script (``ffmpeg_sources.py`` packs them for every release). The licence texts of
the libraries are copied next to the program (the BSD licences ask for them in binary copies).

Only what PoundSad uses is built (``configure_args``): every demuxer, parser and audio decoder
(the audio of any supported audio or video file; no video decoders, the app always passes
``-vn``), every audio filter except the external ones (``rubberband`` is GPL: the app falls back
to atempo/asetrate), the six export encoders and their muxers, the file and pipe protocols, and
only the ``ffmpeg`` program. ``--enable-version3`` and nothing GPL or non-free: the result is
LGPL-3.0-or-later, the licence of the bundled Qt too.

Targets (``TARGETS``):
    win-x64       cross-compiled on Linux: mingw-w64 (``x86_64-w64-mingw32-gcc``, win32 thread
                  model: Debian/Ubuntu's default; a posix one is refused), a native
                  C compiler (configure builds helper tools with it), nasm,
                  make, pkg-config. Win32 threads, static libgcc: no MinGW DLLs.
    macos-arm64   on an Apple Silicon Mac; macos-x64 on an Intel Mac. Xcode command line tools,
                  make, pkg-config (and nasm on Intel). Same minimum macOS as the app (14).
    linux         this machine, for the tests only (Linux installs use the distribution's ffmpeg).

Usage::

    python packaging/desktop/build_ffmpeg.py --target win-x64 --dest DIR [--cache DIR] [--jobs N]
    python packaging/desktop/build_ffmpeg.py --list      # the pinned sources

``DIR`` receives ``ffmpeg`` (``ffmpeg.exe``), ``BUILDINFO.txt`` (versions, configure line,
compiler, this script's SHA-256) and ``LICENSE-<library>.txt``. ``ffmpeg_bundle.py`` turns that
folder into the ``ffmpeg/`` folder of an installer. The build runs third-party configure scripts
and makefiles: run it in CI or a container. Downloads are cached in ``--cache`` (default
``build/desktop/cache/sources`` in the repository, else ``cache/`` next to this script; a
tarball already there under its own name is used too), the work tree is ``--work`` (default a
temporary directory, removed afterwards). Standard library only, and self-contained: the source
archive ships this file alone.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
# In the repository (packaging/desktop/) the cache is build/desktop/cache/sources, as for every
# other build download; in the source archive (this script alone) it is cache/ next to it.
IN_REPO = HERE.name == "desktop" and HERE.parent.name == "packaging"
DEFAULT_CACHE = (HERE.parents[1] / "build" / "desktop" / "cache" / "sources" if IN_REPO
                 else HERE / "cache")
MACOS_MIN = "14.0"          # = MAC_MIN_SYSTEM in poundsad.spec (test_ffmpeg_build checks it)
MINGW = "x86_64-w64-mingw32"


@dataclass(frozen=True)
class Tarball:
    name: str
    version: str
    sha256: str
    urls: tuple[str, ...]           # tried in order (mirrors; the same bytes, maybe another name)
    license: str
    license_file: str               # in the tarball: copied to the build as LICENSE-<name>.txt

    @property
    def file(self) -> str:
        return os.path.basename(self.urls[0])

    @property
    def top(self) -> str:
        """The folder the tarball extracts to."""
        return re.sub(r"\.tar\.(gz|xz|bz2)$", "", self.file)


SF = "https://downloads.sourceforge.net/project"
SOURCES = (
    Tarball("ffmpeg", "9.1", "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433",
            ("https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz",
             "https://deb.debian.org/debian/pool/main/f/ffmpeg/ffmpeg_9.1.orig.tar.xz"),  # same bytes
            "LGPL-2.1-or-later (built as LGPL-3.0-or-later)", "LICENSE.md"),
    Tarball("lame", "3.101", "7578af6eebd578b2bd64e468fac4ae1f03670a7e028166e67f855674b9b6aeac",
            (f"{SF}/lame/lame/3.101/lame-3.101.tar.gz",
             "https://master.dl.sourceforge.net/project/lame/lame/3.101/lame-3.101.tar.gz"),
            "LGPL-2.0-or-later", "COPYING"),
    Tarball("libogg", "1.3.6", "5c8253428e181840cd20d41f3ca16557a9cc04bad4a3d04cce84808677fa1061",
            ("https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.xz",
             "https://ftp.osuosl.org/pub/xiph/releases/ogg/libogg-1.3.6.tar.xz"),
            "BSD-3-Clause", "COPYING"),
    Tarball("libvorbis", "1.3.7", "b33cc4934322bcbf6efcbacf49e3ca01aadbea4114ec9589d1b1e9d20f72954b",
            ("https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.xz",
             "https://ftp.osuosl.org/pub/xiph/releases/vorbis/libvorbis-1.3.7.tar.xz"),
            "BSD-3-Clause", "COPYING"),
    Tarball("opus", "1.6.1", "6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1",
            ("https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz",
             "https://ftp.osuosl.org/pub/xiph/releases/opus/opus-1.6.1.tar.gz"),
            "BSD-3-Clause", "COPYING"),
    Tarball("zlib", "1.4", "4f11c512053d7bab8d9e9b89bde3575add3e4c50a383b42ef6cb837035fc5a7c",
            ("https://github.com/madler/zlib/releases/download/v1.4/zlib-1.4.tar.xz",
             "https://zlib.net/zlib-1.4.tar.xz",              # moves to fossils/ when superseded
             "https://zlib.net/fossils/zlib-1.4.tar.xz"),
            "Zlib", "LICENSE"),
)
BY_NAME = {s.name: s for s in SOURCES}
FFMPEG = BY_NAME["ffmpeg"]
# The release asset with SOURCES and this script (ffmpeg_sources.py), linked by THIRD_PARTY.txt.
SOURCE_ARCHIVE = f"ffmpeg-{FFMPEG.version}-sources.tar"

TARGETS = {
    "win-x64": {"exe": "ffmpeg.exe", "os": "windows"},
    "macos-arm64": {"exe": "ffmpeg", "os": "macos", "arch": "arm64"},
    "macos-x64": {"exe": "ffmpeg", "os": "macos", "arch": "x86_64"},
    "linux": {"exe": "ffmpeg", "os": "linux"},
}

# What the app encodes to (audio_engine.EXPORT_FORMATS) and writes on pipes (s16le), by their
# configure names (the s16le muxer is pcm_s16le there).
ENCODERS = ("libmp3lame", "libvorbis", "libopus", "flac", "aac", "pcm_s16le")
MUXERS = ("mp3", "ogg", "opus", "wav", "flac", "ipod", "pcm_s16le")
PROTOCOLS = ("file", "pipe")
# allcodecs.c groups its codecs under comments; these groups are the audio ones.
AUDIO_CODEC_GROUPS = ("audio codecs", "PCM codecs", "DPCM codecs", "ADPCM codecs")


# ------------------------------------------------------------------ component lists
def audio_decoders(allcodecs_c: str) -> list[str]:
    """The native audio decoders listed in libavcodec/allcodecs.c."""
    out, group = [], None
    for line in allcodecs_c.splitlines():
        m = re.match(r"\s*/\*\s*(.*?)\s*\*/\s*$", line)
        if m:
            group = m.group(1)
            continue
        m = re.match(r"\s*extern const FFCodec ff_(\w+)_decoder;", line)
        if m and group in AUDIO_CODEC_GROUPS:
            out.append(m.group(1))
    return out


def audio_filters(allfilters_c: str) -> list[str]:
    """Every audio-to-audio filter listed in libavfilter/allfilters.c (external ones included:
    configure drops those whose library is not enabled)."""
    return re.findall(r"^extern const FFFilter ff_af_(\w+);", allfilters_c, re.M)


def configure_args(target: str, prefix: Path, ffmpeg_src: Path) -> list[str]:
    """ffmpeg's configure arguments for ``target`` (libraries installed in ``prefix``)."""
    spec = TARGETS[target]
    codecs = (ffmpeg_src / "libavcodec" / "allcodecs.c").read_text(encoding="utf-8")
    filters = (ffmpeg_src / "libavfilter" / "allfilters.c").read_text(encoding="utf-8")
    decoders, afilters = audio_decoders(codecs), audio_filters(filters)
    if len(decoders) < 100 or len(afilters) < 100:      # allcodecs.c changed its layout
        raise SystemExit(f"suspicious component lists: {len(decoders)} audio decoders, "
                         f"{len(afilters)} audio filters")
    args = [
        "--disable-everything", "--disable-autodetect", "--disable-doc", "--disable-debug",
        "--disable-programs", "--enable-ffmpeg", "--disable-avdevice", "--disable-swscale",
        "--disable-network", "--enable-version3", "--enable-static", "--disable-shared",
        "--enable-zlib", "--enable-libmp3lame", "--enable-libvorbis", "--enable-libopus",
        "--enable-demuxers", "--enable-parsers",
        "--enable-decoder=" + ",".join(decoders),
        "--enable-filter=" + ",".join(afilters),
        "--enable-encoder=" + ",".join(ENCODERS),
        "--enable-muxer=" + ",".join(MUXERS),
        "--enable-protocol=" + ",".join(PROTOCOLS),
        "--pkg-config=pkg-config", "--pkg-config-flags=--static",
        "--extra-version=poundsad",
    ]
    cflags, ldflags = [f"-I{prefix / 'include'}"], [f"-L{prefix / 'lib'}"]
    if spec["os"] == "windows":
        args += ["--target-os=mingw32", "--arch=x86_64", f"--cross-prefix={MINGW}-",
                 "--enable-cross-compile", "--disable-pthreads", "--enable-w32threads"]
        ldflags += ["-static", "-static-libgcc"]
    elif spec["os"] == "macos":
        flags = [f"-mmacosx-version-min={MACOS_MIN}", "-arch", spec["arch"]]
        cflags += flags
        ldflags += flags
        args += [f"--arch={spec['arch']}"]
    args += ["--extra-cflags=" + " ".join(cflags), "--extra-ldflags=" + " ".join(ldflags)]
    return args


# ------------------------------------------------------------------ binary checks
def pe_info(path: Path) -> dict:
    """A PE executable's (ffmpeg.exe) CPU (``machine``) and the DLLs it imports, delay-loaded
    ones included (``imports``)."""
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("not a PE file")
    machine, nsec = struct.unpack_from("<HH", data, pe + 4)
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dirs = opt + (112 if magic == 0x20B else 96)
    sections = []
    for i in range(nsec):
        s = opt + opt_size + 40 * i
        vsize, va, rsize, raw = struct.unpack_from("<IIII", data, s + 8)
        sections.append((va, max(vsize, rsize), raw))

    def off(rva: int) -> int:
        for va, size, raw in sections:
            if va <= rva < va + size:
                return rva - va + raw
        raise ValueError(f"RVA {rva:#x} outside the sections")

    names = []
    # (data directory, descriptor size, offset of the DLL name in it): imports, delay imports
    for index, size, name_at in ((1, 20, 12), (13, 32, 4)):
        rva = struct.unpack_from("<I", data, dirs + 8 * index)[0] if index < 16 else 0
        p = off(rva) if rva else None
        while p is not None:
            name_rva = struct.unpack_from("<I", data, p + name_at)[0]
            if not name_rva:
                break
            n = off(name_rva)
            names.append(data[n:data.index(b"\0", n)].decode("ascii"))
            p += size
    return {"machine": machine, "imports": names}


def pe_imports(path: Path) -> list[str]:
    return pe_info(path)["imports"]


def macho_info(path: Path) -> dict:
    """A thin 64-bit Mach-O executable's CPU (``cpu``), minimum macOS (``minos``, "14.0"; None
    if not recorded) and the dylibs it loads (``libs``)."""
    data = path.read_bytes()
    if struct.unpack_from("<I", data, 0)[0] != 0xFEEDFACF:
        raise ValueError("not a thin 64-bit Mach-O file")
    cpu, _sub, _type, ncmds = struct.unpack_from("<iiII", data, 4)
    p, libs, minos = 32, [], None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, p)
        if cmd in (0xC, 0x80000018, 0x8000001F, 0x80000023):   # LOAD, WEAK, REEXPORT, UPWARD
            n = p + struct.unpack_from("<I", data, p + 8)[0]
            libs.append(data[n:data.index(b"\0", n)].decode("utf-8"))
        elif cmd in (0x32, 0x24):           # LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
            v = struct.unpack_from("<I", data, p + (12 if cmd == 0x32 else 8))[0]
            minos = f"{v >> 16}.{(v >> 8) & 0xFF}"
        p += size
    return {"cpu": cpu, "minos": minos, "libs": libs}


def macho_libs(path: Path) -> list[str]:
    return macho_info(path)["libs"]


# Windows system DLLs ffmpeg may import (the C runtime: msvcrt, or the UCRT's api-ms-win-crt-*).
WINDOWS_SYSTEM_DLLS = {"kernel32.dll", "user32.dll", "advapi32.dll", "bcrypt.dll", "ole32.dll",
                       "psapi.dll", "shell32.dll", "shlwapi.dll", "msvcrt.dll", "ucrtbase.dll",
                       "ws2_32.dll", "gdi32.dll", "secur32.dll"}
PE_AMD64 = 0x8664
MACHO_CPU = {"arm64": 0x0100000C, "x86_64": 0x01000007}


def foreign_libraries(target: str, exe: Path) -> list[str]:
    """Libraries ``exe`` loads that are not part of the operating system ([] = self-contained)."""
    os_name = TARGETS[target]["os"]
    if os_name == "windows":
        return [d for d in pe_imports(exe)
                if d.lower() not in WINDOWS_SYSTEM_DLLS and not d.lower().startswith("api-ms-win-")]
    if os_name == "macos":
        return [d for d in macho_libs(exe)
                if not (d.startswith("/usr/lib/") or d.startswith("/System/Library/"))]
    return []   # linux: test builds only


def binary_problems(target: str, exe: Path) -> list[str]:
    """Why ``exe`` would not run as ``target``'s bundled ffmpeg ([] = fine): libraries outside
    the OS, another CPU, a newer minimum macOS than the app's."""
    problems = [f"links {lib}" for lib in foreign_libraries(target, exe)]
    spec = TARGETS[target]
    if spec["os"] == "windows" and pe_info(exe)["machine"] != PE_AMD64:
        problems.append(f"not an x86-64 program (machine {pe_info(exe)['machine']:#x})")
    if spec["os"] == "macos":
        info = macho_info(exe)
        if info["cpu"] != MACHO_CPU[spec["arch"]]:
            problems.append(f"not an {spec['arch']} program (cputype {info['cpu']:#x})")
        if info["minos"] != MACOS_MIN:
            problems.append(f"minimum macOS {info['minos']}, not {MACOS_MIN}")
    return problems


def license_problems(exe: Path) -> list[str]:
    """Why ``exe`` would not be an LGPL-3.0 ffmpeg ([] = fine): read from the strings ffmpeg
    embeds (its configure line and licence), so it works for any target on any host."""
    data = exe.read_bytes()
    problems = [f"built with {flag}" for flag in (b"--enable-gpl", b"--enable-nonfree")
                if flag in data]
    if b"LGPL version 3 or later" not in data:
        problems.append("no 'LGPL version 3 or later' licence string")
    return problems


# ------------------------------------------------------------------ downloads
def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def script_sha256() -> str:
    """This script's SHA-256 (LF line ends: a Windows checkout may have CRLF), recorded in
    BUILDINFO.txt: a build made by another version of the script is refused (``check_build``)."""
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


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
        for chunk in iter(lambda: resp.read(1 << 20), b""):
            out.write(chunk)
            h.update(chunk)
            done += len(chunk)
    if total and done != total:
        raise OSError(f"incomplete download: {done} of {total} bytes")
    print(f"  {done / 1e6:.1f} MB", flush=True)
    return h.hexdigest()


def download(url: str, sha256: str, cache: Path, name: str | None = None) -> Path:
    """``url`` into ``cache`` as ``<hash prefix>-<name>`` (``name``: default the URL's), reused
    when a cached copy has the right hash (also one stored under the plain name, as in the source
    archive). An HTTP 4xx answer is not retried: the next mirror is."""
    cache.mkdir(parents=True, exist_ok=True)
    base = name or os.path.basename(url.split("?", 1)[0])
    dest = cache / f"{sha256[:16]}-{base}"
    for cand in (dest, cache / base):
        if cand.is_file() and sha256_of(cand) == sha256:
            print(f"cached: {cand}", flush=True)
            return cand
    part = dest.with_name(dest.name + ".part")
    for attempt in range(1, ATTEMPTS + 1):
        print(f"downloading {url}" + (f" (attempt {attempt})" if attempt > 1 else ""), flush=True)
        try:
            got = _fetch_to(url, part)
            break
        except NETWORK_ERRORS as exc:                       # network hiccup: retry
            part.unlink(missing_ok=True)
            if isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500:
                raise SystemExit(f"download failed: {url}: {exc}")    # gone: no use retrying
            if attempt == ATTEMPTS:
                raise SystemExit(f"download failed: {url}: {exc}")
            print(f"  {exc}; retrying in {attempt * 5} s", flush=True)
            time.sleep(attempt * 5)
    if got != sha256:
        part.unlink(missing_ok=True)
        raise SystemExit(f"SHA-256 mismatch for {url}\n  expected {sha256}\n  got      {got}")
    os.replace(part, dest)
    return dest


def fetch(src: Tarball, cache: Path) -> Path:
    """The tarball in ``cache``, downloaded (and checked) from the first mirror that works."""
    errors = []
    for url in src.urls:
        try:
            path = download(url, src.sha256, cache, src.file)
        except SystemExit as exc:           # download failure or hash mismatch: next mirror
            errors.append(str(exc))
            continue
        return path
    raise SystemExit(f"{src.name}: no mirror worked:\n  " + "\n  ".join(errors))


# ------------------------------------------------------------------ building


def extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive) as tf:
        if hasattr(tarfile, "data_filter"):     # Python 3.12+ and the 3.10/3.11 security releases
            tf.extractall(dest, filter="data")
        else:
            tf.extractall(dest)                 # noqa: S202 (pinned by SHA-256)


def run(cmd: list[str], cwd: Path, env: dict, log: Path) -> None:
    """Run a build step; its output goes to ``log``, whose tail is shown if it fails."""
    print(f"$ {' '.join(cmd)}  (in {cwd.name})", flush=True)
    with open(log, "ab") as out:
        out.write(f"\n$ {' '.join(cmd)}\n".encode())
        out.flush()
        code = subprocess.run(cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT).returncode
    if code:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        raise SystemExit(f"failed ({code}): {' '.join(cmd)}\n" + "\n".join(tail))


def build_env(target: str, prefix: Path) -> dict:
    spec = TARGETS[target]
    env = dict(os.environ)
    # Only our own .pc files: nothing from the build machine's libraries gets linked.
    # The plain pkg-config: autoconf would pick a cross wrapper (x86_64-w64-mingw32-pkg-config)
    # that searches the distribution's MinGW libraries instead.
    env["PKG_CONFIG"] = "pkg-config"
    env["PKG_CONFIG_LIBDIR"] = str(prefix / "lib" / "pkgconfig")
    env.pop("PKG_CONFIG_PATH", None)
    env.pop("PKG_CONFIG_SYSROOT_DIR", None)
    # Nothing from the caller's compiler settings: the flags below are the whole build.
    for var in ("CC", "CXX", "CPP", "CPPFLAGS", "CXXFLAGS", "LDFLAGS", "LIBS", "CHOST"):
        env.pop(var, None)
    cflags = "-O2"
    if spec["os"] == "macos":
        env["MACOSX_DEPLOYMENT_TARGET"] = MACOS_MIN
        cflags += f" -arch {spec['arch']} -mmacosx-version-min={MACOS_MIN}"
        env["LDFLAGS"] = f"-arch {spec['arch']} -mmacosx-version-min={MACOS_MIN}"
    env["CFLAGS"] = cflags
    return env


def autotools(src: Path, prefix: Path, target: str, env: dict, log: Path, jobs: int,
              extra: list[str]) -> None:
    host = [f"--host={MINGW}"] if TARGETS[target]["os"] == "windows" else []
    run(["./configure", f"--prefix={prefix}", "--disable-shared", "--enable-static",
         "--disable-dependency-tracking", *host, *extra], src, env, log)
    run(["make", f"-j{jobs}"], src, env, log)
    run(["make", "install"], src, env, log)


def build_libraries(srcs: dict[str, Path], prefix: Path, target: str, env: dict, log: Path,
                    jobs: int) -> None:
    windows = TARGETS[target]["os"] == "windows"
    # zlib has its own configure (no --host: the cross compiler comes from CHOST).
    zenv = dict(env, CHOST=MINGW) if windows else env
    run(["./configure", f"--prefix={prefix}", "--static"], srcs["zlib"], zenv, log)
    run(["make", f"-j{jobs}", "libz.a"], srcs["zlib"], zenv, log)
    run(["make", "install"], srcs["zlib"], zenv, log)
    autotools(srcs["libogg"], prefix, target, env, log, jobs, [])
    vorbis_configure = srcs["libvorbis"] / "configure"
    # libvorbis 1.3.7 passes -force_cpusubtype_ALL on macOS, which current Apple linkers reject.
    vorbis_configure.write_text(vorbis_configure.read_text(encoding="utf-8")
                                .replace("-force_cpusubtype_ALL", ""), encoding="utf-8")
    autotools(srcs["libvorbis"], prefix, target, env, log, jobs,
              [f"--with-ogg={prefix}", "--disable-docs", "--disable-examples", "--disable-oggtest"])
    # Opus enables a stack protector and _FORTIFY_SOURCE by default: on MinGW they need libssp
    # (a DLL), or __memcpy_chk at ffmpeg's link with older mingw-w64.
    autotools(srcs["opus"], prefix, target, env, log, jobs,
              ["--disable-doc", "--disable-extra-programs"]
              + (["--disable-stack-protector", "--disable-hardening"] if windows else []))
    # LAME 3.101's id3tag.c mixes char and unsigned char pointers: an error since GCC 14.
    lame_env = dict(env, CFLAGS=env["CFLAGS"] + " -Wno-error=incompatible-pointer-types")
    autotools(srcs["lame"], prefix, target, lame_env, log, jobs,
              ["--disable-frontend", "--disable-decoder", "--disable-gtktest"])


def compiler_version(target: str) -> str:
    cc = f"{MINGW}-gcc" if TARGETS[target]["os"] == "windows" else "cc"
    try:
        out = subprocess.run([cc, "--version"], capture_output=True, text=True).stdout
    except OSError:
        return "unknown"
    version = out.splitlines()[0] if out else "unknown"
    if TARGETS[target]["os"] == "windows":
        version += f", thread model {mingw_thread_model()}"
    return version


def mingw_thread_model() -> str:
    """The MinGW compiler's thread model ("win32", "posix", "mcf"; "unknown")."""
    try:
        res = subprocess.run([f"{MINGW}-gcc", "-v"], capture_output=True, text=True)
    except OSError:
        return "unknown"
    m = re.search(r"^Thread model: (\S+)", res.stdout + res.stderr, re.M)
    return m.group(1) if m else "unknown"


def build(target: str, dest: Path, cache: Path, work: Path, jobs: int) -> Path:
    spec = TARGETS[target]
    # A posix-thread MinGW would link winpthreads statically: no DLL shows it, and its licence
    # notice is not among the ones we ship. Only the win32 thread model links nothing extra.
    if spec["os"] == "windows" and (model := mingw_thread_model()) != "win32":
        raise SystemExit(f"{MINGW}-gcc has the {model} thread model, not win32 (Debian/Ubuntu: "
                         f"the default x86_64-w64-mingw32-gcc-win32 alternative)")
    if re.search(r"\s", str(work)):
        raise SystemExit(f"the work folder must have no spaces (autoconf and ffmpeg's configure "
                         f"refuse them): {work}")
    work.mkdir(parents=True, exist_ok=True)
    srcs = {}
    for src in SOURCES:
        archive = fetch(src, cache)
        extract(archive, work)
        srcs[src.name] = work / src.top
        if not srcs[src.name].is_dir():
            raise SystemExit(f"{archive.name} did not extract to {src.top}/")
    prefix = work / "prefix"
    log = work / "build.log"
    env = build_env(target, prefix)
    build_libraries(srcs, prefix, target, env, log, jobs)
    ff = srcs["ffmpeg"]
    args = configure_args(target, prefix, ff)
    ffenv = dict(env)
    for var in ("CFLAGS", "LDFLAGS"):       # ffmpeg takes them as --extra-cflags/--extra-ldflags
        ffenv.pop(var, None)
    run(["./configure", *args], ff, ffenv, log)
    run(["make", f"-j{jobs}", "ffmpeg" + (".exe" if spec["os"] == "windows" else "")], ff, ffenv, log)
    exe = ff / spec["exe"]
    if not exe.is_file():
        raise SystemExit(f"the build produced no {spec['exe']} (configure dropped the program?)")
    problems = license_problems(exe) + binary_problems(target, exe)
    if problems:
        raise SystemExit(f"{exe.name}: " + "; ".join(problems))
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("LICENSE-*.txt"):
        old.unlink()
    for other in ("ffmpeg", "ffmpeg.exe"):          # another target's program, in a reused folder
        (dest / other).unlink(missing_ok=True)
    shutil.copy2(exe, dest / spec["exe"])
    for src in SOURCES:
        shutil.copyfile(srcs[src.name] / src.license_file, dest / f"LICENSE-{src.name}.txt")
    lines = [f"PoundSad's ffmpeg for {target}, built by packaging/desktop/build_ffmpeg.py",
             f"script SHA-256: {script_sha256()}",
             f"compiler: {compiler_version(target)}", "", "sources (SHA-256):"]
    lines += [f"  {s.name} {s.version}  {s.file}  {s.sha256}" for s in SOURCES]
    lines += ["", "configure " + " ".join(args)]
    (dest / "BUILDINFO.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{dest / spec['exe']} ({(dest / spec['exe']).stat().st_size / 1e6:.1f} MB)", flush=True)
    return dest / spec["exe"]


def check_build(build_dir: Path, target: str | None = None) -> tuple[str, Path]:
    """A ``--dest`` folder of this script -> (its target, its program), or SystemExit if it is
    not a usable LGPL build of the current pins and script (``target``: the one expected)."""
    try:
        info = (build_dir / "BUILDINFO.txt").read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"{build_dir}: not a build_ffmpeg.py output ({exc})")
    m = re.match(r"PoundSad's ffmpeg for (\S+),", info)
    if not m or m.group(1) not in TARGETS:
        raise SystemExit(f"{build_dir}/BUILDINFO.txt: no known target")
    built = m.group(1)
    if target is not None and built != target:
        raise SystemExit(f"{build_dir}: a {built} build, not {target}")
    problems = []
    if f"script SHA-256: {script_sha256()}" not in info:
        problems.append("built by another version of build_ffmpeg.py (rebuild it)")
    problems += [f"not built from {s.file}" for s in SOURCES if s.sha256 not in info]
    problems += [f"no LICENSE-{s.name}.txt" for s in SOURCES
                 if not (build_dir / f"LICENSE-{s.name}.txt").is_file()]
    exe = build_dir / TARGETS[built]["exe"]
    if not exe.is_file():
        problems.append(f"no {exe.name}")
    else:
        problems += license_problems(exe) + binary_problems(built, exe)
    if problems:
        raise SystemExit(f"{build_dir}: " + "; ".join(problems))
    return built, exe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", choices=sorted(TARGETS))
    ap.add_argument("--dest", type=Path)
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    ap.add_argument("--work", type=Path, help="work tree (default: a temporary directory)")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--list", action="store_true", help="print the pinned sources and exit")
    a = ap.parse_args(argv)
    if a.list:
        for s in SOURCES:
            print(f"{s.name:10} {s.version:7} {s.sha256}  {s.urls[0]}")
        return 0
    if not a.target or not a.dest:
        ap.error("--target and --dest are required")
    if a.work:
        build(a.target, a.dest.resolve(), a.cache.resolve(), a.work.resolve(), a.jobs)
    else:
        with tempfile.TemporaryDirectory(prefix="poundsad-ffmpeg-") as tmp:
            build(a.target, a.dest.resolve(), a.cache.resolve(), Path(tmp), a.jobs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
