"""Audio editor dialog (step 3): handles/spin boxes, fades, gain, normalize, save/cancel, preview,
export and entry points. Fake engine + fake waveform loader: no audio, no PipeWire, no KDE.
If soundboard/waveform.py exists, the real WaveformLoader is also tried on a generated file."""
import os
import sys
import tempfile
import time

from _util import check, make_tone, pump, summary, wait_for

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMenu  # noqa: E402

app = QApplication(sys.argv)
from fakes import (FakeEditEngine, FakeHotkeys, FakeRouter, FakeWaveformLoader,  # noqa: E402
                   build_library, fake_peaks)
from soundboard.config import EDIT_FIELDS  # noqa: E402
from soundboard.ui import editor  # noqa: E402
from soundboard.ui.editor import AudioEditorDialog  # noqa: E402
from soundboard.ui.main_window import MainWindow  # noqa: E402

DUR = 4000
editor.make_waveform_loader = lambda parent=None: FakeWaveformLoader(parent)
FakeWaveformLoader.result = ("ready", fake_peaks(2000), DUR)

tmp = tempfile.mkdtemp()
lib = build_library(tmp, 2)
wav = make_tone(os.path.join(tmp, "voce.wav"), 440, DUR / 1000)
sid = lib.add_sound(wav, "Voce").id
eng = FakeEditEngine(lib)

# record every library write
writes = []
_orig_update = lib.update_sound


def _recording_update(sound_id, **fields):
    writes.append((sound_id, dict(fields)))
    return _orig_update(sound_id, **fields)


lib.update_sound = _recording_update


def open_dialog(sound_id=sid, loader=None):
    editor.clear_waveform_cache()
    d = AudioEditorDialog(lib, eng, sound_id, loader=loader)
    d.show()
    d.activateWindow()
    QTest.qWaitForWindowActive(d, 1000)
    wait_for(lambda: d.wave.state() != "loading", 2) if loader is None else pump(0.05)
    return d


def drag(widget, start: QPointF, end: QPointF, steps: int = 6):
    a, b = start.toPoint(), end.toPoint()
    QTest.mousePress(widget, Qt.LeftButton, Qt.NoModifier, a)
    for i in range(1, steps + 1):
        QTest.mouseMove(widget, a + (b - a) * i / steps)
    QTest.mouseRelease(widget, Qt.LeftButton, Qt.NoModifier, b)
    pump(0.02)


def x_of(d, ms):
    return d.wave.time_to_x(ms)


def wheel(widget, pos: QPointF, dy: int, dx: int = 0):
    ev = QWheelEvent(pos, widget.mapToGlobal(pos), QPoint(), QPoint(dx, dy), Qt.NoButton, Qt.NoModifier,
                     Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, ev)


def close_quietly(d):
    d.confirm_discard = lambda: True
    d.reject()
    pump(0.02)


# --- opening -------------------------------------------------------------------------
eng.calls.clear()
d = open_dialog()
pump(0.3)
check("nothing plays when the dialog opens", not eng.preview_calls and not eng.calls, str(eng.calls))
check("waveform loaded", d.wave.state() == "ready" and d.wave.duration() == DUR)
check("spin boxes show the whole file", d.start_spin.value() == 0 and abs(d.end_spin.value() - 4.0) < 1e-9)
check("loader got the sound path", FakeWaveformLoader.instances[-1].loaded == [wav])
check("fresh dialog is not dirty", not d.is_dirty())

# --- handles <-> spin boxes ------------------------------------------------------------
w = d.wave
drag(w, w.handle_pos("start"), QPointF(x_of(d, 1000), w.handle_pos("start").y()))
check("dragging the start handle updates Inizio", abs(d.edits()["trim_start_ms"] - 1000) <= 12
      and abs(d.start_spin.value() * 1000 - d.edits()["trim_start_ms"]) < 0.5, str(d.edits()))
drag(w, w.handle_pos("end"), QPointF(x_of(d, 3000), w.handle_pos("end").y()))
check("dragging the end handle updates Fine", abs(d.edits()["trim_end_ms"] - 3000) <= 12
      and abs(d.end_spin.value() * 1000 - d.edits()["trim_end_ms"]) < 0.5, str(d.edits()))
check("Durata follows the selection", d._len_label.text().startswith(d.locale().toString(
    (d.edits()["trim_end_ms"] - d.edits()["trim_start_ms"]) / 1000, "f", 3)), d._len_label.text())
d.start_spin.setValue(0.5)
d.end_spin.setValue(3.25)
check("spin boxes move the handles", (w._start, w._end) == (500, 3250)
      and abs(w.handle_pos("start").x() - x_of(d, 500)) < 0.01)
d.start_spin.setValue(3.24)
check("Inizio is clamped to Fine - 50 ms", d.edits()["trim_start_ms"] == 3200
      and abs(d.start_spin.value() - 3.2) < 1e-9, str(d.edits()))
d.start_spin.setValue(0.5)
d.end_spin.setValue(0.51)
check("Fine is clamped to Inizio + 50 ms", d.edits()["trim_end_ms"] == 550 and abs(d.end_spin.value() - 0.55) < 1e-9)
d.end_spin.setValue(3.0)
drag(w, w.handle_pos("start"), QPointF(x_of(d, 3900), w.handle_pos("start").y()))
check("start handle cannot pass Fine - 50 ms", d.edits()["trim_start_ms"] == 2950, str(d.edits()))
drag(w, w.handle_pos("end"), QPointF(x_of(d, 100), w.handle_pos("end").y()))
check("end handle cannot pass Inizio + 50 ms", d.edits()["trim_end_ms"] == 3000 or
      d.edits()["trim_end_ms"] - d.edits()["trim_start_ms"] == 50, str(d.edits()))
check("selection always >= 50 ms", d.edits()["trim_end_ms"] - d.edits()["trim_start_ms"] >= 50)
d.start_spin.setValue(9.0)   # beyond the file: clamped by the spin range / constraints
check("Inizio beyond the file stays valid", 0 <= d.edits()["trim_start_ms"] <= d.edits()["trim_end_ms"] - 50)

# --- fades ---------------------------------------------------------------------------------
d.start_spin.setValue(1.0)
d.end_spin.setValue(3.0)
check("fade sliders max = half the selection", d.fade_in_slider.maximum() == 1000 == d.fade_out_slider.maximum())
d.fade_in_slider.setValue(5000)
check("fade-in tops out at half the selection", d.edits()["fade_in_ms"] == 1000 and "1000 ms" in d._fade_in_label.text())
d.fade_out_slider.setValue(300)
check("fade-out set from the slider", d.edits()["fade_out_ms"] == 300 and w._fade_out == 300)
d.end_spin.setValue(2.0)
check("shrinking the selection clamps the fades", d.fade_in_slider.maximum() == 500
      and d.edits()["fade_in_ms"] == 500 and d.edits()["fade_out_ms"] == 300, str(d.edits()))
d.fade_in_slider.setValue(0)
knob = w.handle_pos("fade_in")
drag(w, knob, QPointF(x_of(d, 1200), knob.y()))
check("dragging the fade-in knob sets the fade", abs(d.edits()["fade_in_ms"] - 200) <= 12
      and d.fade_in_slider.value() == d.edits()["fade_in_ms"], str(d.edits()))
knob = w.handle_pos("fade_out")
drag(w, knob, QPointF(x_of(d, 1000), knob.y()))
check("fade-out knob is limited to half the selection", d.edits()["fade_out_ms"] == 500, str(d.edits()))

# --- gain / normalize -----------------------------------------------------------------------
d.gain_slider.setValue(65)
check("gain slider -> box and edits", abs(d.gain_spin.value() - 6.5) < 1e-9 and d.edits()["gain_db"] == 6.5)
d.gain_spin.setValue(-3.0)
check("gain box -> slider", d.gain_slider.value() == -30 and d.edits()["gain_db"] == -3.0)
d.gain_spin.setValue(50)
check("gain limited to +20 dB", d.edits()["gain_db"] == 20.0)
QTest.mouseClick(d.gain_reset, Qt.LeftButton)
check("0 dB reset", d.edits()["gain_db"] == 0.0 and d.gain_slider.value() == 0 and not d.gain_reset.isEnabled())
g0 = w._gain
d.normalize_check.click()
check("normalize checkbox", d.edits()["normalize"] is True and abs(w._gain - g0) > 1e-6)
check("normalize tooltip", d.normalize_check.toolTip() == "Porta il picco a −1 dB", d.normalize_check.toolTip())
check("library untouched before Salva", not writes and not lib.get(sid).has_edits())

# --- Salva -----------------------------------------------------------------------------------
d.gain_spin.setValue(2.5)
expected = d.edits()
QTest.mouseClick(d.save_btn, Qt.LeftButton)
pump(0.05)
check("Salva writes exactly the edit fields", len(writes) == 1 and writes[0][0] == sid
      and set(writes[0][1]) == set(EDIT_FIELDS) and writes[0][1] == expected, str(writes))
s = lib.get(sid)
check("Salva stored the values", (s.trim_start_ms, s.trim_end_ms, s.fade_in_ms, s.fade_out_ms, s.gain_db, s.normalize)
      == (1000, 2000, expected["fade_in_ms"], 500, 2.5, True), str(s))
check("Salva closes the dialog (accepted)", d.result() == QDialog.Accepted and not d.isVisible())

# whole selection -> 0 / None
writes.clear()
d = open_dialog()
check("reopened dialog shows the saved values", d.edits() == expected and not d.is_dirty(), str(d.edits()))
d.start_spin.setValue(0)
d.end_spin.setValue(4.0)
d.save()
check("whole file saved as trim 0 / None", writes and writes[-1][1]["trim_start_ms"] == 0
      and writes[-1][1]["trim_end_ms"] is None, str(writes))
writes.clear()
d = open_dialog()
d.start_spin.setValue(0.7)
d.end_spin.setValue(4.0)
d.save()
check("selection up to the file end saved as trim_end None", writes[-1][1]["trim_start_ms"] == 700
      and writes[-1][1]["trim_end_ms"] is None, str(writes))

# --- Annulla / confirmation -----------------------------------------------------------------------
writes.clear()
before = {f: getattr(lib.get(sid), f) for f in EDIT_FIELDS}
d = open_dialog()
asked = []
d.confirm_discard = lambda: asked.append(1) or False
d.gain_spin.setValue(-6)
QTest.mouseClick(d.cancel_btn, Qt.LeftButton)
pump(0.02)
check("Annulla with changes asks; 'keep editing' keeps it open", asked and d.isVisible())
d.confirm_discard = lambda: asked.append(2) or True
QTest.keyClick(d, Qt.Key_Escape)
pump(0.02)
check("Esc asks and discards", asked[-1] == 2 and not d.isVisible() and d.result() == QDialog.Rejected)
check("Annulla writes nothing", not writes and {f: getattr(lib.get(sid), f) for f in EDIT_FIELDS} == before)
asked.clear()
d = open_dialog()
d.confirm_discard = lambda: asked.append(1) or True
QTest.mouseClick(d.cancel_btn, Qt.LeftButton)
check("no confirmation without changes", not asked and not d.isVisible())

# typed but not yet committed value + Ctrl+S
writes.clear()
d = open_dialog()
d.gain_spin.setFocus()
d.gain_spin.lineEdit().selectAll()
QTest.keyClicks(d.gain_spin, "7")
check("typed value not applied before Enter (no keyboard tracking)", d._gain_db != 7.0)
QTest.keyClick(d, Qt.Key_S, Qt.ControlModifier)
pump(0.02)
check("Ctrl+S commits the value being typed", writes and writes[-1][1]["gain_db"] == 7.0, str(writes))
lib.update_sound(sid, gain_db=0.0)
writes.clear()

# --- Ripristina originale ----------------------------------------------------------------------------
lib.update_sound(sid, trim_start_ms=300, trim_end_ms=2500, fade_in_ms=100, fade_out_ms=200, gain_db=-4,
                 normalize=True)
writes.clear()
d = open_dialog()
check("dialog loads the stored edits", d.edits() == {"trim_start_ms": 300, "trim_end_ms": 2500, "fade_in_ms": 100,
                                                     "fade_out_ms": 200, "gain_db": -4.0, "normalize": True})
QTest.mouseClick(d.reset_btn, Qt.LeftButton)
check("Ripristina originale clears every field", d.edits() == {"trim_start_ms": 0, "trim_end_ms": None,
      "fade_in_ms": 0, "fade_out_ms": 0, "gain_db": 0.0, "normalize": False}, str(d.edits()))
check("Ripristina updates the widgets", d.start_spin.value() == 0 and abs(d.end_spin.value() - 4) < 1e-9
      and d.gain_slider.value() == 0 and not d.normalize_check.isChecked() and d.fade_in_slider.value() == 0)
check("Ripristina does not write by itself", not writes and lib.get(sid).has_edits())
QTest.keyClick(d, Qt.Key_S, Qt.ControlModifier)
pump(0.02)
check("Ctrl+S saves", len(writes) == 1 and not lib.get(sid).has_edits() and not d.isVisible())

# --- preview ---------------------------------------------------------------------------------------
lib.update_sound(sid, trim_start_ms=1000, trim_end_ms=3000)
eng.preview_calls.clear()
d = open_dialog()
check("still nothing plays after loading", not eng.preview_calls)
QTest.keyClick(d, Qt.Key_Space)
pump(0.02)
check("Space starts the preview from the selection start",
      eng.preview_calls == [(wav, d.edits(), 0)] and d.is_previewing() and d._play.is_playing(), str(eng.preview_calls))
eng.preview_position.emit(1800)
pump(0.02)
check("playhead follows preview_position", d.wave.playhead() == 1800)
d.gain_spin.setValue(3.0)
d.fade_in_slider.setValue(100)
pump(0.05)
check("edit while previewing: debounced (no immediate restart)", len(eng.preview_calls) == 1)
wait_for(lambda: len(eng.preview_calls) > 1, 1.0)
pump(0.25)
check("edit while previewing restarts once from the current position",
      len(eng.preview_calls) == 2 and eng.preview_calls[1] == (wav, d.edits(), 800), str(eng.preview_calls[1:]))
check("still previewing after the restart", d.is_previewing())
QTest.keyClick(d, Qt.Key_Space)
pump(0.02)
check("Space again stops the preview", eng.stop_preview_calls >= 1 and not eng.previewing and not d.is_previewing())
d.gain_spin.setValue(1.0)
pump(0.3)
check("edits while stopped do not start a preview", len(eng.preview_calls) == 2)
QTest.mouseClick(d._play, Qt.LeftButton)
check("play button starts the preview", len(eng.preview_calls) == 3 and eng.preview_calls[-1][2] == 0)
eng.finish_preview()
pump(0.02)
check("preview_stopped resets the play button", not d.is_previewing() and not d._play.is_playing())
QTest.mouseClick(d._play, Qt.LeftButton)
eng.fail_preview("Nessun dispositivo di uscita audio disponibile")
pump(0.02)
check("preview_failed shown inline", "Anteprima non riuscita" in d.status_text() and not d.is_previewing(),
      d.status_text())
y = d.wave.handle_pos("start").y() + 30
QTest.mouseClick(d.wave, Qt.LeftButton, Qt.NoModifier, QPointF(x_of(d, 2000), y).toPoint())
pump(0.02)
off = eng.preview_calls[-1][2]
check("click on the waveform previews from that point", len(eng.preview_calls) == 5 and abs(off - 1000) <= 12, str(off))
QTest.mouseClick(d.wave, Qt.LeftButton, Qt.NoModifier, QPointF(x_of(d, 3600), y).toPoint())
check("click after the selection previews from its start", eng.preview_calls[-1][2] == 0)
eng.preview_position.emit(2500)
QTest.keyClick(d, Qt.Key_Home)
check("Home restarts the preview at the selection start", eng.preview_calls[-1][2] == 0 and d.is_previewing())
QTest.keyClick(d, Qt.Key_End)
check("End jumps to the selection end (preview stops)", not d.is_previewing() and d.wave.playhead() == 3000)
QTest.keyClick(d, Qt.Key_Home)
check("Home while stopped only moves the playhead", d.wave.playhead() == 1000 and not d.is_previewing())

# closing stops the preview, on every path
for how in ("Annulla", "Esc", "close", "Salva", "dirty Annulla"):
    d.confirm_discard = lambda: True
    if not d.isVisible():
        d = open_dialog()
    QTest.mouseClick(d._play, Qt.LeftButton)
    if how == "dirty Annulla":
        d.gain_spin.setValue(-1.5)
    n = eng.stop_preview_calls
    if how in ("Annulla", "dirty Annulla"):
        QTest.mouseClick(d.cancel_btn, Qt.LeftButton)
    elif how == "Esc":
        QTest.keyClick(d, Qt.Key_Escape)
    elif how == "close":
        d.close()
    else:
        d.save()
    pump(0.02)
    check(f"closing ({how}) stops the preview", not d.isVisible() and eng.stop_preview_calls > n
          and not eng.previewing, f"{eng.stop_preview_calls} {n}")
    eng.preview_position.emit(1234)   # late signals after closing must be harmless
    pump(0.02)
    d = open_dialog()

# --- export ------------------------------------------------------------------------------------------
dest = os.path.join(tmp, "Voce (modificato).wav")
check("default export name", d._default_export_path() == os.path.join(tmp, "Voce (modificato).mp3"),
      d._default_export_path())
d.ask_export_path = lambda: dest
d.gain_spin.setValue(4.0)
eng.export_error = ""
QTest.mouseClick(d.export_btn, Qt.LeftButton)
check("export calls the engine with dest and current edits", eng.export_calls[-1] == (wav, d.edits(), dest))
check("export button disabled while exporting", not d.export_btn.isEnabled() and "corso" in d.status_text())
wait_for(lambda: d.export_btn.isEnabled(), 2)
check("export success shown inline", "Esportato" in d.status_text() and d.add_btn.isVisibleTo(d), d.status_text())
n_sounds = len(lib.sounds)
QTest.mouseClick(d.add_btn, Qt.LeftButton)
check("'Aggiungi alla soundboard' adds the exported file", len(lib.sounds) == n_sounds + 1
      and lib.sounds[-1].path == dest and not d.add_btn.isVisibleTo(d), d.status_text())
eng.export_error = "codec non disponibile"
QTest.mouseClick(d.export_btn, Qt.LeftButton)
wait_for(lambda: d.export_btn.isEnabled(), 2)
check("export failure shown inline", "non riuscita" in d.status_text() and "codec" in d.status_text()
      and not d.add_btn.isVisibleTo(d), d.status_text())
d.ask_export_path = lambda: wav
QTest.mouseClick(d.export_btn, Qt.LeftButton)
check("export over the original is refused", "diverso" in d.status_text() and eng.export_calls[-1][2] != wav)
d.ask_export_path = lambda: None
n = len(eng.export_calls)
QTest.mouseClick(d.export_btn, Qt.LeftButton)
check("cancelled save dialog exports nothing", len(eng.export_calls) == n)
close_quietly(d)

# --- Salva error shown inline ----------------------------------------------------------------------
d = open_dialog()
lib.update_sound = lambda *_a, **_k: (_ for _ in ()).throw(ValueError("La parte da tenere deve durare almeno 50 ms"))
d.save()
check("ValueError from update_sound shown inline, dialog stays open",
      "almeno 50 ms" in d.status_text() and d.isVisible())
lib.update_sound = _recording_update
close_quietly(d)

# --- loading / error states ------------------------------------------------------------------------
manual = FakeWaveformLoader()
manual.result = None
d = open_dialog(loader=manual)
check("loading state", d.wave.state() == "loading" and not d.start_spin.isEnabled()
      and not d.fade_in_slider.isEnabled() and d.gain_slider.isEnabled())
manual.fail("ffmpeg: errore di decodifica")
pump(0.02)
check("error state", d.wave.state() == "error" and "decodifica" in d.wave._message
      and not d.start_spin.isEnabled() and d.normalize_check.isEnabled())
writes.clear()
d.gain_spin.setValue(1.5)
d.save()
check("save after a loader error keeps the stored trim", writes and writes[-1][1]["trim_start_ms"] == 1000
      and writes[-1][1]["trim_end_ms"] == 3000 and writes[-1][1]["gain_db"] == 1.5, str(writes))
check("loader cancelled on close", manual.cancelled)
manual2 = FakeWaveformLoader()
manual2.result = None
d = open_dialog(loader=manual2)
d.gain_spin.setValue(-2.0)
manual2.finish(fake_peaks(2000), DUR)
pump(0.02)
check("changes made while loading survive the load", d.edits()["gain_db"] == -2.0 and d.wave.state() == "ready"
      and d.edits()["trim_start_ms"] == 1000)
close_quietly(d)

# peaks cache: reopening the same unchanged file does not decode it again
editor.clear_waveform_cache()
d = open_dialog()
close_quietly(d)
n_loaders = len(FakeWaveformLoader.instances)
d = AudioEditorDialog(lib, eng, sid)
d.show()
wait_for(lambda: d.wave.state() != "loading", 2)
check("reopening uses the cached peaks", d.wave.state() == "ready" and len(FakeWaveformLoader.instances) == n_loaders)
close_quietly(d)
gone = make_tone(os.path.join(tmp, "sparito.wav"), 440, 0.5)
gid = lib.add_sound(gone, "Sparito").id
os.remove(gone)
d = open_dialog(gid)
check("missing file -> error state", d.wave.state() == "error" and "non trovato" in d.wave._message)
close_quietly(d)

# --- zoom / scroll / smoothness ------------------------------------------------------------------------
d = open_dialog()
wv = d.wave
c = QPointF(x_of(d, 1500), wv.height() / 2)
wheel(wv, c, 120)
check("wheel zooms in around the cursor", wv.zoom() == 2 and abs(wv.x_to_time(c.x()) - 1500) < 3)
for _ in range(10):
    wheel(wv, c, 120)
check("zoom capped at 32x", wv.zoom() == 32 and d._zoom_label.text() == "32x")
for _ in range(3):
    wheel(wv, c, -120)
check("wheel out", wv.zoom() == 4 and d._scroll.isEnabled())
v0 = wv.view_start()
d._scroll.setValue(d._scroll.value() + 500)
check("scrollbar scrolls the view", abs(wv.view_start() - (v0 + 500)) < 1)
wheel(wv, c, 0, -120)
check("horizontal wheel scrolls", wv.view_start() > v0 + 500)
t0 = time.perf_counter()
for z in (1, 32):
    wv.set_zoom(z)
    for _ in range(20):
        wv.repaint()
avg = (time.perf_counter() - t0) / 40 * 1000
check("painting 2000 buckets stays fast", avg < 15, f"{avg:.2f} ms/paint")
QTest.mouseClick(d._zoom_out, Qt.LeftButton)
check("zoom buttons", wv.zoom() == 16)
close_quietly(d)

# --- video note --------------------------------------------------------------------------------------
mp4 = make_tone(os.path.join(tmp, "clip.mp4"), 300, 0.5)
vid = lib.add_sound(mp4, "Clip").id
d = open_dialog(vid)
check("video note shown for videos", d._video_note.isVisibleTo(d) and "solo la traccia audio" in d._video_note.text())
close_quietly(d)
d = open_dialog()
check("no video note for audio", not d._video_note.isVisibleTo(d))
close_quietly(d)

# --- entry points: detail panel button and context menu -----------------------------------------------
w = MainWindow(lib, eng, FakeRouter(), hotkeys=FakeHotkeys())
w.resize(1400, 850)
w.show()
pump(0.2)
opened = []


def close_editor_soon():
    def run():
        for tw in QApplication.topLevelWidgets():
            if isinstance(tw, AudioEditorDialog) and tw.isVisible():
                opened.append(tw._id)
                tw.confirm_discard = lambda: True
                tw.reject()
                return
        QTimer.singleShot(50, run)
    QTimer.singleShot(100, run)


w.select_sound(sid)
pump(0.1)
check("panel shows the 'Modificato' badge", w.detail._edited_badge.isVisibleTo(w.detail))
check("panel has the 'Modifica audio…' button", w.detail._edit_audio.text() == "Modifica audio…")
eng.preview_calls.clear()
close_editor_soon()
QTest.mouseClick(w.detail._edit_audio, Qt.LeftButton)
pump(0.1)
check("panel button opens the editor", opened == [sid], str(opened))
other = [s.id for s in lib.sounds if s.id != sid][0]
w.select_sound(other)
pump(0.1)
check("no badge for an unedited sound", not w.detail._edited_badge.isVisibleTo(w.detail))
seen_actions = []


def pick_menu_action():
    menu = QApplication.activePopupWidget()
    if not isinstance(menu, QMenu):
        QTimer.singleShot(50, pick_menu_action)
        return
    seen_actions.extend(a.text() for a in menu.actions())
    act = next((a for a in menu.actions() if a.text() == "Modifica audio…"), None)
    close_editor_soon()
    menu.close()
    if act is not None:
        act.trigger()


QTimer.singleShot(100, pick_menu_action)
w._context_menu(other, w.mapToGlobal(QPoint(300, 300)))
pump(0.3)
check("context menu has 'Modifica audio…'", "Modifica audio…" in seen_actions, str(seen_actions))
check("context menu opens the editor", opened == [sid, other], str(opened))
check("opening the editor from the window never plays", not eng.preview_calls
      and not [c for c in eng.calls if c[0] == "trigger"])
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
pump(0.05)
check("closed editors and context menus are deleted (not kept as window children)",
      not w.findChildren(AudioEditorDialog) and not [m for m in w.findChildren(QMenu) if m.parent() is w],
      f"{len(w.findChildren(AudioEditorDialog))} editors, "
      f"{len([m for m in w.findChildren(QMenu) if m.parent() is w])} menus")
w.close()

# --- real WaveformLoader, if available ------------------------------------------------------------------
try:
    from soundboard.waveform import WaveformLoader
except Exception as exc:  # real loader unavailable
    print(f"SKIP real WaveformLoader: {exc}")
    WaveformLoader = None
if WaveformLoader is not None:
    real = make_tone(os.path.join(tmp, "reale.wav"), 330, 2.5)
    got = {}
    ld = WaveformLoader()
    ld.ready.connect(lambda peaks, dur: got.update(peaks=peaks, dur=dur))
    ld.failed.connect(lambda msg: got.update(err=msg))
    ld.load(real)
    wait_for(lambda: got, 20)
    check("real loader: ready", "peaks" in got and 1000 <= len(got["peaks"]) <= 4000
          and abs(got["dur"] - 2500) < 80, str({k: (len(v) if k == "peaks" else v) for k, v in got.items()}))
    if "peaks" in got:
        import struct
        import wave
        with wave.open(real) as wf:
            raw = wf.readframes(wf.getnframes())
        file_peak = max(abs(v) for v in struct.unpack("<%dh" % (len(raw) // 2), raw)) / 32768.0
        mx = max(max(abs(a), abs(b)) for a, b in got["peaks"])
        check("real loader: peaks match the file's peak", abs(mx - file_peak) < 0.02 and mx <= 1.0,
              f"loader {mx:.3f}, file {file_peak:.3f}")
    import importlib
    importlib.reload(editor)   # restore the real make_waveform_loader
    rid = lib.add_sound(real, "Reale").id
    editor.clear_waveform_cache()
    d = editor.AudioEditorDialog(lib, eng, rid)
    d.show()
    wait_for(lambda: d.wave.state() != "loading", 20)
    check("editor with the real loader", d.wave.state() == "ready" and abs(d.wave.duration() - 2500) < 80,
          d.wave.state() + " " + d.wave._message)
    d.reject()

sys.exit(summary())
