"""PySide6 main window."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from dataclasses import asdict, replace

from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QFont, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSlider, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from . import ffmpeg as ff
from . import align, fonts
from . import clips, theme, vizrender
from .clip_ui import ClipPanel, RangeBar
from .card_ui import CardPanel
from . import endcard
from .vizsettings import viz_from_dict
from .viz_ui import VizPanel
from .ass import generate_ass
from .editor import TimingEditor
from .lrc import LrcError, check_fits_audio, parse_lrc, read_lrc_file, resolve
from .presets import (BUILTIN, ENTER_FX, EXIT_FX, GROUPS, HIGHLIGHTS, LAYOUTS, Preset, delete_preset,
                      load_user_presets, preset_from_dict, save_preset)
from .theme import icon
from .widgets import Collapsible, ColorButton, DropZone, FuncJob, Job, PreviewLabel, Section, SliderRow, Worker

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
        self.clip_job: Job | None = None
        self.clip_dirs: list[str] = []
        self._fontfiles: set[str] = set()
        self.pending = False
        self.rtmp = self.ptmp = None
        self.render_args: dict = {}
        self.queue: dict | None = None       # batch clip render state
        self._res_before = ""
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
        self._apply_saved_viz()
        self._apply_saved_clip()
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
        self.cancel_btn.clicked.connect(self._cancel_render)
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
        self.edit_btn = QPushButton(" Timing Editor…")
        self.edit_btn.setIcon(icon("stopwatch", theme.TEXT))
        self.edit_btn.setToolTip("Tap-along word timing, waveform fine-tune and optional auto-alignment")
        self.edit_btn.clicked.connect(self._open_editor)
        files.body.addWidget(self.edit_btn)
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

        self.ctl: dict[str, QWidget] = {}
        self._style_sections(st)
        v.addWidget(st)

        self.viz = VizPanel(self, self._schedule_preview)
        v.addWidget(self.viz.section)

        self.clipp = ClipPanel(self._clip_range, self._clip_toggled, self._open_trim, self._render_queue)
        v.addWidget(self.clipp.section)
        self.cardp = CardPanel(self, self._card_preview)
        self.cardp.set_fonts(self._font_families())
        self.cardp.section.setVisible(False)
        v.addWidget(self.cardp.section)

        v.addWidget(self._align_section())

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
        self.out.textChanged.connect(self._update_clip_song)
        v.addWidget(out)
        v.addStretch()

        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setMinimumWidth(440)
        sc.setWidget(content)
        return sc

    # ---------- timing editor / auto-alignment settings ----------
    def _open_editor(self):
        if not self.exe:
            return self._error(FFMPEG_MSG)
        if not (self.paths["audio"] and self.paths["lrc"]):
            return self._error("Load an audio file and a lyrics (.lrc) file first.")
        try:
            self.editor = TimingEditor(self, self.exe, self.paths["audio"], self.paths["lrc"], self.audio_dur,
                                       self.settings)
        except (LrcError, OSError) as e:
            return self._error(str(e))
        self.editor.saved.connect(lambda p: self._load("lrc", p))
        self.editor.show()

    def _align_section(self):
        sec = Section("Auto-alignment", "magic")
        self.provider = QComboBox()
        for k, n in align.PROVIDERS.items():
            self.provider.addItem(n, k)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("API key")
        self.key_status = QLabel("")
        self.key_status.setObjectName("muted")
        self.key_status.setWordWrap(True)
        row = QHBoxLayout()
        for text, fn in ((" Save key", self._save_key), (" Test key", self._test_key), (" Remove", self._remove_key)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        note = QLabel("Optional. The key is kept in Windows Credential Manager, never in a file or log. "
                      "Auto-alignment uploads the song to the provider and is billed to your account.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        for w in (self.provider, self.key_edit):
            sec.body.addWidget(w)
        sec.body.addLayout(row)
        sec.body.addWidget(self.key_status)
        sec.body.addWidget(note)
        self._refresh_key_status()
        return sec

    def _refresh_key_status(self):
        self.key_status.setText("A key is stored." if align.get_key() else "No key set. Auto-alignment is off.")

    def _save_key(self):
        k = self.key_edit.text().strip()
        if not k:
            return self.key_status.setText("Type a key first.")
        try:
            align.set_key(k)
        except align.AlignError as e:
            return self.key_status.setText(str(e))
        self.key_edit.clear()
        self._refresh_key_status()

    def _remove_key(self):
        align.delete_key()
        self._refresh_key_status()

    def _test_key(self):
        k = self.key_edit.text().strip() or align.get_key() or ""
        self.key_status.setText("Testing…")

        def done(r):
            if isinstance(r, align.AlignError):
                self.key_status.setText(str(r))
            elif isinstance(r, Exception):
                self.key_status.setText("Test failed unexpectedly.")
            else:
                self.key_status.setText(f"Key works (account: {r}).")
        self._run(lambda: align.Replicate().test_key(k), done)

    # ---------- style controls ----------
    def _add(self, field: str, w: QWidget) -> QWidget:
        self.ctl[field] = w
        sig = (w.currentIndexChanged if isinstance(w, QComboBox) else
               w.toggled if isinstance(w, QCheckBox) else w.changed if isinstance(w, ColorButton) else
               w.valueChanged)
        sig.connect(self._schedule_preview)
        return w

    @staticmethod
    def _combo(mapping: dict) -> QComboBox:
        c = QComboBox()
        for k, v in mapping.items():
            c.addItem(v, k)
        return c

    @staticmethod
    def _spin(lo, hi, step=1, dec=0, suffix=""):
        w = QDoubleSpinBox() if dec else QSpinBox()
        if dec:
            w.setDecimals(dec)
        w.setRange(lo, hi)
        w.setSingleStep(step)
        if suffix:
            w.setSuffix(suffix)
        return w

    def _style_sections(self, st):
        add, sec = self._add, {}
        for name, open_ in (("Font", True), ("Layout", True), ("Animation", False), ("Highlight", False),
                            ("Text Style", False), ("Background Box", False)):
            sec[name] = Collapsible(name, open_)
            st.body.addWidget(sec[name])
        # Font
        f = sec["Font"].body
        self.font = QComboBox()
        self.font.currentIndexChanged.connect(self._on_font)
        lf = QPushButton(" Load custom font…")
        lf.setIcon(icon("font", theme.TEXT))
        lf.setToolTip("Copy a .ttf / .otf into %APPDATA%\\LyricVideoMaker\\fonts and use it")
        lf.clicked.connect(self._load_font)
        self._populate_fonts()
        f.addRow("Font", self.font)
        f.addRow("", lf)
        f.addRow("Size", add("size", self._spin(12, 400)))
        # Layout
        f = sec["Layout"].body
        f.addRow("Mode", add("layout", self._combo(LAYOUTS)))
        f.addRow("Position", add("position", self._combo({"bottom": "Bottom", "middle": "Middle", "top": "Top"})))
        # Animation
        f = sec["Animation"].body
        f.addRow("Entrance", add("enter", self._combo(ENTER_FX)))
        f.addRow("Exit", add("exit", self._combo(EXIT_FX)))
        f.addRow("Duration", add("anim_ms", SliderRow(0, 1500, 120, " ms")))
        # Highlight
        f = sec["Highlight"].body
        f.addRow("Effect", add("highlight", self._combo(HIGHLIGHTS)))
        f.addRow("Intensity", add("intensity", SliderRow(0, 100, 50, "%")))
        f.addRow("Unsung colour", add("unsung", ColorButton()))
        f.addRow("Sung colour", add("sung", ColorButton()))
        f.addRow("Gradient fill", add("gradient", QCheckBox("Sung colour blends to the colour below")))
        f.addRow("Gradient end", add("sung2", ColorButton("#FF3B6B")))
        # Text style
        f = sec["Text Style"].body
        f.addRow("Outline colour", add("outline_color", ColorButton()))
        f.addRow("Outline width", add("outline_width", self._spin(0, 20, 0.5, 1)))
        f.addRow("Shadow colour", add("shadow_color", ColorButton()))
        f.addRow("Shadow distance", add("shadow", self._spin(0, 20, 0.5, 1)))
        f.addRow("Shadow opacity", add("shadow_opacity", SliderRow(0, 100, 61, "%")))
        f.addRow("Soft blur", add("blur", self._spin(0, 10, 0.5, 1)))
        f.addRow("Letter spacing", add("letter_spacing", self._spin(-5, 40, 0.5, 1, " px")))
        f.addRow("Line spacing", add("line_spacing", self._spin(50, 250, 5, 0, " %")))
        row = QHBoxLayout()
        for field, text in (("bold", "Bold"), ("italic", "Italic"), ("uppercase", "UPPERCASE")):
            row.addWidget(add(field, QCheckBox(text)))
        row.addStretch()
        f.addRow("", row)
        # Background box
        f = sec["Background Box"].body
        f.addRow("", add("box", QCheckBox("Show box behind lyrics")))
        f.addRow("Colour", add("box_color", ColorButton("#000000")))
        f.addRow("Opacity", add("box_opacity", SliderRow(0, 100, 55, "%")))
        f.addRow("Padding", add("box_padding", self._spin(0, 120, 2, 0, " px")))

    @staticmethod
    def _get(w):
        if isinstance(w, QComboBox):
            return w.currentData()
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, ColorButton):
            return w.color()
        return w.value()

    @staticmethod
    def _put(w, v):
        if isinstance(w, QComboBox):
            w.setCurrentIndex(max(w.findData(v), 0))
        elif isinstance(w, QCheckBox):
            w.setChecked(bool(v))
        elif isinstance(w, ColorButton):
            w.set_color(v)
        else:
            w.setValue(v)

    # ---------- fonts ----------
    def _register_font(self, path: str) -> list[str]:
        fid = QFontDatabase.addApplicationFont(path)
        self._fontfiles.add(path)
        return QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []

    def _populate_fonts(self, select: str | None = None):
        """Bundled + custom fonts first (each name drawn in its own font), then a few installed ones."""
        keep = select or (self.font.currentData() if self.font.count() else None)
        fams = [fam for fam, _ in fonts.BUNDLED]
        for _, rel in fonts.BUNDLED:
            self._register_font(str(fonts.bundled_dir() / rel))
        custom: list[str] = []
        for f in fonts.font_files(fonts.user_fonts_dir()):
            custom += [c for c in self._register_font(str(f)) if c not in fams and c not in custom]
        installed = set(QFontDatabase.families())
        system = [s for s in ("Arial", "Segoe UI", "Impact", "Courier New") if s in installed]
        self.font.blockSignals(True)
        self.font.clear()
        for fam in sorted(fams) + sorted(custom) + system:
            self._font_item(fam)
        self.font.blockSignals(False)
        if hasattr(self, "cardp"):
            self.cardp.set_fonts(self._font_families())
        if keep:
            self._set_font(keep)
        self._on_font()

    def _font_families(self) -> list[str]:
        return [self.font.itemData(i) for i in range(self.font.count())]

    def _font_item(self, fam: str):
        self.font.addItem(fam, fam)
        self.font.setItemData(self.font.count() - 1, QFont(fam, 14), Qt.FontRole)

    def _set_font(self, fam: str):
        i = self.font.findData(fam)
        if i < 0:  # e.g. a preset that names an installed font that isn't in the short list
            self._font_item(fam)
            i = self.font.count() - 1
        self.font.setCurrentIndex(i)

    def _on_font(self, *_):
        fam = self.font.currentData()
        if fam:
            self.font.setFont(QFont(fam, 11))
        self._schedule_preview()

    def _load_font(self):
        p, _ = QFileDialog.getOpenFileName(self, "Load custom font", self.dirs.get("font", ""),
                                           "Fonts (*.ttf *.otf)")
        if not p:
            return
        try:
            dest = fonts.install_custom_font(p)
        except (OSError, ValueError) as e:
            return self._error(f"Could not load the font:\n{e}")
        self.dirs["font"] = os.path.dirname(p)
        fams = self._register_font(str(dest))
        if not fams:
            return self._error("Qt could not read that font file.")
        self._populate_fonts(fams[0])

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
        self.clip_btn = QPushButton(" Preview 5s clip")
        self.clip_btn.setIcon(icon("film", theme.TEXT))
        self.clip_btn.setToolTip("Render 5 seconds from the scrubber position and play it (shows animations)")
        self.clip_btn.clicked.connect(self._clip)
        h.addWidget(ic)
        h.addWidget(t)
        h.addStretch()
        h.addWidget(self.clip_btn)
        h.addWidget(rb)
        v.addLayout(h)
        self.preview = PreviewLabel()
        v.addWidget(self.preview, 1)
        sh = QHBoxLayout()
        self.tlabel = QLabel("0:00")
        self.tlabel.setMinimumWidth(80)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setProperty("wheelFree", True)  # scrubber keeps its normal wheel behaviour
        self.slider.setRange(0, 1800)
        self.slider.valueChanged.connect(self._on_scrub)
        sh.addWidget(self.tlabel)
        sh.addWidget(self.slider, 1)
        v.addLayout(sh)
        rh = QHBoxLayout()
        rh.setContentsMargins(0, 0, 0, 0)
        cl = QLabel("Clip")
        cl.setObjectName("muted")
        cl.setMinimumWidth(80)
        self.rangebar = RangeBar()
        self.rangebar.rangeChanged.connect(lambda s, e: self.clipp.set_range(s, e))
        self.rangebar.handleMoved.connect(lambda t: self.slider.setValue(int(round(t * 10))))
        self.rangebar_row = QWidget()
        self.rangebar_row.setLayout(rh)
        rh.addWidget(cl)
        rh.addWidget(self.rangebar, 1)
        self.rangebar_row.setVisible(False)
        v.addWidget(self.rangebar_row)
        return w

    # ---------- clips & shorts ----------
    def _events(self) -> list:
        if not self.paths["lrc"] or not os.path.isfile(self.paths["lrc"]):
            return []
        try:
            return resolve(parse_lrc(read_lrc_file(self.paths["lrc"])), self.audio_dur)
        except LrcError:
            return []

    def _refresh_clip_lines(self):
        self.clipp.set_lines(self._events())

    def _clip_range(self, s: float, e: float):
        self.rangebar.set_range(s, e)
        if self.clipp.is_on():
            self.slider.setValue(int(round(s * 10)))

    def _clip_toggled(self, on: bool):
        self.rangebar_row.setVisible(on)
        self.cardp.section.setVisible(on)
        if on:
            self._res_before = self.res.currentText()
            self.res.setCurrentIndex(max(self.res.findText(clips.CLIP_RES), 0))
            self.slider.setValue(int(round(self.clipp.start * 10)))
        elif self._res_before:
            self.res.setCurrentIndex(max(self.res.findText(self._res_before), 0))
        self._update_clip_song()
        self._schedule_preview()

    def _update_clip_song(self, *_):
        song = self.paths["audio"] or self.paths["lrc"]
        out = self.out.text().strip()
        self.clipp.set_song(song, os.path.dirname(out) if out else (os.path.dirname(song) if song else
                                                                   self.dirs.get("out", "")))

    def _card_logo(self) -> str | None:
        lp = self.viz.logo_path
        if lp and os.path.isfile(lp) and not self.viz.is_on():   # visualizer on: it already draws the logo
            return lp
        return None

    def _open_trim(self):
        if not self.exe:
            return self._error(FFMPEG_MSG)
        from .trim_ui import TrimDialog
        dlg = TrimDialog(self, self.exe, self._chosen_encoder, self.dirs.get("out", ""))
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        self._trim_dlg = dlg

    # ---------- scrubber ----------
    def _scrub_max(self) -> float:
        return self.audio_dur or (self.lrc_end + 5 if self.lrc_end else 180.0)

    def _update_scrub_range(self):
        self.slider.blockSignals(True)
        self.slider.setRange(0, max(int(self._scrub_max() * 10), 10))
        self.slider.blockSignals(False)
        self.rangebar.set_maximum(self._scrub_max())
        self.clipp.set_duration(self.audio_dur)
        self.rangebar.set_range(self.clipp.start, self.clipp.end)
        self._on_scrub(self.slider.value(), refresh=False)

    def _on_scrub(self, v, refresh=True):
        self.tlabel.setText(f"{fmt_time(v / 10)} / {fmt_time(self._scrub_max())}")
        if refresh:
            self._schedule_preview()

    # ---------- presets ----------
    def _reload_presets(self, select: str | None = None):
        self.preset.blockSignals(True)
        self.preset.clear()
        groups: dict[str, list[Preset]] = {g: [] for g in GROUPS}
        for p in BUILTIN + load_user_presets():
            groups[p.group if p.group in groups else "Custom"].append(p)
        bold = QFont()
        bold.setBold(True)
        for g in GROUPS:
            if not groups[g]:
                continue
            self.preset.addItem(g.upper())  # non-selectable group header
            head = self.preset.model().item(self.preset.count() - 1)
            head.setEnabled(False)
            head.setFont(bold)
            for p in groups[g]:
                self.preset.addItem(p.name, p)
        self.preset.blockSignals(False)
        i = self.preset.findText(select) if select else -1
        self.preset.setCurrentIndex(i if i > 0 else 1)
        self._on_preset()

    def _on_preset(self, *_):
        p: Preset | None = self.preset.currentData()
        if p:
            self._apply_preset(p)
            self._schedule_preview()

    def _apply_preset(self, p: Preset):
        self._set_font(p.font)
        for field, w in self.ctl.items():
            self._put(w, getattr(p, field))

    def _current_preset(self) -> Preset:
        d = {field: self._get(w) for field, w in self.ctl.items()}
        return Preset(name=self.preset.currentText(), font=self.font.currentData() or "Arial", group="Custom",
                      **d)

    def _save_preset(self):
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:", text=self.preset.currentText())
        name = name.strip()
        if not ok or not name:
            return
        if name in {b.name for b in BUILTIN}:
            name += " (custom)"
        try:
            save_preset(replace(self._current_preset(), name=name, group="Custom"))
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
            self._refresh_clip_lines()
            self._update_clip_song()
            self.slider.setValue(int((lines[0].start + 1.5) * 10))
        elif kind == "audio":
            self.paths[kind] = path
            self.audio_dur = None
            zone.set_info(name, "Reading…", tooltip=path)
            if not self.out.text():
                self.out.setText(os.path.splitext(path)[0] + ".mp4")
            self._update_clip_song()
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
        self._refresh_clip_lines()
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
        self._refresh_clip_lines()
        self._update_clip_song()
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

    def _build_ass(self, tmp: str, dur: float | None, clip: tuple | None = None) -> str | None:
        """clip = (start, length, ClipFx): lyrics stop at the clip end when an end card follows it."""
        card = bool(clip) and clip[2].card > 0
        if not self.paths["lrc"] and not card:
            return None   # visualizer-only: no lyrics
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        p = self._current_preset()
        ass = None
        if self.paths["lrc"]:
            try:
                lines = parse_lrc(read_lrc_file(self.paths["lrc"]))
                if dur:
                    check_fits_audio(lines, dur)
            except LrcError as e:
                raise UserError(str(e))
            events = resolve(lines, dur)
            if card:
                events = clips.trim_events(events, clip[0] + clip[1])
            ass = generate_ass(events, p, w, h)
        if card:
            ass = clips.add_end_card(ass, p, w, h, clip[0] + clip[1], clip[2])
        path = os.path.join(tmp, "lyrics.ass")
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write(ass)
        return path

    def _viz_req(self, ass, w, h, **kw) -> vizrender.VizRequest:
        audio = self.paths["audio"] if self.paths["audio"] and os.path.isfile(self.paths["audio"]) else None
        bg = self.paths["bg"] if self.paths["bg"] and os.path.isfile(self.paths["bg"]) else None
        return vizrender.VizRequest(self.exe, self.viz.settings(), w, h, audio=audio, bg=bg, bg_duration=self.bg_dur,
                                    ass=ass, fontsdir=self._fontsdir(), audio_dur=self.audio_dur, **kw)

    def _preview(self):
        if self.preview_job:
            self.pending = True
            return
        if self.render_job:
            return
        if not self.exe:
            return self.preview.show_message(FFMPEG_MSG)
        viz = self.viz.is_on()
        if not self.paths["lrc"] and not viz:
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
        if viz:
            req, png, t = self._viz_req(ass, w, h), self.png, self.slider.value() / 10
            self.preview_job = FuncJob(lambda c, p: vizrender.render_still(req, t, png, c))
            self.preview_job.finished_ok.connect(self._preview_done)
            self.preview_job.start()
            return
        cmd = ff.build_preview_cmd(self.exe, self.paths["bg"] or None, ass, self.png, w, h,
                                   self.slider.value() / 10, self.bg_dur, self._fontsdir())
        self.preview_job = Job(cmd)
        self.preview_job.finished_ok.connect(self._preview_done)
        self.preview_job.start()

    def _fontsdir(self) -> str | None:
        try:
            return fonts.filter_fonts_dir()
        except OSError:
            return None

    # ---------- 5 s animated clip ----------
    def _clip(self):
        if self.clip_job or self.render_job:
            return
        try:
            if not self.exe:
                raise UserError(FFMPEG_MSG)
            if not self.paths["lrc"] and not self.viz.is_on():
                raise UserError("Choose a lyrics (.lrc) file first.")
            tmp = tempfile.mkdtemp(prefix="lvm_clip_")
            self.clip_dirs.append(tmp)
            ass = self._build_ass(tmp, self.audio_dur)
        except UserError as e:
            return self._error(str(e))
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        audio = self.paths["audio"] if self.paths["audio"] and os.path.isfile(self.paths["audio"]) else None
        self.clip_out = os.path.join(tmp, "clip.mp4")
        if self.viz.is_on():
            req = self._viz_req(ass, w, h, out=self.clip_out, start=self._preview_start(), length=5.0, fast=True)
            self.clip_btn.setEnabled(False)
            self.statusBar().showMessage("Rendering 5 s preview clip…")
            self.clip_job = FuncJob(lambda c, p: vizrender.render_video(req, p, c))
            self.clip_job.finished_ok.connect(self._clip_done)
            self.clip_job.start()
            return
        cmd = ff.build_clip_cmd(self.exe, audio, self.paths["bg"] or None, ass, self.clip_out, w, h,
                                self._preview_start(), 5.0, self.bg_dur, self._fontsdir())
        self.clip_btn.setEnabled(False)
        self.statusBar().showMessage("Rendering 5 s preview clip…")
        self.clip_job = Job(cmd, 5.0)
        self.clip_job.finished_ok.connect(self._clip_done)
        self.clip_job.start()

    def _card_preview(self):
        """Render just the end card (after one frame of the clip end) and play it."""
        if self.clip_job or self.render_job:
            return
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        lead = 1 / ff.FPS
        try:
            if not self.exe:
                raise UserError(FFMPEG_MSG)
            fx = self.clipp.fx(self._card_logo(), self.cardp.style(), force_card=True)
            if not (fx.card_text.strip() or fx.card_handle.strip() or fx.card_note.strip()):
                raise UserError("Type the end card text in Clips & Shorts first.")
            fx = replace(fx, fade_in=0.0)
            s = self.clipp.end if self.clipp.is_on() else self.slider.value() / 10
            if self.audio_dur:
                s = min(s, max(self.audio_dur - lead, 0.0))
            tmp = tempfile.mkdtemp(prefix="lvm_card_")
            self.clip_dirs.append(tmp)
            ass = self._build_ass(tmp, self.audio_dur, (s, lead, fx))
            fx = clips.prepare_fx(fx, w, h, s, lead, tmp)
        except UserError as e:
            return self._error(str(e))
        audio = self.paths["audio"] if self.paths["audio"] and os.path.isfile(self.paths["audio"]) else None
        self.clip_out = os.path.join(tmp, "card.mp4")
        if self.viz.is_on():
            req = self._viz_req(ass, w, h, out=self.clip_out, start=s, length=lead, clip=fx, fast=True)
            self.clip_job = FuncJob(lambda c, p: vizrender.render_video(req, p, c))
        else:
            self.clip_job = Job(clips.build_clip_render_cmd(self.exe, audio, self.paths["bg"] or None, ass,
                                                            self.clip_out, w, h, s, lead, fx, self.bg_dur, "libx264",
                                                            self._fontsdir()), lead + fx.card)
        self.clip_btn.setEnabled(False)
        self.cardp.preview_btn.setEnabled(False)
        self.statusBar().showMessage("Rendering end card preview…")
        self.clip_job.finished_ok.connect(self._clip_done)
        self.clip_job.start()

    def _preview_start(self) -> float:
        """'Preview 5s clip' starts at the clip start when Clip is on, else at the scrubber."""
        return self.clipp.start if self.clipp.is_on() else self.slider.value() / 10

    def _clip_done(self, ok: bool, msg: str):
        job, self.clip_job = self.clip_job, None
        if job:
            self._release(job)
        self.clip_btn.setEnabled(True)
        self.cardp.preview_btn.setEnabled(True)
        self.statusBar().clearMessage()
        if not ok:
            if msg != "Cancelled":
                self._error("Preview clip failed:\n\n" + msg[-500:])
            return
        self._play_clip(self.clip_out)

    def _play_clip(self, path: str):
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
        except ImportError:
            return os.startfile(path)  # no Qt multimedia: use the default player
        dlg = QDialog(self)
        dlg.setWindowTitle("5 s preview")
        dlg.resize(960, 540)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(0, 0, 0, 0)
        vw = QVideoWidget()
        lay.addWidget(vw)
        player = QMediaPlayer(dlg)
        player.setAudioOutput(QAudioOutput(dlg))
        player.setVideoOutput(vw)
        player.setLoops(QMediaPlayer.Loops.Infinite)
        fallback = []

        def failed(*_):
            if not fallback:
                fallback.append(1)
                dlg.close()
                os.startfile(path)

        def closed(*_):
            player.stop()
            player.setSource(QUrl())
            if not fallback:
                self._rm(os.path.dirname(path))

        player.errorOccurred.connect(failed)
        dlg.finished.connect(closed)
        player.setSource(QUrl.fromLocalFile(path))
        dlg.show()
        player.play()
        self._clip_dlg = dlg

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
        if self.render_job:
            return
        try:
            clip = (self.clipp.start, self.clipp.end, self.clipp.out_path()) if self.clipp.is_on() else None
            self.render_args = self._prepare_render(clip)
        except UserError as e:
            return self._error(str(e))
        self._start_render(self._chosen_encoder())

    def _clip_out(self, out: str) -> str:
        out = out.strip()
        if out and not os.path.isabs(out):
            base = self.out.text().strip()
            out = os.path.join(os.path.dirname(base) if base else self.dirs.get("out", ""), out)
        return os.path.normpath(out) if out else ""

    def _prepare_render(self, clip: tuple | None = None) -> dict:
        """Validate inputs and write the ASS. clip = (start, end, out) or None for the full song. Raises UserError."""
        if not self.exe:
            raise UserError(FFMPEG_MSG)
        viz = self.viz.is_on()
        if not self.paths["lrc"] and not viz:
            raise UserError("Choose a lyrics (.lrc) file.")
        if not self.paths["audio"]:
            raise UserError("Choose an audio file.")
        if not self.paths["bg"] and not viz:
            raise UserError("Choose a background (GIF, MP4, PNG or JPG).")
        out = self._clip_out(clip[2]) if clip else self.out.text().strip()
        if not out:
            raise UserError("Choose an output path.")
        for label, k in (("Lyrics", "lrc"), ("Audio", "audio"), ("Background", "bg")):
            if self.paths[k] and not os.path.isfile(self.paths[k]):
                raise UserError(f"{label} file not found:\n{self.paths[k]}")
        dur = self.audio_dur or ff.probe_duration(self.exe, self.paths["audio"])
        if not dur:
            raise UserError(f"FFmpeg could not read the audio file:\n{self.paths['audio']}")
        cl = None
        if clip:
            s, e = clips.clamp_range(clip[0], clip[1], dur)
            if e - s < clips.MIN_CLIP:
                raise UserError(f"The clip must be at least {clips.MIN_CLIP} s long and inside the song.")
            cl = (s, e - s, self.clipp.fx(self._card_logo(), self.cardp.style()))
        self._rm(self.rtmp)
        self.rtmp = tempfile.mkdtemp(prefix="lvm_")
        ass = self._build_ass(self.rtmp, dur, cl)
        w, h = ff.RESOLUTIONS[self.res.currentText()]
        if cl:   # custom end card style: own ASS + background layer
            cl = (cl[0], cl[1], clips.prepare_fx(cl[2], w, h, cl[0], cl[1], self.rtmp))
        vreq = None
        if viz:
            vreq = (self._viz_req(ass, w, h, out=out, start=cl[0], length=cl[1], clip=cl[2]) if cl
                    else self._viz_req(ass, w, h, out=out))
        return dict(audio=self.paths["audio"], bg=self.paths["bg"], ass=ass, out=out, w=w, h=h, dur=dur,
                    fonts=self._fontsdir(), viz=vreq, clip=cl)

    def _start_render(self, encoder: str):
        a = self.render_args
        self.render_enc = encoder
        self.bar.setValue(0)
        self.render_btn.setEnabled(False)
        self.clip_btn.setEnabled(False)
        self.clipp.set_busy(True)
        self.cancel_btn.setEnabled(True)
        self.t0, self.last_p = time.monotonic(), 0.0
        self.tick.start()
        self._tick()
        self.statusBar().showMessage(f"Rendering with {ff.ENCODERS[encoder]}…")
        cl = a.get("clip")
        if a["viz"]:
            req = (replace(a["viz"], encoder=encoder, audio_dur=a["dur"]) if cl
                   else replace(a["viz"], encoder=encoder, length=None, audio_dur=a["dur"]))
            self.render_job = FuncJob(lambda c, p: vizrender.render_video(req, p, c))
        elif cl:
            self.render_job = Job(clips.build_clip_render_cmd(
                self.exe, a["audio"], a["bg"] or None, a["ass"], a["out"], a["w"], a["h"], cl[0], cl[1], cl[2],
                self.bg_dur, encoder, a["fonts"]), cl[1] + cl[2].card)
        else:
            self.render_job = Job(ff.build_render_cmd(self.exe, a["audio"], a["bg"], a["ass"], a["out"], a["w"],
                                                      a["h"], a["dur"], encoder, a["fonts"]), a["dur"])
        self.render_job.progress.connect(self._on_progress)
        self.render_job.finished_ok.connect(self._render_done)
        self.render_job.start()

    def _on_progress(self, v: float):
        if self.queue and int(v * 100) != int(self.last_p * 100):
            self.clipp.set_status(self.queue["i"], f"{int(v * 100)}%")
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
        if self.queue:
            return self._queue_step_done(ok, msg)
        self.render_btn.setEnabled(True)
        self.clip_btn.setEnabled(True)
        self.clipp.set_busy(False)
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

    # ---------- render queue ----------
    def _cancel_render(self):
        if self.queue:
            self.queue["cancelled"] = True
        if self.render_job:
            self.render_job.cancel()

    def _render_queue(self):
        if self.render_job:
            return
        items = self.clipp.queued()
        if not items:
            return self._error('The queue is empty: set a clip range and press "Add to queue".')
        self.queue = {"items": items, "i": -1, "done": 0, "failed": 0, "cancelled": False, "t0": time.monotonic()}
        for r in range(len(items)):
            self.clipp.set_status(r, "Queued")
        self._queue_next()

    def _queue_next(self):
        q = self.queue
        while True:
            if q["cancelled"]:
                return self._queue_finished()
            q["i"] += 1
            if q["i"] >= len(q["items"]):
                return self._queue_finished()
            it = q["items"][q["i"]]
            try:
                self.render_args = self._prepare_render((it["start"], it["end"], it["out"]))
            except UserError as e:
                q["failed"] += 1
                self.clipp.set_status(q["i"], "Failed: " + str(e).splitlines()[0])
                continue
            self.clipp.set_status(q["i"], "0%")
            self.last_p = 0.0
            self._start_render(self._chosen_encoder())
            self.statusBar().showMessage(f"Rendering clip {q['i'] + 1} of {len(q['items'])}…")
            return

    def _queue_step_done(self, ok: bool, msg: str):
        q = self.queue
        out = self.render_args.get("out", "")
        if ok:
            q["done"] += 1
            self.clipp.set_status(q["i"], "Done")
        else:
            if os.path.exists(out):
                try:
                    os.remove(out)
                except OSError:
                    pass
            if msg != "Cancelled" and self.render_enc == "h264_nvenc":
                self.clipp.set_status(q["i"], "NVENC failed, retrying on CPU…")
                return self._start_render("libx264")
            if msg == "Cancelled":
                self.clipp.set_status(q["i"], "Cancelled")
            else:
                q["failed"] += 1
                self.clipp.set_status(q["i"], "Failed: " + (msg.strip().splitlines() or ["FFmpeg error"])[-1][:80])
        self._rm(self.rtmp)
        self.rtmp = None
        self._queue_next()

    def _queue_finished(self):
        q, self.queue = self.queue, None
        for k in range(q["i"] + 1, len(q["items"])):
            self.clipp.set_status(k, "Skipped")
        self.render_btn.setEnabled(True)
        self.clip_btn.setEnabled(True)
        self.clipp.set_busy(False)
        self.cancel_btn.setEnabled(False)
        self.bar.setValue(0 if q["cancelled"] else 1000)
        self.timing.setText(f"Queue: {fmt_time(time.monotonic() - q['t0'])}")
        summary = f"{q['done']} of {len(q['items'])} clips rendered" + (f", {q['failed']} failed" if q["failed"] else "")
        self.statusBar().showMessage(("Queue cancelled: " if q["cancelled"] else "Queue finished: ") + summary)
        if not q["cancelled"]:
            QMessageBox.information(self, "Lyric Video Maker", summary + ".")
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
            pr = preset_from_dict(json.loads(self._saved_style))
            if pr.name == self.preset.currentText():
                self._apply_preset(pr)
        except (ValueError, TypeError):
            pass

    def _apply_saved_viz(self):
        raw = self.settings.value("viz", None)
        if not raw:
            return
        try:
            pr = viz_from_dict(json.loads(raw))
        except (ValueError, TypeError):
            return
        v = self.viz
        v.preset.blockSignals(True)
        v.preset.setCurrentIndex(max(v.preset.findText(self.settings.value("viz_preset", "")), 1))
        v.preset.blockSignals(False)
        v.apply(pr)
        v.enable.blockSignals(True)
        v.enable.setChecked(pr.enabled)
        v.enable.blockSignals(False)

    def _apply_saved_clip(self):
        raw = self.settings.value("clip", None)
        if raw:
            try:
                self.clipp.restore(json.loads(raw))
            except (ValueError, TypeError, AttributeError):
                pass
        self.rangebar_row.setVisible(self.clipp.is_on())
        self.cardp.section.setVisible(self.clipp.is_on())
        raw = self.settings.value("card_style", None)
        if raw:
            try:
                self.cardp.restore(endcard.card_from_dict(json.loads(raw)), self.settings.value("card_preset", ""))
            except (ValueError, TypeError, AttributeError):
                pass

    def _save_settings(self):
        s = self.settings
        s.setValue("clip", json.dumps(self.clipp.state()))
        s.setValue("card_style", json.dumps(endcard.card_to_dict(self.cardp.style())))
        s.setValue("card_preset", self.cardp.preset.currentText())
        s.setValue("geometry", self.saveGeometry())
        s.setValue("splitter", self.split.saveState())
        for k, v in self.dirs.items():
            s.setValue(f"dir/{k}", v)
        s.setValue("resolution", self.res.currentText())
        s.setValue("encoder", self.enc.currentData())
        s.setValue("preset", self.preset.currentText())
        s.setValue("style", json.dumps(asdict(self._current_preset())))
        s.setValue("viz", json.dumps(asdict(self.viz.settings())))
        s.setValue("viz_preset", self.viz.preset.currentText())

    def closeEvent(self, e):
        self._save_settings()
        self.ptimer.stop()
        if self.queue:
            self.queue["cancelled"] = True
        for j in (self.render_job, self.preview_job, self.clip_job):
            if j:
                j.cancel()
                j.wait(3000)
        for t in list(self._threads):
            t.wait(3000)
        self._rm(self.rtmp)
        self._rm(self.ptmp)
        for d in self.clip_dirs:
            self._rm(d)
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
    from .wheelguard import install_wheel_guard
    install_wheel_guard(app)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
