"""End card style (independent of the lyric style): model, presets, layout and ASS generation (no Qt).

Sizes are given for a 1080 px short side and scaled to the output resolution, so a style looks the same at
1080x1920, 1920x1080 or 1080x1080. Times in the generated ASS are absolute song times (like the lyrics).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from .ass import _esc, ass_color, ass_time

POSITIONS = {"center": "Centre", "upper": "Upper third", "lower": "Lower third", "top": "Top", "bottom": "Bottom"}
POS_Y = {"center": 0.5, "upper": 1 / 3, "lower": 2 / 3, "top": 0.14, "bottom": 0.86}
ALIGNS = {"left": "Left", "center": "Centre", "right": "Right"}
ENTER = {"none": "None", "fade": "Fade", "pop": "Pop", "slide_up": "Slide up", "slide_side": "Slide from side",
         "zoom": "Zoom", "typewriter": "Typewriter"}
IDLE = {"none": "None", "pulse": "Slow pulse", "float": "Float"}
BACKGROUNDS = {"dim": "Dimmed video", "blur": "Blurred video", "solid": "Solid colour", "gradient": "Gradient",
               "image": "Image"}
GRAD_DIRS = {"vertical": "Vertical", "horizontal": "Horizontal", "diagonal": "Diagonal"}
LOGO_POS = {"above": "Above text", "below": "Below text"}
LINES = ("main", "handle", "note")
FLOAT_PERIOD = 1.2       # s, one up or down move
PULSE_PERIOD = 0.8       # s, one grow or shrink


@dataclass
class CardLine:
    font: str = "Arial"
    size: int = 96                 # px at a 1080 px short side
    color: str = "#FFFFFF"
    outline_color: str = "#000000"
    outline: float = 3.0
    shadow: float = 2.0
    bold: bool = True
    italic: bool = False
    uppercase: bool = False
    spacing: float = 0.0           # letter spacing
    enter: str = "fade"


@dataclass
class CardStyle:
    name: str = "Custom"
    group: str = "Custom"
    match_lyrics: bool = True      # on: the card uses the lyric style (the original behaviour)
    main: CardLine = field(default_factory=lambda: CardLine())
    handle: CardLine = field(default_factory=lambda: CardLine(size=58, bold=False, color="#FFD400"))
    note: CardLine = field(default_factory=lambda: CardLine(size=42, bold=False, color="#CFCFCF", outline=2.0))
    position: str = "center"
    off_x: int = 0                 # percent of the width
    off_y: int = 0                 # percent of the height
    line_spacing: int = 100        # percent
    align: str = "center"
    logo_on: bool = True
    logo_size: int = 30            # percent of the short side
    logo_pos: str = "above"
    enter_ms: int = 450
    stagger: bool = True
    stagger_s: float = 0.3
    exit_fade: float = 0.6         # s, all lines fade out at the very end
    idle: str = "none"
    bg: str = "dim"
    dim: int = 45                  # percent black over the video (dim and blur)
    blur: int = 40                 # percent
    bg_color: str = "#101018"
    bg_color2: str = "#3A1C71"
    bg_dir: str = "vertical"
    bg_image: str = ""
    music_under: bool = False      # keep the music under the card instead of fading it out at the clip end
    music_vol: int = 40            # percent
    crossfade: float = 0.0         # s, clip -> card background


_FIELDS = {f.name for f in fields(CardStyle)}
_LINE_FIELDS = {f.name for f in fields(CardLine)}
NOT_IN_PRESET = {"name", "group", "match_lyrics", "bg_image"}   # a preset never swaps your image or the toggle


def line_from_dict(d) -> CardLine:
    if isinstance(d, CardLine):
        return d
    try:
        return CardLine(**{k: v for k, v in (d or {}).items() if k in _LINE_FIELDS})
    except TypeError:
        return CardLine()


def card_from_dict(d: dict, group: str | None = None) -> CardStyle:
    d = {k: v for k, v in (d or {}).items() if k in _FIELDS}
    for k in LINES:
        if k in d:
            d[k] = line_from_dict(d[k])
    if group:
        d["group"] = group
    try:
        return CardStyle(**d)
    except TypeError:
        return CardStyle()


def card_to_dict(s: CardStyle) -> dict:
    return asdict(s)


def apply_preset(cur: CardStyle, p: CardStyle) -> CardStyle:
    keep = {k: getattr(cur, k) for k in NOT_IN_PRESET}
    keep["name"], keep["group"] = p.name, p.group
    return replace(p, **keep)


def _C(name, **kw):
    return CardStyle(name=name, group="Built-in", match_lyrics=False, **kw)


BUILTIN = [
    _C("Clean", main=CardLine("Arial", 88, "#FFFFFF", "#000000", 0, 3, True, enter="fade"),
       handle=CardLine("Arial", 54, "#DDDDDD", "#000000", 0, 2, False, enter="fade"),
       note=CardLine("Arial", 40, "#AAAAAA", "#000000", 0, 2, False, enter="fade"),
       bg="blur", blur=45, dim=35, stagger=True, stagger_s=0.25),
    _C("Bold Pop", main=CardLine("Bangers", 130, "#FFD400", "#000000", 6, 4, False, uppercase=True, spacing=2,
                                 enter="pop"),
       handle=CardLine("Bangers", 72, "#FFFFFF", "#000000", 4, 3, False, enter="pop"),
       note=CardLine("Bangers", 48, "#FF3B6B", "#000000", 3, 2, False, enter="pop"),
       bg="gradient", bg_color="#FF3B6B", bg_color2="#5A189A", bg_dir="diagonal", idle="pulse", crossfade=0.4),
    _C("Neon", main=CardLine("Monoton", 96, "#FF3BD4", "#2A0033", 2, 0, False, enter="zoom"),
       handle=CardLine("Righteous", 60, "#7DF9FF", "#002A33", 2, 0, False, enter="slide_up"),
       note=CardLine("Righteous", 42, "#FFFFFF", "#000000", 1, 0, False, enter="fade"),
       bg="solid", bg_color="#07000F", idle="float", crossfade=0.5),
    _C("Minimal", main=CardLine("Bebas Neue", 84, "#FFFFFF", "#000000", 0, 0, False, spacing=6, enter="typewriter"),
       handle=CardLine("Bebas Neue", 50, "#BBBBBB", "#000000", 0, 0, False, spacing=4, enter="fade"),
       note=CardLine("Bebas Neue", 38, "#888888", "#000000", 0, 0, False, spacing=3, enter="fade"),
       bg="dim", dim=70, align="left", position="lower", logo_size=18, logo_pos="above", stagger_s=0.4),
]


# ---------- user presets ----------
def presets_dir() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home())) / "LyricVideoMaker" / "cardpresets"


def _file_for(name: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|]', "_", name).strip() or "preset"
    return presets_dir() / f"{safe}.json"


def save_preset(p: CardStyle) -> Path:
    path = _file_for(p.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(card_to_dict(p), indent=2), encoding="utf-8")
    return path


def delete_preset(name: str) -> None:
    _file_for(name).unlink(missing_ok=True)


def load_user_presets() -> list[CardStyle]:
    d, out = presets_dir(), []
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        try:
            out.append(card_from_dict(json.loads(f.read_text(encoding="utf-8")), "Custom"))
        except (OSError, ValueError, TypeError):
            continue
    return out


# ---------- layout ----------
def _scale(w: int, h: int) -> float:
    return min(w, h) / 1080


def visible_lines(s: CardStyle, texts) -> list[tuple[str, CardLine, str]]:
    """(key, line style, text) for each non-empty text in order main, handle, note."""
    out = []
    for k, t in zip(LINES, texts):
        t = (t or "").strip()
        if t:
            ln = getattr(s, k)
            out.append((k, ln, t.upper() if ln.uppercase else t))
    return out


def layout(s: CardStyle, texts, w: int, h: int, logo: bool = False) -> dict:
    """Positions: {'lines': [(key, x, y, an, size_px)], 'logo': (x, y, width, box) | None, 'block': (top, height)}.
    y is the centre of each line; the logo is drawn width px wide, centred vertically in a box px tall slot."""
    k = _scale(w, h)
    vis = visible_lines(s, texts)
    sizes = [max(round(ln.size * k), 8) for _, ln, _ in vis]
    lh = [sz * 1.25 * s.line_spacing / 100 for sz in sizes]
    lw = max(round(min(w, h) * s.logo_size / 100) // 2 * 2, 2) if logo else 0
    gap = round(28 * k) if logo and vis else 0
    total = sum(lh) + lw + gap
    margin_y, margin_x = h * 0.04, w * 0.08
    cy = h * POS_Y.get(s.position, 0.5) + h * s.off_y / 100
    top = min(max(cy - total / 2, margin_y), max(h - margin_y - total, margin_y))
    ax = {"left": margin_x, "right": w - margin_x}.get(s.align, w / 2) + w * s.off_x / 100
    an = {"left": 4, "right": 6}.get(s.align, 5)
    y = top
    logo_box = None
    if logo and s.logo_pos != "below":
        logo_box = (y, lw)
        y += lw + gap
    lines = []
    for (key, _, _), sz, hh in zip(vis, sizes, lh):
        lines.append((key, round(ax), round(y + hh / 2), an, sz))
        y += hh
    if logo and s.logo_pos == "below":
        y += gap
        logo_box = (y, lw)
    lg = None
    if logo_box:
        lx = {"left": ax, "right": ax - lw}.get(s.align, ax - lw / 2)
        lg = (round(lx), round(logo_box[0]), lw, lw)
    return {"lines": lines, "logo": lg, "block": (top, total)}


def entrance_times(s: CardStyle, n: int, t0: float, dur: float) -> list[tuple[float, float]]:
    """(start, entrance length) per visible line; with stagger each line starts stagger_s after the previous."""
    out = []
    for j in range(n):
        st = min(t0 + (j * max(s.stagger_s, 0) if s.stagger else 0.0), t0 + dur - 0.1)
        a = min(max(s.enter_ms, 0) / 1000, max(t0 + dur - st - 0.1, 0))
        out.append((st, a))
    return out


# ---------- ASS ----------
def _style_line(name: str, ln: CardLine, size: int, k: float) -> str:
    c = ass_color(ln.color)
    back = ass_color("#000000", 0x70)
    return (f"Style: {name},{ln.font},{size},{c},{c},{ass_color(ln.outline_color)},{back},{-1 if ln.bold else 0},"
            f"{-1 if ln.italic else 0},0,0,100,100,{ln.spacing:g},0,1,{ln.outline * k:g},{ln.shadow * k:g},5,0,0,0,1")


def _ms(x: float) -> int:
    return max(round(x * 1000), 0)


def _entrance(kind: str, x: int, y: int, a: float, w: int, h: int, align: str) -> str:
    A = _ms(a)
    if kind == "fade":
        return f"\\pos({x},{y})\\fad({A},0)"
    if kind == "pop":
        m = round(A * 0.65)
        return f"\\pos({x},{y})\\fscx0\\fscy0\\t(0,{m},\\fscx115\\fscy115)\\t({m},{A},\\fscx100\\fscy100)"
    if kind == "slide_up":
        return f"\\move({x},{y + round(h * 0.06)},{x},{y},0,{A})\\fad({round(A * 0.6)},0)"
    if kind == "slide_side":
        dx = round(w * 0.25) * (1 if align == "right" else -1)
        return f"\\move({x + dx},{y},{x},{y},0,{A})\\fad({round(A * 0.6)},0)"
    if kind == "zoom":
        return f"\\pos({x},{y})\\fscx170\\fscy170\\alpha&HFF&\\t(0,{A},\\fscx100\\fscy100\\alpha&H00&)"
    return f"\\pos({x},{y})"


def _hold(idle: str, x: int, y: int, t0: float, t1: float, h: int) -> list[tuple[float, float, str]]:
    """Segments after the entrance: (start, end, position/motion tags)."""
    if t1 <= t0:
        return []
    if idle == "pulse":
        n = int((t1 - t0) / PULSE_PERIOD)
        tags = "".join(f"\\t({_ms(i * PULSE_PERIOD)},{_ms((i + 1) * PULSE_PERIOD)},"
                       f"\\fscx{104 if i % 2 == 0 else 100}\\fscy{104 if i % 2 == 0 else 100})" for i in range(n))
        return [(t0, t1, f"\\pos({x},{y}){tags}")]
    if idle == "float":
        amp = max(round(h * 0.008), 2)
        cuts = [t0]
        while cuts[-1] + FLOAT_PERIOD < t1 - FLOAT_PERIOD / 2:
            cuts.append(cuts[-1] + FLOAT_PERIOD)
        cuts.append(t1)
        segs = []
        for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
            y0, y1 = (y, y - amp) if i % 2 == 0 else (y - amp, y)
            segs.append((a, b, f"\\move({x},{y0},{x},{y1},0,{_ms(b - a)})"))
        return segs
    return [(t0, t1, f"\\pos({x},{y})")]


def card_events(s: CardStyle, texts, w: int, h: int, t0: float, dur: float, logo: bool = False) -> list[str]:
    lay = layout(s, texts, w, h, logo)
    vis = visible_lines(s, texts)
    t_end = t0 + dur
    ex = _ms(min(max(s.exit_fade, 0), dur / 2))
    out = []
    times = entrance_times(s, len(vis), t0, dur)
    for (key, ln, text), (_, x, y, an, _sz), (st, a) in zip(vis, lay["lines"], times):
        body = _esc(text)
        name = f"Card_{key}"
        kind = ln.enter if a > 0 else "none"
        segs: list[tuple[float, float, str]] = []
        if kind == "typewriter":
            n = max(len(body), 1)
            for i in range(1, n + 1):
                c0, c1 = st + a * (i - 1) / n, st + a * i / n
                segs.append((c0, c1, f"\\pos({x},{y})", body[:i] + ("{\\alpha&HFF&}" + body[i:] if body[i:] else "")))
        elif kind != "none":
            segs.append((st, st + a, _entrance(kind, x, y, a, w, h, s.align), body))
        hold_from = st + a if kind != "none" else st
        segs += [(p, q, tags, body) for p, q, tags in _hold(s.idle, x, y, hold_from, t_end, h)]
        for i, (p, q, tags, txt) in enumerate(segs):
            fad = f"\\fad(0,{ex})" if i == len(segs) - 1 and ex else ""
            out.append(f"Dialogue: 3,{ass_time(p)},{ass_time(q)},{name},,0,0,0,,{{\\an{an}{tags}{fad}}}{txt}")
    return out


def card_ass(s: CardStyle, texts, w: int, h: int, t0: float, dur: float, logo: bool = False) -> str:
    """Complete ASS file holding only the end card (rendered on top of the card background)."""
    from .clips import blank_ass
    k = _scale(w, h)
    styles = [_style_line(f"Card_{key}", ln, sz, k)
              for (key, ln, _), (_, _, _, _, sz) in zip(visible_lines(s, texts), layout(s, texts, w, h, logo)["lines"])]
    head, sep, tail = blank_ass(w, h).partition("\n[Events]")
    ev = card_events(s, texts, w, h, t0, dur, logo)
    return head.rstrip("\n") + "\n" + "\n".join(styles) + "\n" + sep + tail.rstrip("\n") + "\n" + "\n".join(ev) + "\n"


def custom(s) -> bool:
    return s is not None and not s.match_lyrics
