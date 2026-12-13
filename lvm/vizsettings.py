"""Visualizer settings + presets (Qt-free). Custom presets: JSON in %APPDATA%\\LyricVideoMaker\\vizpresets."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

BANDS = {"bass": "Bass", "mids": "Mids", "highs": "Highs", "overall": "Overall"}
BG_TYPES = {"file": "Image / GIF / video", "solid": "Solid colour", "gradient": "Two-colour gradient"}
GRAD_DIRS = {"vertical": "Top → bottom", "horizontal": "Left → right", "diagonal": "Diagonal"}
LOGO_POS = {"center": "Centre", "top_left": "Top left", "top_right": "Top right",
            "bottom_left": "Bottom left", "bottom_right": "Bottom right"}
GROUPS = ("Built-in", "Custom")


@dataclass
class VizSettings:
    name: str = "Custom"
    group: str = "Custom"
    enabled: bool = False
    sensitivity: int = 100          # percent
    smoothing: int = 50             # 0 = twitchy, 100 = very smooth
    # background
    bg_type: str = "file"
    bg_color: str = "#101018"
    bg_color2: str = "#3A1C71"
    bg_dir: str = "vertical"
    # logo
    logo_path: str = ""
    logo_pos: str = "center"
    logo_size: int = 30             # percent of the short screen side (long logo side)
    logo_pulse: bool = False
    logo_pulse_amt: int = 50
    logo_pulse_band: str = "bass"
    logo_glow: bool = False
    logo_glow_amt: int = 60
    logo_glow_color: str = "#FFFFFF"
    logo_rot: bool = False
    logo_rot_amt: int = 30          # 100 = 30 deg/s
    logo_shake: bool = False
    logo_shake_amt: int = 40
    # frame effects
    zoom: bool = False
    zoom_amt: int = 40
    zoom_band: str = "bass"
    flash: bool = False
    flash_amt: int = 35
    flash_color: str = "#FFFFFF"
    vignette: bool = False
    vignette_amt: int = 50
    vignette_band: str = "overall"
    shake: bool = False
    shake_amt: int = 35
    shake_band: str = "bass"
    rgb: bool = False
    rgb_amt: int = 35
    tint: bool = False
    tint_amt: int = 40
    tint_band: str = "mids"
    border: bool = False
    border_amt: int = 50
    border_color: str = "#00E5FF"
    border_band: str = "overall"
    # shapes
    bars: bool = False
    bars_pos: str = "bottom"        # bottom | top
    bars_mirror: bool = False
    bars_count: int = 48
    bars_size: int = 30             # max height, % of screen height
    bars_color: str = "#00E5FF"
    bars_color2: str = "#FF3BD4"
    bars_grad: bool = True
    bars_opacity: int = 90
    ring: bool = False
    ring_pos: str = "logo"          # logo | center
    ring_count: int = 64
    ring_size: int = 25             # radius, % of short side
    ring_height: int = 10           # bar length, % of short side
    ring_color: str = "#FF3BD4"
    ring_color2: str = "#00E5FF"
    ring_grad: bool = True
    ring_opacity: int = 90
    wave: bool = False
    wave_pos: str = "bottom"        # bottom | middle | top
    wave_size: int = 14             # amplitude, % of screen height
    wave_thick: int = 4
    wave_color: str = "#FFFFFF"
    wave_color2: str = "#00E5FF"
    wave_grad: bool = False
    wave_opacity: int = 90
    parts: bool = False
    parts_pos: str = "center"       # center | logo | bottom
    parts_count: int = 50           # per beat
    parts_size: int = 6             # px at 1080p
    parts_color: str = "#FFD400"
    parts_color2: str = "#FF3B6B"
    parts_grad: bool = True
    parts_opacity: int = 90


_FIELDS = {f.name for f in fields(VizSettings)}
NOT_IN_PRESET = {"name", "group", "enabled", "logo_path"}   # a preset never swaps your logo or the on/off switch


def viz_from_dict(d: dict, group: str | None = None) -> VizSettings:
    d = {k: v for k, v in d.items() if k in _FIELDS}
    if group:
        d["group"] = group
    try:
        return VizSettings(**d)
    except TypeError:
        return VizSettings()


def apply_preset(cur: VizSettings, p: VizSettings) -> VizSettings:
    """Preset values over the current settings, keeping enabled / logo path."""
    keep = {k: getattr(cur, k) for k in NOT_IN_PRESET}
    keep["name"], keep["group"] = p.name, p.group
    return replace(p, **keep)


def _V(name, **kw):
    return VizSettings(name=name, group="Built-in", **kw)


BUILTIN = [
    _V("Club Pulse", bg_type="gradient", bg_color="#12002B", bg_color2="#3A0CA3", bars=True, bars_mirror=True,
       bars_count=64, bars_size=35, zoom=True, zoom_amt=45, flash=True, flash_amt=30, rgb=True, rgb_amt=30,
       vignette=True, logo_pulse=True, sensitivity=110, smoothing=35),
    _V("Chill Glow", bg_type="gradient", bg_color="#06142B", bg_color2="#0B6E7F", logo_glow=True, logo_glow_amt=75,
       logo_glow_color="#7DF9FF", logo_pulse=True, logo_pulse_amt=25, border=True, border_amt=45, wave=True,
       wave_pos="middle", wave_size=10, wave_grad=True, sensitivity=85, smoothing=85),
    _V("Neon Ring", bg_type="solid", bg_color="#0A0014", ring=True, ring_count=72, logo_pulse=True, logo_glow=True,
       logo_glow_color="#FF3BD4", tint=True, tint_amt=35, rgb=True, rgb_amt=20, smoothing=45),
    _V("Retro Bars", bg_type="gradient", bg_color="#FF8A00", bg_color2="#5A189A", bg_dir="vertical", bars=True,
       bars_count=24, bars_size=40, bars_color="#FFE600", bars_color2="#FF3B6B", vignette=True, vignette_amt=60,
       shake=True, shake_amt=12, smoothing=30),
    _V("Minimal Logo", bg_type="solid", bg_color="#111114", logo_pulse=True, logo_pulse_amt=30, logo_glow=True,
       logo_glow_amt=30, smoothing=70, sensitivity=90),
    _V("Bass Shake", bg_type="solid", bg_color="#140000", shake=True, shake_amt=65, zoom=True, zoom_amt=60,
       flash=True, flash_amt=40, flash_color="#FF2A2A", rgb=True, rgb_amt=55, bars=True, bars_color="#FF2A2A",
       bars_color2="#FFB400", logo_shake=True, logo_shake_amt=60, logo_pulse=True, sensitivity=120, smoothing=20),
    _V("Dreamy", bg_type="gradient", bg_color="#FF9ACF", bg_color2="#5B7CFA", bg_dir="diagonal", logo_glow=True,
       logo_rot=True, logo_rot_amt=20, parts=True, parts_count=30, parts_size=5, tint=True, tint_amt=45,
       vignette=True, vignette_amt=30, sensitivity=90, smoothing=90),
    _V("Particle Burst", bg_type="solid", bg_color="#05060F", parts=True, parts_count=90, parts_size=7,
       logo_pulse=True, logo_pulse_amt=45, flash=True, flash_amt=18, ring=True, ring_count=48, ring_height=6,
       smoothing=40),
]


def presets_dir() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home())) / "LyricVideoMaker" / "vizpresets"


def _file_for(name: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|]', "_", name).strip() or "preset"
    return presets_dir() / f"{safe}.json"


def save_preset(p: VizSettings) -> Path:
    path = _file_for(p.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(p), indent=2), encoding="utf-8")
    return path


def delete_preset(name: str) -> None:
    _file_for(name).unlink(missing_ok=True)


def load_user_presets() -> list[VizSettings]:
    d, out = presets_dir(), []
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        try:
            out.append(viz_from_dict(json.loads(f.read_text(encoding="utf-8")), "Custom"))
        except (OSError, ValueError, TypeError):
            continue
    return out
