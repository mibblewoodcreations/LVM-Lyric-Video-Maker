"""Reusable widgets and thread helpers."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPixmap
from PySide6.QtWidgets import (QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider,
                               QToolButton, QVBoxLayout, QWidget)

from . import ffmpeg as ff
from .vizrender import Cancel
from .theme import ACCENT, MUTED, icon


class Worker(QThread):
    """Run fn() off the UI thread; emit its result (or the exception)."""
    done = Signal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            r = self.fn()
        except Exception as e:  # noqa: BLE001
            r = e
        self.done.emit(r)


class Job(QThread):
    progress = Signal(float)
    finished_ok = Signal(bool, str)

    def __init__(self, cmd, duration=None):
        super().__init__()
        self.cmd, self.duration, self.runner = cmd, duration, ff.Runner()

    def run(self):
        ok, msg = self.runner.run(self.cmd, self.duration, self.progress.emit)
        self.finished_ok.emit(ok, msg)

    def cancel(self):
        self.runner.cancel()


class FuncJob(QThread):
    """Job-compatible thread for the Python-side visualizer: fn(cancel, progress_cb) -> (ok, message)."""
    progress = Signal(float)
    finished_ok = Signal(bool, str)

    def __init__(self, fn):
        super().__init__()
        self.fn, self.token = fn, Cancel()

    def run(self):
        try:
            ok, msg = self.fn(self.token, self.progress.emit)
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"{type(e).__name__}: {e}"
        if self.token.cancelled:
            ok, msg = False, "Cancelled"
        self.finished_ok.emit(ok, msg)

    def cancel(self):
        self.token.cancel()


class ColorButton(QPushButton):
    changed = Signal()

    def __init__(self, color="#FFFFFF"):
        super().__init__()
        self.setFixedSize(56, 26)
        self.set_color(color)
        self.clicked.connect(self._pick)

    def set_color(self, c: str):
        self._c = c
        self.setStyleSheet(f"background:{c}; border:1px solid #555; border-radius:6px;")

    def color(self) -> str:
        return self._c

    def _pick(self):
        from .colordialog import pick_color
        c = pick_color(self, QColor(self._c))
        if c is not None and c.isValid():
            self.set_color(c.name().upper())
            self.changed.emit()


class Section(QFrame):
    """Card with an icon + title header; add content via .body (QVBoxLayout)."""

    def __init__(self, title: str, icon_name: str):
        super().__init__()
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 14)
        outer.setSpacing(10)
        h = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(icon(icon_name, ACCENT).pixmap(16, 16))
        t = QLabel(title.upper())
        t.setObjectName("sectionTitle")
        h.addWidget(ic)
        h.addWidget(t)
        h.addStretch()
        outer.addLayout(h)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outer.addLayout(self.body)


class Collapsible(QWidget):
    """Header button that folds a QFormLayout (.body) away."""

    def __init__(self, title: str, expanded: bool = False):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(6)
        self.btn = QToolButton()
        self.btn.setText(" " + title)
        self.btn.setCheckable(True)
        self.btn.setChecked(expanded)
        self.btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.btn.setStyleSheet("QToolButton{border:none;font-weight:600;text-align:left;padding:4px 0;}")
        self.btn.setProperty("wheelBlock", True)  # header never reacts to the wheel
        self.btn.toggled.connect(self._toggle)
        self.box = QWidget()
        self.body = QFormLayout(self.box)
        self.body.setContentsMargins(4, 2, 0, 6)
        self.body.setHorizontalSpacing(10)
        self.body.setLabelAlignment(Qt.AlignLeft)
        v.addWidget(self.btn)
        v.addWidget(self.box)
        self._toggle(expanded)

    def _toggle(self, on: bool):
        self.btn.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.box.setVisible(on)


class SliderRow(QWidget):
    """Horizontal slider with a live value label."""
    valueChanged = Signal(int)

    def __init__(self, lo: int, hi: int, value: int, suffix: str = ""):
        super().__init__()
        self.suffix = suffix
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(lo, hi)
        self.label = QLabel()
        self.label.setMinimumWidth(56)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.slider, 1)
        h.addWidget(self.label)
        self.slider.valueChanged.connect(self._changed)
        self.slider.setValue(value)
        self._changed(value)

    def _changed(self, v: int):
        self.label.setText(f"{v}{self.suffix}")
        self.valueChanged.emit(v)

    def value(self) -> int:
        return self.slider.value()

    def setValue(self, v: int):
        self.slider.setValue(int(v))


class DropZone(QFrame):
    """Click-to-browse file slot. Dropping is handled by the window (events bubble up)."""
    browse = Signal()
    cleared = Signal()

    def __init__(self, title: str, icon_name: str, hint: str):
        super().__init__()
        self.setObjectName("zone")
        self.setCursor(Qt.PointingHandCursor)
        self.title, self.icon_name, self.hint = title, icon_name, hint
        self.thumb = QLabel()
        self.thumb.setObjectName("thumb")
        self.thumb.setFixedSize(96, 54)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.name = QLabel()
        self.name.setStyleSheet("font-weight:600;")
        self.sub = QLabel()
        self.sub.setObjectName("muted")
        self.x = QPushButton()
        self.x.setObjectName("flat")
        self.x.setIcon(icon("times"))
        self.x.setToolTip("Clear")
        self.x.setCursor(Qt.ArrowCursor)
        self.x.clicked.connect(self.cleared)
        v = QVBoxLayout()
        v.setSpacing(2)
        v.addStretch()
        v.addWidget(self.name)
        v.addWidget(self.sub)
        v.addStretch()
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 8, 8, 8)
        h.addWidget(self.thumb)
        h.addLayout(v, 1)
        h.addWidget(self.x, 0, Qt.AlignTop)
        self.clear()

    def _set_filled(self, filled: bool):
        self.setProperty("filled", filled)
        self.style().unpolish(self)
        self.style().polish(self)
        self.x.setVisible(filled)

    def clear(self):
        self._set_filled(False)
        self.name.setText(self.title)
        self.sub.setText(self.hint)
        self.thumb.setPixmap(icon(self.icon_name).pixmap(QSize(26, 26)))
        self.setToolTip("")

    def set_info(self, filename: str, sub: str, pix: QPixmap | None = None, tooltip: str = ""):
        self._set_filled(True)
        fm = QFontMetrics(self.name.font())
        self.name.setText(fm.elidedText(filename, Qt.ElideMiddle, 230))
        self.sub.setText(sub)
        self.setToolTip(tooltip or filename)
        if pix is not None and not pix.isNull():
            self.thumb.setPixmap(pix.scaled(self.thumb.size(), Qt.KeepAspectRatioByExpanding,
                                            Qt.SmoothTransformation))
        else:
            self.thumb.setPixmap(icon(self.icon_name, ACCENT).pixmap(QSize(26, 26)))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.browse.emit()


class PreviewLabel(QLabel):
    """Aspect-preserving image that shrinks freely with the window."""

    def __init__(self):
        super().__init__()
        self.setObjectName("preview")
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self._pix: QPixmap | None = None

    def show_pixmap(self, pix: QPixmap):
        self._pix = pix
        self._fit()

    def show_message(self, text: str):
        self._pix = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def _fit(self):
        if self._pix and not self._pix.isNull():
            self.setPixmap(self._pix.scaled(self.size() - QSize(4, 4), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()
