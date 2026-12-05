"""PySide6 main window."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from dataclasses import asdict, fields, replace

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFontComboBox, QFormLayout,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSlider, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from . import ffmpeg as ff
from . import theme
from .ass import generate_ass
from .lrc import LrcError, check_fits_audio, parse_lrc, read_lrc_file, resolve
from .presets import BUILTIN, Preset, delete_preset, load_user_presets, save_preset
from .theme import icon
from .widgets import ColorButton, DropZone, Job, PreviewLabel, Section, Worker

AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg"}
LYRIC_EXT = {".lrc", ".txt"}
BG_EXT = {".gif", ".mp4", ".png", ".jpg", ".jpeg"}
FILTERS = {
    "audio": "Audio (*.mp3 *.wav *.flac *.m4a *.ogg)",
    "lrc": "Lyrics (*.lrc *.txt)",
    "bg": "Background (*.gif *.mp4 *.png *.jpg *.jpeg)",
}
FFMPEG_MSG = ("FFmpeg was not found.\n\nPlace ffmpeg.exe in a 'bin' folder next to this app, or install FFmpeg "
              "and add it to your PATH (https://ffmpeg.org/download.html).")


class UserError(Exception):
    pass


def fmt_time(s: float) -> str:
    s = max(int(round(s)), 0)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Lyric Video Maker")
        ico = theme.resource("assets/icon.ico")
        if os.path.isfile(ico):
            self.setWindowIcon(QIcon(ico))
        self.setAcceptDrops(True)
        self.setMinimumSize(1100, 700)
        self.settings = QSettings("LyricVideoMaker", "LyricVideoMaker")
        self.exe = ff.find_ffmpeg()
        self.paths = {"audio": "", "lrc": "", "bg": ""}
        self.audio_dur: float | None = None
        self.bg_dur: float | None = None
        self.lrc_end: float | None = None
        self.dirs: dict[str, str] = {}
        self.nvenc: tuple[bool, str] | None = None   # None = still detecting
        self.render_job: Job | None = None
        self.preview_job: Job | None = None
        self.pending = False
        self.rtmp = self.ptmp = None
        self.render_args: dict = {}
        self.render_enc = "libx264"
        self.t0 = 0.0
        self.last_p = 0.0
        self._threads: set = set()
        self._thumbdir = tempfile.mkdtemp(prefix="lvm_thumbs_")
        self._thumbn = 0
        self.ptimer = QTimer(self, singleShot=True, interval=500)
        self.ptimer.timeout.connect(self._preview)
        self.tick = QTimer(self, interval=1000)
        self.tick.timeout.connect(self._tick)
        self._build()
        self._load_settings()
        self._reload_presets(self._saved_preset)
        self._apply_saved_style()
        self._update_enc_label()
        if self.exe:
            self._run(lambda: ff.detect_nvenc(self.exe), self._nvenc_ready)
        else:
            self._nvenc_ready((False, "FFmpeg not found"))
            self.preview.show_message(FFMPEG_MSG)
            self.statusBar().showMessage("FFmpeg not found", 0)
        if self.exe:
            self.preview.show_message("Drop a lyrics (.lrc) file to see a live preview")

    # ---------- threads ----------
    def _run(self, fn, cb):
        w = Worker(fn)
        self._threads.add(w)

        def done(r, w=w):
            self._release(w)
            cb(r)
        w.done.connect(done)
        w.start()

    def _release(self, t):
        """Keep a QThread object alive until its thread has really finished."""
        if t.isFinished():
            self._threads.discard(t)
        else:
            self._threads.add(t)
            t.finished.connect(lambda t=t: self._threads.discard(t))

    # ---------- layout ----------
    def _build(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 10)
        root.setSpacing(12)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.split = split
        split.addWidget(self._left_panel())
        split.addWidget(self._right_panel())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([470, 800])
        root.addWidget(split, 1)

        bar = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFormat("%p%")
        self.bar.setMinimumHeight(26)
        self.timing = QLabel("")
        self.timing.setObjectName("muted")
        self.timing.setMinimumWidth(190)
        self.cancel_btn = QPushButton(" Cancel")
        self.cancel_btn.setIcon(icon("stop", theme.TEXT))
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(lambda: self.render_job and self.render_job.cancel())
        self.render_btn = QPushButton(" Render")
        self.render_btn.setObjectName("render")
        self.render_btn.setIcon(icon("play", "white"))
        self.render_btn.setMinimumHeight(48)
        self.render_btn.clicked.connect(self._render)
        bar.addWidget(self.bar, 1)
        bar.addWidget(self.timing)
        bar.addWidget(self.cancel_btn)
        bar.addWidget(self.render_btn)
        root.addLayout(bar)

        self.enc_label = QLabel("")
        self.statusBar().addPermanentWidget(self.enc_label)

    def _left_panel(self):
        content = QWidget()
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(12)

        files = Section("Files", "folder-open")
        self.zones = {
            "audio": DropZone("Audio", "music", "MP3, WAV, FLAC, M4A, OGG"),
            "lrc": DropZone("Lyrics", "align-left", "LRC file (line or word timestamps)"),
            "bg": DropZone("Background", "image", "GIF, MP4, PNG or JPG"),
        }
        for k, z in self.zones.items():
            z.browse.connect(lambda k=k: self._browse(k))
            z.cleared.connect(lambda k=k: self._clear(k))
            files.body.addWidget(z)
        v.addWidget(files)

        st = Section("Style", "palette")
        self.preset = QComboBox()
        self.preset.currentIndexChanged.connect(self._on_preset)
        save, dele = QPushButton(), QPushButton()
        for b, ic, tip in ((save, "save", "Save as custom preset"), (dele, "trash-alt", "Delete custom preset")):
            b.setIcon(icon(ic, theme.TEXT))
            b.setToolTip(tip)
            b.setFixedWidth(36)
        save.clicked.connect(self._save_preset)
        dele.clicked.connect(self._delete_preset)
        ph = QHBoxLayout()
        ph.addWidget(self.preset, 1)
        ph.addWidget(save)
        ph.addWidget(dele)
        st.body.addLayout(ph)

        self.font = QFontComboBox()
        self.bold = QCheckBox("Bold")
        fh = QHBoxLayout()
        fh.addWidget(self.font, 1)
        fh.addWidget(self.bold)
        st.body.addLayout(fh)
        self.size = QSpinBox()
        self.size.setRange(12, 300)
        self.pos = QComboBox()
        self.pos.addItems(["bottom", "middle", "top"])
        self.unsung, self.sung, self.ocol = ColorButton(), ColorButton(), ColorButton()
        self.owidth, self.shadow, self.blur = QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox()
        for w in (self.owidth, self.shadow):
            w.setRange(0, 20)
            w.setSingleStep(0.5)
        self.blur.setRange(0, 10)
        self.blur.setSingleStep(0.5)
        g = QGridLayout()
        g.setHorizontalSpacing(10)
        cells = [("Size", self.size), ("Position", self.pos), ("Unsung", self.unsung), ("Sung", self.sung),
                 ("Outline", self.ocol), ("Width", self.owidth), ("Shadow", self.shadow), ("Glow", self.blur)]
        for i, (lbl, w) in enumerate(cells):
            r, c = divmod(i, 2)
            g.addWidget(QLabel(lbl), r, c * 2)
            g.addWidget(w, r, c * 2 + 1)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        st.body.addLayout(g)
        self.nextline = QCheckBox("Show next line (dimmed)")
        st.body.addWidget(self.nextline)
        v.addWidget(st)
        for sig in (self.font.currentFontChanged, self.size.valueChanged, self.bold.toggled,
                    self.unsung.changed, self.sung.changed, self.ocol.changed, self.owidth.valueChanged,
                    self.shadow.valueChanged, self.blur.valueChanged, self.pos.currentIndexChanged,
                    self.nextline.toggled):
            sig.connect(self._schedule_preview)

        out = Section("Output", "file-export")
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        self.res = QComboBox()
        self.res.addItems(ff.RESOLUTIONS)
        self.res.currentIndexChanged.connect(self._schedule_preview)
        self.enc = QComboBox()
        self.enc.addItem("Auto (recommended)", "auto")
        self.enc.addItem("NVIDIA NVENC", "nvenc")
        self.enc.addItem("CPU only", "cpu")
        self.enc.currentIndexChanged.connect(self._update_enc_label)
        self.enc.model().item(1).setEnabled(False)
        self.enc.setItemData(1, "Detecting NVENC support…", Qt.ToolTipRole)
        self.out = QLineEdit()
        self.out.setPlaceholderText("Output .mp4")
        ob = QPushButton()
        ob.setIcon(icon("folder-open", theme.TEXT))
        ob.clicked.connect(self._pick_out)
        oh = QHBoxLayout()
        oh.addWidget(self.out, 1)
        oh.addWidget(ob)
        form.addRow("Resolution", self.res)
        form.addRow("Encoder", self.enc)
        form.addRow("Save to", oh)
        out.body.addLayout(form)
        v.addWidget(out)
        v.addStretch()

        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setMinimumWidth(440)
        sc.setWidget(content)
        return sc

    def _right_panel(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        h = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(icon("eye", theme.ACCENT).pixmap(16, 16))
        t = QLabel("PREVIEW")
        t.setObjectName("sectionTitle")
        rb = QPushButton(" Refresh")
        rb.setIcon(icon("sync-alt", theme.TEXT))
        rb.clicked.connect(self._preview)
        h.addWidget(ic)
        h.addWidget(t)
        h.addStretch()
        h.addWidget(rb)
        v.addLayout(h)
        self.preview = PreviewLabel()
        v.addWidget(self.preview, 1)
        sh = QHBoxLayout()
        self.tlabel = QLabel("0:00")
        self.tlabel.setMinimumWidth(80)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1800)
        self.slider.valueChanged.connect(self._on_scrub)
        sh.addWidget(self.tlabel)
        sh.addWidget(self.slider, 1)
        v.addLayout(sh)
        return w

    # ---------- scrubber ----------
    def _scrub_max(self) -> float:
        return self.audio_dur or (self.lrc_end + 5 if self.lrc_end else 180.0)

    def _update_scrub_range(self):
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(int(self._scrub_max() * 10), 10))
        self.slider.blockSignals(False)
        self._on_scrub(self.slider.value(), refresh=False)

    def _on_scrub(self, v, refresh=True):
        self.tlabel.setText(f"{fmt_time(v / 10)} / {fmt_time(self._scrub_max())}")
        if refresh:
            self._schedule_preview()

    # ---------- presets ----------
    def _reload_presets(self, select: str | None = None):
        self.preset.blockSignals(True)
        self.preset.clear()
        for p in BUILTIN + load_user_presets():
            self.preset.addItem(p.name, p)
        self.preset.blockSignals(False)
        if select:
            self.preset.setCurrentIndex(max(self.preset.findText(select), 0))
        self._on_preset()

    def _on_preset(self, *_):
        p: Preset = self.preset.currentData()
        if p:
            self._apply_preset(p)
            self._schedule_preview()

    def _apply_preset(self, p: Preset):
        self.font.setCurrentFont(QFont(p.font))
        self.size.setValue(p.size)
        self.bold.setChecked(p.bold)
        self.unsung.set_color(p.unsung)
        self.sung.set_color(p.sung)
        self.ocol.set_color(p.outline_color)
        self.owidth.setValue(p.outline_width)
        self.shadow.setValue(p.shadow)
        self.blur.setValue(p.blur)
        self.pos.setCurrentText(p.position)
        self.nextline.setChecked(p.show_next)

    def _current_preset(self) -> Preset:
        return Preset(self.preset.currentText(), self.font.currentFont().family(), self.size.value(),
                      self.bold.isChecked(), self.unsung.color(), self.sung.color(), self.ocol.color(),
                      self.owidth.value(), self.shadow.value(), self.pos.currentText(), self.blur.value(),
                      self.nextline.isChecked())

    def _save_preset(self):
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:", text=self.preset.currentText())
        name = name.strip()
        if not ok or not name:
            return
        if name in {b.name for b in BUILTIN}:
            name += " (custom)"
        try:
            save_preset(replace(self._current_preset(), name=name))
        except OSError as e:
            return self._error(f"Could not save preset:\n{e}")
        self._reload_presets(name)

    def _delete_preset(self):
        name = self.preset.currentText()
        if name in {b.name for b in BUILTIN}:
            return self._error("Built-in presets can't be deleted.")
        delete_preset(name)
        self._reload_presets()

    # ---------- files ----------
    def _browse(self, kind: str):
        p, _ = QFileDialog.getOpenFileName(self, "Choose file", self.dirs.get(kind, ""), FILTERS[kind])
        if p:
            self._load(kind, p)

    def _pick_out(self):
        start = self.out.text() or self.dirs.get("out", "")
        p, _ = QFileDialog.getSaveFileName(self, "Output", start, "MP4 (*.mp4)")
        if p:
            self.out.setText(os.path.normpath(p if p.lower().endswith(".mp4") else p + ".mp4"))
            self.dirs["out"] = os.path.dirname(p)

    def _load(self, kind: str, path: str):
        path = os.path.normpath(path)
        name = os.path.basename(path)
        self.dirs[kind] = os.path.dirname(path)
        zone = self.zones[kind]
        if kind == "lrc":
            try:
                lines = [l for l in parse_lrc(read_lrc_file(path)) if l.text]
            except LrcError as e:
                return self._error(str(e))
            self.paths[kind] = path
            self.lrc_end = max(l.start for l in lines)
            enh = any(l.words for l in lines)
            zone.set_info(name, f"{len(lines)} lines" + (" · word timing" if enh else ""), tooltip=path)
            self._update_scrub_range()
            self.slider.setValue(int((lines[0].start + 1.5) * 10))
        elif kind == "audio":
            self.paths[kind] = path
            self.audio_dur = None
            zone.set_info(name, "Reading…", tooltip=path)
            if not self.out.text():
                self.out.setText(os.path.splitext(path)[0] + ".mp4")
            if self.exe:
                self._run(lambda: ff.probe_duration(self.exe, path), lambda d: self._audio_ready(path, d))
        else:
            self.paths[kind] = path
            self.bg_dur = None
            zone.set_info(name, "Reading…", tooltip=path)
            self._thumbn += 1
            png = os.path.join(self._thumbdir, f"t{self._thumbn}.png")
            if self.exe:
                self._run(lambda: self._probe_bg(path, png), lambda r: self._bg_ready(path, r))
        self._schedule_preview()

    def _probe_bg(self, path, png):
        dur = None if ff.bg_kind(path) == "image" else ff.probe_duration(self.exe, path)
        return dur, (png if ff.thumbnail(self.exe, path, png) else None)

    def _audio_ready(self, path, dur):
        if self.paths["audio"] != path or isinstance(dur, Exception):
            return
        self.audio_dur = dur
        self.zones["audio"].set_info(os.path.basename(path), fmt_time(dur) if dur else "Duration unknown",
                                     tooltip=path)
        self._update_scrub_range()
        self._schedule_preview()

    def _bg_ready(self, path, res):
        if self.paths["bg"] != path or isinstance(res, Exception):
            return
        dur, png = res
        self.bg_dur = dur
        kind = ff.bg_kind(path)
        sub = "Still image" if kind == "image" else f"{kind.upper() if kind == 'gif' else 'Video'} · " \
            f"{dur:.1f}s loop" if dur else "Looped"
        self.zones["bg"].set_info(os.path.basename(path), sub, QPixmap(png) if png else None, tooltip=path)
        self._schedule_preview()

    def _clear(self, kind: str):
        self.paths[kind] = ""
        self.zones[kind].clear()
        if kind == "audio":
            self.audio_dur = None
        elif kind == "bg":
            self.bg_dur = None
        else:
            self.lrc_end = None
        self._update_scrub_range()
        self._schedule_preview()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            ext = os.path.splitext(p)[1].lower()
            kind = "audio" if ext in AUDIO_EXT else "lrc" if ext in LYRIC_EXT else "bg" if ext in BG_EXT else None
            if kind:
                self._load(kind, p)

    # ---------- encoder ----------
    def _nvenc_ready(self, res):
        if isinstance(res, Exception):
            res = (False, str(res))
        self.nvenc = res
        ok, why = res
        item = self.enc.model().item(1)
        item.setEnabled(ok)
        tip = "Use the NVIDIA GPU hardware encoder." if ok else f"NVENC unavailable. {why}"
        self.enc.setItemData(1, tip, Qt.ToolTipRole)
        self.enc.setToolTip(tip if not ok else "")
        if not ok and self.enc.currentData() == "nvenc":
            self.enc.setCurrentIndex(0)
        self._update_enc_label()

    def _chosen_encoder(self) -> str:
        return ff.resolve_encoder(self.enc.currentData(), bool(self.nvenc and self.nvenc[0]))

    def _update_enc_label(self, *_):
        if self.enc.currentData() == "auto":
            txt = "Encoder: detecting…" if self.nvenc is None else \
                f"Encoder: Auto → {ff.ENCODERS[self._chosen_encoder()]}"
        else:
            txt = f"Encoder: {ff.ENCODERS[self._chosen_encoder()]}"
        self.enc_label.setText(txt)

    # ---------- preview ----------
    def _schedule_preview(self, *_):
        self.ptimer.start()

    def _error(self, msg: str):
        QMessageBox.critical(self, "Lyric Video Maker", msg)

    def _build_ass(self, tmp: str, dur: float | None) -> str:
        try:
            lines = parse_lrc(read_lrc_file(self.paths["lrc"]))
            if dur:
                check_fits_audio(lines, dur)
        except LrcError as e:
            raise UserError(str(e))
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        ass = generate_ass(resolve(lines, dur), self._current_preset(), w, h)
        path = os.path.join(tmp, "lyrics.ass")
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write(ass)
        return path

    def _preview(self):
        if self.preview_job:
            self.pending = True
            return
        if self.render_job:
            return
        if not self.exe:
            return self.preview.show_message(FFMPEG_MSG)
        if not self.paths["lrc"]:
            return self.preview.show_message("Drop a lyrics (.lrc) file to see a live preview")
        for k in ("lrc", "audio", "bg"):
            if self.paths[k] and not os.path.isfile(self.paths[k]):
                return self.preview.show_message(f"File not found:\n{self.paths[k]}")
        self._rm(self.ptmp)
        self.ptmp = tempfile.mkdtemp(prefix="lvm_prev_")
        try:
            ass = self._build_ass(self.ptmp, self.audio_dur)
        except UserError as e:
            return self.preview.show_message(str(e))
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        self.png = os.path.join(self.ptmp, "p.png")
        cmd = ff.build_preview_cmd(self.exe, self.paths["bg"] or None, ass, self.png, w, h,
                                   self.slider.value() / 10, self.bg_dur)
        self.preview_job = Job(cmd)
        self.preview_job.finished_ok.connect(self._preview_done)
        self.preview_job.start()

    def _preview_done(self, ok: bool, msg: str):
        job, self.preview_job = self.preview_job, None
        if job:
            self._release(job)
        if ok and os.path.isfile(self.png):
            self.preview.show_pixmap(QPixmap(self.png))
        elif msg != "Cancelled":
            self.preview.show_message("Preview failed:\n\n" + msg[-400:])
        self._rm(self.ptmp)
        self.ptmp = None
        if self.pending:
            self.pending = False
            self.ptimer.start(0)

    # ---------- render ----------
    @staticmethod
    def _rm(d):
        if d:
            shutil.rmtree(d, ignore_errors=True)

    def _render(self):
        try:
            if not self.exe:
                raise UserError(FFMPEG_MSG)
            if not self.paths["lrc"]:
                raise UserError("Choose a lyrics (.lrc) file.")
            if not self.paths["audio"]:
                raise UserError("Choose an audio file.")
            if not self.paths["bg"]:
                raise UserError("Choose a background (GIF, MP4, PNG or JPG).")
            out = self.out.text().strip()
            if not out:
                raise UserError("Choose an output path.")
            for label, k in (("Lyrics", "lrc"), ("Audio", "audio"), ("Background", "bg")):
                if not os.path.isfile(self.paths[k]):
                    raise UserError(f"{label} file not found:\n{self.paths[k]}")
            dur = self.audio_dur or ff.probe_duration(self.exe, self.paths["audio"])
            if not dur:
                raise UserError(f"FFmpeg could not read the audio file:\n{self.paths['audio']}")
            self._rm(self.rtmp)
            self.rtmp = tempfile.mkdtemp(prefix="lvm_")
            ass = self._build_ass(self.rtmp, dur)
        except UserError as e:
            return self._error(str(e))
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        self.render_args = dict(audio=self.paths["audio"], bg=self.paths["bg"], ass=ass, out=out, w=w, h=h, dur=dur)
        self._start_render(self._chosen_encoder())

    def _start_render(self, encoder: str):
        a = self.render_args
        cmd = ff.build_render_cmd(self.exe, a["audio"], a["bg"], a["ass"], a["out"], a["w"], a["h"], a["dur"],
                                  encoder)
        self.render_enc = encoder
        self.bar.setValue(0)
        self.render_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.t0, self.last_p = time.monotonic(), 0.0
        self.tick.start()
        self._tick()
        self.statusBar().showMessage(f"Rendering with {ff.ENCODERS[encoder]}…")
        self.render_job = Job(cmd, a["dur"])
        self.render_job.progress.connect(self._on_progress)
        self.render_job.finished_ok.connect(self._render_done)
        self.render_job.start()

    def _on_progress(self, v: float):
        self.last_p = v
        self.bar.setValue(int(v * 1000))
        self._tick()

    def _tick(self):
        el = time.monotonic() - self.t0
        eta = f" · ETA {fmt_time(el * (1 - self.last_p) / self.last_p)}" if self.last_p > 0.02 else ""
        self.timing.setText(f"Elapsed {fmt_time(el)}{eta}")

    def _render_done(self, ok: bool, msg: str):
        job, self.render_job = self.render_job, None
        if job:
            self._release(job)
        self.tick.stop()
        self.render_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        out = self.render_args.get("out", "")
        el = time.monotonic() - self.t0
        if ok:
            self.bar.setValue(1000)
            self.timing.setText(f"Done in {fmt_time(el)}")
            self.statusBar().showMessage(f"Finished: {out}")
            QMessageBox.information(self, "Lyric Video Maker", f"Finished:\n{out}")
        else:
            self.bar.setValue(0)
            self.timing.setText("")
            if os.path.exists(out):
                try:
                    os.remove(out)
                except OSError:
                    pass
            if msg == "Cancelled":
                self.statusBar().showMessage("Cancelled")
            else:
                self.statusBar().showMessage("Render failed")
                if self.render_enc == "h264_nvenc":
                    r = QMessageBox.question(
                        self, "NVENC render failed",
                        f"The NVIDIA NVENC render failed:\n\n{msg}\n\nRetry on the CPU (libx264)?")
                    if r == QMessageBox.Yes:
                        return self._start_render("libx264")  # keep temp files for the retry
                else:
                    self._error(f"FFmpeg failed:\n\n{msg}")
        self._rm(self.rtmp)
        self.rtmp = None
        self._schedule_preview()

    # ---------- settings ----------
    def _load_settings(self):
        s = self.settings
        g = s.value("geometry")
        if g:
            self.restoreGeometry(g)
        else:
            self.resize(1320, 820)
        sp = s.value("splitter")
        if sp:
            self.split.restoreState(sp)
        self.dirs = {k: s.value(f"dir/{k}", "") or "" for k in ("audio", "lrc", "bg", "out")}
        self.res.setCurrentIndex(max(self.res.findText(s.value("resolution", "")), 0))
        self.enc.setCurrentIndex(max(self.enc.findData(s.value("encoder", "auto")), 0))
        self._saved_preset = s.value("preset", None)
        self._saved_style = s.value("style", None)

    def _apply_saved_style(self):
        if not self._saved_style:
            return
        try:
            known = {f.name for f in fields(Preset)}
            d = {k: v for k, v in json.loads(self._saved_style).items() if k in known}
            if d.get("name") == self.preset.currentText():
                self._apply_preset(Preset(**d))
        except (ValueError, TypeError):
            pass

    def _save_settings(self):
        s = self.settings
        s.setValue("geometry", self.saveGeometry())
        s.setValue("splitter", self.split.saveState())
        for k, v in self.dirs.items():
            s.setValue(f"dir/{k}", v)
        s.setValue("resolution", self.res.currentText())
        s.setValue("encoder", self.enc.currentData())
        s.setValue("preset", self.preset.currentText())
        s.setValue("style", json.dumps(asdict(self._current_preset())))

    def closeEvent(self, e):
        self._save_settings()
        self.ptimer.stop()
        for j in (self.render_job, self.preview_job):
            if j:
                j.cancel()
                j.wait(3000)
        for t in list(self._threads):
            t.wait(3000)
        self._rm(self.rtmp)
        self._rm(self.ptmp)
        self._rm(self._thumbdir)
        e.accept()


def main():
    import sys
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LyricVideoMaker.App")
    except Exception:  # not Windows / unavailable
        pass
    app = QApplication(sys.argv)
    app.setApplicationName("Lyric Video Maker")
    theme.apply(app)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
