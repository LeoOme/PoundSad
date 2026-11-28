"""Dark theme: palette, colors and the application style sheet."""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QStyleFactory

# --- Colors -----------------------------------------------------------------
ACCENT = "#2CD3C1"          # teal
ACCENT_2 = "#3BA7F5"        # sky, second stop of the accent gradient
ACCENT_HOVER = "#55E0D1"
ACCENT_PRESSED = "#22B5A6"
ACCENT_TEXT = "#062320"     # text/icons drawn on top of the accent

CHROME = "#16171A"      # sidebar, bottom bar, window background
CONTENT = "#0D0E10"     # main content card (sound grid)
PANEL = "#1A1B1F"       # right detail panel card
SURFACE_2 = "#222429"   # inputs, buttons
SURFACE_3 = "#2B2E34"   # hover
SURFACE_4 = "#363A42"   # pressed / checked
BORDER = "#25272C"
TEXT = "#F1F2F4"
TEXT_DIM = "#A3A8B2"
TEXT_FAINT = "#6C717B"
SUCCESS = "#3FD08A"
WARNING = "#F0B44C"
DANGER = "#F06363"

# Letter-tile palette: saturated, white letter readable on all of them.
TILE_PALETTE = [
    "#5468F0",  # indigo
    "#8B55E8",  # violet
    "#D04A94",  # magenta
    "#E5484D",  # red
    "#EE7B30",  # orange
    "#D49B12",  # amber
    "#2FAE66",  # green
    "#139E94",  # teal
    "#2F8AE0",  # blue
    "#6B7AA6",  # slate
    "#B65D35",  # rust
    "#7AA22F",  # olive
]


def qcolor(value, alpha: float | None = None) -> QColor:
    c = QColor(value)
    if alpha is not None:
        c.setAlphaF(alpha)
    return c


def _palette() -> QPalette:
    p = QPalette()
    roles = {
        QPalette.Window: CHROME,
        QPalette.WindowText: TEXT,
        QPalette.Base: SURFACE_2,
        QPalette.AlternateBase: PANEL,
        QPalette.ToolTipBase: SURFACE_3,
        QPalette.ToolTipText: TEXT,
        QPalette.PlaceholderText: TEXT_FAINT,
        QPalette.Text: TEXT,
        QPalette.Button: SURFACE_2,
        QPalette.ButtonText: TEXT,
        QPalette.BrightText: "#FFFFFF",
        QPalette.Highlight: ACCENT,
        QPalette.HighlightedText: ACCENT_TEXT,
        QPalette.Link: ACCENT,
        QPalette.Light: SURFACE_4,
        QPalette.Midlight: SURFACE_3,
        QPalette.Mid: SURFACE_2,
        QPalette.Dark: "#08090A",
        QPalette.Shadow: "#000000",
    }
    for role, color in roles.items():
        p.setColor(QPalette.All, role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(TEXT_FAINT))
    p.setColor(QPalette.Disabled, QPalette.Highlight, QColor(SURFACE_4))
    return p


# --- Generated style-sheet assets (check marks, arrows) ----------------------

_asset_dir: Path | None = None


def _write_assets() -> Path:
    global _asset_dir
    if _asset_dir is not None:
        return _asset_dir
    d = Path(tempfile.mkdtemp(prefix="soundboard-theme-"))
    atexit.register(shutil.rmtree, d, True)

    def make(name: str, size: int, draw) -> None:
        for scale, suffix in ((1, ""), (2, "@2x")):
            pm = QPixmap(size * scale, size * scale)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.scale(scale, scale)
            draw(p, size)
            p.end()
            pm.save(str(d / f"{name}{suffix}.png"), "PNG")

    def pen(color, width):
        pn = QPen(QColor(color), width)
        pn.setCapStyle(Qt.RoundCap)
        pn.setJoinStyle(Qt.RoundJoin)
        return pn

    def check(p, s):
        p.setPen(pen(ACCENT_TEXT, 2.0))
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.52)
        path.lineTo(s * 0.43, s * 0.70)
        path.lineTo(s * 0.77, s * 0.32)
        p.drawPath(path)

    def dash(p, s):
        p.setPen(pen(ACCENT, 2.2))
        p.drawLine(QPointF(s * 0.30, s * 0.5), QPointF(s * 0.70, s * 0.5))

    def chevron(color):
        def draw(p, s):
            p.setPen(pen(color, 1.6))
            p.drawPolyline([QPointF(s * 0.28, s * 0.40), QPointF(s * 0.5, s * 0.62), QPointF(s * 0.72, s * 0.40)])
        return draw

    make("check", 16, check)
    make("dash", 16, dash)
    make("chevron", 16, chevron(TEXT_DIM))
    make("chevron-disabled", 16, chevron(TEXT_FAINT))
    _asset_dir = d
    return d


def _stylesheet(assets: Path) -> str:
    a = assets.as_posix()
    return f"""
* {{ outline: none; }}
QMainWindow, QWidget#central {{ background: {CHROME}; }}
QWidget#sidebar {{ background: {CHROME}; }}
QFrame#contentCard {{
    background: {CONTENT};
    border-radius: 14px;
}}
QFrame#detailPanel {{
    background: {PANEL};
    border-radius: 14px;
}}
QWidget#bottomBar {{ background: {CHROME}; }}
QWidget#transparent, QStackedWidget#pages, QStackedWidget#views, QScrollArea#settingsScroll,
QWidget#settingsBody {{
    background: transparent;
}}
QFrame#settingsCard {{
    background: {PANEL};
    border-radius: 12px;
}}
QFrame#hline {{
    background: {BORDER};
    border: none;
    min-height: 1px; max-height: 1px;
}}
QFrame#vline {{
    background: {SURFACE_3};
    border: none;
    min-width: 1px; max-width: 1px;
}}
QLabel {{ color: {TEXT}; background: transparent; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: 700; }}
QLabel#sectionTitle {{ font-size: 14px; font-weight: 600; }}
QLabel#cardTitle {{ font-size: 14px; font-weight: 600; }}
QLabel#caption {{ color: {TEXT_DIM}; font-size: 12px; }}
QLabel#hint {{ color: {TEXT_FAINT}; font-size: 12px; }}
QLabel#dim {{ color: {TEXT_DIM}; }}
QLabel#emptyTitle {{ font-size: 17px; font-weight: 600; }}
QLabel#percent {{ color: {TEXT_DIM}; font-size: 12px; }}

QLineEdit, QSpinBox, QComboBox {{
    background: {SURFACE_2};
    color: {TEXT};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: {ACCENT};
    selection-color: {ACCENT_TEXT};
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {SURFACE_4}; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QLineEdit#search {{
    border-radius: 11px;
    padding: 8px 12px 8px 6px;
    font-size: 14px;
    background: {SURFACE_2};
}}
QLineEdit#nameEdit {{
    background: transparent;
    font-size: 17px;
    font-weight: 700;
    padding: 4px 6px;
}}
QLineEdit#nameEdit:hover {{ background: {SURFACE_2}; border-color: transparent; }}
QLineEdit#nameEdit:focus {{ background: {SURFACE_2}; border-color: {ACCENT}; }}
QSpinBox {{ padding: 0px; padding-right: 0px; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 0px; border: none; }}
QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{
    border: none;
    width: 24px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}}
QComboBox::down-arrow {{ image: url({a}/chevron.png); width: 14px; height: 14px; }}
QComboBox::down-arrow:disabled {{ image: url({a}/chevron-disabled.png); }}
QComboBox QAbstractItemView {{
    background: {SURFACE_2};
    color: {TEXT};
    border: 1px solid {SURFACE_3};
    padding: 4px;
    selection-background-color: {SURFACE_3};
    selection-color: {TEXT};
    outline: none;
}}

QPushButton {{
    background: {SURFACE_2};
    color: {TEXT};
    border: none;
    border-radius: 9px;
    padding: 8px 14px;
    font-weight: 600;
}}
QPushButton:hover {{ background: {SURFACE_3}; }}
QPushButton:pressed {{ background: {SURFACE_4}; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; background: {SURFACE_2}; }}
QPushButton#primary, QPushButton:default {{ background: {ACCENT}; color: {ACCENT_TEXT}; }}
QPushButton#primary:hover, QPushButton:default:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#primary:pressed, QPushButton:default:pressed {{ background: {ACCENT_PRESSED}; }}
QPushButton#dangerOutline {{
    background: transparent;
    color: {DANGER};
    border: 1px solid {qcolor(DANGER, 0.35).name(QColor.HexArgb)};
}}
QPushButton#dangerOutline:hover {{ background: {qcolor(DANGER, 0.12).name(QColor.HexArgb)}; }}
QPushButton#danger {{ background: {DANGER}; color: #FFFFFF; }}
QPushButton#danger:hover {{ background: #F37C7C; }}
QPushButton#link {{
    background: transparent;
    color: {TEXT_DIM};
    padding: 2px 6px;
    font-weight: 500;
    font-size: 12px;
}}
QPushButton#link:hover {{ color: {ACCENT}; }}

QToolButton {{
    background: transparent;
    color: {TEXT};
    border: none;
    border-radius: 8px;
    padding: 5px;
}}
QToolButton:hover {{ background: {SURFACE_3}; }}
QToolButton:pressed {{ background: {SURFACE_4}; }}
QToolButton:checked {{ background: {SURFACE_3}; }}
QToolButton::menu-indicator {{ image: none; width: 0px; }}
QToolButton#navButton {{ border-radius: 11px; padding: 0px; }}
QToolButton#navButton:checked {{ background: {ACCENT}; }}
QToolButton#navButton:checked:hover {{ background: {ACCENT_HOVER}; }}
QToolButton#chip {{
    background: {SURFACE_2};
    color: {TEXT_DIM};
    padding: 3px 8px;
    font-size: 12px;
    border-radius: 7px;
}}
QToolButton#chip:hover {{ color: {TEXT}; background: {SURFACE_3}; }}

QWidget#segmented {{ background: {SURFACE_2}; border-radius: 8px; }}
QToolButton#segment {{
    color: {TEXT_DIM};
    background: transparent;
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
}}
QToolButton#segment:hover {{ color: {TEXT}; }}
QToolButton#segment:checked {{ background: {SURFACE_4}; color: {TEXT}; }}
QWidget#segmented[large="true"] {{ border-radius: 10px; }}
QWidget#segmented[large="true"] QToolButton#segment {{ padding: 6px 14px; font-size: 13px; border-radius: 8px; }}
QWidget#segmented[large="true"] QToolButton#segment:checked {{ background: {ACCENT}; color: {ACCENT_TEXT}; font-weight: 600; }}

QCheckBox {{ color: {TEXT}; spacing: 10px; background: transparent; }}
QCheckBox::indicator {{
    width: 18px; height: 18px;
    border-radius: 5px;
    border: 1.5px solid {TEXT_FAINT};
    background: transparent;
}}
QCheckBox::indicator:hover {{ border-color: {TEXT_DIM}; }}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
    image: url({a}/check.png);
}}
QCheckBox::indicator:indeterminate {{
    border-color: {ACCENT};
    image: url({a}/dash.png);
}}

QSlider {{ background: transparent; min-height: 18px; }}
QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {SURFACE_4}; }}
QSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px; background: {ACCENT}; }}
QSlider::sub-page:horizontal:disabled {{ background: {TEXT_FAINT}; }}
QSlider::handle:horizontal {{
    background: #F4F5F7;
    width: 14px; height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QSlider::handle:horizontal:hover {{ background: #FFFFFF; }}
QSlider::handle:horizontal:disabled {{ background: {TEXT_FAINT}; }}

QListView {{ background: transparent; border: none; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 6px 2px 6px 0px; }}
QScrollBar::handle:vertical {{ background: {SURFACE_3}; border-radius: 4px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {SURFACE_4}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollBar:horizontal {{ height: 0px; }}

QMenu {{
    background: {SURFACE_2};
    color: {TEXT};
    border: 1px solid {SURFACE_3};
    border-radius: 10px;
    padding: 5px;
}}
QMenu::item {{ padding: 6px 24px 6px 12px; border-radius: 6px; background: transparent; }}
QMenu::item:selected {{ background: {SURFACE_3}; }}
QMenu::item:disabled {{ color: {TEXT_FAINT}; }}
QMenu::separator {{ height: 1px; background: {SURFACE_3}; margin: 4px 6px; }}
QMenu::indicator {{ width: 0px; }}
QMenu::icon {{ padding-left: 6px; }}

QToolTip {{
    background: {SURFACE_3};
    color: {TEXT};
    border: 1px solid {SURFACE_4};
    border-radius: 6px;
    padding: 5px 8px;
}}
QDialog, QMessageBox {{ background: {PANEL}; }}
"""


_applied = False


def apply_theme(app: QApplication | None = None) -> None:
    """Fusion + dark palette + style sheet. Safe to call more than once."""
    global _applied
    app = app or QApplication.instance()
    if app is None or _applied:
        return
    _applied = True
    fusion = QStyleFactory.create("Fusion")
    if fusion is not None:
        app.setStyle(fusion)
    app.setPalette(_palette())
    app.setStyleSheet(_stylesheet(_write_assets()))


def prepare_menu(menu: QMenu) -> QMenu:
    """Rounded popup menus: transparent corners outside the QSS border-radius."""
    menu.setAttribute(Qt.WA_TranslucentBackground, True)
    menu.setWindowFlag(Qt.FramelessWindowHint, True)
    menu.setWindowFlag(Qt.NoDropShadowWindowHint, True)
    menu.setToolTipsVisible(True)
    return menu
