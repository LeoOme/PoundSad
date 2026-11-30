"""Pitch, speed, reverse and effects in the engine (docs/PLAN.md, step 1: R1-R4, R6).

Measured on real decoded PCM: the clips are decoded by the engine's own ffmpeg job
(``_EditedDecodeJob``, the same job playback and the editor preview decode with: preview is
covered by test_engine_edits.py) and exported with ``AudioEngine.export_edited``. Nothing is played, no
audio device or PipeWire node is used: safe while PoundSad is open.
"""
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from array import array

from _util import check, summary, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp(prefix="sb_fx_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")

from soundboard import audio_engine as ae  # noqa: E402  (sets the audio env vars first)
from soundboard.config import EDIT_DEFAULTS, EFFECTS, Library  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)
SR = 48000


# ------------------------------------------------------------------ helpers
def gen(name: str, expr: str, secs: float) -> str:
    path = os.path.join(tmp, name)
    expr = expr.replace(",", "\\,")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc={expr}|{expr}:s=44100:d={secs}", path], check=True)
    return path


def decode(path, **edits):
    """(PCM array, job) for path decoded with edits (unset fields = no edit)."""
    e = ae.normalize_edits({**EDIT_DEFAULTS, **edits})
    job = ae._EditedDecodeJob("t", path, e)
    job.start()
    wait_for(lambda: job.data is not None or job.error_message is not None, 60)
    a = array("h")
    if job.data is not None:
        a.frombytes(bytes(job.data.data()))
    return a, job


def secs(a) -> float:
    return len(a) / 2 / SR


def left(a, t0=None, t1=None):
    n = len(a) // 2
    i0 = 0 if t0 is None else int(t0 * SR)
    i1 = n if t1 is None else min(n, int(t1 * SR))
    return a[i0 * 2:i1 * 2:2]


def power(seg, f) -> float:
    k = 2 * math.cos(2 * math.pi * f / SR)
    s1 = s2 = 0.0
    for x in seg:
        s1, s2 = x + k * s1 - s2, s1
    return (s1 * s1 + s2 * s2 - k * s1 * s2) / max(1, len(seg)) ** 2


def dominant(seg, candidates) -> float:
    return max(candidates, key=lambda f: power(seg, f))


def peak(a) -> float:
    return max(abs(min(a)), abs(max(a))) / 32768.0 if len(a) else 0.0


def rms_diff(a, b) -> float:
    n = min(len(a), len(b))
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(0, n, 7)) / max(1, n // 7)) / 32768.0


CANDS = [110, 220, 330, 440, 523.25, 587.33, 659.26, 880, 1320, 1760]
tone = gen("tone440.wav", "0.5*sin(2*PI*440*t)", 1.0)
# 300 Hz then 1500 Hz: tells forwards from backwards
steps = gen("steps.wav", "0.5*sin(2*PI*if(lt(t,0.5),300,1500)*t)", 1.0)
# a "voice-like" mix with a pulse, so echoes and filters have something to change
voice = gen("voice.wav", "0.35*sin(2*PI*180*t)*(0.6+0.4*sin(2*PI*3*t))+0.15*sin(2*PI*1200*t)"
            "+0.3*lt(mod(t,0.5),0.04)*sin(2*PI*700*t)", 2.0)

print("rubberband available:", "rubberband" in ae._ffmpeg_filters())
try:
    for backend in ("rubberband", "fallback"):
        os.environ["SOUNDBOARD_NO_RUBBERBAND"] = "1" if backend == "fallback" else "0"
        tag = f"[{backend}]"
        # ------------------------------------------------------------ R1 pitch keeps length
        for st, want in ((12, 880), (-12, 220), (7, 659.26)):
            a, job = decode(tone, pitch_semitones=st)
            mid = left(a, 0.2, 0.8)
            check(f"{tag} pitch {st:+} st: 440 Hz -> {want:g} Hz", job.error_message is None
                  and dominant(mid, CANDS) == want, f"{job.error_message} {dominant(mid, CANDS)}")
            # the fallback (asetrate + atempo, only when ffmpeg lacks rubberband) loses up to
            # ~70 ms at the end (each atempo stage drops its lookahead): ±80 ms (docs/PLAN.md, R1)
            tol = 0.02 if backend == "rubberband" else 0.08
            check(f"{tag} pitch {st:+} st keeps the length (±{tol:.0%})", abs(secs(a) - 1.0) <= tol,
                  f"{secs(a):.3f}s")
        # ------------------------------------------------------------ R2 speed keeps pitch
        for sp in (2.0, 0.5, 1.25):
            a, job = decode(tone, speed=sp)
            check(f"{tag} speed {sp}x: length = 1 s / {sp} (±2 %)",
                  job.error_message is None and abs(secs(a) - 1.0 / sp) <= 0.02 / sp,
                  f"{job.error_message} {secs(a):.3f}s")
            check(f"{tag} speed {sp}x keeps 440 Hz",
                  dominant(left(a, 0.1 / sp, 0.9 / sp), CANDS) == 440)
        a, job = decode(tone, speed=0.5, pitch_semitones=12)
        check(f"{tag} pitch +12 and speed 0.5x together: 880 Hz, 2 s",
              dominant(left(a, 0.3, 1.7), CANDS) == 880 and abs(secs(a) - 2.0) <= (0.04 if backend ==
                                                                                 "rubberband" else 0.08),
              f"{secs(a):.3f}s")

    os.environ["SOUNDBOARD_NO_RUBBERBAND"] = "0"
    # ---------------------------------------------------------------- R3 reverse
    a, job = decode(steps, reverse=True)
    check("reverse: the 1500 Hz half comes first",
          dominant(left(a, 0.1, 0.4), [300, 1500]) == 1500 and dominant(left(a, 0.6, 0.9), [300, 1500]) == 300
          and abs(secs(a) - 1.0) < 0.01, f"{secs(a):.3f}s")
    a, job = decode(steps, reverse=True, trim_start_ms=200, trim_end_ms=700)
    check("reverse + trim: only the kept part, backwards (1500 Hz 0.2 s, then 300 Hz 0.3 s)",
          abs(secs(a) - 0.5) < 0.01 and dominant(left(a, 0.02, 0.18), [300, 1500]) == 1500
          and dominant(left(a, 0.25, 0.45), [300, 1500]) == 300, f"{secs(a):.3f}s")
    a, job = decode(steps, reverse=True, speed=2.0)
    check("reverse + speed 2x: backwards, half the length",
          abs(secs(a) - 0.5) < 0.02 and dominant(left(a, 0.05, 0.2), [300, 1500]) == 1500, f"{secs(a):.3f}s")

    # ---------------------------------------------------------------- R4 effects
    dry, _ = decode(voice, gain_db=0.0, normalize=False, fade_in_ms=0, reverse=False, effect="",
                    trim_start_ms=0, trim_end_ms=2000)
    for name in EFFECTS:
        zero, j0 = decode(voice, effect=name, effect_amount=0, trim_end_ms=2000)
        full, j1 = decode(voice, effect=name, effect_amount=100, trim_end_ms=2000)
        half, j2 = decode(voice, effect=name, effect_amount=50, trim_end_ms=2000)
        check(f"effect {name}: 0 % = no effect (identical PCM)", zero == dry, j0.error_message or "")
        d_full, d_half = rms_diff(full, dry), rms_diff(half, dry)
        check(f"effect {name}: 100 % changes the sound clearly, 50 % less",
              j1.error_message is None and d_full > 0.03 and 0 < d_half < d_full,
              f"{j1.error_message} full={d_full:.4f} half={d_half:.4f}")
        want_len = 2.0 + (max(ae.ECHO_DELAYS_MS) / 1000 if name == "echo" else 0.0)   # echo rings out
        check(f"effect {name}: length {want_len:g} s, never clipped (limiter)",
              abs(secs(full) - want_len) < 0.01 and peak(full) <= 0.95, f"{secs(full):.3f}s peak={peak(full):.3f}")
    loud, j = decode(voice, effect="bass", effect_amount=100, gain_db=20.0, trim_end_ms=2000)
    check("effect + gain +20 dB: still limited", j.error_message is None and peak(loud) <= 0.95,
          f"peak={peak(loud):.3f}")
    norm, j = decode(voice, effect="echo", effect_amount=100, normalize=True)
    check("normalize measures the sound after the effect (peak -1 dBFS)",
          j.error_message is None and abs(20 * math.log10(peak(norm)) - (-1.0)) < 0.3,
          f"{20 * math.log10(max(peak(norm), 1e-9)):.2f} dBFS")

    # ---------------------------------------------------------------- length-changing chains
    a, job = decode(tone, speed=0.5, fade_out_ms=300, normalize=True)
    tail = left(a, secs(a) - 0.01)
    # normalize targets the stretched part's peak before the fade (as without stretching)
    check("speed 0.5x + fade-out + normalize: two passes, fade measured on the result",
          job.passes == ["trim", "post"] and abs(secs(a) - 2.0) < 0.04 and peak(tail) < 0.05
          and abs(20 * math.log10(job.peak * job.info["gain"]) + 1.0) < 0.05,
          f"{job.passes} {secs(a):.3f}s tail={peak(tail):.3f}")
    a, job = decode(voice, effect="echo", effect_amount=80, fade_out_ms=200, trim_end_ms=2000)
    check("echo + fade-out: one pass, the fade ends exactly with the echo tail",
          job.passes == ["single"] and abs(secs(a) - 2.42) < 0.01 and peak(left(a, secs(a) - 0.01)) < 0.05,
          f"{job.passes} {secs(a):.3f}s")
    a, job = decode(tone, speed=2.0)
    check("speed alone: a single ffmpeg pass", job.passes == ["single"], str(job.passes))
    a, job = decode(tone, speed=0.75, trim_end_ms=900, fade_out_ms=200)
    check("rubberband + known length + fade-out: one pass, exact length, faded to the end",
          job.passes == ["single"] and len(a) // 2 == round(0.9 * SR / 0.75)
          and peak(left(a, secs(a) - 0.005)) < 0.05, f"{job.passes} {len(a) // 2}")
    a, job = decode(tone, trim_start_ms=1500, effect="echo", effect_amount=80)
    check("echo with the selection past the end of the file: an error, not 0.42 s of silence",
          job.data is None and job.error_message and "fine" in job.error_message.lower(),
          str(job.error_message))
    a, job = decode(tone, speed=2.0, fade_in_ms=400)
    check("fade-in longer than half the sped-up result: redone in two passes, clamped",
          job.passes == ["single", "trim", "post"] and abs(secs(a) - 0.5) < 0.02
          and peak(left(a, 0, 0.005)) < 0.05, f"{job.passes} {secs(a):.3f}s")
    long = gen("long.wav", "0.5*sin(2*PI*if(lt(t,4),300,1500)*t)", 6.0)
    a, job = decode(long, trim_start_ms=3800, trim_end_ms=4400, reverse=True, speed=0.5)
    check("late trim (coarse seek) + reverse + speed: right part, backwards, 1.2 s",
          abs(secs(a) - 1.2) < 0.03 and dominant(left(a, 0.05, 0.35), [300, 1500]) == 1500
          and dominant(left(a, 0.85, 1.15), [300, 1500]) == 300, f"{secs(a):.3f}s")
    check("time-stretched decodes don't claim to know the file length", job.source_frames is None)

    # ---------------------------------------------------------------- R6 export = decode
    eng = ae.AudioEngine(Library(os.path.join(tmp, "cfg")))
    results = []
    eng.export_finished.connect(lambda dest, err: results.append((dest, err)))
    edits = {**EDIT_DEFAULTS, "pitch_semitones": 3.0, "speed": 1.5, "reverse": True,
             "effect": "telephone", "effect_amount": 70, "fade_out_ms": 100}
    dest = os.path.join(tmp, "out.wav")
    eng.export_edited(voice, edits, dest)
    wait_for(lambda: results, 60)
    want, _ = decode(voice, **edits)
    got = array("h")
    if results and not results[0][1]:
        with wave.open(dest) as w:
            got.frombytes(w.readframes(w.getnframes()))
    check("export writes exactly the decoded (edited) PCM", results and not results[0][1]
          and len(got) > 0 and got == want, f"{results} {len(got)} vs {len(want)}")
    key = lambda **kw: ae.edit_key(ae.normalize_edits({**EDIT_DEFAULTS, **kw}))  # noqa: E731
    check("edit_key changes with pitch, speed, reverse and an active effect (cache/preview identity)",
          len({key(pitch_semitones=1.0), key(speed=1.1), key(reverse=True),
               key(effect="echo", effect_amount=5), key(effect="echo", effect_amount=6)} - {None}) == 5)
    check("an inactive effect (no name, or 0 %) has the key of no edit: same cache, fast decoder",
          key(effect="echo") is None and key(effect_amount=50) is None
          and key(gain_db=2.0) == key(gain_db=2.0, effect="robot"))
    eng.shutdown()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
sys.exit(summary())
