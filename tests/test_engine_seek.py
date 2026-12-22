"""playback_position / seek in the real AudioEngine.

Safe by construction, like test_engine_pause: Library + AudioEngine only (no router, mic off),
temporary XDG_CONFIG_HOME, monitor output to a temporary null sink (`sbtest_k1`). It can run
while the user's PoundSad is open.
"""
import os
import shutil
import sys
import tempfile
import time

from _util import NullSink, check, make_tone, pump, qt_device_id, sh, summary, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = tempfile.mkdtemp(prefix="sb_seek_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")

from soundboard import audio_engine as ae  # noqa: E402  (sets QT_AUDIO_BACKEND first)
from soundboard.config import Library  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

SINK = "sbtest_k1"


def near(value, expected, tol=250) -> bool:
    return value is not None and abs(value - expected) <= tol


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
        errors, playing_sig = [], []
        eng.error.connect(lambda sid, msg: errors.append((sid, msg)))
        eng.playing_changed.connect(lambda sid, on: playing_sig.append((sid, on)))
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

        def pos(sid):
            state = eng.playback_position(sid)
            return state[0] if state else None

        def sink_pos_ms() -> list[int]:
            """Real read positions (ms) of the sinks, to compare the clock with the audio."""
            return sorted(e.io._pos * 1000 // ae.BYTES_PER_SEC if hasattr(e.io, "_pos")
                          else e.io.pos() * 1000 // ae.BYTES_PER_SEC
                          for wk in eng._workers for e in list(wk._entries.values()))

        s_long, s_other = add("long.wav", 4.0), add("other.wav", 4.0, 880)
        s_loop = add("loop.wav", 1.0, 660, loop=True)
        check("decoded", wait_for(lambda: all(eng.duration_ms(s) for s in (s_long, s_other, s_loop)),
                                  10))

        # ------------------------------------------------------------ position
        check("not playing: no position", eng.playback_position(s_long) is None)
        eng.seek(s_long, 1000); pump(0.1)
        check("seek of a stopped sound does not start it", not eng.playing_ids() and not playing_sig)
        eng.trigger(s_long); eng.trigger(s_other); pump(1.0)
        check("position follows the playback", near(pos(s_long), 1000)
              and near(eng.playback_position(s_long)[1], 4000, 5), str(eng.playback_position(s_long)))
        check("…and matches what the sinks have read", all(near(p, 1000, 400) for p in sink_pos_ms()),
              str(sink_pos_ms()))

        # ------------------------------------------------------------ seek one of two sounds
        del playing_sig[:]
        eng.seek(s_long, 3200)
        check("seek forward: at the new position at once", near(pos(s_long), 3200, 50), str(pos(s_long)))
        check("the other sound is untouched", near(pos(s_other), 1000), str(pos(s_other)))
        pump(0.2)
        got = sink_pos_ms()
        check("the audio really jumped", len(got) == 2 and near(got[0], 1200, 400)
              and near(got[1], 3400, 400), str(got))
        check("no playing_changed for a seek", not playing_sig, str(playing_sig))
        dt = time_to_end(eng, s_long, 4)
        check("it ends after the part left", dt is not None and dt < 1.5, f"{dt}")
        eng.seek(s_other, 200); pump(0.1)
        check("seek backward", near(pos(s_other), 300), str(pos(s_other)))
        eng.seek(s_other, 10 ** 9)
        dt = time_to_end(eng, s_other, 3)
        check("seek past the end ends the sound", dt is not None and dt < 1.0, f"{dt}")
        eng.trigger(s_other); pump(0.5)
        eng.seek(s_other, -50); pump(0.05)
        check("negative position = start", near(pos(s_other), 50, 100), str(pos(s_other)))
        eng.stop_all(); pump(0.4)

        # ------------------------------------------------------------ paused
        eng.trigger(s_long); pump(0.5)
        eng.pause_all(); pump(0.1)
        p0 = pos(s_long); pump(0.4)
        check("paused: the position stands still", pos(s_long) == p0 and near(p0, 500), str(p0))
        eng.seek(s_long, 3000); pump(0.4)
        check("seek while paused: moved, still paused", pos(s_long) == 3000 and eng.is_paused()
              and eng.paused_ids() == {s_long}, str(pos(s_long)))
        check("…and no audio is read", sink_pos_ms() == [3000], str(sink_pos_ms()))
        eng.seek(s_long, 2800); pump(4.0)       # again, before any resume; past a watchdog tick
        check("…a second seek too", pos(s_long) == 2800 and eng.is_playing(s_long))
        eng.resume_all(); pump(0.3)
        check("resume plays from there", near(pos(s_long), 3100) and near(sink_pos_ms()[0], 3100, 400),
              f"{pos(s_long)} {sink_pos_ms()}")
        dt = time_to_end(eng, s_long, 4)
        check("…to the end", dt is not None and dt < 1.8, f"{dt}")
        eng.trigger(s_long); pump(0.2)
        eng.pause_all(); eng.seek(s_long, 1000); eng.stop(s_long); pump(0.2)
        check("stop after a paused seek: nothing left", not eng.playing_ids() and not eng.is_paused())

        # ------------------------------------------------------------ loop
        eng.trigger(s_loop); pump(2.3)
        check("loop: position within the pass", near(pos(s_loop), 300), str(pos(s_loop)))
        eng.seek(s_loop, 700); pump(0.6)
        check("loop: seek, then it wraps around", eng.is_playing(s_loop) and near(pos(s_loop), 300),
              str(pos(s_loop)))
        lib.update_sound(s_loop, loop=False)
        dt = time_to_end(eng, s_loop, 4)
        check("loop turned off after a seek: ends after its pass", dt is not None and dt < 1.8, f"{dt}")
        lib.update_sound(s_loop, loop=True)
        eng.trigger(s_loop); pump(0.3)
        eng.pause_all(); eng.seek(s_loop, 950)
        lib.update_sound(s_loop, loop=False); pump(0.05)
        check("loop turned off after a paused seek near the end: position kept", pos(s_loop) == 950,
              str(pos(s_loop)))
        eng.stop_all(); pump(0.3)
        lib.update_sound(s_loop, loop=True)

        # ------------------------------------------------------------ same sound overlapped
        lib.update_settings(same_sound_policy="overlap")
        eng.trigger(s_long); pump(0.8)
        eng.trigger(s_long); pump(0.2)
        check("overlap: the newest voice is followed", near(pos(s_long), 200), str(pos(s_long)))
        eng.seek(s_long, 3000); pump(0.2)
        got = sink_pos_ms()
        check("overlap: only the newest voice moves", len(got) == 2 and near(got[0], 1200, 400)
              and near(got[1], 3200, 400), str(got))
        eng.stop_all(); pump(0.3)

        # ------------------------------------------------------------ voice cap, edits
        for _ in range(ae.MAX_VOICES):
            eng.trigger(s_long)
        pump(0.6)
        eng.seek(s_long, 1000); pump(0.3)
        check("at the voice cap a seek drops no voice", eng._debug_stats()["voices"] == ae.MAX_VOICES,
              str(eng._debug_stats()["voices"]))
        eng.stop_all(); pump(0.5)
        eng.trigger(s_long); pump(0.3)
        lib.update_sound(s_long, trim_end_ms=2000)      # re-decoded; the voice keeps the old audio
        wait_for(lambda: near(eng.duration_ms(s_long), 2000, 30), 10)
        eng.seek(s_long, 3000); pump(0.1)
        check("sound edited while playing: position and seek use what is playing",
              near(pos(s_long), 3100) and near(eng.playback_position(s_long)[1], 4000, 5),
              str(eng.playback_position(s_long)))

        # ------------------------------------------------------------ cleanup
        eng.stop_all()
        check("all sinks released", wait_for(lambda: eng._debug_stats()["live_sinks"] == 0
                                             and eng._debug_stats()["live_devices"] == 0, 3),
              str(eng._debug_stats()["live_sinks"]))
        check("no clocks left", not eng._clocks)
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
