"""Shared helpers for the test scripts (run each file with `python3 tests/<name>.py`).

Safety: audio/PipeWire/KDE tests refuse to run while the user's own Soundboard is open
(`python3 -m soundboard`), so nothing can leak into a real call or clash with its sink.
"""
from __future__ import annotations

import math
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Tests check Italian UI/error texts unless a test sets SOUNDBOARD_LANG itself.
os.environ.setdefault("SOUNDBOARD_LANG", "it")
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

_results: list[tuple[str, bool]] = []


def check(name: str, ok, info: str = "") -> bool:
    _results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{info}]" if info else ""), flush=True)
    return bool(ok)


def summary() -> int:
    failed = [n for n, ok in _results if not ok]
    print(f"\n{len(_results) - len(failed)}/{len(_results)} passed"
          + (("  FAILED: " + ", ".join(failed)) if failed else ""), flush=True)
    return 1 if failed else 0


def pump(seconds: float) -> None:
    from PySide6.QtCore import QCoreApplication, QEventLoop
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.AllEvents, 20)
        time.sleep(0.005)


def wait_for(pred, timeout: float) -> bool:
    from PySide6.QtCore import QCoreApplication, QEventLoop
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.AllEvents, 20)
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15).stdout


def user_instance_pids() -> list[int]:
    pids = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if b"-m" in args and b"soundboard" in args:
            pids.append(int(name))
    return pids


def require_no_user_instance() -> None:
    pids = user_instance_pids()
    if pids:
        print(f"SKIP: PoundSad is running (PID {pids}): quit it (tray menu → Quit) before this test.")
        sys.exit(2)


def make_tone(path: str, freq: int = 440, secs: float = 1.0, extra_args=()) -> str:
    """A sine tone at ``path``: 44.1 kHz, stereo, 16 bit, amplitude 1/8 (like ffmpeg's lavfi
    ``sine``). A plain .wav is written with the standard library; any other format is converted
    from one by ffmpeg (with ``extra_args`` before the output). No lavfi: it works with any
    ffmpeg, also PoundSad's own build on Windows/macOS CI, which has no lavfi device."""
    rate = 44100
    amp = 32767 / 8
    pcm = bytearray()
    for i in range(int(round(rate * secs))):
        pcm += struct.pack("<hh", *(int(amp * math.sin(2 * math.pi * freq * i / rate)),) * 2)

    def write_wav(target: str) -> None:
        with wave.open(target, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(pcm))

    if path.lower().endswith(".wav") and not extra_args:
        write_wav(path)
        return path
    # the source outside the target folder: tests watch some of them (imports)
    fd, src = tempfile.mkstemp(suffix=".wav", prefix="sb_tone_")
    os.close(fd)
    try:
        write_wav(src)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-ac", "2", *extra_args, path],
                       check=True)
    finally:
        os.remove(src)
    return path


def tone_ratio(path: str, freq: float) -> float:
    """Energy at `freq` vs. nearby frequencies over the best 200 ms window (Goertzel)."""
    with wave.open(path) as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        raw = w.readframes(n)
    samples = struct.unpack("<%dh" % (len(raw) // 2), raw)[::ch]
    win = int(sr * 0.2)

    def g(seg, f):
        k = 2 * math.cos(2 * math.pi * f / sr)
        a = b = 0.0
        for x in seg:
            a, b = x + k * a - b, a
        return a * a + b * b - k * a * b

    best = 0.0
    for start in range(0, max(1, len(samples) - win), win // 2):
        seg = samples[start:start + win]
        if len(seg) < win:
            break
        off = sum(g(seg, freq * m) for m in (0.71, 1.37, 1.83)) / 3 + 1e-9
        best = max(best, g(seg, freq) / off)
    return best


class NullSink:
    """Temporary PipeWire null sink (context manager), unloaded on exit."""

    def __init__(self, name: str):
        self.name = name
        self.module = None

    def __enter__(self):
        self.module = sh(f"pactl load-module module-null-sink sink_name={self.name} "
                         f"sink_properties=device.description={self.name}").strip()
        return self

    def __exit__(self, *exc):
        if self.module:
            sh(f"pactl unload-module {self.module}")


class FakeMic:
    """A fake microphone source (`sbtest_mic`): injected test tones can never reach real apps."""

    def __enter__(self):
        self.sink = sh("pactl load-module module-null-sink sink_name=sbtest_micsink "
                       "sink_properties=device.description=sbtest_micsink").strip()
        self.src = sh("pactl load-module module-remap-source source_name=sbtest_mic "
                      "master=sbtest_micsink.monitor source_properties=device.description=sbtest_mic").strip()
        self.name = "sbtest_mic"
        return self

    def __exit__(self, *exc):
        for m in (self.src, self.sink):
            if m:
                sh(f"pactl unload-module {m}")


def qt_device_id(match: str):
    from PySide6.QtMultimedia import QMediaDevices
    for d in QMediaDevices.audioOutputs():
        did = bytes(d.id().data()).decode()
        if match in did or match in d.description():
            return did
    return None


def sink_targets() -> list[str]:
    """Sink name of every playing stream."""
    sinks = {l.split()[0]: l.split()[1] for l in sh("pactl list short sinks").splitlines()}
    out = []
    for line in sh("pactl list sink-inputs").splitlines():
        if line.strip().startswith("Sink:"):
            out.append(sinks.get(line.split(":")[1].strip()))
    return out
