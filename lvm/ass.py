"""ASS subtitle generation: four layouts, line entrance/exit animations, word-highlight effects, text box."""
from __future__ import annotations

from dataclasses import replace

from .lrc import Event, Word
from .presets import LAYOUTS, Preset

PREROLL = 6.0   # classic karaoke: longest a line waits on screen before it is sung
LEAD0 = 2.0     # classic karaoke: first pair of lines appears this long before the first lyric


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _tag_color(hex_rgb: str) -> str:
    return "&H" + ass_color(hex_rgb)[4:] + "&"


def _lerp_color(c1: str, c2: str, t: float) -> str:
    a, b = c1.lstrip("#"), c2.lstrip("#")
    mix = [round(int(a[i:i + 2], 16) * (1 - t) + int(b[i:i + 2], 16) * t) for i in (0, 2, 4)]
    return "#{:02X}{:02X}{:02X}".format(*mix)


def _alpha(opacity_pct: float) -> int:
    return max(0, min(255, round(255 * (1 - opacity_pct / 100))))


def ass_time(t: float) -> str:
    cs = round(max(t, 0) * 100)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")")


def effective_layout(p: Preset, show_next: bool | None = None) -> str:
    if show_next is True:
        return "stacked"
    lay = p.layout if p.layout in LAYOUTS else "single"
    return "single" if show_next is False and lay == "stacked" else lay


# ---------------------------------------------------------------- word effects
def _word_fx(p: Preset, t0: int, t1: int, wordpop: bool) -> str:
    """Per-word override tags for the highlight effect. t0/t1 = word start/end in ms from the event start."""
    k = p.intensity / 100
    hl = p.highlight
    if hl == "pop":
        pk = round(100 + 70 * k)
        s0 = 60 if wordpop else 100
        return (f"\\fscx{s0}\\fscy{s0}\\t({t0},{t0 + 100},\\fscx{pk}\\fscy{pk})"
                f"\\t({t0 + 100},{t0 + 240},\\fscx100\\fscy100)")
    if hl == "bounce":
        s0 = 40 if wordpop else 100
        up, dn, ov = 100 + round(70 * k), 100 - round(25 * k), 100 + round(12 * k)
        return (f"\\fscy{s0}\\t({t0},{t0 + 80},\\fscy{up})\\t({t0 + 80},{t0 + 170},\\fscy{dn})"
                f"\\t({t0 + 170},{t0 + 250},\\fscy{ov})\\t({t0 + 250},{t0 + 320},\\fscy100)")
    if hl == "glow":
        ow, bl = p.outline_width, p.blur
        end = max(t1, t0 + 160)
        lit = "" if p.gradient else _tag_color(_lerp_color(p.sung, "#FFFFFF", 0.6))  # paler core, full-colour halo
        c_in = f"\\1c{lit}" if lit else ""
        c_out = f"\\1c{_tag_color(p.sung)}" if lit else ""
        return (f"\\3c{_tag_color(p.outline_color)}\\bord{ow:g}\\blur{bl:g}{c_out}"
                f"\\t({t0},{t0 + 120},{c_in}\\3c{_tag_color(p.sung)}\\bord{ow + 1 + 3 * k:.1f}\\blur{bl + 2 + 5 * k:.1f})"
                f"\\t({end},{end + 300},{c_out}\\3c{_tag_color(p.outline_color)}\\bord{ow:g}\\blur{bl:g})")
    if hl == "shake":
        amp = 2 + 6 * k
        parts = ["\\frz0"]
        for i in range(8):
            a = amp * (1 - i / 9) * (1 if i % 2 == 0 else -1)
            parts.append(f"\\t({t0 + i * 40},{t0 + i * 40 + 40},\\frz{a:.1f})")
        parts.append(f"\\t({t0 + 320},{t0 + 360},\\frz0)")
        return "".join(parts)
    return ""


def _gradient(text: str, i: int, total: int, c1: str, c2: str) -> tuple[str, int]:
    out = []
    for ch in text:
        if not ch.isspace():
            t = i / (total - 1) if total > 1 else 0.0
            out.append("{\\1c" + _tag_color(_lerp_color(c1, c2, t)) + "}" + _esc(ch))
            i += 1
        else:
            out.append(ch)
    return "".join(out), i


def _line_text(words: list[Word], es: float, p: Preset, wordpop: bool, typewriter: float) -> str:
    """Karaoke text for an event window starting at es seconds. Words already sung at es get \\k0."""
    cs = round(es * 100)
    kt = "kf" if p.highlight == "smooth" else "k"
    shadow_a = _alpha(p.shadow_opacity)
    total = sum(1 for w in words for ch in w.text if not ch.isspace())
    gi = 0
    out = []
    for i, w in enumerate(words):
        ws, we = round(w.start * 100), round(w.end * 100)
        if ws > cs:
            out.append(f"{{\\k{ws - cs}}}")  # silent lead-in
            cs = ws
        dur = max(we - cs, 0)
        cs += dur
        tags = [f"\\{kt}{dur}"]
        t0, t1 = round((w.start - es) * 1000), round((w.end - es) * 1000)
        reveal = round(i * typewriter / len(words) * 1000) if typewriter else 0
        if reveal > 0:
            tags.append("\\1a&HFF&\\2a&HFF&\\3a&HFF&\\4a&HFF&"
                        f"\\t({reveal},{reveal + 1},\\1a&H00&\\2a&H00&\\3a&H00&\\4a&H{shadow_a:02X}&)")
        tags.append(_word_fx(p, t0, t1, wordpop))
        text = _esc(w.text)
        if p.gradient:
            text, gi = _gradient(w.text, gi, total, p.sung, p.sung2)
        out.append("{" + "".join(tags) + "}" + text)
    return "".join(out)


# ---------------------------------------------------------------- line animation windows
def _windows(a: float, e: float, x: int, y: int, p: Preset, w: int, idx: int) -> list[dict]:
    """Split the life [a, e] of one line into event windows. ASS allows one \\move per event, so
    effects that move the line (slide, drop) get their own window; all others stay in one event."""
    life = e - a
    dur = p.anim_ms / 1000
    off = round(p.size * 1.5)
    side = -round(w * 0.2) if idx % 2 == 0 else round(w * 0.2)  # even lines enter from the left
    d_in = 0.0 if p.enter in ("none", "typewriter") else min(dur, 0.4 * life)
    d_out = 0.0 if p.exit == "none" else min(dur, 0.4 * life)
    still = (x, y)
    in_segs: list[tuple] = []   # (t0, t1, from, to), seconds relative to a
    out_segs: list[tuple] = []  # relative to e
    fin = fout = 0.0
    zoom_in = zoom_out = 0.0
    tw = 0.0
    if p.enter == "fade":
        fin = d_in
    elif p.enter == "slide_up":
        in_segs, fin = [(0, d_in, (x, y + off), still)], d_in
    elif p.enter == "slide_side":
        in_segs, fin = [(0, d_in, (x + side, y), still)], d_in
    elif p.enter == "zoom":
        zoom_in, fin = d_in, d_in
    elif p.enter == "drop":
        hop = (x, y - round(off * 0.15))
        in_segs = [(0, 0.55 * d_in, (x, y - off), still), (0.55 * d_in, 0.8 * d_in, still, hop),
                   (0.8 * d_in, d_in, hop, still)]
        fin = 0.25 * d_in
    elif p.enter == "typewriter":
        tw = min(dur, 0.8 * life)
    if p.exit == "fade":
        fout = d_out
    elif p.exit == "slide_up":
        out_segs, fout = [(-d_out, 0, still, (x, y - off))], d_out
    elif p.exit == "slide_side":
        out_segs, fout = [(-d_out, 0, still, (x - side, y))], d_out
    elif p.exit == "zoom":
        zoom_out, fout = d_out, d_out
    elif p.exit == "drop":
        out_segs, fout = [(-d_out, 0, still, (x, y + off))], d_out

    segs = [(a + s0, a + s1, p0, p1) for s0, s1, p0, p1 in in_segs]
    t_in = segs[-1][1] if segs else a
    t_out = e + out_segs[0][0] if out_segs else e
    if t_out - t_in > 0.005:
        segs.append((t_in, t_out, still, still))
    segs += [(e + s0, e + s1, p0, p1) for s0, s1, p0, p1 in out_segs]
    segs = [s for s in segs if s[1] - s[0] > 0.005] or [(a, e, still, still)]

    wins = []
    for n, (t0, t1, p0, p1) in enumerate(segs):
        first, last = n == 0, n == len(segs) - 1
        wins.append({"t0": t0, "t1": t1, "p0": p0, "p1": p1, "e": e, "size": p.size,
                     "fin": fin if first else 0.0, "fout": fout if last else 0.0,
                     "zin": zoom_in if first else 0.0, "zout": zoom_out if last else 0.0,
                     "tw": tw if first else 0.0})
    return wins


def _win_tags(win: dict, t0: float, t1: float) -> str:
    """Position / fade / zoom tags for the event slice [t0, t1] of a window (slices only occur in Word Pop)."""
    p0, p1, whole = win["p0"], win["p1"], t0 <= win["t0"] + 1e-6
    if p0 != p1:
        mv = "" if whole else f",{round((win['t0'] - t0) * 1000)},{round((win['t1'] - t0) * 1000)}"
        tags = f"\\move({p0[0]},{p0[1]},{p1[0]},{p1[1]}{mv})"
    else:
        tags = f"\\pos({p0[0]},{p0[1]})"
    fi = round(min(win["fin"], t1 - t0) * 1000) if whole else 0
    fo = round(min(win["fout"], t1 - t0) * 1000) if t1 >= win["t1"] - 1e-6 else 0
    if fi or fo:
        tags += f"\\fad({fi},{fo})"
    small = round(win["size"] * 0.4)
    if win["zin"] and whole:
        tags += f"\\fs{small}\\t(0,{round(win['zin'] * 1000)},\\fs{win['size']})"
    if win["zout"]:
        tags += f"\\t({round((win['e'] - win['zout'] - t0) * 1000)},{round((win['e'] - t0) * 1000)},\\fs{small})"
    return tags


def _style(name: str, p: Preset, size: int, primary: str, secondary: str) -> str:
    back = ass_color(p.shadow_color, _alpha(p.shadow_opacity))
    return (
        f"Style: {name},{p.font},{size},{primary},{secondary},{ass_color(p.outline_color)},"
        f"{back},{-1 if p.bold else 0},{-1 if p.italic else 0},0,0,100,100,{p.letter_spacing:g},0,1,"
        f"{p.outline_width:g},{p.shadow:g},2,60,60,40,1"
    )


def _box_style(p: Preset) -> str:
    return (
        f"Style: Box,{p.font},{p.size},&HFF000000,&HFF000000,{ass_color(p.box_color, _alpha(p.box_opacity))},"
        f"&HFF000000,{-1 if p.bold else 0},{-1 if p.italic else 0},0,0,100,100,{p.letter_spacing:g},0,3,"
        f"{p.box_padding:g},0,2,60,60,40,1"
    )


def _appear(events: list[Event], i: int) -> float:
    """Classic karaoke: a line shows up when the line two before it (same slot) has finished."""
    ev = events[i]
    if i >= 2:
        a = max(events[i - 2].end, ev.start - PREROLL)
    else:
        a = max(0.0, events[0].start - LEAD0)
        if i == 1:
            a = max(a, ev.start - PREROLL)
    return min(a, ev.start)


def generate_ass(events: list[Event], p: Preset, w: int, h: int, show_next: bool | None = None) -> str:
    layout = effective_layout(p, show_next)
    two = layout in ("stacked", "karaoke")
    gap = round(p.size * 1.3 * p.line_spacing / 100)
    margin = round(h * 0.09)
    an = {"bottom": 2, "middle": 5, "top": 8}.get(p.position, 2)
    x = w // 2
    # y of the first / current slot and of the second slot (next line, or lower karaoke line)
    if an == 2:
        y_next = h - margin
        y_cur = y_next - gap if two else y_next
    elif an == 8:
        y_cur = margin
        y_next = y_cur + gap
    else:
        y_cur = h // 2 - (gap // 2 if two else 0)
        y_next = h // 2 + gap // 2
    blur = f"\\blur{p.blur:g}" if p.blur > 0 else ""
    up = (lambda s: s.upper()) if p.uppercase else (lambda s: s)

    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
        "MarginV,Encoding",
        _style("Cur", p, p.size, ass_color(p.sung), ass_color(p.unsung)),
        _style("Next", p, round(p.size * 0.8), ass_color(p.unsung, 0x70), ass_color(p.unsung, 0x70)),
        _box_style(p),
        "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    boxes: list[str] = []
    texts: list[str] = []
    fade_in = round(p.anim_ms) if p.enter != "none" else 0
    fade_out = round(p.anim_ms) if p.exit != "none" else 0
    for i, ev in enumerate(events):
        words = [Word(up(wd.text), wd.start, wd.end) for wd in ev.words]
        if layout == "karaoke":
            a, y = _appear(events, i), (y_cur if i % 2 == 0 else y_next)
        else:
            a, y = ev.start, y_cur
        pw = replace(p, enter="none") if layout == "wordpop" else p  # words pop in by themselves
        for win in _windows(a, ev.end, x, y, pw, w, i):
            slices = [(win["t0"], win["t1"], words)]
            if layout == "wordpop":
                # one event per revealed word: libass keeps the words shown so far centred
                cuts = sorted({win["t0"], win["t1"], *(wd.start for wd in words if win["t0"] < wd.start < win["t1"])})
                slices = [(c0, c1, [wd for wd in words if wd.start <= c0 + 1e-6]) for c0, c1 in zip(cuts, cuts[1:])]
            for t0, t1, vis in slices:
                if not vis:
                    continue
                s, e = ass_time(t0), ass_time(t1)
                tags = f"\\an{an}{_win_tags(win, t0, t1)}"
                body = _line_text(vis, t0, p, layout == "wordpop", win["tw"])
                texts.append(f"Dialogue: 1,{s},{e},Cur,,0,0,0,,{{{tags}{blur}}}{body}")
                if p.box:
                    plain = _esc("".join(wd.text for wd in vis))
                    boxes.append(f"Dialogue: 0,{s},{e},Box,,0,0,0,,{{{tags}}}{plain}")
        if layout == "stacked" and ev.next_text:
            s, e = ass_time(ev.start), ass_time(ev.end)
            fad = f"\\fad({fade_in},{fade_out})"
            tags = f"{{\\an{an}\\pos({x},{y_next}){fad}{blur}}}"
            texts.append(f"Dialogue: 0,{s},{e},Next,,0,0,0,,{tags}{_esc(up(ev.next_text))}")
            if p.box:
                boxes.append(f"Dialogue: 0,{s},{e},Box,,0,0,0,,{{\\an{an}\\pos({x},{y_next}){fad}"
                             f"\\fs{round(p.size * 0.8)}}}{_esc(up(ev.next_text))}")
    return "\n".join(head + boxes + texts) + "\n"
