"""Visualizer controls panel (PySide6). Builds the left-panel section and converts it to / from VizSettings."""
from __future__ import annotations

import os
from dataclasses import replace

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox,
                               QPushButton, QSpinBox, QWidget)

from . import theme
from . import vizsettings as vs
from .theme import icon
from .widgets import Collapsible, ColorButton, Section, SliderRow

LOGO_FILTER = "Logo (*.png *.jpg *.jpeg)"


def _combo(mapping: dict) -> QComboBox:
    c = QComboBox()
    for k, v in mapping.items():
        c.addItem(v, k)
    return c


class VizPanel:
    def __init__(self, parent: QWidget, on_change):
        self.parent, self.on_change = parent, on_change
        self.ctl: dict[str, QWidget] = {}
        self.logo_path = ""
        self._block = False
        self.section = Section("Visualizer", "music")
        self._build()

    # ----- widget factories -----
    def _reg(self, field: str, w: QWidget) -> QWidget:
        self.ctl[field] = w
        sig = (w.currentIndexChanged if isinstance(w, QComboBox) else w.toggled if isinstance(w, QCheckBox)
               else w.changed if isinstance(w, ColorButton) else w.valueChanged)
        sig.connect(self._changed)
        return w

    def _changed(self, *_):
        if not self._block:
            self.on_change()

    def _fx(self, form, on, text, amt=None, band=None, extra=(), lo=0, hi=100):
        """Row: [x] Effect name | strength slider, then optional 'Driven by' band and extra colour pickers."""
        form.addRow(self._reg(on, QCheckBox(text)), self._reg(amt, SliderRow(lo, hi, 50, "%")) if amt else QLabel(""))
        if band:
            form.addRow("   Driven by", self._reg(band, _combo(vs.BANDS)))
        for field, label in extra:
            form.addRow("   " + label, self._reg(field, ColorButton()))

    def _shape(self, form, p, text, size_label, size_rng, pos=None, count=None, count_rng=(8, 128), extra=()):
        form.addRow(self._reg(p, QCheckBox(text)), QLabel(""))
        if pos:
            form.addRow("   Position", self._reg(f"{p}_pos", _combo(pos)))
        if size_label:
            form.addRow("   " + size_label, self._reg(f"{p}_size", SliderRow(*size_rng, 20, "%")))
        for field, label, rng, suf in extra:
            form.addRow("   " + label, self._reg(field, SliderRow(*rng, rng[0], suf)))
        if count:
            sp = QSpinBox()
            sp.setRange(*count_rng)
            form.addRow("   " + count[1], self._reg(count[0], sp))
        form.addRow("   Colour", self._reg(f"{p}_color", ColorButton()))
        form.addRow("   ", self._reg(f"{p}_grad", QCheckBox("Gradient to colour 2")))
        form.addRow("   Colour 2", self._reg(f"{p}_color2", ColorButton()))
        form.addRow("   Opacity", self._reg(f"{p}_opacity", SliderRow(0, 100, 90, "%")))

    # ----- layout -----
    def _build(self):
        body = self.section.body
        self.enable = QCheckBox("Enable music visualizer  (lyrics optional)")
        self.enable.toggled.connect(self._changed)
        body.addWidget(self.enable)

        self.preset = QComboBox()
        self.preset.currentIndexChanged.connect(self._on_preset)
        save, dele = QPushButton(), QPushButton()
        for b, ic, tip in ((save, "save", "Save as custom visualizer preset"),
                           (dele, "trash-alt", "Delete custom visualizer preset")):
            b.setIcon(icon(ic, theme.TEXT))
            b.setToolTip(tip)
            b.setFixedWidth(36)
        save.clicked.connect(self._save_preset)
        dele.clicked.connect(self._delete_preset)
        row = QHBoxLayout()
        row.addWidget(self.preset, 1)
        row.addWidget(save)
        row.addWidget(dele)
        body.addLayout(row)

        names = ("Controls", "Background", "Logo", "Logo effects", "Frame effects", "Spectrum bars", "Spectrum ring",
                 "Waveform", "Particles")
        sec = {n: Collapsible(n, n == "Controls") for n in names}
        for c in sec.values():
            body.addWidget(c)

        f = sec["Controls"].body
        f.addRow("Sensitivity", self._reg("sensitivity", SliderRow(10, 300, 100, "%")))
        f.addRow("Smoothing", self._reg("smoothing", SliderRow(0, 100, 50, "")))
        hint = QLabel("Sensitivity scales every effect. Smoothing: low = twitchy, high = floaty.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        f.addRow(hint)

        f = sec["Background"].body
        f.addRow("Type", self._reg("bg_type", _combo(vs.BG_TYPES)))
        f.addRow("Colour", self._reg("bg_color", ColorButton()))
        f.addRow("Colour 2", self._reg("bg_color2", ColorButton()))
        f.addRow("Gradient", self._reg("bg_dir", _combo(vs.GRAD_DIRS)))
        n = QLabel("“Image / GIF / video” uses the Background file above (black if none).")
        n.setObjectName("muted")
        n.setWordWrap(True)
        f.addRow(n)

        f = sec["Logo"].body
        lb = QPushButton(" Load logo…")
        lb.setIcon(icon("image", theme.TEXT))
        lb.clicked.connect(self._pick_logo)
        cb = QPushButton()
        cb.setIcon(icon("times", theme.TEXT))
        cb.setToolTip("Remove logo")
        cb.setFixedWidth(32)
        cb.clicked.connect(lambda: self.set_logo(""))
        self.logo_lbl = QLabel("No logo")
        self.logo_lbl.setObjectName("muted")
        r = QHBoxLayout()
        r.addWidget(lb)
        r.addWidget(cb)
        r.addWidget(self.logo_lbl, 1)
        f.addRow(r)
        f.addRow("Position", self._reg("logo_pos", _combo(vs.LOGO_POS)))
        f.addRow("Size", self._reg("logo_size", SliderRow(5, 80, 30, "%")))

        f = sec["Logo effects"].body
        self._fx(f, "logo_pulse", "Pulse (scale)", "logo_pulse_amt", "logo_pulse_band")
        self._fx(f, "logo_glow", "Glow on beats", "logo_glow_amt", None, [("logo_glow_color", "Glow colour")])
        self._fx(f, "logo_rot", "Slow rotation", "logo_rot_amt")
        self._fx(f, "logo_shake", "Shake on beats", "logo_shake_amt")

        f = sec["Frame effects"].body
        self._fx(f, "zoom", "Zoom pulse", "zoom_amt", "zoom_band")
        self._fx(f, "flash", "Flash on beats", "flash_amt", None, [("flash_color", "Flash colour")])
        self._fx(f, "vignette", "Breathing vignette", "vignette_amt", "vignette_band")
        self._fx(f, "shake", "Screen shake", "shake_amt", "shake_band")
        self._fx(f, "rgb", "RGB split on beats", "rgb_amt")
        self._fx(f, "tint", "Colour tint shift", "tint_amt", "tint_band")
        self._fx(f, "border", "Border glow", "border_amt", "border_band", [("border_color", "Glow colour")])

        self._shape(sec["Spectrum bars"].body, "bars", "Show bars", "Max height", (5, 80),
                    {"bottom": "Bottom", "top": "Top"}, ("bars_count", "Bar count"))
        sec["Spectrum bars"].body.addRow("   ", self._reg("bars_mirror", QCheckBox("Mirrored (bass in the middle)")))
        self._shape(sec["Spectrum ring"].body, "ring", "Show ring", "Radius", (5, 60),
                    {"logo": "Around logo", "center": "Screen centre"}, ("ring_count", "Bar count"),
                    (16, 180), [("ring_height", "Bar length", (2, 40), "%")])
        self._shape(sec["Waveform"].body, "wave", "Show waveform", "Height", (2, 60),
                    {"bottom": "Bottom", "middle": "Middle", "top": "Top"},
                    extra=[("wave_thick", "Line width", (1, 20), " px")])
        f = sec["Particles"].body
        self._shape(f, "parts", "Particle bursts on beats", None, None,
                    {"center": "Screen centre", "logo": "Logo", "bottom": "Bottom edge"},
                    ("parts_count", "Per beat"), (5, 200))
        sp = QSpinBox()
        sp.setRange(1, 40)
        sp.setSuffix(" px")
        f.addRow("   Size", self._reg("parts_size", sp))
        self.reload_presets()

    # ----- logo -----
    def _pick_logo(self):
        p, _ = QFileDialog.getOpenFileName(self.parent, "Choose logo", os.path.dirname(self.logo_path), LOGO_FILTER)
        if p:
            self.set_logo(os.path.normpath(p))

    def set_logo(self, path: str):
        self.logo_path = path
        self.logo_lbl.setText(os.path.basename(path) if path else "No logo")
        self.logo_lbl.setToolTip(path)
        self._changed()

    # ----- settings <-> widgets -----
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
            w.setValue(int(v))

    def settings(self) -> vs.VizSettings:
        d = {k: self._get(w) for k, w in self.ctl.items()}
        return vs.VizSettings(name=self.preset.currentText(), group="Custom", enabled=self.enable.isChecked(),
                              logo_path=self.logo_path, **d)

    def apply(self, s: vs.VizSettings, keep_logo=False):
        self._block = True
        try:
            for k, w in self.ctl.items():
                self._put(w, getattr(s, k))
            if not keep_logo:
                self.set_logo(s.logo_path)
        finally:
            self._block = False

    def is_on(self) -> bool:
        return self.enable.isChecked()

    # ----- presets -----
    def reload_presets(self, select: str | None = None):
        self.preset.blockSignals(True)
        self.preset.clear()
        bold = QFont()
        bold.setBold(True)
        groups = {"Built-in": list(vs.BUILTIN), "Custom": vs.load_user_presets()}
        for g, items in groups.items():
            if not items:
                continue
            self.preset.addItem(g.upper())
            head = self.preset.model().item(self.preset.count() - 1)
            head.setEnabled(False)
            head.setFont(bold)
            for p in items:
                self.preset.addItem(p.name, p)
        self.preset.blockSignals(False)
        i = self.preset.findText(select) if select else -1
        self.preset.setCurrentIndex(i if i > 0 else 1)
        if not select or i > 0:
            self._on_preset(initial=select is None)

    def _on_preset(self, *_, initial=False):
        p = self.preset.currentData()
        if p:
            self.apply(vs.apply_preset(self.settings(), p), keep_logo=True)
            if not initial:
                self.on_change()

    def _save_preset(self):
        name, ok = QInputDialog.getText(self.parent, "Save visualizer preset", "Preset name:",
                                        text=self.preset.currentText())
        name = name.strip()
        if not ok or not name:
            return
        if name in {b.name for b in vs.BUILTIN}:
            name += " (custom)"
        try:
            vs.save_preset(replace(self.settings(), name=name, group="Custom", enabled=False, logo_path=""))
        except OSError as e:
            return QMessageBox.critical(self.parent, "Lyric Video Maker", f"Could not save preset:\n{e}")
        self.reload_presets(name)

    def _delete_preset(self):
        name = self.preset.currentText()
        if name in {b.name for b in vs.BUILTIN}:
            return QMessageBox.critical(self.parent, "Lyric Video Maker", "Built-in presets can't be deleted.")
        vs.delete_preset(name)
        self.reload_presets()
