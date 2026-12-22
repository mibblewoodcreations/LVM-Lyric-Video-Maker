"""'Trim video' tool: cut any MP4 (fast stream copy or precise re-encode), optional fades and vertical crop."""
from __future__ import annotations

import os
import shutil
import tempfile

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QProgressBar, QPushButton, QRadioButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from . import clips
from . import ffmpeg as ff
from . import theme
from .clip_ui import RangeBar, SecondsSlider
from .theme import icon
from .widgets import Job, Worker

FAST_WARN = ("Fast copies the video without re-encoding: it is instant and lossless, but the start snaps to the "
             "keyframe at or before your start point (often up to a few seconds early). Fades and crop need Precise.")


class CropView(QWidget):
    """Frame preview with a draggable 9:16 crop window (horizontal position 0..1)."""

    def __init__(self, on_change):
        super().__init__()
        self.setMinimumSize(480, 270)
        self.pix: QPixmap | None = None
        self.src = (16, 9)
        self.crop_on = False
        self.pos = 0.5
        self.msg = "Load an MP4 to start"
        self._drag: tuple[float, float] | None = None
        self.on_change = on_change

    def _frame_rect(self) -> QRectF:
        sw, sh = self.src
        k = min(self.width() / sw, self.height() / sh)
        w, h = sw * k, sh * k
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _crop_rect(self) -> QRectF:
        fr = self._frame_rect()
        x, y, w, h = clips.crop_rect(*self.src, self.pos)
        k = fr.width() / self.src[0]
        return QRectF(fr.x() + x * k, fr.y() + y * k, w * k, h * k)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.FIELD))
        if not self.pix:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, self.msg)
            return
        fr = self._frame_rect()
        p.drawPixmap(fr.toRect(), self.pix)
        if self.crop_on:
            cr = self._crop_rect()
            shade = QColor(0, 0, 0, 150)
            p.fillRect(QRectF(fr.left(), fr.top(), cr.left() - fr.left(), fr.height()), shade)
            p.fillRect(QRectF(cr.right(), fr.top(), fr.right() - cr.right(), fr.height()), shade)
            p.fillRect(QRectF(cr.left(), fr.top(), cr.width(), cr.top() - fr.top()), shade)
            p.fillRect(QRectF(cr.left(), cr.bottom(), cr.width(), fr.bottom() - cr.bottom()), shade)
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.drawRect(cr)

    def mousePressEvent(self, e):
        if self.crop_on and self.pix and self._crop_rect().contains(e.position()):
            self._drag = (e.position().x(), self.pos)

    def mouseMoveEvent(self, e):
        if self._drag and self.pix:
            fr, cr = self._frame_rect(), self._crop_rect()
            travel = fr.width() - cr.width()
            if travel > 1:
                self.pos = min(max(self._drag[1] + (e.position().x() - self._drag[0]) / travel, 0.0), 1.0)
                self.update()
                self.on_change()

    def mouseReleaseEvent(self, _):
        self._drag = None


class TrimDialog(QDialog):
    def __init__(self, parent, exe: str, encoder_fn, start_dir: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Trim video")
        self.resize(900, 720)
        self.exe, self.encoder_fn, self.start_dir = exe, encoder_fn, start_dir
        self.src = ""
        self.info: dict = {}
        self.job: Job | None = None
        self._threads: set = set()
        self._frame_busy = False
        self._frame_t: float | None = None
        self.tmp = tempfile.mkdtemp(prefix="lvm_trim_")
        self.ftimer = QTimer(self, singleShot=True, interval=150)
        self.ftimer.timeout.connect(self._grab)
        self._build()

    def _build(self):
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.load_btn = QPushButton(" Load MP4…")
        self.load_btn.setIcon(icon("folder-open", theme.TEXT))
        self.load_btn.clicked.connect(self._pick)
        self.src_label = QLabel("No video loaded")
        self.src_label.setObjectName("muted")
        top.addWidget(self.load_btn)
        top.addWidget(self.src_label, 1)
        v.addLayout(top)

        self.stack = QStackedWidget()
        self.view = CropView(lambda: None)
        self.stack.addWidget(self.view)
        self.player = self.video = None
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
            self.video = QVideoWidget()
            self.player = QMediaPlayer(self)
            self.player.setAudioOutput(QAudioOutput(self))
            self.player.setVideoOutput(self.video)
            self.player.positionChanged.connect(self._play_pos)
            self.stack.addWidget(self.video)
        except ImportError:
            pass
        v.addWidget(self.stack, 1)

        self.bar = RangeBar()
        self.bar.rangeChanged.connect(self._bar_moved)
        self.bar.handleMoved.connect(self._show_at)
        v.addWidget(self.bar)

        form = QFormLayout()
        self.t_start, self.t_end = QLineEdit(), QLineEdit()
        for ed in (self.t_start, self.t_end):
            ed.setPlaceholderText("mm:ss.xx")
            ed.editingFinished.connect(self._typed)
        self.len_label = QLabel("")
        self.len_label.setObjectName("muted")
        self.play_btn = QPushButton(" Play selection")
        self.play_btn.setIcon(icon("play", theme.TEXT))
        self.play_btn.clicked.connect(self._play)
        self.play_btn.setEnabled(self.player is not None)
        th = QHBoxLayout()
        th.addWidget(self.t_start)
        th.addWidget(QLabel("to"))
        th.addWidget(self.t_end)
        th.addWidget(self.len_label, 1)
        th.addWidget(self.play_btn)
        form.addRow("Start / end", th)

        self.fast, self.precise = QRadioButton("Fast (no re-encode)"), QRadioButton("Precise (re-encode, exact cut)")
        self.mode = QButtonGroup(self)
        self.mode.addButton(self.fast)
        self.mode.addButton(self.precise)
        self.fast.setChecked(True)
        mh = QHBoxLayout()
        mh.addWidget(self.fast)
        mh.addWidget(self.precise)
        mh.addStretch()
        form.addRow("Mode", mh)
        self.warn = QLabel(FAST_WARN)
        self.warn.setWordWrap(True)
        self.warn.setStyleSheet("color:#F2B84B;")
        form.addRow(self.warn)
        self.fade_in, self.fade_out = SecondsSlider(0, 3, 0.0), SecondsSlider(0, 3, 0.0)
        form.addRow("Fade in", self.fade_in)
        form.addRow("Fade out", self.fade_out)
        self.crop = QCheckBox("Crop to vertical 1080x1920 (drag the window in the preview)")
        self.crop.toggled.connect(self._crop_toggled)
        form.addRow(self.crop)
        self.out = QLineEdit()
        ob = QPushButton()
        ob.setIcon(icon("folder-open", theme.TEXT))
        ob.clicked.connect(self._pick_out)
        oh = QHBoxLayout()
        oh.addWidget(self.out, 1)
        oh.addWidget(ob)
        form.addRow("Save to", oh)
        v.addLayout(form)
        self.fast.toggled.connect(self._mode_changed)
        self._mode_changed()

        bh = QHBoxLayout()
        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.cancel_btn = QPushButton(" Cancel")
        self.cancel_btn.setIcon(icon("stop", theme.TEXT))
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(lambda: self.job and self.job.cancel())
        self.go = QPushButton(" Trim")
        self.go.setObjectName("render")
        self.go.setIcon(icon("cut", "white"))
        self.go.setMinimumHeight(40)
        self.go.clicked.connect(self._trim)
        self.go.setEnabled(False)
        bh.addWidget(self.prog, 1)
        bh.addWidget(self.cancel_btn)
        bh.addWidget(self.go)
        v.addLayout(bh)

    # ---------- loading ----------
    def _pick(self):
        p, _ = QFileDialog.getOpenFileName(self, "Video to trim", self.start_dir, "Video (*.mp4 *.mov *.m4v *.mkv)")
        if p:
            self.load(p)

    def load(self, path: str):
        path = os.path.normpath(path)
        info = clips.probe_media(self.exe, path)
        if not info.get("duration") or not info.get("w"):
            return QMessageBox.critical(self, "Trim video", f"FFmpeg could not read this video:\n{path}")
        self.src, self.info = path, info
        self.view.src = (info["w"], info["h"])
        self.src_label.setText(f"{os.path.basename(path)}  ·  {info['w']}x{info['h']}  ·  "
                               f"{clips.fmt_time(info['duration'])}" + ("" if info["audio"] else "  ·  no audio"))
        self.bar.set_maximum(info["duration"])
        self.bar.set_range(0.0, info["duration"])
        root, _ = os.path.splitext(path)
        self.out.setText(root + " - trim.mp4")
        self.go.setEnabled(True)
        self._sync()
        self._show_at(0.0)

    def _pick_out(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save trimmed video", self.out.text(), "MP4 (*.mp4)")
        if p:
            self.out.setText(os.path.normpath(p if p.lower().endswith(".mp4") else p + ".mp4"))

    # ---------- range ----------
    def _bar_moved(self, *_):
        self._sync()

    def _sync(self):
        s, e = self.bar.start, self.bar.end
        self.t_start.setText(clips.fmt_time(s))
        self.t_end.setText(clips.fmt_time(e))
        self.len_label.setText(clips.nice_len(e - s))

    def _typed(self):
        if not self.src:
            return
        try:
            s, e = sorted((clips.parse_time(self.t_start.text()), clips.parse_time(self.t_end.text())))
        except ValueError:
            return self._sync()
        s, e = clips.clamp_range(s, e, self.info["duration"])
        moved = s if s != self.bar.start else e
        self.bar.set_range(s, e)
        self._sync()
        self._show_at(moved)

    def _mode_changed(self, *_):
        fast = self.fast.isChecked()
        self.warn.setVisible(fast)
        for w in (self.fade_in, self.fade_out, self.crop):
            w.setEnabled(not fast)
        self._crop_toggled(self.crop.isChecked())

    def _crop_toggled(self, on: bool):
        self.view.crop_on = on and self.precise.isChecked()
        self.view.update()

    # ---------- preview ----------
    def _show_at(self, t: float):
        if not self.src:
            return
        self._frame_t = t
        if self.player and self.stack.currentIndex() == 1:
            self.player.pause()
            self.stack.setCurrentIndex(0)
        self.ftimer.start()

    def _grab(self):
        if self._frame_busy or self._frame_t is None:
            return
        t, self._frame_t, self._frame_busy = self._frame_t, None, True
        png = os.path.join(self.tmp, "f.png")
        cmd = clips.build_frame_cmd(self.exe, self.src, min(t, max(self.info["duration"] - 0.05, 0)), png)
        w = Worker(lambda: ff.Runner().run(cmd))
        self._threads.add(w)

        def done(r, w=w):
            self._threads.discard(w)
            self._frame_busy = False
            if isinstance(r, tuple) and r[0] and os.path.isfile(png):
                self.view.pix = QPixmap(png)
                self.view.update()
            if self._frame_t is not None:
                self.ftimer.start(0)
        w.done.connect(done)
        w.start()

    def _play(self):
        if not (self.player and self.src):
            return
        self.player.setSource(QUrl.fromLocalFile(self.src))
        self.stack.setCurrentIndex(1)
        self.player.setPosition(int(self.bar.start * 1000))
        self.player.play()

    def _play_pos(self, ms: int):
        self.bar.set_playhead(ms / 1000)
        if ms / 1000 >= self.bar.end:
            self.player.pause()

    # ---------- trim ----------
    def _trim(self):
        if self.job or not self.src:
            return
        out = self.out.text().strip()
        if not out:
            return QMessageBox.warning(self, "Trim video", "Choose where to save the trimmed video.")
        if os.path.normcase(os.path.abspath(out)) == os.path.normcase(os.path.abspath(self.src)):
            return QMessageBox.warning(self, "Trim video", "Save to a different file than the source video.")
        precise = self.precise.isChecked()
        s, e = self.bar.start, self.bar.end
        try:
            cmd = clips.build_trim_cmd(self.exe, self.src, out, s, e, "precise" if precise else "fast",
                                       self.fade_in.value() if precise else 0, self.fade_out.value() if precise else 0,
                                       self.view.pos if precise and self.crop.isChecked() else None,
                                       self.encoder_fn(), self.info.get("audio", True))
        except ValueError as ex:
            return QMessageBox.warning(self, "Trim video", str(ex))
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        self.out_path = out
        self.prog.setValue(0)
        self.go.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.job = Job(cmd, e - s)
        self.job.progress.connect(lambda p: self.prog.setValue(int(p * 1000)))
        self.job.finished_ok.connect(self._done)
        self.job.start()

    def _done(self, ok: bool, msg: str):
        job, self.job = self.job, None
        if job:
            job.wait()
        self.go.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if ok:
            self.prog.setValue(1000)
            QMessageBox.information(self, "Trim video", f"Saved:\n{self.out_path}")
            return
        self.prog.setValue(0)
        if os.path.exists(self.out_path):
            try:
                os.remove(self.out_path)
            except OSError:
                pass
        if msg != "Cancelled":
            QMessageBox.critical(self, "Trim video", f"FFmpeg failed:\n\n{msg[-600:]}")

    def done(self, r):
        if self.job:
            self.job.cancel()
            self.job.wait(3000)
        if self.player:
            self.player.stop()
        for t in list(self._threads):
            t.wait(3000)
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().done(r)
