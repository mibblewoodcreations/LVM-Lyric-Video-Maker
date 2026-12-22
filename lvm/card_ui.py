"""'End card style' panel: card text styling independent of the lyric style, layout, animation, background,
music under the card, presets and the end card preview button."""
from __future__ import annotations

import os
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QInputDialog, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTabWidget,
                               QVBoxLayout, QWidget)

from . import endcard as ec
from . import theme
from .clip_ui import SecondsSlider
from .theme import icon
from .widgets import Collapsible, ColorButton, Section, SliderRow

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg)"


def _combo(mapping: dict) -> QComboBox:
    c = QComboBox()
    for k, v in mapping.items():
        c.addItem(v, k)
    return c


def _get(w):
    if isinstance(w, QCheckBox):
        return w.isChecked()
    if isinstance(w, QComboBox):
        return w.currentData()
    if isinstance(w, ColorButton):
        return w.color()
    if isinstance(w, QLineEdit):
        return w.text()
    return w.value()


def _put(w, v):
    w.blockSignals(True)
    try:
        if isinstance(w, QCheckBox):
            w.setChecked(bool(v))
        elif isinstance(w, QComboBox):
            i = w.findData(v)
            if i < 0 and isinstance(v, str) and v:      # e.g. a font that isn't in the list
                w.addItem(v, v)
                i = w.count() - 1
            w.setCurrentIndex(max(i, 0))
        elif isinstance(w, ColorButton):
            w.set_color(v)
        elif isinstance(w, QLineEdit):
            w.setText(str(v))
        else:
            w.setValue(v)
    finally:
        w.blockSignals(False)
    if isinstance(w, (SliderRow, SecondsSlider)):         # refresh the value label
        w.slider.valueChanged.emit(w.slider.value())


class CardPanel:
    def __init__(self, parent: QWidget, on_preview, on_change=lambda: None):
        self.parent = parent
        self.on_change = on_change
        self.ctl: dict = {}
        self.line_ctl: dict[str, dict] = {k: {} for k in ec.LINES}
        self.fonts: list[str] = ["Arial"]
        self.section = Section("End card style", "id-card")
        b = self.section.body
        self.match = QCheckBox("Match lyrics style")
        self.match.setChecked(True)
        self.match.setToolTip("On: the card uses the lyric font and colours. Off: style the card on its own below.")
        self.match.toggled.connect(self._match_toggled)
        b.addWidget(self.match)
        self.box = QWidget()
        v = QVBoxLayout(self.box)
        v.setContentsMargins(0, 0, 0, 0)
        b.addWidget(self.box)
        self._build(v)
        self.preview_btn = QPushButton(" Preview end card")
        self.preview_btn.setIcon(icon("film", theme.TEXT))
        self.preview_btn.setToolTip("Render just the end card as a short clip and play it")
        self.preview_btn.clicked.connect(on_preview)
        b.addWidget(self.preview_btn)
        self.reload_presets()
        self.apply(ec.CardStyle())
        self._match_toggled(True)

    # ---------- build ----------
    def _reg(self, field: str, w):
        self.ctl[field] = w
        self._hook(w)
        return w

    def _hook(self, w):
        for sig in ("toggled", "currentIndexChanged", "changed", "valueChanged", "textChanged"):
            if hasattr(w, sig) and not (sig == "toggled" and not isinstance(w, QCheckBox)):
                getattr(w, sig).connect(self._changed)
                break

    def _changed(self, *_):
        self._sync_enabled()
        self.on_change()

    def _build(self, v):
        ph = QHBoxLayout()
        self.preset = QComboBox()
        self.preset.currentIndexChanged.connect(self._on_preset)
        save, dele = QPushButton(), QPushButton()
        for bt, ic, tip in ((save, "save", "Save end card preset"), (dele, "trash-alt", "Delete end card preset")):
            bt.setIcon(icon(ic, theme.TEXT))
            bt.setToolTip(tip)
            bt.setFixedWidth(36)
        save.clicked.connect(self._save_preset)
        dele.clicked.connect(self._delete_preset)
        ph.addWidget(self.preset, 1)
        ph.addWidget(save)
        ph.addWidget(dele)
        v.addLayout(ph)

        txt = Collapsible("Text", True)
        tabs = QTabWidget()
        for key, title in (("main", "Main"), ("handle", "Handle"), ("note", "Note")):
            tabs.addTab(self._line_tab(key), title)
        txt.body.addRow(tabs)
        v.addWidget(txt)

        lay = Collapsible("Position & layout")
        f = lay.body
        f.addRow("Position", self._reg("position", _combo(ec.POSITIONS)))
        f.addRow("X offset", self._reg("off_x", SliderRow(-50, 50, 0, "%")))
        f.addRow("Y offset", self._reg("off_y", SliderRow(-50, 50, 0, "%")))
        f.addRow("Line spacing", self._reg("line_spacing", SliderRow(50, 250, 100, "%")))
        f.addRow("Alignment", self._reg("align", _combo(ec.ALIGNS)))
        f.addRow(self._reg("logo_on", QCheckBox("Show logo (from the visualizer, if loaded)")))
        f.addRow("Logo size", self._reg("logo_size", SliderRow(5, 80, 30, "%")))
        f.addRow("Logo", self._reg("logo_pos", _combo(ec.LOGO_POS)))
        v.addWidget(lay)

        an = Collapsible("Animation")
        f = an.body
        f.addRow("Entrance length", self._reg("enter_ms", SliderRow(0, 1500, 450, " ms")))
        f.addRow(self._reg("stagger", QCheckBox("Stagger: lines enter one after another")))
        f.addRow("Stagger delay", self._reg("stagger_s", SecondsSlider(0, 1.5, 0.3)))
        f.addRow("Fade out", self._reg("exit_fade", SecondsSlider(0, 2, 0.6)))
        f.addRow("Idle motion", self._reg("idle", _combo(ec.IDLE)))
        v.addWidget(an)

        bg = Collapsible("Background")
        f = bg.body
        f.addRow("Background", self._reg("bg", _combo(ec.BACKGROUNDS)))
        f.addRow("Dim", self._reg("dim", SliderRow(0, 100, 45, "%")))
        f.addRow("Blur", self._reg("blur", SliderRow(0, 100, 40, "%")))
        ch = QHBoxLayout()
        ch.addWidget(self._reg("bg_color", ColorButton("#101018")))
        ch.addWidget(self._reg("bg_color2", ColorButton("#3A1C71")))
        ch.addWidget(self._reg("bg_dir", _combo(ec.GRAD_DIRS)), 1)
        self._color_row = QWidget()
        self._color_row.setLayout(ch)
        ch.setContentsMargins(0, 0, 0, 0)
        f.addRow("Colours", self._color_row)
        ih = QHBoxLayout()
        ih.setContentsMargins(0, 0, 0, 0)
        img = self._reg("bg_image", QLineEdit())
        img.setPlaceholderText("PNG or JPG")
        ib = QPushButton()
        ib.setIcon(icon("folder-open", theme.TEXT))
        ib.clicked.connect(self._pick_image)
        ih.addWidget(img, 1)
        ih.addWidget(ib)
        self._img_row = QWidget()
        self._img_row.setLayout(ih)
        f.addRow("Image", self._img_row)
        v.addWidget(bg)

        au = Collapsible("Audio & timing")
        f = au.body
        f.addRow(self._reg("music_under", QCheckBox("Keep music playing under the card")))
        f.addRow("Music volume", self._reg("music_vol", SliderRow(0, 100, 40, "%")))
        f.addRow("Crossfade into card", self._reg("crossfade", SecondsSlider(0, 1.5, 0.0)))
        v.addWidget(au)

    def _line_tab(self, key: str) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.setLabelAlignment(Qt.AlignLeft)
        c = self.line_ctl[key]

        def reg(field, wid):
            c[field] = wid
            self._hook(wid)
            return wid
        font = reg("font", QComboBox())
        f.addRow("Font", font)
        size = reg("size", QSpinBox())
        size.setRange(12, 300)
        f.addRow("Size", size)
        ch = QHBoxLayout()
        ch.addWidget(reg("color", ColorButton()))
        ch.addWidget(reg("outline_color", ColorButton("#000000")))
        ch.addStretch()
        f.addRow("Colour / outline", ch)
        ol, sh, sp = QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox()
        for wid, hi in ((ol, 20), (sh, 20), (sp, 40)):
            wid.setRange(0 if wid is not sp else -10, hi)
            wid.setSingleStep(0.5)
            wid.setDecimals(1)
        f.addRow("Outline", reg("outline", ol))
        f.addRow("Shadow", reg("shadow", sh))
        f.addRow("Letter spacing", reg("spacing", sp))
        bh = QHBoxLayout()
        for field, label in (("bold", "Bold"), ("italic", "Italic"), ("uppercase", "UPPERCASE")):
            bh.addWidget(reg(field, QCheckBox(label)))
        bh.addStretch()
        f.addRow(bh)
        f.addRow("Entrance", reg("enter", _combo(ec.ENTER)))
        return w

    # ---------- fonts ----------
    def set_fonts(self, fams: list[str]):
        self.fonts = list(fams) or ["Arial"]
        for c in self.line_ctl.values():
            cb = c["font"]
            keep = cb.currentData()
            cb.blockSignals(True)
            cb.clear()
            for fam in self.fonts:
                cb.addItem(fam, fam)
                cb.setItemData(cb.count() - 1, QFont(fam, 13), Qt.FontRole)
            cb.blockSignals(False)
            if keep:
                _put(cb, keep)

    # ---------- state ----------
    def _match_toggled(self, on: bool):
        self.box.setEnabled(not on)
        self._sync_enabled()
        self.on_change()

    def _sync_enabled(self):
        if "crossfade" not in self.ctl:    # still building
            return
        g = lambda k: _get(self.ctl[k])   # noqa: E731
        kind = g("bg")
        self.ctl["dim"].setEnabled(kind in ("dim", "blur"))
        self.ctl["blur"].setEnabled(kind == "blur")
        self._color_row.setEnabled(kind in ("solid", "gradient"))
        self.ctl["bg_color2"].setEnabled(kind == "gradient")
        self.ctl["bg_dir"].setEnabled(kind == "gradient")
        self._img_row.setEnabled(kind == "image")
        self.ctl["stagger_s"].setEnabled(g("stagger"))
        self.ctl["music_vol"].setEnabled(g("music_under"))
        for k in ("logo_size", "logo_pos"):
            self.ctl[k].setEnabled(g("logo_on"))

    def style(self) -> ec.CardStyle:
        d = {k: _get(w) for k, w in self.ctl.items()}
        for key, c in self.line_ctl.items():
            d[key] = ec.line_from_dict({k: _get(w) for k, w in c.items()})
        return ec.CardStyle(name=self.preset.currentText(), group="Custom", match_lyrics=self.match.isChecked(), **d)

    def apply(self, s: ec.CardStyle, keep_image: bool = False):
        for k, w in self.ctl.items():
            if keep_image and k == "bg_image":
                continue
            _put(w, getattr(s, k))
        for key, c in self.line_ctl.items():
            ln = getattr(s, key)
            for k, w in c.items():
                _put(w, getattr(ln, k))
        self._sync_enabled()

    def restore(self, s: ec.CardStyle, preset: str = ""):
        self.preset.blockSignals(True)
        i = self.preset.findText(preset) if preset else -1
        self.preset.setCurrentIndex(max(i, 0))
        self.preset.blockSignals(False)
        self.apply(s)
        self.match.setChecked(s.match_lyrics)
        self._match_toggled(s.match_lyrics)

    # ---------- presets ----------
    def reload_presets(self, select: str | None = None):
        self.preset.blockSignals(True)
        self.preset.clear()
        self.preset.addItem("Custom", None)
        self._presets = {}
        for p in ec.BUILTIN + ec.load_user_presets():
            self._presets[p.name] = p
            self.preset.addItem(p.name, p.group)
        self.preset.setCurrentIndex(max(self.preset.findText(select), 0) if select else 0)
        self.preset.blockSignals(False)

    def _on_preset(self, *_):
        p = self._presets.get(self.preset.currentText())
        if p:
            self.apply(ec.apply_preset(self.style(), p), keep_image=True)
            self.on_change()

    def _save_preset(self):
        name, ok = QInputDialog.getText(self.parent, "Save end card preset", "Preset name:")
        name = name.strip()
        if not ok or not name:
            return
        if any(p.name == name for p in ec.BUILTIN):
            return QMessageBox.warning(self.parent, "End card", "That name is used by a built-in preset.")
        ec.save_preset(replace(self.style(), name=name, group="Custom", match_lyrics=False, bg_image=""))
        self.reload_presets(name)

    def _delete_preset(self):
        name = self.preset.currentText()
        if self.preset.currentData() != "Custom":
            return QMessageBox.information(self.parent, "End card", "Only your own presets can be deleted.")
        ec.delete_preset(name)
        self.reload_presets()

    def _pick_image(self):
        cur = self.ctl["bg_image"].text()
        p, _ = QFileDialog.getOpenFileName(self.parent, "Card background image", os.path.dirname(cur), IMAGE_FILTER)
        if p:
            self.ctl["bg_image"].setText(os.path.normpath(p))
