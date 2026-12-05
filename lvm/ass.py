"""ASS subtitle generation with \\kf karaoke fill."""
from __future__ import annotations

from .lrc import Event
from .presets import Preset


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_time(t: float) -> str:
    cs = round(max(t, 0) * 100)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")")


def _karaoke(ev: Event) -> str:
    cursor = round(ev.start * 100)
    out = []
    for w in ev.words:
        ws, we = round(w.start * 100), round(w.end * 100)
        if ws > cursor:
            out.append(f"{{\\k{ws - cursor}}}")  # silent lead-in
            cursor = ws
        dur = max(we - cursor, 0)
        out.append(f"{{\\kf{dur}}}{_esc(w.text)}")
        cursor += dur
    return "".join(out)


def _style(name: str, p: Preset, size: int, primary: str, secondary: str) -> str:
    return (
        f"Style: {name},{p.font},{size},{primary},{secondary},{ass_color(p.outline_color)},"
        f"&H64000000,{-1 if p.bold else 0},0,0,0,100,100,0,0,1,{p.outline_width:g},{p.shadow:g},2,60,60,40,1"
    )


def generate_ass(events: list[Event], p: Preset, w: int, h: int, show_next: bool | None = None) -> str:
    show_next = p.show_next if show_next is None else show_next
    gap = round(p.size * 1.3)
    margin = round(h * 0.09)
    an = {"bottom": 2, "middle": 5, "top": 8}.get(p.position, 2)
    x = w // 2
    # y of the "current" line and of the dimmed next line
    if an == 2:
        y_next = h - margin
        y_cur = y_next - gap if show_next else y_next
    elif an == 8:
        y_cur = margin
        y_next = y_cur + gap
    else:
        y_cur = h // 2 - (gap // 2 if show_next else 0)
        y_next = h // 2 + gap // 2
    blur = f"\\blur{p.blur:g}" if p.blur > 0 else ""

    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
        "MarginV,Encoding",
        _style("Cur", p, p.size, ass_color(p.sung), ass_color(p.unsung)),
        _style("Next", p, round(p.size * 0.8), ass_color(p.unsung, 0x70), ass_color(p.unsung, 0x70)),
        "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    ev_lines = []
    for ev in events:
        s, e = ass_time(ev.start), ass_time(ev.end)
        tags = f"{{\\an{an}\\pos({x},{y_cur})\\fad(120,120){blur}}}"
        ev_lines.append(f"Dialogue: 1,{s},{e},Cur,,0,0,0,,{tags}{_karaoke(ev)}")
        if show_next and ev.next_text:
            tags = f"{{\\an{an}\\pos({x},{y_next})\\fad(120,120){blur}}}"
            ev_lines.append(f"Dialogue: 0,{s},{e},Next,,0,0,0,,{tags}{_esc(ev.next_text)}")
    return "\n".join(head + ev_lines) + "\n"
