"""Clips & Shorts: clip range maths, end card ASS, clip render and video trim FFmpeg commands (no Qt).

Timing model: a clip keeps the song's absolute times. Lyrics (ASS) are rendered with the frame PTS shifted
by +start, the audio is seeked to start and the visualizer reads analysis frame frame_index(start) + k, so
every frame of the clip is identical to the same moment of the full video (a line already being sung at
the clip start shows up mid-fill, it does not restart).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace

from . import endcard
from . import ffmpeg as ff
from .ass import _esc, _style, ass_color, ass_time
from .lrc import Event, Word
from .presets import Preset

CLIP_RES = "1080x1920 (TikTok / Shorts)"
QUICK_LENGTHS = (15, 30, 60, 90)
CARD_RANGE = (2.0, 6.0)
MIN_CLIP = 0.5
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ---------- times ----------
def parse_time(s: str) -> float:
    """'mm:ss.xx', 'h:mm:ss.xx' or plain seconds -> seconds. Raises ValueError."""
    parts = str(s).strip().split(":")
    if not parts or len(parts) > 3 or any(not re.fullmatch(r"\d+(\.\d*)?|\.\d+", p.strip()) for p in parts):
        raise ValueError(f"Not a time: {s!r} (use mm:ss.xx)")
    vals = [float(p) for p in parts]
    if len(vals) > 1 and vals[-1] >= 60:
        raise ValueError(f"Seconds must be under 60: {s!r}")
    t = 0.0
    for v in vals:
        t = t * 60 + v
    return t


def fmt_time(t: float) -> str:
    """seconds -> 'mm:ss.xx' (minutes may exceed 59)."""
    cs = round(max(t, 0.0) * 100)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{m:02d}:{s:02d}.{cs:02d}"


def _name_time(t: float) -> str:
    s = max(int(round(t)), 0)
    return f"{s // 60}m{s % 60:02d}s"


def clip_filename(song: str, start: float, end: float) -> str:
    """'<song name> - clip <start>-<end>.mp4' with Windows-safe times, e.g. 'Song - clip 0m45s-1m15s.mp4'."""
    base = os.path.splitext(os.path.basename(song or ""))[0].strip() or "clip"
    base = _BAD_NAME.sub("_", base)
    return f"{base} - clip {_name_time(start)}-{_name_time(end)}.mp4"


# ---------- range ----------
def tick_span(ticked) -> list[int]:
    """Ticked line indices -> the contiguous run from the first to the last tick."""
    idx = sorted(set(ticked))
    return list(range(idx[0], idx[-1] + 1)) if idx else []


def ticks_to_range(events: list[Event], ticked) -> tuple[float, float] | None:
    """First ticked line's start .. last ticked line's end (non-adjacent ticks include everything between)."""
    idx = [i for i in tick_span(ticked) if 0 <= i < len(events)]
    if not idx:
        return None
    return events[idx[0]].start, events[idx[-1]].end


def pad_range(start: float, end: float, pre: float, post: float, dur: float | None = None) -> tuple[float, float]:
    s = max(start - max(pre, 0.0), 0.0)
    e = end + max(post, 0.0)
    if dur:
        e = min(e, dur)
    return s, max(e, s)


def snap_end(events: list[Event], target: float, after: float) -> float:
    """Line end nearest to target, among line ends later than `after` (target itself if none)."""
    ends = [ev.end for ev in events if ev.end > after + 1e-6]
    return min(ends, key=lambda e: (abs(e - target), e)) if ends else target


def quick_range(events: list[Event], start: float, length: float, post: float = 0.0,
                dur: float | None = None) -> tuple[float, float]:
    """Quick-length button: extend from start by length; with lyrics, snap the end to the nearest line end."""
    end = start + length
    if events:
        end = snap_end(events, end, start) + max(post, 0.0)
    if dur:
        end = min(end, dur)
    return start, max(end, start)


def clamp_range(start: float, end: float, dur: float | None) -> tuple[float, float]:
    s = max(start, 0.0)
    e = max(end, s)
    if dur:
        s, e = min(s, dur), min(e, dur)
    return s, e


def line_at(events: list[Event], t: float) -> int | None:
    for i, ev in enumerate(events):
        if ev.start <= t < ev.end:
            return i
    return None


def line_progress(ev: Event, t: float) -> float:
    """Fraction of a line's words already filled at song time t."""
    if not ev.words or t <= ev.start:
        return 0.0
    total = sum(max(w.end - w.start, 0) for w in ev.words) or 1.0
    done = sum(min(max(t - w.start, 0), w.end - w.start) for w in ev.words)
    return min(done / total, 1.0)


def trim_events(events: list[Event], end: float) -> list[Event]:
    """Lines cut at the clip end (used when an end card follows, so lyrics don't run over it)."""
    out = []
    for ev in events:
        if ev.start >= end:
            continue
        if ev.end > end:
            ev = Event(ev.start, end, ev.text,
                       [Word(w.text, min(w.start, end), min(w.end, end)) for w in ev.words], ev.next_text)
        out.append(ev)
    return out


def frame_range(start: float, length: float, fps: float) -> range:
    """Analysis frames a clip reads: the full song's frame at the clip start, onwards."""
    from .analysis import frame_count, frame_index
    i0 = frame_index(start, fps)
    return range(i0, i0 + frame_count(length, fps))


# ---------- effects / end card ----------
@dataclass
class ClipFx:
    fade_in: float = 0.5        # audio + video
    fade_out: float = 1.0
    card: float = 0.0           # end card seconds after the clip (0 = none)
    card_text: str = ""
    card_handle: str = ""
    logo: str | None = None     # logo overlaid on the end card (None when the visualizer already draws it)
    card_note: str = ""
    style: object = None        # endcard.CardStyle; None or match_lyrics -> the card follows the lyric style
    card_ass: str | None = None     # own end card ASS (custom style), written by prepare_fx
    card_layer: str | None = None   # gradient / image background for the card, written by prepare_fx


def _custom(fx: ClipFx) -> bool:
    return fx.card > 0 and endcard.custom(fx.style)


def blank_ass(w: int, h: int) -> str:
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
        "MarginV,Encoding", "", "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]) + "\n"


def add_end_card(ass_text: str | None, p: Preset, w: int, h: int, t0: float, fx: ClipFx) -> str:
    """'Match lyrics style' end card: text in the lyric preset's font + colours, appended to the lyric ASS,
    shown from song time t0 for fx.card seconds. A custom card style is rendered separately (prepare_fx)."""
    ass_text = ass_text or blank_ass(w, h)
    text, handle, note = fx.card_text.strip(), fx.card_handle.strip(), fx.card_note.strip()
    if fx.card <= 0 or _custom(fx) or not (text or handle or note):
        return ass_text
    scale = min(w, h) / 1080
    size = max(round(p.size * 1.1), round(64 * scale))
    hsize = round(size * 0.62)
    styles = [_style("Card", p, size, ass_color(p.sung), ass_color(p.sung)),
              _style("CardSub", p, hsize, ass_color(p.unsung), ass_color(p.unsung))]
    s, e = ass_time(t0), ass_time(t0 + fx.card)
    y = round(h * (0.58 if fx.logo else 0.5))
    ev = []
    if text:
        ev.append(f"Dialogue: 2,{s},{e},Card,,0,0,0,,{{\\an5\\pos({w // 2},{y})\\fad(300,0)}}{_esc(text)}")
    y2 = y + round(size * 1.35) if text else y
    if handle:
        ev.append(f"Dialogue: 2,{s},{e},CardSub,,0,0,0,,{{\\an5\\pos({w // 2},{y2})\\fad(300,0)}}{_esc(handle)}")
    if note:
        y3 = y2 + round(hsize * 1.4) if (text or handle) else y
        ev.append(f"Dialogue: 2,{s},{e},CardSub,,0,0,0,,{{\\an5\\pos({w // 2},{y3})\\fad(300,0)\\fscx75\\fscy75}}"
                  f"{_esc(note)}")
    head, sep, tail = ass_text.partition("\n[Events]")
    head = head.rstrip("\n") + "\n" + "\n".join(styles) + "\n"
    return head + sep + tail.rstrip("\n") + "\n" + "\n".join(ev) + "\n"


def card_texts(fx: ClipFx) -> tuple[str, str, str]:
    return fx.card_text, fx.card_handle, fx.card_note


def card_has_logo(fx: ClipFx) -> bool:
    if not (fx.logo and os.path.isfile(fx.logo)):
        return False
    return fx.style.logo_on if _custom(fx) else True


def prepare_fx(fx: ClipFx, w: int, h: int, start: float, length: float, tmp: str) -> ClipFx:
    """Custom card style: write its own ASS and the gradient / image background layer into tmp."""
    if not _custom(fx):
        return fx
    cs = fx.style
    logo = card_has_logo(fx)
    fx = replace(fx, logo=fx.logo if logo else None)
    path = os.path.join(tmp, "endcard.ass")
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(endcard.card_ass(cs, card_texts(fx), w, h, start + length, fx.card, logo))
    layer = None
    if cs.bg == "gradient":
        from .vizrender import make_gradient
        layer = os.path.join(tmp, "card_bg.png")
        make_gradient(w, h, cs.bg_color, cs.bg_color2, cs.bg_dir).save(layer)
    elif cs.bg == "image" and cs.bg_image and os.path.isfile(cs.bg_image):
        layer = cs.bg_image
    return replace(fx, card_ass=path, card_layer=layer)


def _fmt(x: float) -> str:
    return f"{x:.3f}"


def _hex(c: str) -> str:
    return "0x" + c.lstrip("#")[:6].upper()


def music_under(fx: ClipFx) -> bool:
    return _custom(fx) and bool(fx.style.music_under)


def _card_bg(g: list[str], chain: list[str], fx: ClipFx, start: float, end: float, w: int, h: int,
             layer_idx: int | None) -> str:
    """Custom card background over the running video from `end` on (optionally crossfaded). -> current label"""
    cs = fx.style
    kind = cs.bg
    if kind == "image" and layer_idx is None:
        kind = "dim"                     # image missing: fall back to the original dimmed video
    if kind == "gradient" and layer_idx is None:
        kind = "solid"
    cf = min(max(cs.crossfade, 0.0), fx.card)
    en = f"enable='gte(t,{_fmt(end)})'"
    fade = f",format=rgba,fade=t=in:st={_fmt(end)}:d={_fmt(cf)}:alpha=1" if cf > 0 else ""
    if kind in ("gradient", "image"):
        g.append(f"[0:v]{','.join(chain)}[b0]")
        g.append(f"[{layer_idx}:v]{ff._fill_filter(w, h)},fps={ff.FPS},format=rgba,"
                 f"setpts=PTS+{_fmt(start)}/TB{fade}[cl]")
        g.append(f"[b0][cl]overlay=eof_action=repeat:{en}[b1]")
        return "b1"
    flt = []
    if kind == "blur":
        r = max(1, round(cs.blur / 100 * min(w, h) / 36))
        flt.append(f"boxblur=luma_radius={r}:luma_power=2:chroma_radius={min(r, min(w, h) // 4)}:chroma_power=2")
    if kind == "solid":
        flt.append(f"drawbox=c={_hex(cs.bg_color)}@1:t=fill")
    elif cs.dim > 0:
        flt.append(f"drawbox=c=black@{min(cs.dim, 100) / 100:.2f}:t=fill")
    if not flt:
        g.append(f"[0:v]{','.join(chain)}[b0]")
        return "b0"
    if cf <= 0:
        g.append(f"[0:v]{','.join(chain + [f + ':' + en for f in flt])}[b0]")
        return "b0"
    g.append(f"[0:v]{','.join(chain)},split[m][c]")
    g.append(f"[c]{','.join(flt)}{fade}[cl]")
    g.append(f"[m][cl]overlay={en}[b1]")
    return "b1"


def clip_graph(start: float, length: float, fx: ClipFx, ass: str | None, fontsdir: str | None, w: int, h: int,
               pre: list[str], logo_idx: int | None, audio_idx: int | None, layer_idx: int | None = None) -> str:
    """filter_complex: [0:v] -> [v] (+ [audio_idx:a] -> [a]). Times inside are absolute song times."""
    end = start + length
    total = length + max(fx.card, 0.0)
    chain = [*pre, f"setpts=PTS+{_fmt(start)}/TB"]
    g: list[str] = []
    if _custom(fx):
        cur = _card_bg(g, chain, fx, start, end, w, h, layer_idx)
        over = [ff.ass_filter(a, fontsdir) for a in (ass, fx.card_ass) if a]
        if over:
            g.append(f"[{cur}]{','.join(over)}[b]")
            cur = "b"
        if logo_idx is not None:
            lay = endcard.layout(fx.style, card_texts(fx), w, h, True)["logo"]
            if lay:
                x, y, lw, box = lay
                g.append(f"[{logo_idx}:v]scale={lw}:-2,format=rgba,setpts=PTS+{_fmt(start)}/TB,"
                         f"fade=t=in:st={_fmt(end)}:d={_fmt(max(fx.style.crossfade, 0.4))}:alpha=1[lg]")
                g.append(f"[{cur}][lg]overlay={x}:{y}+({box}-h)/2:enable='gte(t,{_fmt(end)})'[bl]")
                cur = "bl"
    else:
        if fx.card > 0:
            chain.append(f"drawbox=c=black@0.45:t=fill:enable='gte(t,{_fmt(end)})'")
        if ass:
            chain.append(ff.ass_filter(ass, fontsdir))
        g.append(f"[0:v]{','.join(chain)}[b]")
        cur = "b"
        if logo_idx is not None and fx.card > 0:
            lw = max(2, round(min(w, h) * 0.32) // 2 * 2)
            g.append(f"[{logo_idx}:v]scale={lw}:-2,format=rgba[lg]")
            g.append(f"[b][lg]overlay=(W-w)/2:H*0.36-h/2:enable='gte(t,{_fmt(end)})'[bl]")
            cur = "bl"
    post = ["setpts=PTS-STARTPTS"]
    fi, fo = min(max(fx.fade_in, 0), total / 2), min(max(fx.fade_out, 0), total / 2)
    if fi > 0:
        post.append(f"fade=t=in:st=0:d={_fmt(fi)}")
    if fo > 0:
        post.append(f"fade=t=out:st={_fmt(total - fo)}:d={_fmt(fo)}")
    post.append("format=yuv420p")
    g.append(f"[{cur}]{','.join(post)}[v]")
    if audio_idx is not None:
        g.append(f"[{audio_idx}:a]{','.join(audio_chain(length, fx))}[a]")
    return ";".join(g)


def audio_chain(length: float, fx: ClipFx) -> list[str]:
    """Clip-relative audio filters. Default: fade out at the clip end, silence under the card.
    Music under the card: keep playing from the clip end at music_vol %, fading out with the card."""
    afi = min(max(fx.fade_in, 0), length / 2)
    a = ["asetpts=PTS-STARTPTS"]
    if afi > 0:
        a.append(f"afade=t=in:st=0:d={_fmt(afi)}")
    if music_under(fx):
        total = length + fx.card
        v = min(max(fx.style.music_vol, 0), 100) / 100
        r = min(0.6, fx.card / 2)
        a.append(f"volume='if(lt(t,{_fmt(length)}),1,if(lt(t,{_fmt(length + r)}),"
                 f"1-{1 - v:.3f}*(t-{_fmt(length)})/{_fmt(r)},{v:.3f}))':eval=frame")
        fo = min(max(fx.fade_out, 0.3), fx.card)
        a.append(f"afade=t=out:st={_fmt(total - fo)}:d={_fmt(fo)}")
        return a
    afo = min(max(fx.fade_out, 0), length / 2)
    if afo > 0:
        a.append(f"afade=t=out:st={_fmt(length - afo)}:d={_fmt(afo)}")
    if fx.card > 0:
        a.append("apad")     # silence under the end card
    return a


def clip_inputs(audio: str | None, start: float, length: float, fx: ClipFx, first_idx: int = 1):
    """Extra inputs after input 0: audio seeked to the clip, card background layer, end card logo.
    -> (args, audio_idx, logo_idx, layer_idx)"""
    args, idx, a_idx, l_idx, k_idx = [], first_idx, None, None, None
    if audio:
        alen = length + fx.card if music_under(fx) else length
        args += ["-ss", _fmt(start), "-t", _fmt(alen), "-i", audio]
        a_idx, idx = idx, idx + 1
    if _custom(fx) and fx.card_layer and os.path.isfile(fx.card_layer):
        args += ["-loop", "1", "-framerate", str(ff.FPS), "-i", fx.card_layer]
        k_idx, idx = idx, idx + 1
    if fx.logo and fx.card > 0 and os.path.isfile(fx.logo):
        args += ["-loop", "1", "-framerate", str(ff.FPS), "-i", fx.logo]
        l_idx = idx
    return args, a_idx, l_idx, k_idx


def build_clip_render_cmd(ffmpeg: str, audio: str | None, bg: str | None, ass: str | None, out: str, w: int, h: int,
                          start: float, length: float, fx: ClipFx, bg_duration: float | None = None,
                          encoder: str = "libx264", fontsdir: str | None = None) -> list[str]:
    """Lyric video (no visualizer) of [start, start+length] plus optional end card."""
    cmd = [ffmpeg, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
           *ff._bg_input(bg, w, h, ff.looped_time(start, bg_duration))]
    extra, a_idx, l_idx, k_idx = clip_inputs(audio, start, length, fx)
    cmd += extra
    graph = clip_graph(start, length, fx, ass, fontsdir, w, h, [ff._fill_filter(w, h), f"fps={ff.FPS}"], l_idx, a_idx,
                       k_idx)
    cmd += ["-filter_complex", graph, "-map", "[v]", *ff._video_codec_args(encoder)]
    cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if a_idx is not None else ["-an"]
    return cmd + ["-t", _fmt(length + max(fx.card, 0.0)), "-movflags", "+faststart", out]


# ---------- trim existing videos ----------
def crop_filter(pos: float, w: int = 1080, h: int = 1920) -> str:
    """Largest 9:16 window, slid horizontally by pos (0 = left edge, 1 = right edge), scaled to w x h."""
    pos = min(max(pos, 0.0), 1.0)
    cw, ch = "min(iw\\,ih*9/16)", "min(ih\\,iw*16/9)"
    return (f"crop=w='{cw}':h='{ch}':x='(iw-{cw})*{pos:.4f}':y='(ih-{ch})/2',"
            f"scale={w}:{h},setsar=1")


def crop_rect(src_w: int, src_h: int, pos: float) -> tuple[float, float, float, float]:
    """(x, y, w, h) of the crop window in source pixels, matching crop_filter."""
    cw, ch = min(src_w, src_h * 9 / 16), min(src_h, src_w * 16 / 9)
    return (src_w - cw) * min(max(pos, 0.0), 1.0), (src_h - ch) / 2, cw, ch


def build_trim_cmd(ffmpeg: str, src: str, out: str, start: float, end: float, mode: str = "fast",
                   fade_in: float = 0.0, fade_out: float = 0.0, crop: float | None = None,
                   encoder: str = "libx264", has_audio: bool = True) -> list[str]:
    """mode 'fast': stream copy (no re-encode; the cut snaps to the keyframe at or before start, so fades and
    crop are not possible). mode 'precise': re-encode with the chosen encoder, exact cut, fades, optional crop."""
    d = end - start
    if d <= 0:
        raise ValueError("End must be after start.")
    head = [ffmpeg, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1", "-ss", _fmt(start), "-i", src,
            "-t", _fmt(d), "-map", "0:v:0"]
    if mode == "fast":
        if fade_in > 0 or fade_out > 0 or crop is not None:
            raise ValueError("Fast trim copies the streams: fades and crop need Precise mode.")
        return head + ["-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero",
                       "-movflags", "+faststart", out]
    if mode != "precise":
        raise ValueError(f"Unknown trim mode: {mode}")
    vf = [crop_filter(crop)] if crop is not None else []
    fi, fo = min(max(fade_in, 0), d / 2), min(max(fade_out, 0), d / 2)
    if fi > 0:
        vf.append(f"fade=t=in:st=0:d={_fmt(fi)}")
    if fo > 0:
        vf.append(f"fade=t=out:st={_fmt(d - fo)}:d={_fmt(fo)}")
    vf.append("format=yuv420p")
    cmd = head + (["-map", "0:a:0"] if has_audio else []) + ["-vf", ",".join(vf), *ff._video_codec_args(encoder)]
    if has_audio:
        af = []
        if fi > 0:
            af.append(f"afade=t=in:st=0:d={_fmt(fi)}")
        if fo > 0:
            af.append(f"afade=t=out:st={_fmt(d - fo)}:d={_fmt(fo)}")
        cmd += (["-af", ",".join(af)] if af else []) + ["-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-an"]
    return cmd + ["-movflags", "+faststart", out]


def build_frame_cmd(ffmpeg: str, src: str, t: float, out_png: str, width: int = 640) -> list[str]:
    return [ffmpeg, "-y", "-v", "error", "-ss", _fmt(max(t, 0)), "-i", src, "-frames:v", "1",
            "-vf", f"scale={width}:-2", "-update", "1", out_png]


def parse_media_info(stderr: str) -> dict:
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    v = re.search(r"Stream #\S+.*?Video:.*?(\d{2,5})x(\d{2,5})", stderr)
    return {"duration": int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None,
            "w": int(v[1]) if v else None, "h": int(v[2]) if v else None,
            "audio": bool(re.search(r"Stream #\S+.*?Audio:", stderr))}


def probe_media(ffmpeg: str, path: str) -> dict:
    import subprocess
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return parse_media_info(r.stderr)


def card_seconds(v: float) -> float:
    return min(max(v, CARD_RANGE[0]), CARD_RANGE[1])


def nice_len(t: float) -> str:
    return f"{t:.1f} s" if t < 60 else f"{int(t // 60)}:{t % 60:04.1f}"

