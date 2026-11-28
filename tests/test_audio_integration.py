"""End-to-end audio: real Library + AudioEngine + PipeWireRouter + MainWindow.

Monitor output goes to a temporary null sink and the mic injection targets a fake microphone
(`sbtest_mic`), so nothing is audible and nothing reaches real apps (e.g. Discord).
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from _util import (FakeMic, NullSink, check, make_tone, pump, qt_device_id, require_no_user_instance,
                   sh, sink_targets, summary, tone_ratio, wait_for)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SOUNDBOARD_HOTKEY_COMPONENT"] = "soundboard_test_audio"
require_no_user_instance()

from soundboard import app as sbapp  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

tmp = tempfile.mkdtemp(prefix="sb_audio_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")
parts = None
rec = None
try:
    with NullSink("sbtest_monitor"), FakeMic() as mic:
        qa = QApplication(sys.argv)
        parts = sbapp.build(config_path=os.path.join(tmp, "cfg"))
        lib, eng, router, win = parts.library, parts.engine, parts.router, parts.window
        win.resize(1400, 850)
        win.show()
        check("internal sink ready", wait_for(router.is_sink_ready, 5))
        check("internal sink is not the default output", "soundboard_inject" not in sh("pactl get-default-sink"))

        files = [make_tone(os.path.join(tmp, "tono440.wav"), 440, 1.2),
                 make_tone(os.path.join(tmp, "tono880.ogg"), 880, 0.8),
                 make_tone(os.path.join(tmp, "lungo660.mp3"), 660, 4.0)]
        ids = [lib.add_sound(f).id for f in files]
        check("durations decoded", wait_for(lambda: all(eng.duration_ms(i) for i in ids), 5),
              str([eng.duration_ms(i) for i in ids]))
        wait_for(lambda: qt_device_id("sbtest_monitor"), 3)
        check("fake mic listed", wait_for(lambda: mic.name in [s.name for s in router.list_sources()], 3))
        lib.update_settings(monitor_device=qt_device_id("sbtest_monitor"), monitor_enabled=True,
                            monitor_volume=0.5, mic_enabled=True, mic_source=mic.name, mic_volume=1.0,
                            other_sounds_policy="overlap", same_sound_policy="restart")
        pump(0.3)
        check("router target follows settings", router.target_source() == mic.name)

        wav = os.path.join(tmp, "rec.wav")
        rec = subprocess.Popen(["pw-record", "--target", mic.name, "--format", "s16", "--rate", "48000",
                                "--channels", "2", wav], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        check("recording app gets injected", wait_for(lambda: router.injected_clients(), 5),
              str(router.injected_clients()))

        grid = win.grid
        c = grid.visualRect(grid.model().index(0, 0)).center()
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, pos=c); pump(0.3)
        check("single click only selects", not eng.playing_ids())
        QTest.mousePress(grid.viewport(), Qt.LeftButton, pos=c)
        QTest.mouseRelease(grid.viewport(), Qt.LeftButton, pos=c)
        QTest.mouseDClick(grid.viewport(), Qt.LeftButton, pos=c)
        QTest.mouseRelease(grid.viewport(), Qt.LeftButton, pos=c)
        check("double click plays", wait_for(lambda: eng.is_playing(ids[0]), 1))
        pump(0.15)
        targets = sink_targets()
        check("stream on monitor test sink", "sbtest_monitor" in targets, str(targets))
        check("stream on internal inject sink", "soundboard_inject" in targets, str(targets))
        check("playback ends by itself", wait_for(lambda: not eng.is_playing(ids[0]), 3))
        pump(0.3)
        rec.send_signal(signal.SIGINT); rec.wait(5); rec = None
        r = tone_ratio(wav, 440)
        check("440 Hz tone arrives in the recording app (mic injection)", r > 50, f"ratio={r:.0f}")

        lib.update_settings(other_sounds_policy="stop")
        eng.trigger(ids[2]); pump(0.3); eng.trigger(ids[0]); pump(0.3)
        check("other=stop stops the long sound", not eng.is_playing(ids[2]) and eng.is_playing(ids[0]))
        eng.stop_all(); pump(0.3)
        lib.update_settings(other_sounds_policy="overlap", same_sound_policy="stop")
        eng.trigger(ids[2]); pump(0.3); eng.trigger(ids[0]); pump(0.3)
        check("other=overlap keeps both", eng.is_playing(ids[2]) and eng.is_playing(ids[0]))
        eng.trigger(ids[2]); pump(0.3)
        check("same=stop toggles off", not eng.is_playing(ids[2]))
        eng.stop_all(); pump(0.3)
        lib.update_settings(same_sound_policy="overlap")
        for _ in range(4):
            eng.trigger(ids[2]); pump(0.05)
        # Streams are opened on worker threads: allow a moment for the last voice to appear.
        def n_streams():
            return sum(1 for t in sink_targets() if t in ("sbtest_monitor", "soundboard_inject"))
        wait_for(lambda: n_streams() >= 8, 1.0)
        n = n_streams()
        check("same=overlap stacks voices (4 voices x 2 outputs)", n >= 8, f"streams={n}")
        QTest.keyClick(win, Qt.Key_Escape); pump(0.5)
        check("Esc stops everything", not eng.playing_ids())

        lib.update_sound(ids[1], loop=True, play_mode="stop")
        eng.trigger(ids[1]); pump(2.0)
        check("loop keeps playing past its length", eng.is_playing(ids[1]))
        eng.trigger(ids[1]); pump(0.5)
        check("per-sound avvia/ferma stops the loop", not eng.is_playing(ids[1]))

        rec = subprocess.Popen(["pw-record", "--target", mic.name, os.path.join(tmp, "r2.wav")],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(lambda: router.injected_clients(), 5)
        lib.update_settings(mic_enabled=False); pump(0.5)
        check("mic off removes injection", not router.injected_clients())
        eng.trigger(ids[0]); pump(0.2)
        check("mic off: no stream to inject sink", "soundboard_inject" not in sink_targets())
        rec.send_signal(signal.SIGINT); rec.wait(5); rec = None
        eng.stop_all()

        win.list_btn.click(); pump(0.2)
        check("list view persisted", lib.settings.view_mode == "list")
        t0 = time.monotonic()
        parts.shutdown(); parts = None
        check("shutdown fast", time.monotonic() - t0 < 1.5)
        pump(0.5)
        check("inject sink removed", "soundboard_inject" not in sh("pactl list short sinks"))
        check("no leftover links", "soundboard_inject" not in sh("pw-link -l"))
finally:
    if rec:
        rec.kill()
    if parts:
        parts.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)
check("no test modules left", "sbtest" not in sh("pactl list short modules"))
sys.exit(summary())
