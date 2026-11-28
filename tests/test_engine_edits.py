"""Audio edits in the engine: trim / normalize / gain / fades at decode time, cache invalidation,
editor preview (monitor only) and export.

Safe by construction, so it does NOT call require_no_user_instance() and can run while the
user's Soundboard is open: it builds Library + AudioEngine directly (no router, no
`soundboard_inject` sink, mic_enabled stays False), uses a temporary XDG_CONFIG_HOME, and sends
the monitor output only to a temporary null sink (`sbtest_e1`) that is unloaded at the end.
Every stream this process opens is checked to land on that null sink.
"""
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from array import array

from _util import NullSink, check, pump, qt_device_id, sh, summary, tone_ratio, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp(prefix="sb_e1_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")

from soundboard import audio_engine as ae  # noqa: E402  (sets QT_AUDIO_BACKEND first)
from soundboard.config import Library  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

SINK = "sbtest_e1"
SR = 48000


# ------------------------------------------------------------------ helpers
def gen(name: str, expr: str, secs: float, extra=()) -> str:
    """Stereo 48 kHz test file from an aevalsrc expression of t (same on both channels)."""
    path = os.path.join(tmp, name)
    expr = expr.replace(",", "\\,")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc={expr}|{expr}:s={SR}:d={secs}", *extra, path], check=True)
    return path


def sine(f, amp=0.5):
    return f"{amp}*sin(2*PI*{f}*t)"


def pcm(eng, sid) -> array:
    a = array("h")
    a.frombytes(bytes(eng._cache[sid].data.data()))
    return a


def peak(a) -> float:
    return max(abs(min(a)), abs(max(a))) / 32768.0 if len(a) else 0.0


def rms(a) -> float:
    return math.sqrt(sum(x * x for x in a) / len(a)) / 32768.0 if len(a) else 0.0


def goertzel(seg, f, sr=SR) -> float:
    k = 2 * math.cos(2 * math.pi * f / sr)
    a = b = 0.0
    for x in seg:
        a, b = x + k * a - b, a
    return (a * a + b * b - k * a * b) / max(1, len(seg)) ** 2


def left_ms(a, start_ms, end_ms):
    """Left channel samples of interleaved stereo PCM between two times (ms)."""
    return a[int(start_ms * SR / 1000) * 2:int(end_ms * SR / 1000) * 2:2]


def own_targets() -> list[str]:
    """Sink name of every playback stream opened by THIS process."""
    sinks = {ln.split()[0]: ln.split()[1] for ln in sh("pactl list short sinks").splitlines()}
    out, sink = [], None
    for line in sh("pactl list sink-inputs").splitlines() + ["Sink Input #end"]:
        s = line.strip()
        if s.startswith("Sink Input #"):
            sink = None
        elif s.startswith("Sink:"):
            sink = sinks.get(s.split(":", 1)[1].strip())
        elif s.startswith("application.process.id") and s.split("=", 1)[1].strip().strip('"') \
                == str(os.getpid()):
            out.append(sink)
    return out


seen_targets: list[str] = []


def note_targets():
    seen_targets.extend(own_targets())


class Recorder:
    def __init__(self, name):
        self.path = os.path.join(tmp, name + ".wav")
        self.proc = subprocess.Popen(
            ["parecord", "-d", f"{SINK}.monitor", "--format=s16le", "--rate=48000",
             "--channels=2", "--file-format=wav", "--latency-msec=20", self.path],
            stderr=subprocess.DEVNULL)
        pump(0.4)

    def stop(self) -> array:
        self.proc.send_signal(signal.SIGINT)
        self.proc.wait(5)
        with wave.open(self.path) as w:
            raw = w.readframes(w.getnframes())
        a = array("h")
        a.frombytes(raw)
        return a[0::2]                  # left channel


def active_region(mono, thr_ratio=0.02, win=480):
    """(start, end) sample indexes of the region louder than thr_ratio * loudest 10 ms window."""
    rmss = [rms(mono[i:i + win]) for i in range(0, len(mono) - win, win)]
    top = max(rmss) if rmss else 0
    idx = [i for i, r in enumerate(rmss) if r > top * thr_ratio]
    if not idx:
        return 0, 0
    return idx[0] * win, (idx[-1] + 1) * win


def _exc_of(fn):
    try:
        fn()
    except Exception as exc:
        return exc
    return None


def spin(pred, timeout: float) -> bool:
    """Run a real Qt event loop (no sleeps, unlike wait_for) until pred() or timeout: used for
    timings, since QProcess pipe I/O advances one event-loop turn at a time."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(1)
    poll.timeout.connect(lambda: pred() and loop.quit())
    QTimer.singleShot(int(timeout * 1000), loop.quit)
    poll.start()
    if not pred():
        loop.exec()
    poll.stop()
    return bool(pred())


def ffprobe(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,codec_name", "-of", "compact", path],
                         capture_output=True, text=True).stdout
    types = [ln.split("codec_type=")[1].split("|")[0] for ln in out.splitlines()
             if ln.startswith("stream|")]
    dur = [ln.split("duration=")[1] for ln in out.splitlines() if ln.startswith("format|")]
    return {"types": types, "duration": float(dur[0]) if dur and dur[0] != "N/A" else None}


rec = None
eng = None
try:
    # ------------------------------------------------------------------ test media
    tone = gen("tone_q.wav", sine(1000, 0.25), 3)               # 1 kHz, peak 0.25
    split = gen("split.wav", f"if(lt(t,1),{sine(440)},{sine(880)})", 3)   # 440 Hz 0-1 s, then 880
    quiet = gen("quiet.wav", sine(1000, 0.05), 2)
    loud = gen("loud.wav", sine(1000, 0.9), 2)
    long30 = gen("long30.mp3", sine(523, 0.3), 30, ["-c:a", "libmp3lame", "-q:a", "4"])
    mono = os.path.join(tmp, "mono.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc={sine(1000, 0.4)}:s=44100:d=2", mono], check=True)
    video = os.path.join(tmp, "clip.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x240:rate=25:duration=3", "-f", "lavfi", "-i",
                    f"aevalsrc={sine(660)}:s=48000:d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", video], check=True)
    sources = [tone, split, quiet, loud, long30, mono, video]
    stat0 = {p: (os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in sources}

    with NullSink(SINK):
        qa = QApplication(sys.argv)
        lib = Library(os.path.join(tmp, "cfg"))
        eng = ae.AudioEngine(lib)
        errors = []
        eng.error.connect(lambda sid, msg: errors.append((sid, msg)))
        dev = None
        wait_for(lambda: qt_device_id(SINK), 5)
        dev = qt_device_id(SINK)
        check("null sink visible to Qt", dev is not None, str(dev))
        if dev is None:
            raise SystemExit("no test sink")
        # Monitor -> null sink BEFORE any sound is added (prefetch never plays, but be strict).
        lib.update_settings(monitor_device=dev, monitor_enabled=True, monitor_volume=1.0,
                            mic_enabled=False, other_sounds_policy="overlap",
                            same_sound_policy="restart")
        check("mic disabled", lib.settings.mic_enabled is False)

        def add(path, **edits):
            sid = lib.add_sound(path).id
            if edits:
                lib.update_sound(sid, **edits)
            return sid

        def decoded(sid, timeout=15):
            return wait_for(lambda: eng.duration_ms(sid) is not None, timeout)

        # ------------------------------------------------------------ fast path (no regression)
        s_plain = add(tone)
        decoded(s_plain)
        m = eng._debug_stats()["decode_methods"].get(s_plain)
        check("unedited sound uses the fast QAudioDecoder path", m == "QAudioDecoder", str(m))
        check("unedited duration", abs(eng.duration_ms(s_plain) - 3000) <= 2, str(eng.duration_ms(s_plain)))
        base_peak = peak(pcm(eng, s_plain))
        check("unedited peak 0.25", abs(base_peak - 0.25) < 0.005, f"{base_peak:.4f}")

        # ------------------------------------------------------------ trim
        s_split = add(split)
        decoded(s_split)
        check("split file decoded unedited (3 s)", abs(eng.duration_ms(s_split) - 3000) <= 2)
        lib.update_sound(s_split, trim_start_ms=1000)
        check("edit invalidates the cached duration", eng.duration_ms(s_split) is None)
        check("edited sound re-decoded", decoded(s_split))
        m = eng._debug_stats()["decode_methods"].get(s_split)
        check("edited sound uses the ffmpeg edit path", m == "ffmpeg-edit", str(m))
        d = eng.duration_ms(s_split)
        check("trim start 1000: duration 2000 ms", abs(d - 2000) <= 2, f"{d} ms")
        a = pcm(eng, s_split)
        head = left_ms(a, 0, 100)
        g440, g880 = goertzel(head, 440), goertzel(head, 880)
        check("trimmed PCM starts with 880 Hz, no 440 Hz", g880 > 100 * g440, f"880/440={g880 / (g440 + 1e-12):.0f}")
        lib.update_sound(s_split, trim_start_ms=500, trim_end_ms=1500)
        decoded(s_split)
        a = pcm(eng, s_split)
        d = eng.duration_ms(s_split)
        check("trim 500..1500: duration 1000 ms", abs(d - 1000) <= 2, f"{d} ms")
        first, second = left_ms(a, 0, 450), left_ms(a, 550, 1000)
        check("trim 500..1500: 440 Hz then 880 Hz (cut at 1000 ms of the original)",
              goertzel(first, 440) > 100 * goertzel(first, 880)
              and goertzel(second, 880) > 100 * goertzel(second, 440))
        # exact cut position: the 440->880 switch must be at 500 ms of the edited clip
        sw = left_ms(a, 490, 500), left_ms(a, 501, 511)
        check("cut is sample accurate (switch at 500 ms ±1 ms)",
              goertzel(sw[0], 440) > goertzel(sw[0], 880) and goertzel(sw[1], 880) > goertzel(sw[1], 440))

        lib.update_sound(s_split, trim_start_ms=1000, trim_end_ms=None)
        decoded(s_split)
        r = Recorder("trim")
        eng.trigger(s_split)
        pump(0.5)
        note_targets()
        pump(1.9)
        mono_rec = r.stop()
        r440, r880 = tone_ratio(r.path, 440), tone_ratio(r.path, 880)
        check("recording of trimmed sound: 880 Hz present", r880 > 50, f"ratio={r880:.0f}")
        check("recording of trimmed sound: 440 Hz absent", r440 < 5, f"ratio={r440:.1f}")
        s0, s1 = active_region(mono_rec)
        check("recorded length ≈ edited 2000 ms", abs((s1 - s0) / SR * 1000 - 2000) < 40,
              f"{(s1 - s0) / SR * 1000:.0f} ms")

        # ------------------------------------------------------------ fades
        s_fade = add(tone, fade_in_ms=500, fade_out_ms=500)
        decoded(s_fade)
        a = pcm(eng, s_fade)
        mid = rms(left_ms(a, 1400, 1600))
        f_in, f_out = rms(left_ms(a, 0, 50)), rms(left_ms(a, 2950, 3000))
        check("fade in: first 50 ms much quieter than the middle", f_in < 0.1 * mid, f"{f_in:.4f} vs {mid:.4f}")
        check("fade out: last 50 ms much quieter than the middle", f_out < 0.1 * mid, f"{f_out:.4f} vs {mid:.4f}")
        half_in = rms(left_ms(a, 240, 260))
        check("fade in is linear (half amplitude at 250 ms)", abs(half_in / mid - 0.5) < 0.05,
              f"{half_in / mid:.3f}")
        check("fades keep the length", abs(eng.duration_ms(s_fade) - 3000) <= 2)
        check("fades without normalize: one ffmpeg pass (file length known)",
              eng._debug_stats()["decode_passes"].get(s_fade) == ["single"],
              str(eng._debug_stats()["decode_passes"].get(s_fade)))
        check("fade out reaches silence at the very end", peak(left_ms(a, 2995, 3000)) < 0.003)
        r = Recorder("fade")
        eng.trigger(s_fade)
        pump(3.3)
        m_rec = r.stop()
        s0, s1 = active_region(m_rec, 0.005)
        mid_r = rms(m_rec[(s0 + s1) // 2 - 2400:(s0 + s1) // 2 + 2400])
        in_r, out_r = rms(m_rec[s0:s0 + 2400]), rms(m_rec[s1 - 2400:s1])
        check("recorded envelope rises (first 50 ms << middle)", in_r < 0.2 * mid_r, f"{in_r:.4f}/{mid_r:.4f}")
        check("recorded envelope falls (last 50 ms << middle)", out_r < 0.2 * mid_r, f"{out_r:.4f}/{mid_r:.4f}")
        lib.update_sound(s_fade, fade_in_ms=30000, fade_out_ms=30000)   # longer than the clip
        decoded(s_fade)
        a = pcm(eng, s_fade)
        p_center = peak(left_ms(a, 1490, 1510))
        check("fades clamped to half the clip each (full level at the center)",
              abs(p_center - 0.25) < 0.01 and rms(left_ms(a, 0, 50)) < 0.01, f"center peak {p_center:.3f}")

        # ------------------------------------------------------------ gain / normalize / clipping
        s_gain = add(tone, gain_db=6.0)
        decoded(s_gain)
        g = peak(pcm(eng, s_gain)) / base_peak
        check("+6 dB doubles the peak (PCM)", abs(g - 1.995) < 0.02, f"x{g:.3f}")
        r = Recorder("gain")
        eng.trigger(s_plain)
        pump(3.6)
        eng.trigger(s_gain)
        pump(3.3)
        m_rec = r.stop()
        half = len(m_rec) // 2
        p1 = max(abs(x) for x in m_rec[:half]) / 32768
        p2 = max(abs(x) for x in m_rec[half:]) / 32768
        check("+6 dB doubles the recorded peak", p1 > 0 and abs(p2 / p1 - 1.995) < 0.05,
              f"{p1:.3f} -> {p2:.3f} (x{p2 / max(p1, 1e-9):.3f})")

        s_norm = add(quiet, normalize=True)
        decoded(s_norm)
        pn = peak(pcm(eng, s_norm))
        check("normalize uses two passes (peak first)",
              eng._debug_stats()["decode_passes"].get(s_norm) == ["trim", "post"],
              str(eng._debug_stats()["decode_passes"].get(s_norm)))
        check("normalize: quiet tone peak -> -1 dBFS", abs(20 * math.log10(pn) + 1.0) < 0.05,
              f"{20 * math.log10(pn):.3f} dBFS")
        lib.update_sound(s_norm, gain_db=-6.0)
        decoded(s_norm)
        pn = peak(pcm(eng, s_norm))
        check("normalize then gain -6 dB -> -7 dBFS", abs(20 * math.log10(pn) + 7.0) < 0.05,
              f"{20 * math.log10(pn):.3f} dBFS")

        s_loud = add(loud, gain_db=12.0)
        decoded(s_loud)
        a = pcm(eng, s_loud)
        pl = peak(a)
        clipped = sum(1 for x in a if x >= 32767 or x <= -32768)
        check("gain past 0 dBFS is limited, not clipped", pl <= 0.95 and clipped == 0,
              f"peak {pl:.3f}, {clipped} clipped samples")
        check("limiter keeps the length", abs(eng.duration_ms(s_loud) - 2000) <= 2)
        check("limited sound is still loud", rms(left_ms(a, 500, 1500)) > 0.6)

        s_mono_plain = add(mono)
        s_mono_edit = add(mono, trim_start_ms=10)
        decoded(s_mono_plain)
        decoded(s_mono_edit)
        pm1, pm2 = peak(pcm(eng, s_mono_plain)), peak(pcm(eng, s_mono_edit))
        check("mono file: edit path keeps the fast-path level", abs(pm1 - pm2) < 0.01, f"{pm1:.3f} / {pm2:.3f}")

        # ------------------------------------------------------------ invalidation & running voices
        s_inv = add(long30)
        decoded(s_inv, 20)
        eng.trigger(s_inv)
        pump(0.3)
        old = eng._cache[s_inv].data
        lib.update_sound(s_inv, gain_db=-3.0)
        check("edit while playing: voice keeps playing the old audio", eng.is_playing(s_inv))
        decoded(s_inv, 20)
        check("edit re-decodes to new PCM", eng._cache[s_inv].data is not old
              and eng._debug_stats()["decode_methods"].get(s_inv) == "ffmpeg-edit")
        eng.stop(s_inv)
        lib.update_sound(s_inv, gain_db=0.0)
        decoded(s_inv, 20)
        check("resetting all edits returns to the fast path",
              eng._debug_stats()["decode_methods"].get(s_inv) == "QAudioDecoder")

        # ------------------------------------------------------------ timing: 30 s sound
        t0 = time.perf_counter()
        lib.update_sound(s_inv, trim_start_ms=2000, trim_end_ms=28000, normalize=True, gain_db=2.0,
                         fade_in_ms=500, fade_out_ms=1000)
        spin(lambda: eng.duration_ms(s_inv) is not None, 20)
        t_edit = (time.perf_counter() - t0) * 1000
        d = eng.duration_ms(s_inv)
        check("30 s mp3 edited: duration 26000 ms", abs(d - 26000) <= 3, f"{d} ms")
        print(f"INFO edited decode of a 30 s mp3 (trim+normalize+gain+fades): {t_edit:.0f} ms")
        full = {"trim_start_ms": 0, "trim_end_ms": None, "fade_in_ms": 1000, "fade_out_ms": 1000,
                "gain_db": 3.0, "normalize": True}
        job = ae._EditedDecodeJob("", long30, ae.normalize_edits(full))
        job.start()
        spin(lambda: job.data is not None or job.error_message, 20)
        print(f"INFO edited decode of the whole 30 s mp3 (normalize+gain+fades): "
              f"pass1 {job.timings.get('pass1_ms', 0):.0f} ms, total {job.timings.get('total_ms', 0):.0f} ms")
        t0 = time.perf_counter()
        lib.update_sound(s_inv, normalize=False)
        spin(lambda: eng.duration_ms(s_inv) is not None, 20)
        print(f"INFO edited decode of a 30 s mp3 (trim+gain+fades, no normalize): "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms, passes "
              f"{eng._debug_stats()['decode_passes'].get(s_inv)}")
        t0 = time.perf_counter()
        lib.update_sound(s_inv, trim_start_ms=0, trim_end_ms=None)
        spin(lambda: eng.duration_ms(s_inv) is not None, 20)
        print(f"INFO edited decode of a 30 s mp3 (gain+fades to the file end, length known): "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms, passes "
              f"{eng._debug_stats()['decode_passes'].get(s_inv)}")
        a = pcm(eng, s_inv)
        check("mp3 fade-out to the file end ends in silence", peak(a[-200:]) < 0.003 and
              abs(eng.duration_ms(s_inv) - 30000) <= 30, f"{peak(a[-200:]):.4f} {eng.duration_ms(s_inv)} ms")
        # a wrong length hint (file replaced, ...) is detected and redone in two passes
        job = ae._EditedDecodeJob("", tone, ae.normalize_edits({"fade_out_ms": 300}), source_frames=SR * 5)
        job.start()
        spin(lambda: job.data is not None or job.error_message, 10)
        a = array("h"); a.frombytes(bytes(job.data.data()))
        check("wrong length hint: falls back to two passes, fade-out still exact",
              job.passes == ["single", "trim", "post"] and len(a) // 2 == 3 * SR
              and peak(a[-96:]) < 0.003 and abs(peak(left_ms(a, 2600, 2690)) - 0.25) < 0.01,
              f"{job.passes} {len(a) // 2} {peak(a[-96:]):.4f}")
        lib.update_sound(s_inv, trim_start_ms=0, trim_end_ms=None, normalize=False, gain_db=0.0,
                         fade_in_ms=0, fade_out_ms=0)
        t0 = time.perf_counter()
        spin(lambda: eng.duration_ms(s_inv) is not None, 20)
        print(f"INFO fast-path decode of the same 30 s mp3: {(time.perf_counter() - t0) * 1000:.0f} ms")

        # ------------------------------------------------------------ preview
        positions, stopped, failed = [], [], []
        eng.preview_position.connect(positions.append)
        eng.preview_stopped.connect(lambda: stopped.append(time.monotonic()))
        eng.preview_failed.connect(failed.append)
        errors.clear()

        r = Recorder("preview")
        t0 = time.perf_counter()
        eng.preview(split, {"trim_start_ms": 1000, "gain_db": 0.0}, start_ms=500)
        spin(lambda: eng._pv_t0 is not None, 5)
        print(f"INFO preview start (edits match a library sound: its cached PCM is reused): "
              f"{eng.preview_latencies_ms[-1] if eng.preview_latencies_ms else -1:.0f} ms")
        pump(0.3)
        check("preview not in playing_ids", not eng.playing_ids() and eng.is_previewing())
        note_targets()
        tg = own_targets()
        check("preview stream on the null sink only", tg == [SINK], str(tg))
        check("preview_stopped emitted at the end", wait_for(lambda: stopped, 4))
        rec_m = r.stop()
        r440, r880 = tone_ratio(r.path, 440), tone_ratio(r.path, 880)
        check("preview plays the edited content (880 present, 440 absent)", r880 > 50 and r440 < 5,
              f"880:{r880:.0f} 440:{r440:.1f}")
        s0, s1 = active_region(rec_m)
        check("preview from start_ms=500 of the edited clip plays 1500 ms",
              abs((s1 - s0) / SR * 1000 - 1500) < 40, f"{(s1 - s0) / SR * 1000:.0f} ms")
        check("positions start at trim_start + start_ms (original timeline)",
              positions and abs(positions[0] - 1500) <= 1, str(positions[:3]))
        check("positions are monotonic", all(b >= a for a, b in zip(positions, positions[1:])))
        check("positions end at the clip end (3000 ms)", positions and positions[-1] == 3000, str(positions[-3:]))
        rate = len(positions) / 1.5
        check("positions ~30 per second", 20 <= rate <= 45, f"{len(positions)} in 1.5 s")
        check("exactly one preview_stopped", len(stopped) == 1, str(len(stopped)))
        check("no preview errors", not failed and not errors, str(failed + errors))

        # cached PCM: same edits, other start -> no decode, fast start
        positions.clear(); stopped.clear()
        jobs_before = eng._debug_stats()["preview_job"]
        eng.preview(split, {"trim_start_ms": 1000}, start_ms=0)
        check("same edits reuse the decoded PCM (no decode job)", not eng._debug_stats()["preview_job"]
              and not jobs_before)
        spin(lambda: eng._pv_t0 is not None, 2)
        print(f"INFO preview start with cached PCM: {eng.preview_latencies_ms[-1]:.0f} ms")
        pump(0.5)
        # stop_preview
        eng.stop_preview()
        check("stop_preview emits preview_stopped", len(stopped) == 1)
        check("stop_preview ends the stream", wait_for(lambda: eng._debug_stats()["preview_sinks"] == 0
                                                         and not own_targets(), 2), str(own_targets()))
        n = len(positions)
        pump(0.3)
        check("no positions after stop", len(positions) == n)
        check("positions in original timeline from trim_start", positions[0] == 1000, str(positions[:2]))

        eng.stop_preview()
        eng.preview(long30, {"trim_start_ms": 5000, "normalize": True, "fade_in_ms": 200}, start_ms=0)
        spin(lambda: eng._pv_t0 is not None, 10)
        print(f"INFO preview start (fresh decode of the 30 s mp3, normalize+trim+fade, 2 passes): "
              f"{eng.preview_latencies_ms[-1]:.0f} ms")
        eng.stop_preview()
        eng.preview(long30, {"trim_start_ms": 5000, "gain_db": 4.0, "fade_out_ms": 2000}, start_ms=0)
        spin(lambda: eng._pv_t0 is not None, 10)
        print(f"INFO preview start (fresh decode of the 30 s mp3, trim+gain+fade-out, 1 pass): "
              f"{eng.preview_latencies_ms[-1]:.0f} ms")
        eng.stop_preview()

        # rapid repeated preview() (dragging a handle): one stream, stale decodes cancelled
        starts = []
        orig_start = ae._EditedDecodeJob.start

        def counting_start(self):
            starts.append(self.edits["gain_db"])
            return orig_start(self)
        ae._EditedDecodeJob.start = counting_start
        stopped.clear()
        for i in range(25):
            eng.preview(long30, {"gain_db": -float(i % 10) - 1.0, "fade_in_ms": 10 * i}, start_ms=1000 + i)
            pump(0.012)
        last_edits = {"gain_db": -10.0, "fade_in_ms": 250}
        eng.preview(long30, last_edits, start_ms=2000)
        check("rapid previews: plays the latest request", wait_for(
            lambda: eng._pv_t0 is not None and eng._pv_base_ms == 2000, 10))
        pump(0.5)
        note_targets()
        tg = own_targets()
        st = eng._debug_stats()
        check("rapid previews leave exactly one stream", tg == [SINK] and st["preview_sinks"] == 1,
              f"{tg} {st['preview_sinks']}")
        check("rapid previews: stale decodes skipped/cancelled", len(starts) <= 6, f"{len(starts)} decodes for 26 calls")
        check("replacing a preview does not emit preview_stopped", not stopped)
        ae._EditedDecodeJob.start = orig_start

        # preview with the monitor disabled still plays (on the monitor device)
        eng.stop_preview()
        lib.update_settings(monitor_enabled=False)
        r = Recorder("prev_nomon")
        eng.preview(split, {"trim_start_ms": 1000}, start_ms=0)
        pump(0.6)
        note_targets()
        pump(0.6)
        eng.stop_preview()
        pump(0.2)
        r.stop()
        rr = tone_ratio(r.path, 880)
        check("monitor disabled: preview still plays on the monitor device", rr > 50, f"ratio={rr:.0f}")
        lib.update_settings(monitor_enabled=True)

        # stop_all stops the preview too; start_ms beyond the end -> immediate stop
        stopped.clear()
        eng.preview(tone, {"trim_end_ms": 1000})
        pump(0.3)
        eng.stop_all()
        check("stop_all stops the preview", stopped and wait_for(lambda: not own_targets(), 2))
        stopped.clear(); positions.clear()
        eng.preview(tone, {"trim_end_ms": 1000}, start_ms=5000)
        check("start_ms past the end: stops at once", wait_for(lambda: stopped, 1) and positions[-1] == 1000,
              str(positions))
        failed.clear()
        eng.preview(tone, {"trim_start_ms": 900, "trim_end_ms": 920})
        check("invalid edits -> preview_failed (Italian)", failed and "almeno" in failed[0], str(failed))
        eng.preview(os.path.join(tmp, "missing.wav"), {})
        check("missing file -> preview_failed", wait_for(lambda: len(failed) >= 2, 2) and "non trovato" in failed[-1],
              str(failed))
        failed.clear()
        eng.preview(tone, {"trim_start_ms": float("inf")})
        eng.preview(tone, {"fade_in_ms": float("-inf")})
        eng.preview(tone, {}, start_ms=float("inf"))
        check("infinite edit values / start_ms -> preview_failed (no OverflowError)", len(failed) == 3,
              str(failed))
        check("normalize_edits rejects inf with ValueError",
              all(isinstance(_exc_of(lambda k=k: ae.normalize_edits({k: float("inf")})), ValueError)
                  for k in ("trim_start_ms", "trim_end_ms", "fade_in_ms", "fade_out_ms")))

        # ------------------------------------------------------------ export
        exports = []
        eng.export_finished.connect(lambda dest, err: exports.append((dest, err)))
        outdir = os.path.join(tmp, "out")
        os.mkdir(outdir)
        ed = {"trim_start_ms": 500, "trim_end_ms": 2500, "fade_in_ms": 100, "fade_out_ms": 100, "gain_db": 3.0}
        for ext in (".mp3", ".ogg", ".opus", ".wav", ".flac", ".m4a"):
            dest = os.path.join(outdir, "split_edit" + ext)
            exports.clear()
            t0 = time.perf_counter()
            eng.export_edited(split, ed, dest)
            ok = wait_for(lambda: exports, 20)
            ms = (time.perf_counter() - t0) * 1000
            err = exports[0][1] if exports else "timeout"
            info = ffprobe(dest) if os.path.exists(dest) else {}
            dur = info.get("duration")
            check(f"export {ext}: ffprobe reads it, duration 2.000 s ±30 ms, audio only",
                  ok and err == "" and dur is not None and abs(dur - 2.0) <= 0.03
                  and info.get("types") == ["audio"], f"{err!r} {info} {ms:.0f} ms")
        check("no .part files left", not [f for f in os.listdir(outdir) if f.endswith(".part")],
              str(os.listdir(outdir)))
        # exported content = edited content (wav, decode and compare level/trim)
        w = array("h")
        w.frombytes(subprocess.run(["ffmpeg", "-v", "error", "-i", os.path.join(outdir, "split_edit.wav"),
                                    "-f", "s16le", "-"], capture_output=True).stdout)
        seg = left_ms(w, 200, 450)
        pk = peak(seg)
        check("exported wav: trimmed (440 Hz first) and +3 dB", goertzel(seg, 440) > 100 * goertzel(seg, 880)
              and abs(pk - 0.5 * 10 ** (3 / 20)) < 0.01, f"peak {pk:.3f}")

        for ext in (".m4a", ".mp3"):
            dest = os.path.join(outdir, "video_audio" + ext)
            exports.clear()
            eng.export_edited(video, {"trim_start_ms": 1000}, dest)
            wait_for(lambda: exports, 20)
            info = ffprobe(dest) if os.path.exists(dest) else {}
            check(f"export from video {ext}: audio only, 2 s", exports and exports[0][1] == ""
                  and info.get("types") == ["audio"] and abs((info.get("duration") or 0) - 2.0) <= 0.05,
                  f"{exports} {info}")

        exports.clear()
        eng.export_edited(split, ed, split)
        wait_for(lambda: exports, 3)
        check("export over the source is refused", exports and exports[0][1] and "originale" in exports[0][1],
              str(exports))
        link = os.path.join(outdir, "link.wav")
        os.symlink(split, link)
        exports.clear()
        eng.export_edited(split, ed, link)
        wait_for(lambda: exports, 3)
        check("export over a symlink to the source is refused", exports and exports[0][1], str(exports))
        exports.clear()
        eng.export_edited(split, ed, os.path.join(outdir, "x.xyz"))
        wait_for(lambda: exports, 3)
        check("unknown extension refused (Italian)", exports and "non supportato" in exports[0][1], str(exports))
        existing = os.path.join(outdir, "existing.ogg")
        with open(existing, "w") as f:
            f.write("old")
        exports.clear()
        eng.export_edited(split, ed, existing)
        wait_for(lambda: exports, 20)
        check("export overwrites the dest the caller chose", exports and exports[0][1] == ""
              and ffprobe(existing).get("types") == ["audio"], str(exports))
        exports.clear()
        eng.export_edited(tone, {"gain_db": 6.0}, os.path.join(outdir, "from_cache.wav"))
        check("export reuses cached edited PCM", eng._exports and next(iter(eng._exports.values()))._decode is None)
        wait_for(lambda: exports, 20)
        check("export from cache ok", exports and exports[0][1] == "", str(exports))
        exports.clear()
        eng.export_edited(tone, {"trim_start_ms": float("inf")}, os.path.join(outdir, "inf.wav"))
        check("export with infinite trim -> export_finished with an error",
              wait_for(lambda: exports, 3) and exports[0][1], str(exports))
        exports.clear()
        eng.export_edited(tone, 5, os.path.join(outdir, "nondict.wav"))
        check("export with non-dict edits -> export_finished with an error (no TypeError)",
              wait_for(lambda: exports, 3) and exports[0][1]
              and not os.path.exists(os.path.join(outdir, "nondict.wav")), str(exports))

        # ------------------------------------------------------------ _LoopDevice (no buffer export)
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Signal
        pattern = bytes((i * 7 + 3) & 0xFF for i in range(10007))
        shared = QByteArray(pattern)
        holder = QBuffer()
        holder.setData(shared)                      # e.g. a non-loop voice / the preview
        d1 = ae._LoopDevice(shared)
        d2 = ae._LoopDevice(shared)
        d1.open(QIODevice.OpenModeFlag.ReadOnly)
        check("_LoopDevice does not detach a shared QByteArray", shared.isSharedWith(holder.data()))
        del holder
        got = b"".join(d1.readData(n) for n in (5, 4096, 10007, 3, 25000, 7, 30032))
        want = (pattern * 10)[:len(got)]
        check("_LoopDevice wraps byte-exactly across passes", got == want and d1.passes == 6,
              f"len={len(got)} passes={d1.passes}")
        d1.looping = False
        rest = d1.read(1 << 20).data()
        check("_LoopDevice: looping off finishes the current pass, then end of data",
              len(rest) == 7 * len(pattern) - len(got) and rest == (pattern * 10)[len(got):7 * len(pattern)]
              and d1._pos == len(pattern) and d1.atEnd() and d1.bytesAvailable() == 0
              and d1.readData(10) == b"", f"rest={len(rest)} pos={d1._pos}")
        d1.close(); d2.close()

        # ------------------------------------------------------------ loop off -> on during a pass
        lw = ae._PlaybackWorker(set())
        ldev = ae._LoopDevice(QByteArray(pattern))
        ldev.open(QIODevice.OpenModeFlag.ReadOnly)
        lbuf = QBuffer()
        lbuf.setData(QByteArray(pattern))
        lw._entries[(7, ae.KIND_MONITOR)] = ae._SinkEntry(7, ae.KIND_MONITOR, None, ldev, 1.0, None, True)
        lw._entries[(7, ae.KIND_MIC)] = ae._SinkEntry(7, ae.KIND_MIC, None, lbuf, 1.0, None, False)
        ldev.readData(4000)
        lw.set_loop(7, False)
        off_ok = not ldev.looping and lw._entries[(7, ae.KIND_MONITOR)].deadline is not None
        lw.set_loop(7, True)
        e_mon, e_mic = lw._entries[(7, ae.KIND_MONITOR)], lw._entries[(7, ae.KIND_MIC)]
        got = ldev.readData(20000)
        check("set_loop off then on before the pass ends: keeps looping (worker)",
              off_ok and ldev.looping and e_mon.looping and e_mon.deadline is None
              and len(got) == 20000 and ldev.passes == 2 and not ldev.atEnd(),
              f"looping={ldev.looping} passes={ldev.passes} deadline={e_mon.deadline}")
        check("set_loop on leaves a voice started without loop alone",
              not e_mic.looping and e_mic.deadline is not None)
        lw._entries.clear()
        ldev.close()
        lw.deleteLater()

        short = gen("short_loop.wav", sine(440, 0.3), 0.6)
        s_loop = add(short)
        lib.update_sound(s_loop, loop=True)
        decoded(s_loop)
        eng.trigger(s_loop)
        wait_for(lambda: eng.is_playing(s_loop), 3)
        pump(0.15)
        lib.update_sound(s_loop, loop=False)
        pump(0.05)
        lib.update_sound(s_loop, loop=True)
        pump(1.6)
        check("loop turned off and on again during a pass keeps looping", eng.is_playing(s_loop))
        lib.update_sound(s_loop, loop=False)
        check("loop off: the voice ends after its current pass",
              wait_for(lambda: not eng.is_playing(s_loop), 3))

        # ------------------------------------------------------------ sink start failure: error first
        class _FailSink(QObject):
            stateChanged = Signal()

            def __init__(self, *_a, **_k):
                super().__init__(_k.get("parent") or (_a[2] if len(_a) > 2 else None))

            def setBufferSize(self, n): pass
            def setVolume(self, v): pass
            def start(self, io): pass
            def stop(self): pass
            def error(self): return ae.QtAudio.Error.OpenError
            def state(self): return ae.QtAudio.State.StoppedState

        order = []
        worker = ae._PlaybackWorker(set())
        worker.sink_error.connect(lambda vid, msg: order.append(("error", vid)))
        worker.sink_ended.connect(lambda vid, kind: order.append(("ended", vid)))
        real_sink = ae.QAudioSink
        ae.QAudioSink = _FailSink
        try:
            worker.start_sink(424242, ae.KIND_MONITOR, {"data": QByteArray(b"\0" * 400),
                                                        "device": ae.QAudioDevice(), "gain": 1.0})
        finally:
            ae.QAudioSink = real_sink
            worker._watchdog.stop()
        check("failed sink start: sink_error before sink_ended",
              order == [("error", 424242), ("ended", 424242)] and not worker._entries, str(order))
        worker.deleteLater()

        # ------------------------------------------------------------ safety / cleanup
        check("source files unchanged (mtime and size)",
              all((os.stat(p).st_mtime_ns, os.stat(p).st_size) == stat0[p] for p in sources))
        check("streams seen during the test", len(seen_targets) >= 3, str(seen_targets))
        check("every stream of this process went to the null sink", set(seen_targets) == {SINK},
              str(set(seen_targets)))
        check("no engine errors (preview failures go to preview_failed only)", not errors, str(errors))
        eng.shutdown()
        eng = None
        pump(0.3)
finally:
    if eng is not None:
        try:
            eng.shutdown()
        except Exception:
            pass
    shutil.rmtree(tmp, ignore_errors=True)

left = sh("pactl list short modules | grep sbtest").strip()
check("no sbtest modules left", not left, left)
sys.exit(summary())
