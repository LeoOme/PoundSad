"""File pickers, confirmation and the "Edit sound" dialog."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import SUPPORTED_IMAGE_EXTS, SUPPORTED_MEDIA_EXTS
from ..i18n import tr
from . import theme
from .icons import image_preview, symbol_icon
from .widgets import VolumeSlider

_last_dirs: dict[str, str] = {}


def _filter(label: str, exts) -> str:
    pats = " ".join(f"*{e}" for e in sorted(exts))
    return f"{label} ({pats});;{tr('All files')} (*)"


def choose_audio_files(parent: QWidget | None) -> list[str]:
    files, _ = QFileDialog.getOpenFileNames(
        parent, tr("Add sounds"), _last_dirs.get("audio", os.path.expanduser("~")),
        _filter(tr("Audio and video files"), SUPPORTED_MEDIA_EXTS))
    if files:
        _last_dirs["audio"] = str(Path(files[0]).parent)
    return files


def choose_audio_file(parent: QWidget | None, current: str = "") -> str | None:
    start = str(Path(current).parent) if current else _last_dirs.get("audio", os.path.expanduser("~"))
    path, _ = QFileDialog.getOpenFileName(parent, tr("Choose the audio or video file"), start,
                                          _filter(tr("Audio and video files"), SUPPORTED_MEDIA_EXTS))
    if path:
        _last_dirs["audio"] = str(Path(path).parent)
    return path or None


def choose_image(parent: QWidget | None) -> str | None:
    path, _ = QFileDialog.getOpenFileName(
        parent, tr("Choose an image"), _last_dirs.get("image", os.path.expanduser("~")),
        _filter(tr("Images"), SUPPORTED_IMAGE_EXTS))
    if path:
        _last_dirs["image"] = str(Path(path).parent)
    return path or None


def confirm_delete(parent: QWidget | None, name: str) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.NoIcon)
    box.setWindowTitle(tr("Delete sound"))
    box.setText(tr("Delete “{name}”?", name=name))
    box.setInformativeText(tr("The sound will be removed from your soundboard. "
                              "The file on disk is not deleted."))
    delete = box.addButton(tr("Delete"), QMessageBox.DestructiveRole)
    delete.setObjectName("danger")
    cancel = box.addButton(tr("Cancel"), QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is delete


class EditSoundDialog(QDialog):
    """Name, file path, icon and per-sound volume. The volume applies live (Preview uses it);
    Cancel restores the original volume."""

    ICON = 96

    def __init__(self, library, engine, sound_id: str, parent=None):
        super().__init__(parent)
        self._library = library
        self._engine = engine
        self._id = sound_id
        s = library.get(sound_id)
        self._orig_volume = s.volume
        self._icon_path = s.icon          # path currently shown
        self._icon_changed = False
        self.setWindowTitle(tr("Edit sound"))
        self.setModal(True)
        self.setMinimumWidth(500)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(16)

        top = QHBoxLayout()
        top.setSpacing(18)
        icon_col = QVBoxLayout()
        icon_col.setSpacing(8)
        self._preview = QLabel()
        self._preview.setFixedSize(self.ICON, self.ICON)
        icon_col.addWidget(self._preview, 0, Qt.AlignHCenter)
        btns = QHBoxLayout()
        btns.setSpacing(4)
        self._choose_icon = QPushButton(tr("Choose…"))
        self._choose_icon.setObjectName("link")
        self._remove_icon = QPushButton(tr("Remove"))
        self._remove_icon.setObjectName("link")
        btns.addWidget(self._choose_icon)
        btns.addWidget(self._remove_icon)
        icon_col.addLayout(btns)
        icon_col.addStretch(1)
        top.addLayout(icon_col)

        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        name_lbl = QLabel(tr("Name"))
        name_lbl.setObjectName("caption")
        self._name = QLineEdit(s.name)
        self._name.setPlaceholderText(tr("Sound name"))
        path_lbl = QLabel(tr("File"))
        path_lbl.setObjectName("caption")
        self._path = QLineEdit(s.path)
        self._browse = QPushButton(tr("Browse…"))
        self._path_warn = QLabel("")
        self._path_warn.setStyleSheet(f"color: {theme.WARNING}; font-size: 12px;")
        form.addWidget(name_lbl, 0, 0, 1, 2)
        form.addWidget(self._name, 1, 0, 1, 2)
        form.addWidget(path_lbl, 2, 0, 1, 2)
        form.addWidget(self._path, 3, 0)
        form.addWidget(self._browse, 3, 1)
        form.addWidget(self._path_warn, 4, 0, 1, 2)
        form.setRowMinimumHeight(2, 22)
        top.addLayout(form, 1)
        root.addLayout(top)

        vol_lbl = QLabel(tr("Sound volume"))
        vol_lbl.setObjectName("caption")
        root.addWidget(vol_lbl)
        vol = QHBoxLayout()
        vol.setSpacing(10)
        self._slider = VolumeSlider()
        self._slider.setValue(round(s.volume * 100))
        self._spin = QSpinBox()
        self._spin.setRange(0, 100)
        self._spin.setValue(self._slider.value())
        self._spin.setFixedWidth(54)
        self._spin.setButtonSymbols(QSpinBox.NoButtons)
        self._spin.setAlignment(Qt.AlignCenter)
        self._test = QPushButton(tr("Preview"))
        self._test.setIconSize(QSize(16, 16))
        vol.addWidget(self._slider, 1)
        vol.addWidget(self._spin)
        vol.addWidget(self._test)
        root.addLayout(vol)

        root.addStretch(1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self._cancel = QPushButton(tr("Cancel"))
        self._ok = QPushButton(tr("Save"))
        self._ok.setObjectName("primary")
        self._ok.setDefault(True)
        bottom.addWidget(self._cancel)
        bottom.addWidget(self._ok)
        root.addLayout(bottom)

        self._choose_icon.clicked.connect(self._on_choose_icon)
        self._remove_icon.clicked.connect(self._on_remove_icon)
        self._browse.clicked.connect(self._on_browse)
        self._path.textChanged.connect(self._validate)
        self._name.textChanged.connect(self._validate)
        self._name.textChanged.connect(lambda _t: self._update_preview())
        self._slider.valueChanged.connect(self._spin.setValue)
        self._spin.valueChanged.connect(self._slider.setValue)
        self._slider.valueChanged.connect(self._on_volume)
        self._test.clicked.connect(self._on_test)
        self._ok.clicked.connect(self._on_save)
        self._cancel.clicked.connect(self.reject)
        if hasattr(engine, "playing_changed"):
            engine.playing_changed.connect(self._on_playing_changed)
        self._update_preview()
        self._update_test_button()
        self._validate()

    # --- helpers
    def _update_preview(self) -> None:
        dpr = self.devicePixelRatioF()
        self._preview.setPixmap(image_preview(self._icon_path, self.ICON, 12, self._name.text() or "?",
                                              self._id, dpr))
        self._remove_icon.setEnabled(bool(self._icon_path))

    def _validate(self) -> None:
        path = self._path.text().strip()
        msg = ""
        if not path or not os.path.isfile(path):
            msg = tr("File not found")
        elif Path(path).suffix.lower() not in SUPPORTED_MEDIA_EXTS:
            msg = tr("Unsupported format")
        self._path_warn.setText(msg)
        self._ok.setEnabled(bool(self._name.text().strip()) and not msg)

    def _update_test_button(self) -> None:
        playing = False
        try:
            playing = self._engine.is_playing(self._id)
        except Exception:
            pass
        self._test.setText(tr("Stop") if playing else tr("Preview"))
        self._test.setIcon(symbol_icon("stop" if playing else "play", theme.TEXT))

    # --- slots
    def _on_choose_icon(self) -> None:
        path = choose_image(self)
        if path:
            self._icon_path = path
            self._icon_changed = True
            self._update_preview()

    def _on_remove_icon(self) -> None:
        self._icon_path = None
        self._icon_changed = True
        self._update_preview()

    def _on_browse(self) -> None:
        path = choose_audio_file(self, self._path.text())
        if path:
            self._path.setText(path)

    def _on_volume(self, v: int) -> None:
        try:
            self._library.update_sound(self._id, volume=v / 100.0)
        except (KeyError, ValueError):
            pass

    def _on_test(self) -> None:
        if self._engine.is_playing(self._id):
            self._engine.stop(self._id)
        else:
            self._engine.trigger(self._id)
        self._update_test_button()

    def _on_playing_changed(self, sound_id: str, _playing: bool) -> None:
        if sound_id == self._id:
            self._update_test_button()

    def _on_save(self) -> None:
        s = self._library.get(self._id)
        if s is None:
            self.reject()
            return
        fields = {}
        name = self._name.text().strip()
        path = self._path.text().strip()
        if name and name != s.name:
            fields["name"] = name
        if path and path != s.path:
            fields["path"] = path
        try:
            # icon first: it is the step that fails on bad images or disk errors, and nothing
            # must be renamed/relinked when it does (Cancel can't undo that)
            if self._icon_changed:
                self._library.set_icon(self._id, self._icon_path)
                self._icon_changed = False
            if fields:
                self._library.update_sound(self._id, **fields)
        except (KeyError, ValueError, OSError) as exc:
            self._path_warn.setText(str(exc))
            return
        self.accept()

    def reject(self) -> None:
        s = self._library.get(self._id)
        if s is not None and abs(s.volume - self._orig_volume) > 1e-6:
            try:
                self._library.update_sound(self._id, volume=self._orig_volume)
            except (KeyError, ValueError):
                pass
        super().reject()

    def done(self, r):
        if hasattr(self._engine, "playing_changed"):
            try:
                self._engine.playing_changed.disconnect(self._on_playing_changed)
            except (RuntimeError, TypeError):
                pass
        super().done(r)
