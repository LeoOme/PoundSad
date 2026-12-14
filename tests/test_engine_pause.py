"""Pause / resume of all sounds in the real AudioEngine (QAudioSink suspend/resume).

Safe by construction, like test_engine_edits: Library + AudioEngine only (no router, no
`soundboard_inject` sink, mic_enabled stays False), temporary XDG_CONFIG_HOME, monitor output to
a temporary null sink (`sbtest_p1`) that is unloaded at the end. It can run while the user's
PoundSad is open.

A paused stream must be corked on the server (no audio), keep its position (it ends after the
part it had left, not after the whole sound), survive past the worker watchdog's deadline, and
resume. Sounds triggered while paused play normally; a sound still decoding when pausing
starts only at resume.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

from _util import NullSink, check, make_tone, pump, qt_device_id, sh, summary, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp(prefix="sb_pause_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")

from soundboard import audio_engine as ae  # noqa: E402  (sets QT_AUDIO_BACKEND first)
from soundboard.config import Library  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

SINK = "sbtest_p1"


def corked_on_sink() -> list[bool]:
    """Corked flag of every stream playing on SINK (C locale: pactl output is translated)."""
    env = dict(os.environ, LC_ALL="C")
    short = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True,
                           env=env).stdout
    ids = {ln.split()[0] for ln in short.splitlines() if ln.split()[1:2] == [SINK]}
    out, sink, corked = [], None, None
    text = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True,
                          env=env).stdout
    for line in text.splitlines() + ["Sink Input #end"]:
        line = line.strip()
        if line.startswith("Sink Input #"):
            if sink in ids and corked is not None:
                out.append(corked)
            sink, corked = None, None
        elif line.startswith("Sink:"):
            sink = line.split(":", 1)[1].strip()
        elif line.startswith("Corked:"):
            corked = line.split(":", 1)[1].strip() == "yes"
    return out


def time_to_end(eng, sid, timeout: float) -> float | None:
    t0 = time.monotonic()
    if not wait_for(lambda: not eng.is_playing(sid), timeout):
        return None
    return time.monotonic() - t0


eng = None
try:
    with NullSink(SINK):
        qa = QApplication(sys.argv)
        lib = Library(os.path.join(tmp, "cfg"))
        eng = ae.AudioEngine(lib)
        errors, paused_sig = [], []
        eng.error.connect(lambda sid, msg: errors.append((sid, msg)))
        eng.paused_changed.connect(paused_sig.append)
        wait_for(lambda: qt_device_id(SINK), 5)
        dev = qt_device_id(SINK)
        check("null sink visible to Qt", dev is not None, str(dev))
        if dev is None:
            raise SystemExit("no test sink")
        lib.update_settings(monitor_device=dev, monitor_enabled=True, monitor_volume=1.0,
                            mic_enabled=False, other_sounds_policy="overlap",
                            same_sound_policy="restart")

        def add(name, secs, freq=440, **fields):
            sid = lib.add_sound(make_tone(os.path.join(tmp, name), freq, secs)).id
            if fields:
                lib.update_sound(sid, **fields)
            return sid

        s_long = add("long.wav", 2.0)
        s_short = add("short.wav", 0.6, 880)
        s_loop = add("loop.wav", 0.8, 660, loop=True)
        check("decoded", wait_for(lambda: all(eng.duration_ms(s) for s in (s_long, s_short, s_loop)),
                                  10))

        # ------------------------------------------------------------ nothing to pause
        eng.pause_all(); pump(0.1)
        check("pause with nothing playing is a no-op", not eng.is_paused() and not paused_sig)
        eng.toggle_pause(); pump(0.1)
        check("toggle with nothing ever played: nothing happens", not eng.is_paused()
              and not paused_sig and not eng.playing_ids() and eng.last_sound_id() is None)
        states = []
        eng.pause_state_changed.connect(lambda: states.append(1))

        # ------------------------------------------------------------ pause keeps the position
        eng.trigger(s_long)
        check("stream starts uncorked", wait_for(lambda: corked_on_sink() == [False], 2),
              str(corked_on_sink()))
        pump(1.2)                                       # ~0.8 s left
        eng.pause_all(); pump(0.05)
        check("paused: is_paused + paused_changed(True)", eng.is_paused() and paused_sig == [True],
              str(paused_sig))
        check("paused: the sound still counts as playing", eng.is_playing(s_long))
        check("paused: paused_ids + pause_state_changed", eng.paused_ids() == {s_long} and states,
              str(eng.paused_ids()))
        check("paused: stream corked on the server", wait_for(lambda: corked_on_sink() == [True], 2),
              str(corked_on_sink()))
        # 2 s sound: watchdog deadline = 2*1.25 + 3 + drain ~ 5.8 s after its start
        pump(5.5)
        check("paused past the watchdog deadline: still there and corked",
              eng.is_playing(s_long) and corked_on_sink() == [True], str(corked_on_sink()))
        eng.toggle_pause()
        check("resumed: paused_changed(False)", not eng.is_paused() and paused_sig == [True, False],
              str(paused_sig))
        check("resumed: stream uncorked", wait_for(lambda: corked_on_sink() == [False], 2),
              str(corked_on_sink()))
        dt = time_to_end(eng, s_long, 5)
        check("resumed from where it was (ends after the ~0.8 s left, not 2 s)",
              dt is not None and 0.3 < dt < 1.6, f"{dt}")

        # ------------------------------------------------------------ new sounds while paused
        eng.trigger(s_long); pump(0.3)
        eng.toggle_pause(); pump(0.05)
        eng.trigger(s_short)
        check("sound triggered while paused plays (paused one stays corked)",
              wait_for(lambda: sorted(corked_on_sink()) == [False, True], 2), str(corked_on_sink()))
        check("still paused while the new sound plays", eng.is_paused())
        check("paused_ids: only the paused sound", eng.paused_ids() == {s_long}, str(eng.paused_ids()))
        dt = time_to_end(eng, s_short, 3)
        check("new sound ends normally", dt is not None, f"{dt}")
        check("paused sound unaffected (once the short one has drained)",
              eng.is_playing(s_long) and wait_for(lambda: corked_on_sink() == [True], 2),
              str(corked_on_sink()))
        n = len(paused_sig)
        eng.stop_all(); pump(0.2)
        check("stop_all while paused: nothing left, no longer paused",
              not eng.playing_ids() and not eng.is_paused() and paused_sig[n:] == [False],
              str(paused_sig[n:]))
        check("stop_all while paused: streams gone", wait_for(lambda: not corked_on_sink(), 2),
              str(corked_on_sink()))

        # ------------------------------------------------------------ policies on a paused sound
        eng.trigger(s_long); pump(0.3)
        eng.pause_all(); pump(0.05)
        eng.trigger(s_long)                             # same_sound_policy = restart
        check("restart replaces the paused voice: playing, not paused",
              eng.is_playing(s_long) and not eng.is_paused())
        check("restart: one uncorked stream", wait_for(lambda: corked_on_sink() == [False], 2),
              str(corked_on_sink()))
        eng.pause_all(); pump(0.05)
        eng.stop(s_long); pump(0.1)
        check("stop of the paused sound ends the pause", not eng.is_paused()
              and not eng.is_playing(s_long))
        lib.update_settings(same_sound_policy="stop")
        eng.trigger(s_long); pump(0.3)
        eng.pause_all(); pump(0.05)
        eng.trigger(s_long); pump(0.1)                  # play/stop toggle
        check("same=stop on a paused sound stops it", not eng.is_playing(s_long)
              and not eng.is_paused())
        lib.update_settings(same_sound_policy="restart")

        # ------------------------------------------------------------ loop turned off while paused
        eng.trigger(s_loop); pump(1.0)                  # second pass
        eng.pause_all(); pump(0.05)
        lib.update_sound(s_loop, loop=False); pump(0.05)
        pump(4.6)                                       # > 0.8*1.25 + 3 + drain
        check("loop turned off while paused: not killed by the watchdog",
              eng.is_playing(s_loop) and corked_on_sink() == [True], str(corked_on_sink()))
        eng.resume_all()
        dt = time_to_end(eng, s_loop, 4)
        check("…and it ends after its current pass once resumed", dt is not None and dt < 1.6,
              f"{dt}")

        # ------------------------------------------------------------ paused while decoding
        s_new = add("new.wav", 0.6, 550)
        eng.trigger(s_new)                              # not decoded yet: pending
        decoding = eng.duration_ms(s_new) is None
        check("decoding counts as something to pause (not a replay)", eng.can_pause()
              and not eng.playing_ids())
        eng.pause_all()
        check("pause while decoding: is_paused", eng.is_paused() and decoding)
        check("decoded while paused", wait_for(lambda: eng.duration_ms(s_new) is not None, 10))
        pump(0.4)
        check("…but does not start while paused", not eng.is_playing(s_new)
              and not corked_on_sink(), str(corked_on_sink()))
        eng.resume_all()
        check("…and starts at resume", eng.is_playing(s_new) and not eng.is_paused())
        check("…and ends normally", time_to_end(eng, s_new, 3) is not None)
        s_new2 = add("new2.wav", 0.6, 600)
        eng.trigger(s_new2); eng.pause_all(); eng.stop(s_new2)
        check("stop of a sound paused while decoding ends the pause", not eng.is_paused())
        pump(1.0)
        eng.resume_all(); pump(0.4)
        check("…and it never starts", not eng.is_playing(s_new2))

        # ------------------------------------------------------------ decode fails while paused
        bad = os.path.join(tmp, "bad.wav")
        with open(bad, "wb") as f:
            f.write(b"RIFF....not audio at all" * 64)
        s_bad = lib.add_sound(bad).id
        n_err = len(errors)
        eng.trigger(s_bad); eng.pause_all()
        check("bad file paused while decoding", eng.is_paused())
        check("decode error reported once", wait_for(lambda: len(errors) > n_err, 15)
              and all(sid == s_bad for sid, _ in errors[n_err:]), str(errors[n_err:]))
        pump(0.2)
        check("…and it no longer counts as paused", not eng.is_paused())
        eng.resume_all(); pump(1.0)
        check("…resume does not report it again", len(errors) == n_err + 1, str(errors[n_err:]))
        del errors[n_err:]

        # ------------------------------------------------------------ toggle replays the last sound
        eng.stop_all(); pump(0.3)
        eng.trigger(s_short)
        check("short sound ends", time_to_end(eng, s_short, 3) is not None)
        check("last sound remembered", eng.last_sound_id() == s_short, str(eng.last_sound_id()))
        n = len(states)
        eng.toggle_pause()
        check("toggle with nothing playing replays the last sound", eng.is_playing(s_short)
              and not eng.is_paused(), str(eng.playing_ids()))
        eng.toggle_pause()
        check("…and toggling again pauses it", eng.is_paused() and eng.paused_ids() == {s_short})
        eng.stop_all(); pump(0.2)
        lib.remove_sound(s_short); pump(0.1)
        check("removed sound is no longer the last one", eng.last_sound_id() is None
              and len(states) > n)
        eng.toggle_pause(); pump(0.1)
        check("…and toggle does nothing", not eng.playing_ids() and not eng.is_paused())

        # ------------------------------------------------------------ cleanup
        eng.stop_all()
        check("all sinks released", wait_for(lambda: eng._debug_stats().get("live_sinks", 0) == 0, 3),
              str(eng._debug_stats().get("live_sinks")))
        check("no engine errors", not errors, str(errors))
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
