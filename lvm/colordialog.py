"""Shared, dark-themed, non-native colour picker. Custom colours persist via QSettings."""
from __future__ import annotations

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QColorDialog, QWidget

from .theme import ACCENT, ACCENT_HOVER, BG, BORDER, CARD, FIELD, MUTED, TEXT

_KEY = "customColors"
_SLOTS = 16

QSS = f"""
QColorDialog {{ background:{BG}; color:{TEXT}; }}
QColorDialog QLabel {{ color:{TEXT}; background:transparent; }}
QColorDialog QLineEdit, QColorDialog QSpinBox {{
    background:{FIELD}; color:{TEXT}; border:1px solid #4A4F5C; border-radius:4px; padding:3px 4px;
    selection-background-color:{ACCENT}; selection-color:white; }}
QColorDialog QLineEdit:focus, QColorDialog QSpinBox:focus {{ border-color:{ACCENT}; }}
QColorDialog QSpinBox::up-button, QColorDialog QSpinBox::down-button {{
    background:{CARD}; border-left:1px solid #4A4F5C; width:16px; }}
QColorDialog QSpinBox::up-button:hover, QColorDialog QSpinBox::down-button:hover {{ background:{BORDER}; }}
QColorDialog QSpinBox::up-arrow {{ image:none; width:0; height:0;
    border-left:4px solid transparent; border-right:4px solid transparent; border-bottom:5px solid {TEXT}; }}
QColorDialog QSpinBox::down-arrow {{ image:none; width:0; height:0;
    border-left:4px solid transparent; border-right:4px solid transparent; border-top:5px solid {TEXT}; }}
QColorDialog QPushButton {{ background:{CARD}; color:{TEXT}; border:1px solid #4A4F5C; border-radius:6px;
    padding:5px 12px; min-width:70px; }}
QColorDialog QPushButton:hover {{ border-color:{ACCENT}; }}
QColorDialog QPushButton:default {{ background:{ACCENT}; border:1px solid {ACCENT}; color:white; font-weight:600; }}
QColorDialog QPushButton:default:hover {{ background:{ACCENT_HOVER}; }}
"""


def _dark_palette() -> QPalette:
    p = QPalette()
    for role, c in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, FIELD), (QPalette.AlternateBase, CARD),
        (QPalette.Text, TEXT), (QPalette.Button, CARD), (QPalette.ButtonText, TEXT),
        (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, "#FFFFFF"), (QPalette.PlaceholderText, MUTED),
        # swatch grids draw their cell frames with these roles: keep them visible on dark
        (QPalette.Dark, "#8A90A0"), (QPalette.Mid, "#6A7080"), (QPalette.Midlight, "#4A4F5C"),
        (QPalette.Shadow, "#8A90A0"), (QPalette.Light, "#B0B5C3"),
    ):
        p.setColor(role, QColor(c))
    return p


def _load_custom(dlg: QColorDialog, settings: QSettings):
    for i in range(_SLOTS):
        v = settings.value(f"{_KEY}/{i}")
        if v:
            c = QColor(str(v))
            if c.isValid():
                QColorDialog.setCustomColor(i, c)


def _save_custom(settings: QSettings):
    for i in range(_SLOTS):
        settings.setValue(f"{_KEY}/{i}", QColorDialog.customColor(i).name(QColor.HexArgb))
    settings.sync()


def make_dialog(parent: QWidget | None, initial, alpha: bool = False, title: str = "Select Color",
                settings: QSettings | None = None) -> QColorDialog:
    settings = settings or QSettings("LyricVideoMaker", "LyricVideoMaker")
    dlg = QColorDialog(QColor(initial), parent)
    opts = QColorDialog.DontUseNativeDialog
    if alpha:
        opts |= QColorDialog.ShowAlphaChannel
    dlg.setOptions(opts)
    dlg.setWindowTitle(title)
    dlg.setCurrentColor(QColor(initial))
    dlg.setPalette(_dark_palette())
    dlg.setStyleSheet(QSS)
    _load_custom(dlg, settings)
    return dlg


def pick_color(parent: QWidget | None, initial, alpha: bool = False, title: str = "Select Color",
               settings: QSettings | None = None) -> QColor | None:
    """Modal picker. Returns the chosen QColor on OK, else None (caller updates UI only on OK)."""
    settings = settings or QSettings("LyricVideoMaker", "LyricVideoMaker")
    dlg = make_dialog(parent, initial, alpha, title, settings)
    ok = dlg.exec() == QColorDialog.Accepted
    _save_custom(settings)
    return dlg.currentColor() if ok else None
