"""Bundled (OFL) + user fonts. Qt-free so it can be unit-tested; FFmpeg gets a fontsdir, never system fonts."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

# (family name as used in the ASS Fontname field, path relative to the fonts folder)
BUNDLED = [
    ("Anton", "anton/Anton-Regular.ttf"),
    ("Bangers", "bangers/Bangers-Regular.ttf"),
    ("Bebas Neue", "bebasneue/BebasNeue-Regular.ttf"),
    ("Lilita One", "lilitaone/LilitaOne-Regular.ttf"),
    ("Knewave", "knewave/Knewave-Regular.ttf"),
    ("Lobster", "lobster/Lobster-Regular.ttf"),
    ("Monoton", "monoton/Monoton-Regular.ttf"),
    ("Pacifico", "pacifico/Pacifico-Regular.ttf"),
    ("Press Start 2P", "pressstart2p/PressStart2P-Regular.ttf"),
    ("Righteous", "righteous/Righteous-Regular.ttf"),
]
FONT_EXT = {".ttf", ".otf"}


def bundled_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent.parent
    return Path(base) / "fonts"


def user_fonts_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "LyricVideoMaker" / "fonts"


def font_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in FONT_EXT)


def install_custom_font(src: str) -> Path:
    """Copy a .ttf/.otf into the user fonts folder (overwriting a same-named file)."""
    p = Path(src)
    if p.suffix.lower() not in FONT_EXT:
        raise ValueError("Choose a .ttf or .otf font file.")
    dest = user_fonts_dir()
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / p.name
    if p.resolve() != out.resolve():
        shutil.copy2(p, out)
    return out


def filter_fonts_dir() -> str:
    """The single, flat directory handed to the ass filter's fontsdir option.

    FFmpeg's fontsdir is not recursive (sub-folders only produce warnings), so the bundled
    per-font folders plus any custom fonts are mirrored into a fontcache folder next to the user fonts folder.
    """
    user = user_fonts_dir()
    cache = user.parent / "fontcache"
    cache.mkdir(parents=True, exist_ok=True)
    want = {}
    for f in font_files(bundled_dir()) + font_files(user):
        want[f.name] = f  # custom fonts are listed last, so they win a name clash
    for old in cache.iterdir():
        if old.is_file() and old.name not in want:
            old.unlink(missing_ok=True)
    for name, f in want.items():
        dst = cache / name
        if not dst.exists() or dst.stat().st_size != f.stat().st_size or dst.stat().st_mtime < f.stat().st_mtime:
            shutil.copy2(f, dst)
    return str(cache)
