"""Style presets: built-ins plus user JSON presets in %APPDATA%\\LyricVideoMaker\\presets."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path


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
    shadow: float = 1.0
    position: str = "bottom"       # bottom | middle | top
    blur: float = 0.0              # soft edge / glow
    show_next: bool = False


BUILTIN = [
    Preset("Classic Karaoke", "Arial", 64, True, "#FFFFFF", "#FFD400", "#000000", 3, 1, "bottom"),
    Preset("Neon Glow", "Segoe UI", 72, True, "#8E7DFF", "#00FFEA", "#FF00E5", 2, 0, "middle", blur=3),
    Preset("Minimal White", "Segoe UI", 56, False, "#B8B8B8", "#FFFFFF", "#000000", 1, 0, "bottom"),
    Preset("Bold Pop", "Impact", 90, False, "#FFFFFF", "#FF3B6B", "#000000", 5, 4, "middle"),
    Preset("Retro", "Courier New", 60, True, "#F4E3B1", "#FF8A00", "#3B1F0A", 3, 3, "bottom"),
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
    known = {f.name for f in fields(Preset)}
    for f in sorted(d.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            out.append(Preset(**{k: v for k, v in data.items() if k in known}))
        except (OSError, ValueError, TypeError):
            continue  # skip unreadable / malformed preset files
    return out
