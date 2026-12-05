"""Style presets: built-ins plus user JSON presets in %APPDATA%\\LyricVideoMaker\\presets."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path


GROUPS = ("Classic", "Flashy", "Custom")
LAYOUTS = {"karaoke": "Classic Karaoke (2 lines)", "single": "Single Line", "stacked": "Stacked (next dimmed)",
           "wordpop": "Word Pop"}
ENTER_FX = {"none": "None", "fade": "Fade", "slide_up": "Slide Up", "slide_side": "Slide from Side",
            "zoom": "Zoom In", "drop": "Drop / Bounce", "typewriter": "Typewriter"}
EXIT_FX = {k: v for k, v in ENTER_FX.items() if k != "typewriter"}
HIGHLIGHTS = {"smooth": "Smooth Fill", "instant": "Instant Colour", "pop": "Pop / Scale", "bounce": "Bounce",
              "glow": "Glow", "shake": "Shake"}


@dataclass
class Preset:
    name: str = "Custom"
    font: str = "Arial"
    size: int = 64
    bold: bool = True
    unsung: str = "#FFFFFF"        # colour before the fill passes
    sung: str = "#FFD400"          # colour after the fill passes
    outline_color: str = "#000000"
    outline_width: float = 3.0
    shadow: float = 1.0            # shadow distance
    position: str = "bottom"       # bottom | middle | top
    blur: float = 0.0              # soft edge
    show_next: bool = False        # legacy: old files with True load as layout "stacked"
    # --- visual effects system ---
    group: str = "Custom"          # Classic | Flashy | Custom
    layout: str = "single"         # karaoke | single | stacked | wordpop
    italic: bool = False
    uppercase: bool = False
    letter_spacing: float = 0.0
    line_spacing: int = 100        # percent of the default gap between two lines
    shadow_color: str = "#000000"
    shadow_opacity: int = 61       # percent
    enter: str = "fade"
    exit: str = "fade"
    anim_ms: int = 120             # entrance / exit duration
    highlight: str = "smooth"      # smooth | instant | pop | bounce | glow | shake
    intensity: int = 50            # 0-100, strength of pop / bounce / glow / shake
    gradient: bool = False         # sung colour fades to sung2 across the line
    sung2: str = "#FF3B6B"
    box: bool = False
    box_color: str = "#000000"
    box_opacity: int = 55          # percent
    box_padding: int = 18          # px


_FIELDS = {f.name for f in fields(Preset)}


def preset_from_dict(d: dict, group: str | None = None) -> Preset:
    """Tolerant loader: ignores unknown keys, fills new settings with defaults, migrates show_next."""
    d = {k: v for k, v in d.items() if k in _FIELDS}
    if "layout" not in d and d.get("show_next"):
        d["layout"] = "stacked"
    if group:
        d["group"] = group
    return Preset(**d)


def _P(name, group, font, size, unsung, sung, **kw):
    return Preset(name=name, group=group, font=font, size=size, unsung=unsung, sung=sung, **kw)


BUILTIN = [
    Preset("Classic Karaoke", "Arial", 64, True, "#FFFFFF", "#FFD400", "#000000", 3, 1, "bottom", group="Classic"),
    Preset("Neon Glow", "Segoe UI", 72, True, "#8E7DFF", "#00FFEA", "#FF00E5", 2, 0, "middle", blur=3,
           group="Flashy"),
    Preset("Minimal White", "Segoe UI", 56, False, "#B8B8B8", "#FFFFFF", "#000000", 1, 0, "bottom",
           group="Classic"),
    Preset("Bold Pop", "Impact", 90, False, "#FFFFFF", "#FF3B6B", "#000000", 5, 4, "middle", group="Flashy"),
    Preset("Retro", "Courier New", 60, True, "#F4E3B1", "#FF8A00", "#3B1F0A", 3, 3, "bottom", group="Classic"),
    # ---- Classic: karaoke-bar, two fixed lines, smooth fill ----
    _P("Karaoke Bar", "Classic", "Bebas Neue", 84, "#FFFFFF", "#FFD400", bold=False, layout="karaoke",
       outline_width=2, shadow=1, box=True, box_opacity=50, letter_spacing=2, anim_ms=200),
    _P("Clean Duo", "Classic", "Righteous", 62, "#E8EEF7", "#00C2FF", bold=False, layout="karaoke",
       outline_color="#0B1A2B", outline_width=3, shadow=2, enter="slide_up", exit="fade", anim_ms=260),
    _P("Rounded Pastel", "Classic", "Lilita One", 70, "#FFFFFF", "#7CF5C8", bold=False, layout="karaoke",
       outline_color="#1E3A5F", outline_width=4, shadow=2, enter="slide_side", exit="slide_side", anim_ms=280),
    _P("Lobster Gold", "Classic", "Lobster", 74, "#F5E6C8", "#FFB400", bold=False, layout="karaoke",
       outline_color="#2A1600", outline_width=3, shadow=3, enter="zoom", exit="fade", anim_ms=240),
    _P("Sunset Gradient", "Classic", "Pacifico", 60, "#FFFFFF", "#FF5E9C", bold=False, layout="stacked",
       outline_color="#2B0B33", outline_width=3, shadow=2, gradient=True, sung2="#FFC857", anim_ms=220),
    # ---- Flashy: TikTok style, word pop, bold, glow ----
    _P("TikTok Pop", "Flashy", "Anton", 120, "#FFFFFF", "#FFE600", bold=False, layout="wordpop",
       position="middle", uppercase=True, outline_width=6, shadow=4, highlight="pop", intensity=70,
       enter="none", exit="zoom", anim_ms=160),
    _P("Bounce House", "Flashy", "Bangers", 110, "#FFFFFF", "#FF3B6B", bold=False, layout="wordpop",
       position="middle", uppercase=True, outline_width=6, shadow=5, highlight="bounce", intensity=75,
       enter="none", exit="drop", anim_ms=220, letter_spacing=2),
    _P("Glow Rush", "Flashy", "Bebas Neue", 130, "#FFFFFF", "#00F0FF", bold=False, layout="wordpop",
       position="middle", uppercase=True, outline_color="#003B66", outline_width=3, shadow=0,
       highlight="glow", intensity=80, enter="none", exit="fade", anim_ms=140),
    _P("Brush Shake", "Flashy", "Knewave", 96, "#FFFFFF", "#FF9F1C", bold=False, layout="single",
       position="middle", uppercase=True, outline_width=5, shadow=4, highlight="shake", intensity=60,
       enter="drop", exit="slide_up", anim_ms=260),
    _P("Arcade", "Flashy", "Press Start 2P", 44, "#FF4FD8", "#39FF14", bold=False, layout="single",
       outline_color="#12002B", outline_width=3, shadow=3, highlight="instant", box=True, box_color="#12002B",
       box_opacity=70, enter="typewriter", exit="fade", anim_ms=500, letter_spacing=1),
]


def presets_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "LyricVideoMaker" / "presets"


def _file_for(name: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|]', "_", name).strip() or "preset"
    return presets_dir() / f"{safe}.json"


def save_preset(p: Preset) -> Path:
    path = _file_for(p.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(p), indent=2), encoding="utf-8")
    return path


def delete_preset(name: str) -> None:
    _file_for(name).unlink(missing_ok=True)


def load_user_presets() -> list[Preset]:
    out = []
    d = presets_dir()
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        try:
            out.append(preset_from_dict(json.loads(f.read_text(encoding="utf-8")), "Custom"))
        except (OSError, ValueError, TypeError):
            continue  # skip unreadable / malformed preset files
    return out
