"""packaging/desktop/build_ffmpeg.py: the minimal LGPL ffmpeg bundled with the Windows/macOS
installers.

Always (offline): the pins, the component lists, the configure arguments of every target, the
PE/Mach-O dependency readers and the licence check, on synthetic inputs.
With ``POUNDSAD_FFMPEG_BUILD=<dir>`` (the ``--dest`` of a build): that build's licence and
libraries; and, when it runs on this machine, the app's real ffmpeg pipelines with it: every
sample in tests/media (all supported audio/video formats) decoded, every edit and effect,
the second pass, every export format. No Qt objects, no audio: safe while PoundSad is open."""
import array
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from _util import PROJECT, check, summary

sys.path.insert(0, os.path.join(PROJECT, "packaging", "desktop"))
import build_ffmpeg as bf  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="sb_ffbuild_"))
MEDIA = Path(PROJECT) / "tests" / "media"

# ------------------------------------------------------------------ pins
names = [s.name for s in bf.SOURCES]
check("six sources, unique names", sorted(names) == sorted(set(names)) and len(names) == 6, names)
check("every pin is a SHA-256", all(re.fullmatch(r"[0-9a-f]{64}", s.sha256) for s in bf.SOURCES))
check("every URL is https and names its version",
      all(u.startswith("https://") and s.version in u for s in bf.SOURCES for u in s.urls))
check("mirrors serve the same tarball (same name, or Debian's .orig of it)",
      all(os.path.basename(u) in (s.file, f"{s.name}_{s.version}.orig.tar.{s.file.rsplit('.', 1)[1]}")
          for s in bf.SOURCES for u in s.urls))
check("FFmpeg and LAME have a second mirror", all(len(bf.BY_NAME[n].urls) >= 2 for n in ("ffmpeg", "lame")))
check("top folders", [s.top for s in bf.SOURCES][:2] == ["ffmpeg-9.1", "lame-3.101"],
      [s.top for s in bf.SOURCES])
spec_text = (Path(PROJECT) / "packaging" / "desktop" / "poundsad.spec").read_text(encoding="utf-8")
m = re.search(r'^MAC_MIN_SYSTEM = "([0-9.]+)"', spec_text, re.M)
check("macOS minimum = the app's", m and m.group(1) == bf.MACOS_MIN, m and m.group(1))

# ------------------------------------------------------------------ component lists
ALLCODECS = "\n".join(
    ["/* video codecs */", "extern const FFCodec ff_h264_decoder;",
     "/* audio codecs */", "extern const FFCodec ff_aac_encoder;", "extern const FFCodec ff_aac_decoder;"]
    + [f"extern const FFCodec ff_a{i}_decoder;" for i in range(60)]
    + ["/* PCM codecs */", "extern const FFCodec ff_pcm_s16le_decoder;",
       "/* DPCM codecs */", "extern const FFCodec ff_dpcm_x_decoder;",
       "/* ADPCM codecs */"] + [f"extern const FFCodec ff_adpcm_{i}_decoder;" for i in range(40)]
    + ["/* subtitles */", "extern const FFCodec ff_ass_decoder;",
       "/* external libraries */", "extern const FFCodec ff_libopus_decoder;"])
dec = bf.audio_decoders(ALLCODECS)
check("audio decoders: only the audio groups",
      "aac" in dec and "pcm_s16le" in dec and "dpcm_x" in dec and "adpcm_3" in dec
      and not {"h264", "ass", "libopus"} & set(dec) and "aac_encoder" not in dec, len(dec))
ALLFILTERS = "\n".join([f"extern const FFFilter ff_af_f{i};" for i in range(120)]
                       + ["extern const FFFilter ff_af_aecho;", "extern const FFFilter ff_vf_scale;",
                          "extern const FFFilter ff_asrc_sine;", "  extern const FFFilter ff_af_indented;"])
filt = bf.audio_filters(ALLFILTERS)
check("audio filters: af_ only", "aecho" in filt and "scale" not in filt and "sine" not in filt
      and "indented" not in filt and len(filt) == 121, len(filt))

fake_src = TMP / "ffmpeg-src"
(fake_src / "libavcodec").mkdir(parents=True)
(fake_src / "libavfilter").mkdir(parents=True)
(fake_src / "libavcodec" / "allcodecs.c").write_text(ALLCODECS, encoding="utf-8")
(fake_src / "libavfilter" / "allfilters.c").write_text(ALLFILTERS, encoding="utf-8")
prefix = TMP / "prefix"
args = {t: bf.configure_args(t, prefix, fake_src) for t in bf.TARGETS}
for t, a in args.items():
    flags = set(a)
    check(f"{t}: LGPL v3, nothing GPL/non-free/autodetected",
          "--enable-version3" in flags and "--disable-autodetect" in flags
          and "--disable-everything" in flags
          and not any(x.startswith(("--enable-gpl", "--enable-nonfree")) for x in a))
    opt = {x.split("=", 1)[0]: x.split("=", 1)[1] for x in a if "=" in x}
    check(f"{t}: the app's encoders, muxers, protocols",
          opt["--enable-encoder"].split(",") == list(bf.ENCODERS)
          and set(opt["--enable-muxer"].split(",")) == {"mp3", "ogg", "opus", "wav", "flac", "ipod", "pcm_s16le"}
          and opt["--enable-protocol"] == "file,pipe"
          and {"--enable-libmp3lame", "--enable-libvorbis", "--enable-libopus", "--enable-zlib",
               "--enable-demuxers", "--enable-parsers", "--enable-ffmpeg"} <= flags
          and "aecho" in opt["--enable-filter"].split(",")
          and "aac" in opt["--enable-decoder"].split(","))
    check(f"{t}: our include/lib folders", f"-I{prefix / 'include'}" in opt["--extra-cflags"]
          and f"-L{prefix / 'lib'}" in opt["--extra-ldflags"])
w = args["win-x64"]
check("win-x64: cross, Win32 threads, static runtime",
      "--target-os=mingw32" in w and "--enable-w32threads" in w and "--disable-pthreads" in w
      and f"--cross-prefix={bf.MINGW}-" in w
      and "-static-libgcc" in next(x for x in w if x.startswith("--extra-ldflags")))
for t in ("macos-arm64", "macos-x64"):
    cf = next(x for x in args[t] if x.startswith("--extra-cflags"))
    check(f"{t}: arch and minimum macOS", f"-mmacosx-version-min={bf.MACOS_MIN}" in cf
          and f"-arch {bf.TARGETS[t]['arch']}" in cf and f"--arch={bf.TARGETS[t]['arch']}" in args[t])
small = TMP / "small-src"
(small / "libavcodec").mkdir(parents=True)
(small / "libavfilter").mkdir(parents=True)
(small / "libavcodec" / "allcodecs.c").write_text("/* audio codecs */\nextern const FFCodec ff_aac_decoder;\n")
(small / "libavfilter" / "allfilters.c").write_text(ALLFILTERS)
try:
    bf.configure_args("linux", prefix, small)
    check("a changed allcodecs.c layout stops the build", False)
except SystemExit as exc:
    check("a changed allcodecs.c layout stops the build", "suspicious" in str(exc))


# ------------------------------------------------------------------ dependency readers
def make_pe(dlls: list[str], delayed: list[str] = (), machine: int = 0x8664) -> bytes:
    """A minimal PE32+ image: one section holding the import directory for ``dlls`` and the
    delay-load import directory for ``delayed``."""
    sect_rva, sect_raw = 0x1000, 0x200
    imp_size, delay_size = 20 * (len(dlls) + 1), 32 * (len(delayed) + 1)
    body = bytearray(imp_size + delay_size)                 # descriptors + terminators
    for table, size, name_at, base in ((dlls, 20, 12, 0), (delayed, 32, 4, imp_size)):
        for i, name in enumerate(table):
            struct.pack_into("<I", body, base + size * i + name_at, sect_rva + len(body))
            body += name.encode() + b"\0"
    opt = bytearray(240)
    struct.pack_into("<H", opt, 0, 0x20B)
    struct.pack_into("<I", opt, 112 + 8 * 1, sect_rva)                  # imports
    if delayed:
        struct.pack_into("<I", opt, 112 + 8 * 13, sect_rva + imp_size)  # delay-load imports
    section = bytearray(40)
    section[:6] = b".idata"
    struct.pack_into("<IIII", section, 8, len(body), sect_rva, len(body), sect_raw)
    head = bytearray(0x40)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x40)
    coff = b"PE\0\0" + struct.pack("<HHIIIHH", machine, 1, 0, 0, 0, len(opt), 0x22)
    img = bytes(head) + coff + bytes(opt) + bytes(section)
    return img + bytes(sect_raw - len(img)) + bytes(body)


def make_macho(dylibs: list[str], cpu: int = 0x0100000C, minos: tuple | None = (14, 0)) -> bytes:
    cmds, n = b"", 0
    for i, name in enumerate(dylibs):
        raw = name.encode() + b"\0"
        size = (24 + len(raw) + 7) // 8 * 8
        cmd = 0xC if i % 2 == 0 else 0x80000018             # LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB
        cmds += struct.pack("<IIIIII", cmd, size, 24, 0, 0, 0) + raw.ljust(size - 24, b"\0")
        n += 1
    if minos:                                                # LC_BUILD_VERSION, platform macOS
        cmds += struct.pack("<IIIIII", 0x32, 24, 1, minos[0] << 16 | minos[1] << 8, 15 << 16, 0)
        n += 1
    cmds += struct.pack("<II", 0x19, 16) + bytes(8)          # an unrelated command (LC_SEGMENT_64-ish)
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, cpu, 0, 2, n + 1, len(cmds), 0, 0)
    return header + cmds


pe = TMP / "fake.exe"
pe.write_bytes(make_pe(["KERNEL32.dll", "msvcrt.dll", "libwinpthread-1.dll",
                        "api-ms-win-crt-runtime-l1-1-0.dll"], delayed=["libssp-0.dll", "bcrypt.dll"]))
check("PE imports read, delay-loaded ones too",
      bf.pe_imports(pe) == ["KERNEL32.dll", "msvcrt.dll", "libwinpthread-1.dll",
                            "api-ms-win-crt-runtime-l1-1-0.dll", "libssp-0.dll", "bcrypt.dll"],
      bf.pe_imports(pe))
check("PE: MinGW DLLs are foreign, system ones not",
      bf.foreign_libraries("win-x64", pe) == ["libwinpthread-1.dll", "libssp-0.dll"],
      bf.foreign_libraries("win-x64", pe))
pe_ok = TMP / "ok.exe"
pe_ok.write_bytes(make_pe(["KERNEL32.dll", "msvcrt.dll"]))
check("PE: a self-contained x86-64 program passes", bf.binary_problems("win-x64", pe_ok) == [])
pe_ok.write_bytes(make_pe(["KERNEL32.dll"], machine=0xAA64))
check("PE: an ARM64 program is refused", bf.binary_problems("win-x64", pe_ok) != [],
      bf.binary_problems("win-x64", pe_ok))
mo = TMP / "fake-macho"
mo.write_bytes(make_macho(["/usr/lib/libSystem.B.dylib", "/opt/homebrew/lib/libmp3lame.0.dylib",
                           "/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation"]))
check("Mach-O dylibs read", len(bf.macho_libs(mo)) == 3 and bf.macho_libs(mo)[1].startswith("/opt/"))
check("Mach-O: Homebrew dylibs are foreign", bf.foreign_libraries("macos-arm64", mo)
      == ["/opt/homebrew/lib/libmp3lame.0.dylib"])
check("Mach-O: minimum macOS read", bf.macho_info(mo)["minos"] == "14.0", bf.macho_info(mo))
mo_ok = TMP / "ok-macho"
for target, cpu, minos, bad in (("macos-arm64", 0x0100000C, (14, 0), False),
                                ("macos-x64", 0x01000007, (14, 0), False),
                                ("macos-x64", 0x0100000C, (14, 0), True),     # arm64 program
                                ("macos-arm64", 0x0100000C, (15, 0), True),   # newer than the app
                                ("macos-arm64", 0x0100000C, None, True)):     # not recorded
    mo_ok.write_bytes(make_macho(["/usr/lib/libSystem.B.dylib"], cpu=cpu, minos=minos))
    probs = bf.binary_problems(target, mo_ok)
    check(f"Mach-O {target}, cpu {cpu:#x}, macOS {minos}: {'refused' if bad else 'accepted'}",
          bool(probs) == bad, probs)
for reader, path in ((bf.pe_imports, mo), (bf.macho_libs, pe)):
    try:
        reader(path)
        check(f"{reader.__name__} refuses another format", False)
    except ValueError:
        check(f"{reader.__name__} refuses another format", True)
lic = TMP / "lic"
lic.write_bytes(b"\0--enable-version3 --enable-libopus\0LGPL version 3 or later\0")
check("licence: LGPL v3 build accepted", bf.license_problems(lic) == [])
lic.write_bytes(b"\0--enable-gpl --enable-libx264\0GPL version 3 or later\0")
check("licence: GPL build refused", len(bf.license_problems(lic)) == 2, bf.license_problems(lic))


# ------------------------------------------------------------------ check_build (a fake build)
LGPL_TAG = b"\0--enable-version3\0LGPL version 3 or later\0"


def fake_build(d: Path, target: str = "win-x64", exe: bytes | None = None,
               script: str | None = None, drop: str | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    for f in d.iterdir():
        f.unlink()
    lines = [f"PoundSad's ffmpeg for {target}, built by packaging/desktop/build_ffmpeg.py",
             f"script SHA-256: {script or bf.script_sha256()}", "compiler: fake", "",
             "sources (SHA-256):"] + [f"  {s.name} {s.version}  {s.file}  {s.sha256}"
                                      for s in bf.SOURCES if s.name != drop]
    (d / "BUILDINFO.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for s in bf.SOURCES:
        (d / f"LICENSE-{s.name}.txt").write_text(f"{s.name} licence\n", encoding="utf-8")
    if exe is None:
        exe = (make_pe(["KERNEL32.dll", "msvcrt.dll"]) if target == "win-x64"
               else make_macho(["/usr/lib/libSystem.B.dylib"],
                               cpu=bf.MACHO_CPU[bf.TARGETS[target].get("arch", "arm64")]))
        exe += LGPL_TAG
    (d / bf.TARGETS[target]["exe"]).write_bytes(exe)
    return d


def refused(d: Path, target: str | None = None) -> str:
    try:
        bf.check_build(d, target)
    except SystemExit as exc:
        return str(exc)
    return ""


fb = TMP / "fakebuild"
fake_build(fb)
check("check_build: a good win-x64 build", bf.check_build(fb) == ("win-x64", fb / "ffmpeg.exe"))
check("check_build: the expected target", "not macos-arm64" in refused(fb, "macos-arm64"))
fake_build(fb, "macos-x64")
check("check_build: a good macos-x64 build", bf.check_build(fb, "macos-x64")[0] == "macos-x64")
fake_build(fb, script="0" * 64)
check("check_build: another script version refused", "another version" in refused(fb))
fake_build(fb, drop="opus")
check("check_build: other sources refused", "not built from opus-" in refused(fb))
fake_build(fb)
(fb / "LICENSE-zlib.txt").unlink()
check("check_build: a missing licence text refused", "no LICENSE-zlib.txt" in refused(fb))
fake_build(fb, exe=make_pe(["KERNEL32.dll", "libwinpthread-1.dll"]) + LGPL_TAG)
check("check_build: a foreign DLL refused", "links libwinpthread-1.dll" in refused(fb))
fake_build(fb, exe=make_pe(["KERNEL32.dll"]) + b"\0--enable-gpl\0GPL version 3 or later\0")
check("check_build: a GPL build refused", "--enable-gpl" in refused(fb))
fake_build(fb)
(fb / "ffmpeg.exe").unlink()
check("check_build: no program refused", "no ffmpeg.exe" in refused(fb))
check("check_build: not a build folder", "not a build_ffmpeg.py output" in refused(TMP / "nothing"))
check("script SHA-256 ignores CRLF", bf.script_sha256() == __import__("hashlib").sha256(
    Path(bf.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())

# ------------------------------------------------------------------ downloads (network faked)
served: dict[str, list] = {}


def fake_fetch_to(url, part):
    item = served[url].pop(0)
    if isinstance(item, Exception):
        raise item
    Path(part).write_bytes(item)
    return __import__("hashlib").sha256(item).hexdigest()


real_fetch_to, real_sleep = bf._fetch_to, bf.time.sleep
bf._fetch_to, bf.time.sleep = fake_fetch_to, lambda s: None
cache = TMP / "dlcache"
good = b"tarball bytes"
good_sha = __import__("hashlib").sha256(good).hexdigest()
served["https://x/a.tar.xz"] = [OSError("reset"), good]
got = bf.download("https://x/a.tar.xz", good_sha, cache)
check("download: retried after a network error, stored under the hash prefix",
      got.name == f"{good_sha[:16]}-a.tar.xz" and got.read_bytes() == good)
check("download: cached copy reused", bf.download("https://x/a.tar.xz", good_sha, cache) == got)
plain = TMP / "plaincache"
plain.mkdir()
(plain / "a.tar.xz").write_bytes(good)
check("download: a tarball under its plain name is used (the source archive's upstream/)",
      bf.download("https://x/a.tar.xz", good_sha, plain) == plain / "a.tar.xz")
served["https://x/b.tar.xz"] = [b"other bytes"]
try:
    bf.download("https://x/b.tar.xz", good_sha, cache)
    check("download: a wrong hash stops", False)
except SystemExit as exc:
    check("download: a wrong hash stops", "SHA-256 mismatch" in str(exc)
          and not list(cache.glob("*b.tar.xz*")))
mirrors = bf.Tarball("t", "1", good_sha, ("https://x/bad/t-1.tar.xz", "https://x/good/t-1.tar.xz"),
                     "MIT", "COPYING")
served["https://x/bad/t-1.tar.xz"] = [b"broken mirror"]
served["https://x/good/t-1.tar.xz"] = [good]
check("fetch: the next mirror after a bad one", bf.fetch(mirrors, TMP / "mcache").read_bytes() == good)
import urllib.error  # noqa: E402
gone = bf.Tarball("t", "1", good_sha, ("https://x/404/t-1.tar.xz", "https://x/deb/t_1.orig.tar.xz"),
                  "MIT", "COPYING")
served["https://x/404/t-1.tar.xz"] = [urllib.error.HTTPError("https://x/404/t-1.tar.xz", 404, "Not Found", {}, None),
                                      OSError("must not be retried")]
served["https://x/deb/t_1.orig.tar.xz"] = [good]
got = bf.fetch(gone, TMP / "gcache")
check("fetch: a 404 is not retried, the next mirror is; stored under the tarball's own name",
      got.name == f"{good_sha[:16]}-t-1.tar.xz" and len(served["https://x/404/t-1.tar.xz"]) == 1, got.name)
bf._fetch_to, bf.time.sleep = real_fetch_to, real_sleep

# ------------------------------------------------------------------ build() preconditions
real_model = bf.mingw_thread_model
bf.mingw_thread_model = lambda: "posix"
try:
    bf.build("win-x64", TMP / "never", TMP / "nocache", TMP / "nowork", 1)
    check("build: a posix-thread MinGW is refused", False)
except SystemExit as exc:
    check("build: a posix-thread MinGW is refused", "posix thread model" in str(exc)
          and not (TMP / "nowork").exists())
bf.mingw_thread_model = lambda: "win32"
try:
    bf.build("win-x64", TMP / "never", TMP / "nocache", TMP / "with space", 1)
    check("build: a work folder with spaces is refused", False)
except SystemExit as exc:
    check("build: a work folder with spaces is refused", "no spaces" in str(exc)
          and not (TMP / "with space").exists())
bf.mingw_thread_model = real_model


# ------------------------------------------------------------------ a real build
build_dir = os.environ.get("POUNDSAD_FFMPEG_BUILD", "")
if not build_dir:
    print("note: POUNDSAD_FFMPEG_BUILD not set: the checks of a built ffmpeg were not run")
    sys.exit(summary())

build_dir = Path(build_dir).resolve()
info = (build_dir / "BUILDINFO.txt").read_text(encoding="utf-8")
target = re.match(r"PoundSad's ffmpeg for (\S+),", info).group(1)
exe = build_dir / bf.TARGETS[target]["exe"]
check(f"build: {target} program present", exe.is_file(), exe)
check("build: LGPL v3, no GPL/non-free", bf.license_problems(exe) == [], bf.license_problems(exe))
check("build: only system libraries, right CPU and minimum OS", bf.binary_problems(target, exe) == [],
      bf.binary_problems(target, exe))
check("build: BUILDINFO lists the pinned sources",
      all(s.sha256 in info for s in bf.SOURCES) and "--enable-version3" in info)
check("build: check_build accepts it (current script, licence texts)", refused(build_dir) == "",
      refused(build_dir))
check("build: the licence texts are the libraries' own",
      "Redistribution and use" in (build_dir / "LICENSE-opus.txt").read_text(encoding="utf-8", errors="replace")
      and "LIBRARY GENERAL PUBLIC" in (build_dir / "LICENSE-lame.txt").read_text(encoding="utf-8", errors="replace"))

host = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
if bf.TARGETS[target]["os"] != host:
    print(f"note: a {target} build does not run here: the pipeline checks were not run")
    sys.exit(summary())

os.environ["SOUNDBOARD_FFMPEG"] = str(exe)
os.environ["SOUNDBOARD_NO_RUBBERBAND"] = "0"
from soundboard import audio_engine as ae  # noqa: E402
from soundboard import config  # noqa: E402
from soundboard.platform_support import ffmpeg_exe  # noqa: E402

check("the app uses this ffmpeg", ffmpeg_exe() == str(exe), ffmpeg_exe())
FRAME = ae.BYTES_PER_FRAME


def ffmpeg(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *args], input=stdin, capture_output=True, timeout=60)


def listing(kind: str) -> set[str]:
    out = ffmpeg(["-hide_banner", f"-{kind}"]).stdout.decode()
    return {p[1] for p in (ln.split() for ln in out.splitlines()) if len(p) >= 2}


filters = ae._ffmpeg_filters()
needed = {"atrim", "asetpts", "areverse", "aresample", "asetrate", "atempo", "aecho", "bass",
          "highpass", "lowpass", "asplit", "amix", "aformat", "astats", "volume", "alimiter",
          "afade"}
check("filters: everything the app uses", needed <= filters, sorted(needed - filters))
check("filters: no rubberband (GPL): the app falls back", "rubberband" not in filters
      and not ae._use_rubberband())
check("encoders", set(bf.ENCODERS) <= listing("encoders"), sorted(set(bf.ENCODERS) - listing("encoders")))
muxers = {"s16le" if m == "pcm_s16le" else m for m in bf.MUXERS}   # -muxers shows format names
check("muxers", muxers <= listing("muxers"), sorted(muxers - listing("muxers")))
check("no video decoders but the misfiled hdr image one",
      not [ln for ln in ffmpeg(["-hide_banner", "-decoders"]).stdout.decode().splitlines()
           if re.match(r"\s*V\S{5}\s+(?!hdr\s)\w", ln)])


def decode(path: Path, edits: dict, stats: bool = True) -> tuple[bytes, str, int]:
    r = ffmpeg(ae._decode_args(str(path), ae.normalize_edits(edits), stats=stats))
    return r.stdout, r.stderr.decode(errors="replace"), r.returncode


def seconds(pcm: bytes) -> float:
    return len(pcm) / FRAME / ae.SAMPLE_RATE


# Every supported extension has a sample, and each decodes to ~0.5 s with a peak.
exts = {p.suffix.lower() for p in MEDIA.iterdir() if p.name != "make_media.sh"}
# .aif .m4v .mts .mpeg are the formats of .aiff .mp4 .m2ts .mpg
missing = config.SUPPORTED_MEDIA_EXTS - exts - {".aif", ".m4v", ".mts", ".mpeg"}
check("a sample for every supported format", not missing, sorted(missing))
for sample in sorted(MEDIA.iterdir()):
    if sample.name == "make_media.sh":
        continue
    pcm, err, code = decode(sample, {})
    peak = ae._astats_peak(err)
    ok = code == 0 and 0.4 < seconds(pcm) < 0.7 and peak and peak > 0.05
    check(f"decode {sample.name}", ok, f"{seconds(pcm):.2f} s" if ok else
          f"exit {code}, {seconds(pcm):.2f} s, peak {peak}, {err.strip()[-300:]}")


# The two other ways the app runs ffmpeg on a file: the waveform (waveform.py) and the plain
# playback decode (audio_engine._DecodeJob).
from soundboard import waveform  # noqa: E402
for sample in (MEDIA / "clip.mp4", MEDIA / "tone.opus"):
    r = ffmpeg(["-nostdin", "-v", "error", "-i", str(sample), "-vn", "-sn", "-dn", "-ac", "1",
                "-ar", str(waveform.WAVEFORM_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"])
    n = len(r.stdout) / 2 / waveform.WAVEFORM_RATE
    check(f"waveform {sample.name}", r.returncode == 0 and 0.4 < n < 0.7, f"{n:.2f} s")
    r = ffmpeg(["-nostdin", "-v", "error", "-i", str(sample), "-vn", "-sn", "-f", "s16le",
                "-acodec", "pcm_s16le", "-ac", str(ae.CHANNELS), "-ar", str(ae.SAMPLE_RATE), "-"])
    check(f"playback decode {sample.name}", r.returncode == 0 and 0.4 < seconds(r.stdout) < 0.7,
          f"{seconds(r.stdout):.2f} s")


# The edits and effects on a 4 s tone (Python-made: this ffmpeg can't generate one).
def tone(path: Path, secs: float, freq: float = 440.0) -> Path:
    n = int(secs * 44100)
    samples = array.array("h", (int(12000 * math.sin(2 * math.pi * freq * i / 44100)) for i in range(n)))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(samples.tobytes())
    return path


src = tone(TMP / "tone4.wav", 4.0)
CASES = [({}, 4.0), ({"reverse": True}, 4.0), ({"pitch_semitones": 5.0}, 4.0),
         ({"pitch_semitones": -12.0}, 4.0), ({"speed": 0.5}, 8.0), ({"speed": 2.0}, 2.0),
         ({"pitch_semitones": 3.0, "speed": 1.5}, 4.0 / 1.5),
         ({"trim_start_ms": 3500}, 0.5), ({"trim_start_ms": 500, "trim_end_ms": 1500}, 1.0)]
CASES += [({"effect": fx, "effect_amount": amt}, 4.0) for fx in config.EFFECTS for amt in (40, 100)]
for edits, want in CASES:
    pcm, err, code = decode(src, edits)
    tail = ae._effect_tail_frames(ae.normalize_edits(edits)) / ae.SAMPLE_RATE
    ok = code == 0 and abs(seconds(pcm) - want - tail) < 0.05 and ae._astats_peak(err) is not None
    check(f"edit {edits}", ok, f"{seconds(pcm):.3f} s" if ok else
          f"exit {code}, {seconds(pcm):.3f} s (want {want + tail:.3f}), {err.strip()[-300:]}")

# Second pass (gain, normalize, limiter, fades) on the decoded PCM, as the app runs it.
pcm, err, _ = decode(src, {})
frames, peak = len(pcm) // FRAME, ae._astats_peak(err)
for edits in ({"gain_db": 12.0}, {"gain_db": -6.0}, {"normalize": True},
              {"fade_in_ms": 500, "fade_out_ms": 1000}):
    post, _info = ae._post_filters(ae.normalize_edits(edits), frames, peak)
    r = ffmpeg(["-nostdin", "-v", "error", "-f", "s16le", "-ar", str(ae.SAMPLE_RATE), "-ac",
                str(ae.CHANNELS), "-i", "pipe:0", "-af", ",".join(post), "-f", "s16le", "-ar",
                str(ae.SAMPLE_RATE), "-ac", str(ae.CHANNELS), "-"], stdin=pcm)
    ok = bool(post) and r.returncode == 0 and len(r.stdout) == len(pcm)
    check(f"second pass {edits}", ok, "" if ok else
          f"exit {r.returncode}, {len(r.stdout)} of {len(pcm)} bytes, {r.stderr.decode()[-300:]}")

# Export: every format, as the app encodes it, then read back.
one_s = pcm[: ae.SAMPLE_RATE * FRAME]
for ext, (codec, muxer) in ae.EXPORT_FORMATS.items():
    dest = TMP / f"export{ext}"
    part = TMP / f"export{ext}.part"
    r = ffmpeg(["-nostdin", "-v", "error", "-f", "s16le", "-ar", str(ae.SAMPLE_RATE), "-ac",
                str(ae.CHANNELS), "-i", "pipe:0", *codec, "-f", muxer, "-n", str(part)], stdin=one_s)
    ok = r.returncode == 0 and part.is_file()
    if ok:
        os.replace(part, dest)
        back, err, code = decode(dest, {})
        ok = code == 0 and 0.95 < seconds(back) < 1.1
    check(f"export {ext}", ok, "" if ok else f"exit {r.returncode}, {r.stderr.decode()[-300:]}")

sys.exit(summary())
