"""Clips & Shorts panel: clip range (line ticklist, scrubber handles, typed times), fades, end card, render queue."""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QSlider, QVBoxLayout, QWidget)

from . import clips
from . import theme
from .theme import icon
from .widgets import Section


class RangeBar(QWidget):
    """Two draggable handles (start / end) over a time track; optional playhead."""
    rangeChanged = Signal(float, float)   # emitted while dragging
    handleMoved = Signal(float)           # time of the handle being dragged (for previews)

    R = 7

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(24)
        self.setMouseTracking(True)
        self.maximum = 180.0
        self.start, self.end = 0.0, 30.0
        self.playhead: float | None = None
        self._drag: str | None = None
        self.setToolTip("Drag the handles to set the clip start and end")

    def set_maximum(self, m: float):
        self.maximum = max(m, 0.1)
        self.update()

    def set_range(self, s: float, e: float):
        self.start, self.end = s, e
        self.update()

    def set_playhead(self, t: float | None):
        self.playhead = t
        self.update()

    def _x(self, t: float) -> float:
        return self.R + (self.width() - 2 * self.R) * min(max(t / self.maximum, 0), 1)

    def _t(self, x: float) -> float:
        return min(max((x - self.R) / max(self.width() - 2 * self.R, 1), 0), 1) * self.maximum

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.BORDER))
        p.drawRoundedRect(QRectF(self.R, cy - 3, self.width() - 2 * self.R, 6), 3, 3)
        xs, xe = self._x(self.start), self._x(self.end)
        p.setBrush(QColor(theme.ACCENT))
        p.drawRect(QRectF(xs, cy - 3, max(xe - xs, 1), 6))
        if self.playhead is not None:
            p.setPen(QPen(QColor(theme.TEXT), 2))
            x = self._x(self.playhead)
            p.drawLine(int(x), 2, int(x), self.height() - 2)
            p.setPen(Qt.NoPen)
        for x in (xs, xe):
            p.setBrush(QColor("white"))
            p.drawRoundedRect(QRectF(x - 4, cy - self.R - 2, 8, 2 * self.R + 4), 3, 3)

    def mousePressEvent(self, e):
        x = e.position().x()
        ds, de = abs(x - self._x(self.start)), abs(x - self._x(self.end))
        self._drag = "s" if ds < de or (ds == de and x < self._x(self.start)) else "e"
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e):
        if not self._drag:
            return
        t = round(self._t(e.position().x()), 2)
        if self._drag == "s":
            self.start = min(t, self.end)
            moved = self.start
        else:
            self.end = max(t, self.start)
            moved = self.end
        self.update()
        self.rangeChanged.emit(self.start, self.end)
        self.handleMoved.emit(moved)

    def mouseReleaseEvent(self, _):
        self._drag = None


class SecondsSlider(QWidget):
    """Slider in tenths of a second with a '0.5 s' label."""
    valueChanged = Signal(float)

    def __init__(self, lo: float, hi: float, value: float):
        super().__init__()
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(round(lo * 10), round(hi * 10))
        self.label = QLabel()
        self.label.setMinimumWidth(48)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.slider, 1)
        h.addWidget(self.label)
        self.slider.valueChanged.connect(self._changed)
        self.setValue(value)
        self._changed(self.slider.value())

    def _changed(self, v: int):
        self.label.setText(f"{v / 10:.1f} s")
        self.valueChanged.emit(v / 10)

    def value(self) -> float:
        return self.slider.value() / 10

    def setValue(self, v: float):
        self.slider.setValue(round(float(v) * 10))


class ClipPanel:
    """Builds the 'Clips & Shorts' section. The main window owns rendering; this owns clip state."""

    def __init__(self, on_range, on_toggle, on_trim, on_queue_render):
        self.on_range = on_range
        self.events: list = []
        self.dur: float | None = None
        self.song = ""
        self.out_dir = ""
        self.start, self.end = 0.0, 30.0
        self._auto_out = True
        self._busy = False
        self.section = Section("Clips & Shorts", "cut")
        b = self.section.body

        self.enable = QCheckBox("Clip: render only part of the song")
        self.enable.setToolTip("Off = the full song, as before")
        self.enable.toggled.connect(self._toggled)
        self.enable.toggled.connect(on_toggle)
        b.addWidget(self.enable)
        self.box = QWidget()
        v = QVBoxLayout(self.box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        b.addWidget(self.box)

        self.lines_hint = QLabel("Tick lines to set the range (ticks between two ticks are included).")
        self.lines_hint.setObjectName("muted")
        self.lines_hint.setWordWrap(True)
        v.addWidget(self.lines_hint)
        self.lines = QListWidget()
        self.lines.setMaximumHeight(170)
        self.lines.itemChanged.connect(self._ticked)
        v.addWidget(self.lines)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        self.t_start, self.t_end = QLineEdit(), QLineEdit()
        for ed in (self.t_start, self.t_end):
            ed.setPlaceholderText("mm:ss.xx")
            ed.editingFinished.connect(self._typed)
        th = QHBoxLayout()
        th.addWidget(self.t_start)
        th.addWidget(QLabel("to"))
        th.addWidget(self.t_end)
        form.addRow("Start / end", th)
        self.pad_pre, self.pad_post = QDoubleSpinBox(), QDoubleSpinBox()
        for sp in (self.pad_pre, self.pad_post):
            sp.setRange(0, 5)
            sp.setSingleStep(0.1)
            sp.setDecimals(2)
            sp.setSuffix(" s")
            sp.setValue(0.5)
            sp.valueChanged.connect(self._repad)
        ph = QHBoxLayout()
        ph.addWidget(QLabel("before"))
        ph.addWidget(self.pad_pre)
        ph.addWidget(QLabel("after"))
        ph.addWidget(self.pad_post)
        form.addRow("Padding", ph)
        qh = QHBoxLayout()
        for L in clips.QUICK_LENGTHS:
            bt = QPushButton(f"{L} s")
            bt.setToolTip(f"End {L} s after the start (snapped to the nearest line end)")
            bt.clicked.connect(lambda _=False, L=L: self._quick(L))
            qh.addWidget(bt)
        form.addRow("Quick length", qh)
        self.len_label = QLabel("")
        self.len_label.setObjectName("muted")
        form.addRow("Clip length", self.len_label)
        self.fade_in = SecondsSlider(0, 3, 0.5)
        self.fade_out = SecondsSlider(0, 3, 1.0)
        form.addRow("Fade in", self.fade_in)
        form.addRow("Fade out", self.fade_out)

        self.card = QCheckBox("Add end card")
        self.card.setToolTip("Text card after the clip; background keeps running, logo from the visualizer if loaded")
        form.addRow(self.card)
        self.card_text = QLineEdit("Full song on YouTube")
        self.card_handle = QLineEdit()
        self.card_handle.setPlaceholderText("@yourchannel (optional)")
        self.card_note = QLineEdit()
        self.card_note.setPlaceholderText("Link in bio (optional)")
        self.card_len = SecondsSlider(*clips.CARD_RANGE, 3.0)
        form.addRow("Card text", self.card_text)
        form.addRow("Handle", self.card_handle)
        form.addRow("Note", self.card_note)
        form.addRow("Card length", self.card_len)
        self.card.toggled.connect(self._card_toggled)
        self._card_toggled(False)
        self.card.toggled.connect(lambda *_: self._sync())
        self.card_len.valueChanged.connect(lambda *_: self._sync())

        self.out = QLineEdit()
        self.out.setPlaceholderText("Clip file name")
        self.out.textEdited.connect(self._out_edited)
        form.addRow("Clip file", self.out)
        v.addLayout(form)

        qrow = QHBoxLayout()
        self.add_btn = QPushButton(" Add to queue")
        self.add_btn.setIcon(icon("plus", theme.TEXT))
        self.add_btn.clicked.connect(self._enqueue)
        self.qrender = QPushButton(" Render queue")
        self.qrender.setIcon(icon("layer-group", theme.TEXT))
        self.qrender.clicked.connect(on_queue_render)
        self.qremove = QPushButton()
        self.qremove.setIcon(icon("trash-alt", theme.TEXT))
        self.qremove.setToolTip("Remove selected clip from the queue")
        self.qremove.setFixedWidth(36)
        self.qremove.clicked.connect(self._dequeue)
        qrow.addWidget(self.add_btn)
        qrow.addWidget(self.qrender)
        qrow.addWidget(self.qremove)
        v.addLayout(qrow)
        self.queue = QListWidget()
        self.queue.setMaximumHeight(120)
        v.addWidget(self.queue)

        self.trim_btn = QPushButton(" Trim video…")
        self.trim_btn.setIcon(icon("cut", theme.TEXT))
        self.trim_btn.setToolTip("Cut any MP4, with optional fades and a vertical crop for shorts")
        self.trim_btn.clicked.connect(on_trim)
        b.addWidget(self.trim_btn)
        self._toggled(False)
        self._sync()

    # ---------- state ----------
    def is_on(self) -> bool:
        return self.enable.isChecked()

    def _toggled(self, on: bool):
        self.box.setVisible(on)

    def _card_toggled(self, on: bool):
        for w in (self.card_text, self.card_handle, self.card_note, self.card_len):
            w.setEnabled(on)

    def set_busy(self, busy: bool):
        self._busy = busy
        for w in (self.add_btn, self.qrender, self.qremove):
            w.setEnabled(not busy)

    def set_lines(self, events: list):
        self.events = events or []
        self.lines.blockSignals(True)
        self.lines.clear()
        for ev in self.events:
            it = QListWidgetItem(f"{clips.fmt_time(ev.start)}  {ev.text}")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.lines.addItem(it)
        self.lines.blockSignals(False)
        has = bool(self.events)
        self.lines.setVisible(has)
        self.lines_hint.setText("Tick lines to set the range (lines between two ticks are included)." if has else
                                "No lyrics loaded: set the range with the scrubber handles or by typing times.")

    def set_duration(self, dur: float | None):
        self.dur = dur
        s, e = clips.clamp_range(self.start, self.end, dur)
        self.set_range(s, e, keep_ticks=True, notify=False)

    def set_song(self, song: str, out_dir: str):
        self.song, self.out_dir = song, out_dir
        self._update_out()

    def fx(self, logo: str | None = None, style=None, force_card: bool = False) -> clips.ClipFx:
        """style: endcard.CardStyle from the End card style panel; force_card: card on (for its preview)."""
        on = self.card.isChecked() or force_card
        return clips.ClipFx(self.fade_in.value(), self.fade_out.value(),
                            clips.card_seconds(self.card_len.value()) if on else 0.0,
                            self.card_text.text(), self.card_handle.text(), logo if on else None,
                            self.card_note.text(), style)

    def out_path(self) -> str:
        return self.out.text().strip()

    def length(self) -> float:
        return self.end - self.start

    # ---------- range sources ----------
    def set_range(self, s: float, e: float, keep_ticks: bool = False, notify: bool = True):
        self.start, self.end = clips.clamp_range(s, e, self.dur)
        if not keep_ticks:
            self._clear_ticks()
        self._sync()
        if notify:
            self.on_range(self.start, self.end)

    def _sync(self):
        self.t_start.setText(clips.fmt_time(self.start))
        self.t_end.setText(clips.fmt_time(self.end))
        L = self.length()
        warn = "  (too short)" if L < clips.MIN_CLIP else ""
        card = f" + {clips.card_seconds(self.card_len.value()):.1f} s card" if self.card.isChecked() else ""
        self.len_label.setText(f"{clips.nice_len(L)}{card}{warn}")
        self._update_out()

    def _clear_ticks(self):
        self.lines.blockSignals(True)
        for i in range(self.lines.count()):
            self.lines.item(i).setCheckState(Qt.Unchecked)
        self.lines.blockSignals(False)

    def _ticks(self) -> list[int]:
        return [i for i in range(self.lines.count()) if self.lines.item(i).checkState() == Qt.Checked]

    def _ticked(self, *_):
        span = clips.tick_span(self._ticks())
        self.lines.blockSignals(True)
        for i in span:
            self.lines.item(i).setCheckState(Qt.Checked)
        self.lines.blockSignals(False)
        self._repad()

    def _repad(self, *_):
        r = clips.ticks_to_range(self.events, self._ticks())
        if r:
            self.set_range(*clips.pad_range(*r, self.pad_pre.value(), self.pad_post.value(), self.dur),
                           keep_ticks=True)

    def _typed(self):
        try:
            s, e = clips.parse_time(self.t_start.text()), clips.parse_time(self.t_end.text())
        except ValueError:
            return self._sync()     # revert to the last valid range
        if e < s:
            s, e = e, s
        if (s, e) != (self.start, self.end):
            self.set_range(s, e)

    def _quick(self, L: int):
        self.set_range(*clips.quick_range(self.events, self.start, L, self.pad_post.value(), self.dur))

    # ---------- output name ----------
    def _out_edited(self, txt: str):
        self._auto_out = not txt.strip()

    def _update_out(self):
        if not self._auto_out:
            return
        name = clips.clip_filename(self.song, self.start, self.end)
        self.out.setText(os.path.normpath(os.path.join(self.out_dir, name)) if self.out_dir else name)

    # ---------- queue ----------
    def _enqueue(self):
        if self.length() < clips.MIN_CLIP:
            return
        out = self.out_path() or clips.clip_filename(self.song, self.start, self.end)
        it = QListWidgetItem()
        it.setData(Qt.UserRole, {"start": self.start, "end": self.end, "out": out})
        self.queue.addItem(it)
        self.set_status(self.queue.count() - 1, "Queued")

    def _dequeue(self):
        for it in self.queue.selectedItems():
            self.queue.takeItem(self.queue.row(it))

    def queued(self) -> list[dict]:
        return [self.queue.item(i).data(Qt.UserRole) for i in range(self.queue.count())]

    def set_status(self, i: int, status: str):
        it = self.queue.item(i)
        if it:
            d = it.data(Qt.UserRole)
            it.setText(f"{clips.fmt_time(d['start'])}-{clips.fmt_time(d['end'])}  {os.path.basename(d['out'])}"
                       f"  ·  {status}")
            it.setToolTip(d["out"])

    # ---------- settings ----------
    def state(self) -> dict:
        return {"enabled": self.is_on(), "pad_pre": self.pad_pre.value(), "pad_post": self.pad_post.value(),
                "fade_in": self.fade_in.value(), "fade_out": self.fade_out.value(), "card": self.card.isChecked(),
                "card_text": self.card_text.text(), "card_handle": self.card_handle.text(),
                "card_note": self.card_note.text(),
                "card_len": self.card_len.value()}

    def restore(self, d: dict):
        try:
            self.pad_pre.setValue(float(d.get("pad_pre", 0.5)))
            self.pad_post.setValue(float(d.get("pad_post", 0.5)))
            self.fade_in.setValue(float(d.get("fade_in", 0.5)))
            self.fade_out.setValue(float(d.get("fade_out", 1.0)))
            self.card_len.setValue(float(d.get("card_len", 3.0)))
            self.card.setChecked(bool(d.get("card", False)))
            self.card_text.setText(str(d.get("card_text", "Full song on YouTube")))
            self.card_handle.setText(str(d.get("card_handle", "")))
            self.card_note.setText(str(d.get("card_note", "")))
            self.enable.blockSignals(True)
            self.enable.setChecked(bool(d.get("enabled", False)))
            self.enable.blockSignals(False)
            self._toggled(self.is_on())
        except (TypeError, ValueError):
            pass
        self._sync()
