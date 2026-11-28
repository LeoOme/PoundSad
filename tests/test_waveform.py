"""WaveformLoader: bucket count, value range, silence, short/long files, cancel/replace, errors,
GUI responsiveness while loading a 10-minute video.

Safe by construction (no audio output, no PipeWire modules, no app instance), so it does NOT
call require_no_user_instance() and can run while the user's Soundboard is open.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

from _util import check, summary

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402

from soundboard.waveform import WAVEFORM_BUCKETS, WaveformLoader  # noqa: E402

app = QCoreApplication(sys.argv)
tmp = tempfile.mkdtemp(prefix="sb_wave_")


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def spin(pred, timeout: float, gaps: list | None = None) -> bool:
    """Real event loop until pred() or timeout; records the longest gaps between 2 ms ticks."""
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(2)
    last = [time.perf_counter()]

    def tick():
        now = time.perf_counter()
        if gaps is not None:
            gaps.append(now - last[0])
        last[0] = now
        if pred():
            loop.quit()
    poll.timeout.connect(tick)
    QTimer.singleShot(int(timeout * 1000), loop.quit)
    poll.start()
    if not pred():
        loop.exec()
    poll.stop()
    return bool(pred())


class Catcher:
    def __init__(self, loader):
        self.ready, self.failed = [], []
        loader.ready.connect(lambda p, d: self.ready.append((p, d)))
        loader.failed.connect(self.failed.append)

    def any(self):
        return bool(self.ready or self.failed)


try:
    gapped = os.path.join(tmp, "gapped.wav")      # 0.5 sine, silent between 1 s and 2 s
    ff("-f", "lavfi", "-i", "aevalsrc=if(between(t\\,1\\,2)\\,0\\,0.5*sin(2*PI*1000*t)):s=44100:d=3", gapped)
    short = os.path.join(tmp, "short.ogg")
    ff("-f", "lavfi", "-i", "aevalsrc=0.8*sin(2*PI*300*t):s=48000:d=0.1", "-c:a", "libvorbis", short)
    video = os.path.join(tmp, "long.mp4")
    t0 = time.perf_counter()
    ff("-f", "lavfi", "-i", "testsrc=size=160x120:rate=5:duration=600", "-f", "lavfi", "-i",
       "aevalsrc=0.3*sin(2*PI*440*t):s=48000:d=600", "-c:v", "libx264", "-preset", "ultrafast",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", video)
    print(f"INFO generated the 10-minute test video in {time.perf_counter() - t0:.1f} s")
    mute = os.path.join(tmp, "muto.mp4")
    ff("-f", "lavfi", "-i", "testsrc=size=160x120:rate=5:duration=1", "-c:v", "libx264",
       "-pix_fmt", "yuv420p", mute)
    junk = os.path.join(tmp, "rotto.mp3")
    with open(junk, "w") as f:
        f.write("questo non è audio\n" * 100)
    stat0 = {p: (os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in (gapped, short, video)}

    w = WaveformLoader()
    c = Catcher(w)

    # ------------------------------------------------------------ basic shape / values
    w.load(gapped)
    spin(c.any, 10)
    ok = bool(c.ready)
    check("gapped.wav loads", ok, str(c.failed))
    if ok:
        peaks, dur = c.ready[0]
        check("bucket count = 2000", len(peaks) == WAVEFORM_BUCKETS == 2000, str(len(peaks)))
        check("duration 3000 ms", abs(dur - 3000) <= 2, str(dur))
        check("values are (min, max) floats in -1..1 with min <= max",
              all(isinstance(a, float) and isinstance(b, float) and -1.0 <= a <= b <= 1.0 for a, b in peaks))
        silent = peaks[700:1300]                 # 1.05 s .. 1.95 s
        loud = peaks[50:600]
        check("silent region gives near-zero peaks", max(max(abs(a), abs(b)) for a, b in silent) < 0.01,
              f"{max(max(abs(a), abs(b)) for a, b in silent):.4f}")
        check("loud region peaks ≈ ±0.5", all(0.45 < b < 0.56 and -0.56 < a < -0.45 for a, b in loud),
              f"{min(b for a, b in loud):.3f}..{max(b for a, b in loud):.3f}")

    # ------------------------------------------------------------ short file
    c.ready.clear(); c.failed.clear()
    w.load(short)
    spin(c.any, 10)
    check("100 ms file: still exactly 2000 buckets", c.ready and len(c.ready[0][0]) == 2000
          and abs(c.ready[0][1] - 100) <= 10, str(c.ready[0][1] if c.ready else c.failed))

    # ------------------------------------------------------------ 10-minute video: speed + GUI
    c.ready.clear(); c.failed.clear()
    gaps = []
    t0 = time.perf_counter()
    w.load(video)
    spin(c.any, 30, gaps)
    t_load = time.perf_counter() - t0
    max_gap = max(gaps) * 1000 if gaps else 0
    print(f"INFO 10-minute video waveform: {t_load * 1000:.0f} ms, longest event-loop stall {max_gap:.1f} ms")
    check("10-minute video: 2000 buckets, 600 s", c.ready and len(c.ready[0][0]) == 2000
          and abs(c.ready[0][1] - 600000) <= 50, str(c.ready[0][1] if c.ready else c.failed))
    check("10-minute video loads fast (< 3 s)", t_load < 3.0, f"{t_load:.2f} s")
    check("GUI never blocked > 50 ms while loading", max_gap < 50, f"{max_gap:.1f} ms")
    if c.ready:
        peaks = c.ready[0][0]
        check("long file values ≈ ±0.3", all(0.25 < b < 0.36 for a, b in peaks[10:-10]),
              f"{min(b for a, b in peaks[10:-10]):.3f}..{max(b for a, b in peaks[10:-10]):.3f}")

    # ------------------------------------------------------------ cancel / replace
    c.ready.clear(); c.failed.clear()
    w.load(video)
    spin(lambda: False, 0.1)
    w.cancel()
    spin(c.any, 1.5)
    check("cancel(): no signal afterwards", not c.any() and not w.is_loading())
    w.load(video)
    spin(lambda: False, 0.05)
    w.load(gapped)                    # replaces the running load
    spin(c.any, 10)
    spin(lambda: False, 1.0)
    check("load() replaces a running load: only the newest result",
          len(c.ready) == 1 and not c.failed and abs(c.ready[0][1] - 3000) <= 2,
          str([d for _, d in c.ready]) + str(c.failed))

    # ------------------------------------------------------------ errors (Italian)
    for path, word in ((os.path.join(tmp, "manca.wav"), "non trovato"), (junk, "forma d'onda"),
                       (mute, "non contiene")):
        c.ready.clear(); c.failed.clear()
        w.load(path)
        spin(c.any, 10)
        check(f"error for {os.path.basename(path)}: {word!r}", c.failed and word in c.failed[0] and not c.ready,
              str(c.failed))

    check("source files unchanged", all((os.stat(p).st_mtime_ns, os.stat(p).st_size) == stat0[p]
                                        for p in stat0))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
sys.exit(summary())
