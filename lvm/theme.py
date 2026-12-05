"""Dark theme: Fusion + dark palette + one accent colour (custom QSS; pyqtdarktheme doesn't support
current Python/PySide6 releases)."""
from __future__ import annotations

import os
import sys

import qtawesome as qta
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = "#7C6CFF"
ACCENT_HOVER = "#9588FF"
BG, CARD, FIELD, BORDER = "#14161B", "#1C1F26", "#12141A", "#2C303B"
TEXT, MUTED = "#E6E8EE", "#8A90A0"


def resource(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def icon(name: str, color: str = MUTED) -> QIcon:
    return qta.icon(f"fa5s.{name}", color=color, color_disabled="#4A4F5C")


def apply(app: QApplication):
    app.setStyle("Fusion")
    p = QPalette()
    for role, c in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, FIELD), (QPalette.AlternateBase, CARD),
        (QPalette.Text, TEXT), (QPalette.Button, CARD), (QPalette.ButtonText, TEXT), (QPalette.ToolTipBase, CARD),
        (QPalette.ToolTipText, TEXT), (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, "#FFFFFF"),
        (QPalette.PlaceholderText, MUTED), (QPalette.Link, ACCENT),
    ):
        p.setColor(role, QColor(c))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, QColor("#5A5F6C"))
    app.setPalette(p)
    app.setStyleSheet(QSS)


QSS = f"""
QToolTip {{ background:{CARD}; color:{TEXT}; border:1px solid {BORDER}; padding:4px; }}
QScrollArea {{ border:none; background:transparent; }}
QSplitter::handle {{ background:{BG}; }}
QStatusBar {{ background:{CARD}; color:{MUTED}; border-top:1px solid {BORDER}; }}
QStatusBar::item {{ border:none; }}
QFrame#card {{ background:{CARD}; border:1px solid {BORDER}; border-radius:10px; }}
QLabel#sectionTitle {{ font-size:13px; font-weight:600; color:{TEXT}; }}
QLabel#muted {{ color:{MUTED}; }}
QLabel#preview {{ background:#0C0D11; border:1px solid {BORDER}; border-radius:10px; color:{MUTED}; }}
QPushButton {{ background:{FIELD}; border:1px solid {BORDER}; border-radius:6px; padding:5px 10px; }}
QPushButton:hover {{ border-color:{ACCENT}; }}
QPushButton:disabled {{ color:#5A5F6C; }}
QPushButton#render {{ background:{ACCENT}; border:none; color:white; font-size:16px; font-weight:700;
    padding:12px 28px; border-radius:10px; }}
QPushButton#render:hover {{ background:{ACCENT_HOVER}; }}
QPushButton#render:disabled {{ background:#3A3760; color:#8A87B5; }}
QPushButton#flat {{ background:transparent; border:none; padding:4px; }}
QPushButton#flat:hover {{ background:{BORDER}; border-radius:6px; }}
QFrame#zone {{ background:{FIELD}; border:1px dashed #3B404D; border-radius:8px; }}
QFrame#zone:hover {{ border-color:{ACCENT}; }}
QFrame#zone[filled="true"] {{ border:1px solid {BORDER}; background:{FIELD}; }}
QFrame#zone[filled="true"]:hover {{ border-color:{ACCENT}; }}
QLabel#thumb {{ background:#0C0D11; border-radius:6px; }}
QProgressBar {{ background:{FIELD}; border:1px solid {BORDER}; border-radius:8px; height:20px;
    text-align:center; color:{TEXT}; font-weight:600; }}
QProgressBar::chunk {{ background:{ACCENT}; border-radius:7px; }}
QSlider::groove:horizontal {{ height:6px; background:{BORDER}; border-radius:3px; }}
QSlider::sub-page:horizontal {{ background:{ACCENT}; border-radius:3px; }}
QSlider::handle:horizontal {{ background:white; width:16px; height:16px; margin:-5px 0; border-radius:8px; }}
QCheckBox::indicator:checked {{ background:{ACCENT}; border:1px solid {ACCENT}; border-radius:3px; }}
QCheckBox::indicator:unchecked {{ background:{FIELD}; border:1px solid {BORDER}; border-radius:3px; }}
QCheckBox::indicator {{ width:16px; height:16px; }}
QScrollBar:vertical {{ background:transparent; width:10px; }}
QScrollBar::handle:vertical {{ background:{BORDER}; border-radius:5px; min-height:30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
"""
