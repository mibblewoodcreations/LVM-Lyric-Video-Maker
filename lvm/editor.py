"""Timing editor window: tap-along, calibration, waveform fine-tune, optional auto-alignment."""
from __future__ import annotations

import html
import os
import subprocess
import tempfile
import threading
import time
from array import array

from PySide6.QtCore import QEvent, QObject, QSettings, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
    QProgressDialog, QPushButton, QSizePolicy, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from . import align, timing
from .ffmpeg import _NOWIN
from .lrc import parse_lrc, read_lrc_file
from .timing import EditLine
from .widgets import Worker

ORANGE = "#FF9F1C"
GREEN = "#6BE675"
SPEEDS = (("0.5x", 0.5), ("0.75x", 0.75), ("1x", 1.0))
NOTICE = ("Auto-alignment uploads this song to Replicate (the provider) so it can be analysed.\n\n"
          "Usage is billed to your own Replicate account. Only lines without word timings are filled in, and "
          "the result is loaded into the editor for you to check, not into the render.")


def mmss(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


# ------------------------------------------------------------------ audio transport
class Transport(QObject):
    """Plays [start, end] of a file and reports song time. Position is interpolated between the
    player's coarse updates so taps get sub-update accuracy."""
    tick = Signal(float)
    ended = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(QAudioOutput(self))
        self.speed, self.src, self.end = 1.0, "", None
        self.playing, self._pending = False, None
        self._last = (0.0, time.perf_counter())
        self._last_raw = -1
        self.player.mediaStatusChanged.connect(self._status)
        self.timer = QTimer(self, interval=5)
        self.timer.timeout.connect(self._poll)

    def set_source(self, path: str, speed: float):
        self.speed = speed
        if path != self.src:
            self.stop()
            self.src = path
            self.player.setSource(QUrl.fromLocalFile(path))

    def play(self, start: float, end: float | None):
        self.end, self._pending = end, max(start, 0.0)
        if self.player.mediaStatus() not in (QMediaPlayer.MediaStatus.NoMedia, QMediaPlayer.MediaStatus.LoadingMedia):
            self._begin()

    def _status(self, st):
        if self._pending is not None and st in (QMediaPlayer.MediaStatus.LoadedMedia,
                                                QMediaPlayer.MediaStatus.BufferedMedia):
            self._begin()

    def _begin(self):
        start, self._pending = self._pending, None
        self.player.setPosition(int(start / self.speed * 1000))
        self.player.play()
        self._last, self._last_raw = (start, time.perf_counter()), -1
        self.playing = True
        self.timer.start()

    def stop(self):
        self.timer.stop()
        self.playing, self._pending = False, None
        self.player.pause()

    def now(self) -> float:
        pos, clk = self._last
        return pos + (min(time.perf_counter() - clk, 0.05) * self.speed if self.playing else 0.0)

    def _poll(self):
        raw = self.player.position()
        if raw != self._last_raw and self.playing:
            self._last_raw = raw
            self._last = (raw / 1000 * self.speed, time.perf_counter())
        t = self.now()
        self.tick.emit(t)
        if self.end is not None and t >= self.end:
            self.stop()
            self.ended.emit()


# ------------------------------------------------------------------ waveform
class WaveView(QWidget):
    moved = Signal(int, float)
    play_from = Signal(int)
    selected = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(170)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.samples: array | None = None
        self.rate = 8000
        self.a, self.b = 0.0, 5.0              # visible range (s)
        self.bounds = (0.0, 5.0)               # line start / end
        self.markers: list[tuple[float, str, str]] = []   # (time, word, kind: set|est|flag)
        self.sel = -1
        self.head: float | None = None
        self.limits = lambda i: (0.0, 1e9)
        self._drag, self._moved_px, self._cache = -1, 0, None

    # view helpers
    def total(self) -> float:
        return len(self.samples) / self.rate if self.samples else 1.0

    def fit(self, ls: float, le: float):
        self.bounds = (ls, le)
        self.a, self.b = max(0.0, ls - 0.5), min(self.total(), le + 0.5) if self.samples else le + 0.5
        self._cache = None
        self.update()

    def _x(self, t: float) -> float:
        return (t - self.a) / (self.b - self.a) * self.width()

    def _t(self, x: float) -> float:
        return self.a + x / max(self.width(), 1) * (self.b - self.a)

    def set_markers(self, m, sel=None):
        self.markers = m
        if sel is not None:
            self.sel = sel
        self.update()

    def set_samples(self, s):
        self.samples, self._cache = s, None
        self.update()

    # painting
    def _wave(self) -> QPixmap:
        key = (self.a, self.b, self.size().width(), self.size().height(), id(self.samples))
        if self._cache and self._cache[0] == key:
            return self._cache[1]
        w, h = self.width(), self.height()
        pm = QPixmap(w, h)
        pm.fill(QColor("#0E1117"))
        if self.samples:
            p = QPainter(pm)
            p.setPen(QPen(QColor("#4B6BFB")))
            mid, amp = h / 2, h / 2 - 22
            n = len(self.samples)
            for x in range(w):
                i0 = max(int(self._t(x) * self.rate), 0)
                i1 = min(max(int(self._t(x + 1) * self.rate), i0 + 1), n)
                if i0 >= n:
                    break
                seg = self.samples[i0:i1]
                p.drawLine(x, int(mid - max(seg) / 32768 * amp), x, int(mid - min(seg) / 32768 * amp))
            p.end()
        self._cache = (key, pm)
        return pm

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._wave())
        ls, le = self.bounds
        p.fillRect(0, 0, int(max(self._x(ls), 0)), self.height(), QColor(0, 0, 0, 120))
        p.fillRect(int(self._x(le)), 0, self.width(), self.height(), QColor(0, 0, 0, 120))
        for x in (self._x(ls), self._x(le)):
            p.setPen(QPen(QColor("#8B93A7"), 1, Qt.DashLine))
            p.drawLine(int(x), 0, int(x), self.height())
        for i, (t, word, kind) in enumerate(self.markers):
            x = int(self._x(t))
            col = QColor(ORANGE if kind == "flag" else "#8B93A7" if kind == "est" else "#FFD400")
            if i == self.sel:
                col = QColor("#00E5FF")
            p.setPen(QPen(col, 3 if i == self.sel else 2, Qt.DotLine if kind == "est" else Qt.SolidLine))
            p.drawLine(x, 0, x, self.height())
            p.setPen(col)
            p.drawText(x + 4, 14 + (i % 2) * 14, word.strip())
        if self.head is not None:
            p.setPen(QPen(QColor("#FFFFFF"), 1))
            p.drawLine(int(self._x(self.head)), 0, int(self._x(self.head)), self.height())

    # interaction
    def _near(self, x: float) -> int:
        best = min(range(len(self.markers)), key=lambda i: abs(self._x(self.markers[i][0]) - x), default=-1)
        return best if best >= 0 and abs(self._x(self.markers[best][0]) - x) <= 8 else -1

    def _word_at(self, t: float) -> int:
        idx = -1
        for i, m in enumerate(self.markers):
            if m[0] <= t:
                idx = i
        return max(idx, 0) if self.markers else -1

    def mousePressEvent(self, e):
        self.setFocus()
        i = self._near(e.position().x())
        self._moved_px = 0
        if i < 0:
            i = self._word_at(self._t(e.position().x()))
            self._drag = -1
        else:
            self._drag = i
        self._press = e.position().x()
        if i >= 0:
            self.sel = i
            self.selected.emit(i)
            self.update()

    def mouseMoveEvent(self, e):
        if self._drag < 0:
            return
        if abs(e.position().x() - self._press) > 3:
            self._moved_px = 1
        if self._moved_px:
            self._set(self._drag, self._t(e.position().x()))

    def mouseReleaseEvent(self, e):
        if self.sel >= 0 and not self._moved_px:
            self.play_from.emit(self.sel)   # a click (no drag) plays from that word
        self._drag = -1

    def _set(self, i: int, t: float):
        lo, hi = self.limits(i)
        t = min(max(t, lo), hi)
        if hi > lo and abs(t - self.markers[i][0]) > 1e-6:
            self.markers[i] = (t, self.markers[i][1], "set")
            self.moved.emit(i, t)
            self.update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Left, Qt.Key_Right) and self.sel >= 0:
            step = 0.05 if e.modifiers() & Qt.ShiftModifier else 0.01
            self._set(self.sel, self.markers[self.sel][0] + (step if e.key() == Qt.Key_Right else -step))
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        span, c = self.b - self.a, self._t(e.position().x())
        if e.modifiers() & Qt.AltModifier:   # Alt + wheel pans
            d = -span * 0.1 * (1 if e.angleDelta().y() > 0 else -1)
            self.a, self.b = self.a + d, self.b + d
        else:
            f = 0.8 if e.angleDelta().y() > 0 else 1.25
            span = min(max(span * f, 0.3), max(self.total(), 1.0))
            r = (c - self.a) / (self.b - self.a)
            self.a, self.b = c - r * span, c + (1 - r) * span
        if self.a < 0:
            self.a, self.b = 0.0, self.b - self.a
        self._cache = None
        self.update()


# ------------------------------------------------------------------ auto-align worker
class AlignJob(QThread):
    progress = Signal(str)
    result = Signal(object)

    def __init__(self, ffmpeg: str, audio: str, key: str, tmp: str):
        super().__init__()
        self.ffmpeg, self.audio, self.key, self.tmp = ffmpeg, audio, key, tmp
        self.cancel_ev = threading.Event()

    def run(self):
        try:
            self.progress.emit("Preparing audio…")
            mp3 = os.path.join(self.tmp, "upload.mp3")
            r = subprocess.run(timing.build_upload_cmd(self.ffmpeg, self.audio, mp3), capture_output=True,
                               text=True, creationflags=_NOWIN)
            if r.returncode:
                raise align.AlignError("provider", "Could not prepare the audio for upload: " + r.stderr[-200:])
            self.result.emit(align.Replicate().align(mp3, self.key, on_progress=self.progress.emit,
                                                     cancel=self.cancel_ev))
        except align.AlignError as e:
            self.result.emit(e)
        except Exception as e:  # noqa: BLE001
            self.result.emit(align.AlignError("provider", f"Unexpected error: {type(e).__name__}"))


# ------------------------------------------------------------------ calibration
class CalibrationDialog(QDialog):
    def __init__(self, parent, tmp: str):
        super().__init__(parent)
        self.setWindowTitle("Calibrate tap latency")
        self.resize(460, 300)
        self.path = os.path.join(tmp, "click.wav")
        self.clicks = timing.write_click_track(self.path)
        self.offset_ms: int | None = None
        self.taps: list[float] = []
        self.running = False
        self.tr = Transport(self)
        self.tr.set_source(self.path, 1.0)
        self.tr.tick.connect(self._tick)
        self.tr.ended.connect(self._done)
        v = QVBoxLayout(self)
        self.info = QLabel(f"A click plays at {timing.CAL_BPM} BPM, {timing.CAL_BEATS} beats. Press Space exactly "
                           f"on every click. The first {timing.CAL_IGNORE} taps are ignored (warm-up).")
        self.info.setWordWrap(True)
        self.big = QLabel("Ready")
        self.big.setAlignment(Qt.AlignCenter)
        self.big.setStyleSheet("font-size:40px;font-weight:700;")
        self.result = QLabel("")
        self.result.setWordWrap(True)
        self.start_btn = QPushButton("Start")
        self.use_btn = QPushButton("Use this offset")
        self.use_btn.setEnabled(False)
        for b in (self.start_btn, self.use_btn):
            b.setFocusPolicy(Qt.NoFocus)
        self.start_btn.clicked.connect(self._start)
        self.use_btn.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.start_btn)
        row.addWidget(self.use_btn)
        for w in (self.info, self.big, self.result):
            v.addWidget(w)
        v.addLayout(row)
        QShortcut(QKeySequence(Qt.Key_Space), self, activated=self._tap)

    def _start(self):
        self.taps, self.running = [], True
        self.use_btn.setEnabled(False)
        self.result.setText("")
        self.tr.play(0.0, self.clicks[-1] + 0.8)

    def _tick(self, t):
        if self.running:
            n = sum(c <= t + 0.05 for c in self.clicks)
            self.big.setText(f"Beat {n} / {len(self.clicks)}  —  taps {len(self.taps)}")

    def _tap(self):
        if self.running:
            self.taps.append(self.tr.now())

    def _done(self):
        self.running = False
        off = timing.median_offset(self.taps, self.clicks)
        if off is None:
            self.big.setText("Not enough taps")
            self.result.setText("Too few taps landed near a click. Try again, tapping on each click.")
            return
        self.offset_ms = round(off * 1000)
        self.big.setText(f"{self.offset_ms} ms")
        self.result.setText(f"Median offset of {max(len(self.taps) - timing.CAL_IGNORE, 0)} taps. "
                            "Positive = you tap late; it will be subtracted from every tap.")
        self.use_btn.setEnabled(True)

    def done(self, r):
        self.tr.stop()
        super().done(r)


# ------------------------------------------------------------------ the editor
class TimingEditor(QWidget):
    saved = Signal(str)

    def __init__(self, parent, ffmpeg: str, audio: str, lrc_path: str, audio_dur: float | None, settings: QSettings):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Timing Editor")
        self.resize(1100, 720)
        self.ffmpeg, self.audio, self.lrc_path, self.settings = ffmpeg, audio, lrc_path, settings
        self.tmp = tempfile.mkdtemp(prefix="lvm_edit_")
        text = read_lrc_file(lrc_path)
        self.meta = timing.meta_lines(text)
        self.lines = timing.build_lines(parse_lrc(text), audio_dur)
        self.audio_dur = audio_dur
        self.cur, self.taps, self.mode, self.t_now = 0, [], "idle", 0.0
        self.ready, self.speed = True, 1.0
        self._threads: set = set()
        self.job: AlignJob | None = None
        self.session = timing.session_file(audio, lrc_path)
        locked = True
        s = timing.load_session(self.session, self.lines) if self.session.is_file() else None
        if s and QMessageBox.question(self, "Timing Editor", "Restore your unsaved progress from last time?") \
                == QMessageBox.Yes:
            locked, self.cur = s
        elif s:  # declined: rebuild clean lines
            self.lines = timing.build_lines(parse_lrc(text), audio_dur)
        self._build(locked)
        self.tr = Transport(self)
        self.tr.set_source(audio, 1.0)
        self.tr.tick.connect(self._tick)
        self.tr.ended.connect(self._ended)
        self.autosave = QTimer(self, singleShot=True, interval=800)
        self.autosave.timeout.connect(self._autosave)
        self.ui = QTimer(self, interval=33)   # throttled playhead / highlight refresh
        self.ui.timeout.connect(self._paint_time)
        self._recalc()
        self._fill_list()
        if not self.lines[self.cur].editable:
            self._step(1, first=True)
        self.select(self.cur)
        self._decode_wave()
        self._update_align_state()

    # ---- UI
    def _btn(self, text: str, fn, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        b.setFocusPolicy(Qt.NoFocus)
        b.setToolTip(tip)
        b.clicked.connect(fn)
        return b

    def _build(self, locked: bool):
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.speed_box = QComboBox()
        for n, s in SPEEDS:
            self.speed_box.addItem(n, s)
        self.speed_box.setCurrentIndex(2)
        self.speed_box.setFocusPolicy(Qt.NoFocus)
        self.speed_box.currentIndexChanged.connect(self._set_speed)
        self.lock = QCheckBox("Lock line starts")
        self.lock.setChecked(locked)
        self.lock.setFocusPolicy(Qt.NoFocus)
        self.lock.setToolTip("On: line start times from the LRC are never changed; only word times are set.")
        self.lock.toggled.connect(lambda *_: (self._refresh(), self._changed()))
        self.off = QSpinBox()
        self.off.setRange(-500, 1000)
        self.off.setSuffix(" ms")
        self.off.setValue(int(self.settings.value("timing/offset_ms", 0) or 0))
        self.off.setFocusPolicy(Qt.ClickFocus)
        self.off.editingFinished.connect(self._offset_edited)
        self.off.valueChanged.connect(lambda v: self.settings.setValue("timing/offset_ms", v))
        top.addWidget(QLabel("Speed"))
        top.addWidget(self.speed_box)
        top.addWidget(self.lock)
        top.addSpacing(16)
        top.addWidget(QLabel("Tap offset"))
        top.addWidget(self.off)
        top.addWidget(self._btn("Recalibrate", self._calibrate, "Play a click track and tap along"))
        top.addStretch()
        self.align_btn = self._btn("Auto-align…", self._auto_align)
        top.addWidget(self.align_btn)
        top.addWidget(self._btn("Save timed LRC", self.save, "Writes <name>_timed.lrc next to the original"))
        v.addLayout(top)
        self.align_note = QLabel("")
        self.align_note.setStyleSheet("color:#8B93A7;")
        v.addWidget(self.align_note)

        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setMinimumWidth(240)
        self.list.currentRowChanged.connect(lambda r: r >= 0 and r != self.cur and self.select(r))
        split.addWidget(self.list)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 0, 0, 0)
        self.words = QLabel()
        self.words.setWordWrap(True)
        self.words.setAlignment(Qt.AlignCenter)
        self.words.setTextFormat(Qt.RichText)
        self.words.setMinimumHeight(150)
        self.words.setFrameShape(QFrame.StyledPanel)
        self.status = QLabel("")
        self.status.setStyleSheet("color:#8B93A7;")
        self.wave = WaveView()
        self.wave.limits = self._limits
        self.wave.moved.connect(self._marker_moved)
        self.wave.play_from.connect(self._play_from)
        rv.addWidget(self.words, 1)
        rv.addWidget(self.status)
        rv.addWidget(self.wave, 1)
        bar = QHBoxLayout()
        for text, fn, tip in (("Tap line (Space)", self._tap_or_start, "Space starts the line, then taps each word"),
                              ("Redo line (R)", self._redo, ""), ("◀ Previous", lambda: self._step(-1), "PageUp"),
                              ("Next ▶", lambda: self._step(1), "PageDown"),
                              ("Undo tap (⌫)", self._undo, "Backspace"), ("Play back", self._play_back, "P")):
            bar.addWidget(self._btn(text, fn, tip))
        rv.addLayout(bar)
        split.addWidget(right)
        split.setSizes([260, 840])
        v.addWidget(split, 1)
        for key, fn in ((Qt.Key_Space, self._tap_or_start), (Qt.Key_R, self._redo), (Qt.Key_Backspace, self._undo),
                        (Qt.Key_PageUp, lambda: self._step(-1)), (Qt.Key_PageDown, lambda: self._step(1)),
                        (Qt.Key_P, self._play_back)):
            QShortcut(QKeySequence(key), self, activated=fn)

    @property
    def L(self) -> EditLine:
        return self.lines[self.cur]

    def _offset_s(self) -> float:
        return self.off.value() / 1000

    def _offset_edited(self):
        self.off.clearFocus()

    # ---- list / navigation
    def _recalc(self):
        for i, l in enumerate(self.lines):
            nxt = self.lines[i + 1].start if i + 1 < len(self.lines) else float("inf")
            end = min(nxt, l.start + timing.MAX_LINE_SECONDS)
            if self.audio_dur:
                end = min(end, self.audio_dur)
            l.end = max(end, l.start + 0.05)

    def _fill_list(self):
        self.list.blockSignals(True)
        self.list.clear()
        for l in self.lines:
            it = QListWidgetItem()
            self.list.addItem(it)
            self._style_item(it, l)
        self.list.blockSignals(False)

    def _style_item(self, it: QListWidgetItem, l: EditLine):
        if not l.editable:
            it.setText(f"{mmss(l.start)}   — instrumental —")
            it.setForeground(QColor("#5B6172"))
            return
        known = sum(s is not None for s in l.starts)
        mark = "✓" if l.done else "◐" if known else "○"
        it.setText(f"{mark}  {mmss(l.start)}  {l.text}")
        it.setForeground(QColor(ORANGE if l.flagged else GREEN if l.done else "#C9CEDC"))

    def _update_item(self):
        self._style_item(self.list.item(self.cur), self.L)

    def select(self, i: int):
        self.tr.stop()
        self.cur, self.taps, self.mode = i, [], "idle"
        self.list.blockSignals(True)
        self.list.setCurrentRow(i)
        self.list.blockSignals(False)
        self.wave.sel = -1
        self.wave.fit(self.L.start, self.L.end)
        self._refresh()
        self._changed()

    def _step(self, d: int, first=False):
        i = self.cur + (0 if first else d)
        while 0 <= i < len(self.lines) and not self.lines[i].editable:
            i += d or 1
        if 0 <= i < len(self.lines):
            self.cur = i
            if not first:
                self.select(i)

    # ---- display
    def _filled(self) -> list[float]:
        return timing.fill_missing(self.L.starts, self.L.tokens, self.L.start, self.L.end)

    def _refresh(self):
        l = self.L
        parts = []
        filled = self._filled() if l.editable else []
        for i, tok in enumerate(l.tokens):
            style = "color:#C9CEDC;"
            if self.mode == "tap":
                if i < len(self.taps):
                    style = f"color:{GREEN};"
                elif i == len(self.taps):
                    style = "background:#FFD400;color:#000;"
            elif self.mode == "play":
                style = "color:#FFD400;" if filled and self.t_now >= filled[i] else "color:#C9CEDC;"
            elif i in l.flagged:
                style = f"color:{ORANGE};"
            elif l.starts[i] is None:
                style = "color:#6B7186;"
            parts.append(f'<span style="{style}">{html.escape(tok).replace(" ", "&nbsp;")}</span>')
        self.words.setText('<div style="font-size:38px;font-weight:700;">' + "".join(parts) + "</div>")
        if l.editable:
            kinds = ["flag" if i in l.flagged else "set" if l.starts[i] is not None else "est" for i in range(len(l.tokens))]
            self.wave.set_markers([(t, w, k) for t, w, k in zip(filled, l.tokens, kinds)])
        if self.mode == "idle":
            n = sum(s is not None for s in l.starts)
            hint = "Space = start this line, then Space on each word's start." if l.editable else ""
            self.status.setText(f"{n}/{len(l.tokens)} words timed. {hint}")

    def _paint_time(self):
        if self.tr.playing:
            self.wave.head = self.t_now
            self.wave.update()
            if self.mode == "play":
                self._refresh()

    def _tick(self, t):
        self.t_now = t

    # ---- tap-along
    def _tap_or_start(self):
        if not self.L.editable or not self.ready:
            return
        if self.mode == "idle":
            return self._start_tap()
        if self.mode == "tap":
            self.taps, st = timing.add_tap(self.L.start, self.L.end, self.taps, self.tr.now(), self._offset_s(),
                                           len(self.L.tokens), self.lock.isChecked())
            self.status.setText({"rejected": "Tap rejected: outside this line's time window.",
                                 "merged": "Tap ignored: under 40 ms after the previous one.",
                                 "full": "All words already tapped.", "ok": f"Tapped {len(self.taps)}/{len(self.L.tokens)}"}[st])
            self._refresh()
        elif self.mode == "play":
            self.tr.stop()
            self.mode = "idle"
            self._refresh()

    def _start_tap(self):
        self.taps, self.mode = [], "tap"
        self.wave.head = None
        self.ui.start()
        self.tr.play(max(0.0, self.L.start - 1.0), self.L.end + 0.1)   # 1 s pre-roll
        self._refresh()
        self.status.setText("Listening… Space on the start of each highlighted word.")

    def _redo(self):
        if self.L.editable and self.ready:
            self._start_tap()

    def _undo(self):
        if self.mode == "tap" and self.taps:
            self.taps.pop()
        else:
            known = [i for i, s in enumerate(self.L.starts) if s is not None]
            if not known:
                return
            self.L.starts[known[-1]] = None
            self.L.flagged.discard(known[-1])
            self._update_item()
            self._changed()
        self._refresh()

    def _ended(self):
        self.ui.stop()
        self.wave.head = None
        if self.mode == "tap":
            if self.taps:
                l = self.L
                l.starts = self.taps + [None] * (len(l.tokens) - len(self.taps))
                l.flagged = set()
                if not self.lock.isChecked():
                    l.start = self.taps[0]
                    self._recalc()
                    self._fill_list()
                self._update_item()
                self._changed()
            complete = len(self.taps) == len(self.L.tokens)
            self.mode = "idle"
            self._refresh()
            self.status.setText("Line timed. Play back to check it, or go to the next line." if complete
                                else f"Only {len(self.taps)}/{len(self.L.tokens)} words tapped. R to redo the line.")
        else:
            self.mode = "idle"
            self._refresh()

    def _play_back(self):
        if not self.L.editable or not self.ready:
            return
        self.mode = "play"
        self.ui.start()
        self.tr.play(max(0.0, self.L.start - 0.3), self.L.end)
        self.status.setText("Playing back with karaoke highlight…")

    def _play_from(self, i: int):
        if not self.ready or not self.L.editable:
            return
        self.mode = "play"
        self.ui.start()
        self.tr.play(self._filled()[i], self.L.end)

    # ---- waveform editing
    def _limits(self, i: int) -> tuple[float, float]:
        l, f = self.L, self._filled()
        if i == 0:
            if self.lock.isChecked():
                lo = l.start
            else:
                lo = (self.lines[self.cur - 1].start + 0.05) if self.cur > 0 else 0.0
        else:
            lo = f[i - 1] + 0.01
        hi = (f[i + 1] - 0.01) if i + 1 < len(f) else l.end - 0.01
        return lo, hi

    def _marker_moved(self, i: int, t: float):
        l = self.L
        l.starts[i] = t
        l.flagged.discard(i)
        if i == 0 and not self.lock.isChecked():
            l.start = t
            self._recalc()
        self._update_item()
        self._changed()
        if self.mode == "idle":
            n = sum(s is not None for s in l.starts)
            self.status.setText(f"{n}/{len(l.tokens)} words timed. Marker moved to {t:.2f}s.")

    # ---- speed (pitch-preserving atempo pre-render)
    def _set_speed(self):
        self.speed = self.speed_box.currentData()
        self.tr.stop()
        if self.speed == 1.0:
            self.tr.set_source(self.audio, 1.0)
            self.ready = True
            return
        out = os.path.join(self.tmp, f"slow_{self.speed:g}.wav")
        if os.path.isfile(out):
            self.tr.set_source(out, self.speed)
            return
        self.ready = False
        self.status.setText(f"Preparing {self.speed:g}x audio (pitch preserved)…")

        def job():
            r = subprocess.run(timing.build_slow_cmd(self.ffmpeg, self.audio, self.speed, out),
                               capture_output=True, text=True, creationflags=_NOWIN)
            if r.returncode:
                raise RuntimeError(r.stderr[-200:])
            return out

        def done(res, sp=self.speed):
            if isinstance(res, Exception):
                self.status.setText(f"Could not prepare slow audio: {res}")
                self.speed_box.setCurrentIndex(2)
                return
            if self.speed == sp:
                self.tr.set_source(res, sp)
                self.ready = True
                self.status.setText("Ready.")
        self._run(job, done)

    def _run(self, fn, cb):
        w = Worker(fn)
        self._threads.add(w)
        w.finished.connect(lambda w=w: self._threads.discard(w))
        w.done.connect(cb)
        w.start()

    def _decode_wave(self):
        def job():
            r = subprocess.run(timing.build_pcm_cmd(self.ffmpeg, self.audio), capture_output=True,
                               creationflags=_NOWIN)
            a = array("h")
            a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
            return a

        def done(res):
            if isinstance(res, Exception) or not len(res):
                self.status.setText("Waveform unavailable (FFmpeg could not decode the audio).")
                return
            self.wave.set_samples(res)
            self.wave.fit(self.L.start, self.L.end)
        self._run(job, done)

    # ---- calibration
    def _calibrate(self):
        self.tr.stop()
        dlg = CalibrationDialog(self, self.tmp)
        if dlg.exec() == QDialog.Accepted and dlg.offset_ms is not None:
            self.off.setValue(dlg.offset_ms)

    # ---- auto-align
    def _update_align_state(self):
        key = align.get_key()
        self.align_btn.setEnabled(bool(key) and self.job is None)
        self.align_note.setText("" if key else "Auto-alignment: add an API key in Settings to enable.")

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._update_align_state()

    def _auto_align(self):
        key = align.get_key()
        if not key:
            return self._update_align_state()
        if not self.settings.value("align/notice_ack", False, type=bool):
            r = QMessageBox.question(self, "Upload notice", NOTICE + "\n\nContinue?")
            if r != QMessageBox.Yes:
                return
            self.settings.setValue("align/notice_ack", True)
        self.tr.stop()
        self.job = AlignJob(self.ffmpeg, self.audio, key, self.tmp)
        dlg = QProgressDialog("Starting…", "Cancel", 0, 0, self)
        dlg.setWindowTitle("Auto-alignment")
        dlg.setMinimumDuration(0)
        dlg.setWindowModality(Qt.WindowModal)
        self.job.progress.connect(dlg.setLabelText)
        dlg.canceled.connect(self.job.cancel_ev.set)
        self.job.result.connect(lambda r: self._aligned(r, dlg))
        self.align_btn.setEnabled(False)
        self.job.start()

    def _aligned(self, res, dlg):
        dlg.close()
        job, self.job = self.job, None
        if job:
            job.wait(3000)
        self._update_align_state()
        if isinstance(res, align.AlignError):
            if res.kind != "cancelled":
                titles = {"no_key": "No API key", "bad_key": "API key rejected", "offline": "No internet",
                          "timeout": "Timed out", "provider": "Provider failed", "storage": "Key storage"}
                QMessageBox.warning(self, titles.get(res.kind, "Auto-alignment"), str(res))
            return
        stats = align.match_words(self.lines, res)
        self._fill_list()
        self.select(self.cur)
        self._changed()
        QMessageBox.information(
            self, "Auto-alignment",
            f"Matched {stats['matched']} words. {stats['unmatched']} could not be matched and were spread across "
            "their line; they are shown in orange.\n\nCheck lines with tap-along or the waveform, then Save.")

    # ---- save / autosave
    def _changed(self):
        self.autosave.start()

    def _autosave(self):
        try:
            timing.save_session(self.session, self.lines, self.lock.isChecked(), self.cur)
        except OSError:
            pass

    def save(self):
        if not any(l.editable and any(s is not None for s in l.starts) for l in self.lines):
            return QMessageBox.information(self, "Timing Editor", "No word timings yet. Tap or auto-align first.")
        out = timing.timed_path(self.lrc_path)
        try:
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(timing.write_enhanced_lrc(self.lines, self.meta))
        except OSError as e:
            return QMessageBox.critical(self, "Timing Editor", f"Could not save:\n{e}")
        self._autosave()
        self.saved.emit(out)
        QMessageBox.information(self, "Timing Editor", f"Saved:\n{out}\n\nIt has been loaded in the main window.")

    def closeEvent(self, e):
        self.autosave.stop()
        self._autosave()
        self.tr.stop()
        if self.job:
            self.job.cancel_ev.set()
            self.job.wait(3000)
        for t in list(self._threads):
            t.wait(3000)
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)
        e.accept()
