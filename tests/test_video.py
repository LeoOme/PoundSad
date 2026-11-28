"""Video files: accepted, audio track decoded (video ignored), right tone played; no-audio video -> error."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile

from _util import NullSink, check, pump, qt_device_id, require_no_user_instance, summary, tone_ratio, wait_for

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SOUNDBOARD_HOTKEY_COMPONENT"] = "soundboard_test_video"
require_no_user_instance()
from soundboard import app as sbapp  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

tmp = tempfile.mkdtemp(prefix="sb_vid_")
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "xdg")
VIDS = {
    "clip_h264_aac.mp4": (["-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=2",
                           "-f", "lavfi", "-i", "sine=frequency=523:duration=2",
                           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"], 523),
    "clip_vp9_opus.mkv": (["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2",
                           "-f", "lavfi", "-i", "sine=frequency=740:duration=2",
                           "-c:v", "libvpx-vp9", "-deadline", "realtime", "-c:a", "libopus", "-shortest"], 740),
    "clip_mjpeg_pcm.mov": (["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2",
                            "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
                            "-c:v", "mjpeg", "-c:a", "pcm_s16le", "-shortest"], 880),
    "muto.mp4": (["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
                  "-c:v", "libx264", "-pix_fmt", "yuv420p"], None),
}
try:
    for name, (args, _) in VIDS.items():
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, os.path.join(tmp, name)], check=True)
    with NullSink("sbtest_vid"):
        qa = QApplication(sys.argv)
        parts = sbapp.build(config_path=os.path.join(tmp, "c"), start_router=False)
        lib, eng = parts.library, parts.engine
        errors = []
        eng.error.connect(lambda sid, msg: errors.append(msg))
        wait_for(lambda: qt_device_id("sbtest_vid"), 3)
        lib.update_settings(monitor_device=qt_device_id("sbtest_vid"), monitor_volume=1.0,
                            mic_enabled=False, other_sounds_policy="stop")
        ids = {n: lib.add_sound(os.path.join(tmp, n)).id for n in VIDS}
        check("all video files accepted", len(ids) == len(VIDS))
        wait_for(lambda: all(eng.duration_ms(ids[n]) for n, v in VIDS.items() if v[1]), 10)
        for n, (_, tone) in VIDS.items():
            if tone is None:
                continue
            d = eng.duration_ms(ids[n])
            check(f"{n}: audio decoded", d and 1900 <= d <= 2100, f"{d} ms")
            wav = os.path.join(tmp, n + ".wav")
            rec = subprocess.Popen(["parecord", "-d", "sbtest_vid.monitor", "--format=s16le", "--rate=48000",
                                    "--channels=2", "--file-format=wav", "--latency-msec=20", wav],
                                   stderr=subprocess.DEVNULL)
            pump(0.4); eng.trigger(ids[n]); pump(2.4)
            rec.send_signal(signal.SIGINT); rec.wait(5)
            r = tone_ratio(wav, tone)
            check(f"{n}: plays its {tone} Hz track", r > 50, f"ratio={r:.0f}")
        errors.clear()
        eng.trigger(ids["muto.mp4"])
        wait_for(lambda: errors, 6)
        check("video without audio -> clear error", errors and "non contiene" in errors[0],
              errors[0] if errors else "no error")
        parts.shutdown()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
sys.exit(summary())
