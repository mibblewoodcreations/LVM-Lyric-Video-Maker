"""Frame-by-frame visualizer renderer (Qt-free).

Pipeline: [FFmpeg decoder: background -> raw RGB] -> Python/Pillow composes effects + shapes ->
[FFmpeg encoder: raw RGB on stdin + song audio, lyrics ASS burned on top]. One frame is in flight at a time
(plus a 3-frame decoder prefetch), so memory stays flat for any song length.
Pillow was chosen over pure numpy: its C paste / blend / transform / composite calls are 5-10x faster
than float numpy maths at 1080p and need no extra dependency.
"""
from __future__ import annotations

import colorsys
import math
import queue
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from . import analysis as an
from . import ffmpeg as ff
from .vizsettings import VizSettings

NO_WIN = ff._NOWIN


def hex_rgb(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError:
        return 255, 255, 255


def lerp_rgb(a, b, t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[k] + (b[k] - a[k]) * t)) for k in range(3))


def gradient_colors(c1: str, c2: str, use: bool, n: int) -> list[tuple[int, int, int]]:
    a, b = hex_rgb(c1), hex_rgb(c2)
    return [lerp_rgb(a, b, k / max(n - 1, 1)) if use else a for k in range(n)]


def make_gradient(w: int, h: int, c1: str, c2: str, direction: str) -> Image.Image:
    a, b = np.array(hex_rgb(c1), np.float32), np.array(hex_rgb(c2), np.float32)
    if direction == "horizontal":
        t = np.broadcast_to(np.linspace(0, 1, w, dtype=np.float32)[None, :], (h, w))
    elif direction == "diagonal":
        t = (np.linspace(0, 1, w, dtype=np.float32)[None, :] + np.linspace(0, 1, h, dtype=np.float32)[:, None]) / 2
    else:
        t = np.broadcast_to(np.linspace(0, 1, h, dtype=np.float32)[:, None], (h, w))
    arr = (a[None, None, :] * (1 - t[..., None]) + b[None, None, :] * t[..., None]).astype(np.uint8)
    return Image.fromarray(arr)


class Cancel:
    """Cancellation token that also kills any FFmpeg processes it knows about."""

    def __init__(self):
        self.cancelled = False
        self.procs: list[subprocess.Popen] = []

    def add(self, p: subprocess.Popen):
        self.procs.append(p)
        if self.cancelled:
            self._kill(p)

    @staticmethod
    def _kill(p):
        try:
            if p.poll() is None:
                p.kill()
        except OSError:
            pass

    def cancel(self):
        self.cancelled = True
        for p in list(self.procs):
            self._kill(p)


# ---------------- background ----------------
class BgSource:
    """Yields RGB frames at w x h: solid, gradient, still image, or looping GIF/video decoded by FFmpeg."""

    def __init__(self, ffmpeg: str, s: VizSettings, path: str | None, w: int, h: int, fps: float,
                 seek: float, cancel: Cancel):
        self.w, self.h = w, h
        self.static: Image.Image | None = None
        self.proc = None
        self.q: queue.Queue = queue.Queue(maxsize=3)
        self.stop = threading.Event()
        self.last: Image.Image | None = None
        self.eof = False
        if s.bg_type == "solid":
            self.static = Image.new("RGB", (w, h), hex_rgb(s.bg_color))
        elif s.bg_type == "gradient":
            self.static = make_gradient(w, h, s.bg_color, s.bg_color2, s.bg_dir)
        elif not path:
            self.static = Image.new("RGB", (w, h), (0, 0, 0))
        else:
            kind = ff.bg_kind(path)
            cmd = [ffmpeg, "-v", "error", *ff._bg_input(path, w, h, seek), "-an", "-vf",
                   f"{ff._fill_filter(w, h)},fps={fps}", "-f", "rawvideo", "-pix_fmt", "rgb24"]
            if kind == "image":
                cmd += ["-frames:v", "1"]
            self.proc = subprocess.Popen(cmd + ["-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         creationflags=NO_WIN)
            cancel.add(self.proc)
            if kind == "image":
                self.static = self._read()
                self._end()
                if self.static is None:
                    self.static = Image.new("RGB", (w, h), (0, 0, 0))
            else:
                threading.Thread(target=self._pump, daemon=True).start()

    def _read(self) -> Image.Image | None:
        size = self.w * self.h * 3
        buf = self.proc.stdout.read(size)
        return Image.frombytes("RGB", (self.w, self.h), buf) if buf and len(buf) == size else None

    def _pump(self):
        while not self.stop.is_set():
            im = self._read()
            while not self.stop.is_set():
                try:
                    self.q.put(im, timeout=0.2)
                    break
                except queue.Full:
                    continue
            if im is None:
                return

    def frame(self) -> Image.Image:
        if self.static is not None:
            return self.static
        if not self.eof:
            try:
                im = self.q.get(timeout=15)
            except queue.Empty:
                im = None
            if im is None:
                self.eof = True
            else:
                self.last = im
        return self.last or Image.new("RGB", (self.w, self.h), (0, 0, 0))

    def _end(self):
        if self.proc:
            try:
                self.proc.kill()
                self.proc.stdout.close()
                self.proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass

    def close(self):
        self.stop.set()
        self._end()


# ---------------- effects ----------------
def _alpha(pct: int) -> int:
    return int(max(0, min(pct, 100)) * 255 / 100)


class VizRenderer:
    """compose(bg, i) -> RGB frame for video frame index i. Stateless in i, so previews can jump anywhere."""

    def __init__(self, s: VizSettings, feats: an.Features, w: int, h: int, fps: float):
        self.s, self.f, self.w, self.h, self.fps = s, feats, w, h, fps
        self.u = min(w, h)
        self.k1080 = h / 1080.0
        self.logo = self._load_logo()
        self._pcache: dict[int, tuple] = {}
        self._solids: dict[tuple, Image.Image] = {}
        self.vig = self.edge = None
        if s.vignette:
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            d = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2) / 1.4142
            self.vig = Image.fromarray((np.clip((d - 0.35) / 0.65, 0, 1) ** 1.6 * 255).astype(np.uint8))
        if s.border:
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            e = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy))
            self.edge = Image.fromarray((np.exp(-e / (0.04 * self.u)) * 255).astype(np.uint8))
        self.tint_phase = np.cumsum(feats.levels[s.tint_band]) / fps if s.tint and feats.n else np.zeros(1)

    def solid(self, rgb) -> Image.Image:
        if rgb not in self._solids:
            self._solids[rgb] = Image.new("RGB", (self.w, self.h), rgb)
        return self._solids[rgb]

    # ----- logo -----
    def _load_logo(self):
        s = self.s
        if not s.logo_path:
            return None
        try:
            im = Image.open(s.logo_path).convert("RGBA")
        except (OSError, ValueError):
            return None
        target = max(s.logo_size, 1) / 100.0 * self.u
        sc = target / max(im.size)
        im = im.resize((max(int(im.width * sc), 1), max(int(im.height * sc), 1)), Image.LANCZOS)
        glow = None
        if s.logo_glow:
            pad = int(max(im.size) * 0.45)
            a = Image.new("L", (im.width + 2 * pad, im.height + 2 * pad), 0)
            a.paste(im.getchannel("A"), (pad, pad))
            glow = a.filter(ImageFilter.GaussianBlur(max(im.size) * 0.12))
        m = int(0.04 * self.u + max(im.size) / 2)
        cx = {"left": m, "right": self.w - m}.get(s.logo_pos.split("_")[-1], self.w / 2) \
            if s.logo_pos != "center" else self.w / 2
        cy = {"top": m, "bottom": self.h - m}.get(s.logo_pos.split("_")[0], self.h / 2) \
            if s.logo_pos != "center" else self.h / 2
        return dict(img=im, glow=glow, c=(cx, cy))

    def _draw_logo(self, img: Image.Image, i: int):
        s, L = self.s, self.logo
        t = i / self.fps
        scale = 1.0
        if s.logo_pulse:
            scale += s.logo_pulse_amt / 100 * 0.25 * self.f.level(s.logo_pulse_band, i)
        ang = (s.logo_rot_amt * 0.3 * t) % 360 if s.logo_rot else 0.0
        dx = dy = 0.0
        if s.logo_shake:
            r = np.random.default_rng(i * 104729 + 7).random(2) * 2 - 1
            amp = s.logo_shake_amt / 100 * 0.03 * self.u * self.f.env(i)
            dx, dy = r[0] * amp, r[1] * amp
        cx, cy = L["c"][0] + dx, L["c"][1] + dy

        def xform(im, resample):
            if abs(scale - 1) > 1e-3:
                im = im.resize((max(int(im.width * scale), 1), max(int(im.height * scale), 1)), Image.BILINEAR)
            return im.rotate(-ang, Image.BICUBIC, expand=True) if ang else im

        if L["glow"] is not None:
            k = min(s.logo_glow_amt / 100 * (0.35 + 1.4 * self.f.env(i) + 0.4 * self.f.level("overall", i)), 1.0)
            g = xform(L["glow"], None)
            lut = [min(int(v * k * 1.6), 255) for v in range(256)]
            m = g.point(lut)
            img.paste(Image.new("RGB", g.size, hex_rgb(s.logo_glow_color)), (int(cx - g.width / 2), int(cy - g.height / 2)), m)
        lg = xform(L["img"], None)
        img.paste(lg, (int(cx - lg.width / 2), int(cy - lg.height / 2)), lg)

    # ----- shapes -----
    @staticmethod
    def _resample(spec: np.ndarray, n: int) -> np.ndarray:
        if n >= len(spec):
            return np.interp(np.linspace(0, len(spec) - 1, n), np.arange(len(spec)), spec)
        edges = np.linspace(0, len(spec), n + 1).astype(int)
        edges[1:] = np.maximum(edges[1:], edges[:-1] + 1)
        return np.add.reduceat(spec, edges[:-1])[:n] / np.diff(edges)[:n]

    def _origin(self, pos: str) -> tuple[float, float]:
        if pos == "logo" and self.logo:
            return self.logo["c"]
        return (self.w / 2, self.h / 2)

    def _bars(self, d: ImageDraw.ImageDraw, i: int):
        s, w, h = self.s, self.w, self.h
        n = max(s.bars_count, 2)
        spec = self.f.spec_at(i)
        if s.bars_mirror:
            half = self._resample(spec, max(n // 2, 1))
            vals = np.concatenate([half[::-1], half])
            n = len(vals)
        else:
            vals = self._resample(spec, n)
        cols = gradient_colors(s.bars_color, s.bars_color2, s.bars_grad, n)
        if s.bars_mirror and s.bars_grad:   # colour by frequency so both halves match
            cols = cols[n // 2:][::-1] + cols[n // 2:]
        a = _alpha(s.bars_opacity)
        tw = w * 0.92
        slot = tw / n
        bw = max(slot * 0.72, 1.0)
        top = s.bars_pos == "top"
        base = h * 0.04 if top else h * 0.96
        H = s.bars_size / 100 * h
        for k in range(n):
            x0 = w * 0.04 + k * slot + (slot - bw) / 2
            ht = max(float(vals[k]) * H, 2.0)
            y0, y1 = (base, base + ht) if top else (base - ht, base)
            d.rectangle((x0, y0, x0 + bw, y1), fill=(*cols[k], a))

    def _ring(self, d: ImageDraw.ImageDraw, i: int):
        s = self.s
        cx, cy = self._origin(s.ring_pos)
        n = max(s.ring_count, 8)
        half = self._resample(self.f.spec_at(i), n // 2)
        vals = np.concatenate([half, half[::-1]])
        n = len(vals)
        r0 = s.ring_size / 100 * self.u
        if s.logo_pulse and self.logo and s.ring_pos == "logo":
            r0 *= 1 + s.logo_pulse_amt / 100 * 0.25 * self.f.level(s.logo_pulse_band, i)
        L = s.ring_height / 100 * self.u
        base = gradient_colors(s.ring_color, s.ring_color2, s.ring_grad, n // 2 + 1)
        cols = base[:n // 2] + base[:n // 2][::-1]
        a = _alpha(s.ring_opacity)
        width = max(int(2 * math.pi * r0 / n * 0.55), 2)
        for k in range(n):
            ang = -math.pi / 2 + 2 * math.pi * k / n
            c, sn = math.cos(ang), math.sin(ang)
            r1 = r0 + max(float(vals[k]) * L, 2.0)
            d.line((cx + c * r0, cy + sn * r0, cx + c * r1, cy + sn * r1), fill=(*cols[k % len(cols)], a), width=width)

    def _wave(self, d: ImageDraw.ImageDraw, i: int):
        s, w, h = self.s, self.w, self.h
        wv = self.f.wave_at(i)
        y0 = {"bottom": 0.82, "middle": 0.5, "top": 0.18}.get(s.wave_pos, 0.5) * h
        amp = s.wave_size / 100 * h / 2
        xs = np.linspace(w * 0.04, w * 0.96, len(wv))
        pts = [(float(x), float(y0 - v * amp)) for x, v in zip(xs, wv)]
        a, width = _alpha(s.wave_opacity), max(int(s.wave_thick * self.k1080), 1)
        if s.wave_grad:
            cols = gradient_colors(s.wave_color, s.wave_color2, True, len(pts))
            for k in range(len(pts) - 1):
                d.line((pts[k], pts[k + 1]), fill=(*cols[k], a), width=width)
        else:
            d.line(pts, fill=(*hex_rgb(s.wave_color), a), width=width, joint="curve")

    def _pgen(self, b: int):
        """Particles spawned by the beat at frame b: seeded, so any frame renders identically."""
        if b not in self._pcache:
            s = self.s
            if len(self._pcache) > 64:
                self._pcache.clear()
            r = np.random.default_rng(b * 2654435761 % 2 ** 32)
            n = max(int(s.parts_count * (0.5 + 0.5 * float(self.f.beat_strength[b]))), 1)
            lo, hi = (-math.pi, 0.0) if s.parts_pos == "bottom" else (0.0, 2 * math.pi)
            ang = r.uniform(lo, hi, n)
            spd = r.uniform(0.12, 0.5, n) * self.u
            sz = r.uniform(0.5, 1.4, n)
            ct = r.random(n)
            ox = r.uniform(0.05, 0.95, n) * self.w
            self._pcache[b] = (ang, spd, sz, ct, ox)
        return self._pcache[b]

    def _parts(self, d: ImageDraw.ImageDraw, i: int):
        s = self.s
        life = 1.2
        bf = self.f.beat_frames
        lo, hi = np.searchsorted(bf, i - int(life * self.fps)), np.searchsorted(bf, i, side="right")
        c1, c2 = hex_rgb(s.parts_color), hex_rgb(s.parts_color2)
        ox0, oy0 = self._origin(s.parts_pos)
        base_a = _alpha(s.parts_opacity)
        for b in bf[lo:hi]:
            age = (i - b) / self.fps
            if age < 0 or age > life:
                continue
            ang, spd, sz, ct, ox = self._pgen(int(b))
            dist = spd * age * (1 - 0.3 * age / life)
            if s.parts_pos == "bottom":
                x, y = ox + np.cos(ang) * dist * 0.3, self.h + np.sin(ang) * dist
            else:
                x, y = ox0 + np.cos(ang) * dist, oy0 + np.sin(ang) * dist + 0.25 * self.u * age * age
            fade = 1 - age / life
            a = int(base_a * fade)
            rad = s.parts_size * self.k1080 * sz * (0.4 + 0.6 * fade)
            for k in range(len(ang)):
                col = lerp_rgb(c1, c2, ct[k]) if s.parts_grad else c1
                d.ellipse((x[k] - rad[k], y[k] - rad[k], x[k] + rad[k], y[k] + rad[k]), fill=(*col, a))

    # ----- compose -----
    def render(self, bg: Image.Image, i: int) -> Image.Image:
        s, f, w, h = self.s, self.f, self.w, self.h
        img = bg
        if s.tint:
            ph = self.tint_phase[min(i, len(self.tint_phase) - 1)]
            hue = (0.55 + 0.03 * (i / self.fps) + 0.6 * ph) % 1.0
            col = tuple(int(v * 255) for v in colorsys.hsv_to_rgb(hue, 0.85, 1.0))
            amt = s.tint_amt / 100 * 0.5 * (0.3 + 0.7 * f.level(s.tint_band, i))
            img = Image.blend(img, Image.new("RGB", (w, h), col), min(amt, 0.8))
        z, dx, dy = 1.0, 0.0, 0.0
        if s.zoom:
            z += s.zoom_amt / 100 * 0.12 * f.level(s.zoom_band, i)
        if s.shake:
            mx = s.shake_amt / 100 * 0.025 * w
            r = np.random.default_rng(i * 7919 + 13).random(2) * 2 - 1
            lv = f.level(s.shake_band, i)
            dx, dy = r[0] * mx * lv, r[1] * mx * lv
            z = max(z, 1 + 2.2 * mx / w)
        if z > 1.0005 or abs(dx) > 0.2 or abs(dy) > 0.2:
            # crop window of size w/z around the (shaken) centre, scaled back up: far faster than an affine transform
            cw, ch = w / z, h / z
            x0, y0 = w / 2 - dx / z - cw / 2, h / 2 - dy / z - ch / 2
            img = img.resize((w, h), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))
        if img is bg:
            img = bg.copy()
        if s.bars or s.ring or s.wave or s.parts:
            ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            d = ImageDraw.Draw(ov)
            if s.wave:
                self._wave(d, i)
            if s.bars:
                self._bars(d, i)
            if s.ring:
                self._ring(d, i)
            if s.parts:
                self._parts(d, i)
            img.paste(ov, (0, 0), ov)
        if self.logo:
            self._draw_logo(img, i)
        if s.rgb:
            sh = int(s.rgb_amt / 100 * 0.012 * w * f.env(i))
            if sh >= 1:
                r, g, b = img.split()
                r2, b2 = Image.new("L", (w, h)), Image.new("L", (w, h))
                r2.paste(r.crop((0, 0, w - sh, h)), (sh, 0))
                r2.paste(r.crop((0, 0, sh, h)), (0, 0))
                b2.paste(b.crop((sh, 0, w, h)), (0, 0))
                b2.paste(b.crop((w - sh, 0, w, h)), (w - sh, 0))
                img = Image.merge("RGB", (r2, g, b2))
        if self.vig is not None:
            k = s.vignette_amt / 100 * (1.0 - 0.65 * f.level(s.vignette_band, i))
            lut = [min(int(v * k), 255) for v in range(256)]
            img = Image.composite(self.solid((0, 0, 0)), img, self.vig.point(lut))
        if self.edge is not None:
            k = s.border_amt / 100 * (0.25 + 0.75 * f.level(s.border_band, i))
            lut = [min(int(v * k), 255) for v in range(256)]
            img = Image.composite(self.solid(hex_rgb(s.border_color)), img, self.edge.point(lut))
        if s.flash:
            k = s.flash_amt / 100 * 0.8 * f.env(i)
            if k > 0.01:
                img = Image.blend(img, self.solid(hex_rgb(s.flash_color)), min(k, 1.0))
        return img


# ---------------- encode / render ----------------
@dataclass
class VizRequest:
    ffmpeg: str
    settings: VizSettings
    w: int
    h: int
    out: str = ""
    audio: str | None = None
    bg: str | None = None
    bg_duration: float | None = None
    ass: str | None = None
    fontsdir: str | None = None
    encoder: str = "libx264"
    fps: int = ff.FPS
    start: float = 0.0
    length: float | None = None      # None -> whole song
    audio_dur: float | None = None
    fast: bool = False               # preview clip: veryfast x264
    clip: object = None              # clips.ClipFx: render [start, start+length] with fades / end card


def _build_clip_encode_cmd(r: VizRequest, length: float) -> list[str]:
    from . import clips
    fx = r.clip
    cmd = [r.ffmpeg, "-y", "-hide_banner", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{r.w}x{r.h}", "-framerate", str(r.fps), "-i", "pipe:0"]
    extra, a_idx, l_idx, k_idx = clips.clip_inputs(r.audio, r.start, length, fx)
    graph = clips.clip_graph(r.start, length, fx, r.ass, r.fontsdir, r.w, r.h, [], l_idx, a_idx, k_idx)
    codec = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"] if r.fast
             else ff._video_codec_args(r.encoder))
    cmd += [*extra, "-filter_complex", graph, "-map", "[v]", *codec]
    cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"] if a_idx is not None else ["-an"]
    return cmd + ["-t", f"{length + max(fx.card, 0.0):.3f}", "-movflags", "+faststart", r.out]


def build_encode_cmd(r: VizRequest, length: float) -> list[str]:
    if r.clip is not None:
        return _build_clip_encode_cmd(r, length)
    vf = []
    if r.ass:
        vf = ([f"setpts=PTS+{r.start:.3f}/TB", ff.ass_filter(r.ass, r.fontsdir), "setpts=PTS-STARTPTS"]
              if r.start > 0 else [ff.ass_filter(r.ass, r.fontsdir)])
    vf.append("format=yuv420p")
    cmd = [r.ffmpeg, "-y", "-hide_banner", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{r.w}x{r.h}", "-framerate", str(r.fps), "-i", "pipe:0"]
    if r.audio:
        cmd += (["-ss", f"{r.start:.3f}"] if r.start > 0 else []) + ["-i", r.audio, "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0:v:0", "-an"]
    codec = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"] if r.fast
             else ff._video_codec_args(r.encoder))
    cmd += ["-vf", ",".join(vf), *codec]
    if r.audio:
        cmd += ["-c:a", "aac", "-b:a", "128k" if r.fast else "192k"]
    return cmd + ["-t", f"{length:.3f}", "-movflags", "+faststart", r.out]


def load_features(r: VizRequest, nframes: int) -> an.Features:
    s = r.settings
    if r.audio:
        a = an.get_analysis(r.ffmpeg, r.audio, r.fps)
    else:
        a = an.Analysis.silent(nframes, r.fps)
    return an.Features(a, s.sensitivity, s.smoothing)


def render_video(r: VizRequest, on_progress=None, cancel: Cancel | None = None) -> tuple[bool, str]:
    cancel = cancel or Cancel()
    length = r.length or r.audio_dur
    if not length:
        return False, "Unknown duration."
    card = max(getattr(r.clip, "card", 0.0), 0.0) if r.clip is not None else 0.0
    n = an.frame_count(length + card, r.fps)    # frames continue under the end card
    i0 = an.frame_index(r.start, r.fps)         # analysis offset: same frame as the full video at r.start
    try:
        feats = load_features(r, i0 + n)
    except (RuntimeError, OSError) as e:
        return False, str(e)
    if cancel.cancelled:
        return False, "Cancelled"
    rend = VizRenderer(r.settings, feats, r.w, r.h, r.fps)
    src = BgSource(r.ffmpeg, r.settings, r.bg, r.w, r.h, r.fps, ff.looped_time(r.start, r.bg_duration), cancel)
    tail: list[str] = []
    try:
        enc = subprocess.Popen(build_encode_cmd(r, length), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, text=False, creationflags=NO_WIN)
    except OSError as e:
        src.close()
        return False, f"Could not start FFmpeg: {e}"
    cancel.add(enc)

    def drain():
        for line in enc.stderr:
            tail.append(line.decode("utf-8", "replace").strip())
            del tail[:-12]
    t = threading.Thread(target=drain, daemon=True)
    t.start()
    broken = []
    fq: queue.Queue = queue.Queue(maxsize=3)

    def writer():          # tobytes + pipe write overlap with composing the next frame
        while True:
            fr = fq.get()
            if fr is None:
                return
            if broken:
                continue
            try:
                enc.stdin.write(fr.tobytes())
            except (BrokenPipeError, OSError, ValueError):
                broken.append(1)
    wt = threading.Thread(target=writer, daemon=True)
    wt.start()
    last_p = -1.0
    try:
        for k in range(n):
            if cancel.cancelled or broken:
                break
            fq.put(rend.render(src.frame(), i0 + k))
            if on_progress and (k + 1) / n - last_p >= 0.002:
                last_p = (k + 1) / n
                on_progress(last_p)
    finally:
        fq.put(None)
        wt.join()
        src.close()
        try:
            enc.stdin.close()
        except OSError:
            pass
    if cancel.cancelled:
        cancel.cancel()
        enc.wait()
        return False, "Cancelled"
    code = enc.wait()
    t.join(2)
    enc.stderr.close()
    if broken or code != 0:
        return False, "\n".join(x for x in tail if x) or "FFmpeg stopped unexpectedly."
    if on_progress:
        on_progress(1.0)
    return True, ""


def render_still(r: VizRequest, t: float, out_png: str, cancel: Cancel | None = None) -> tuple[bool, str]:
    """One frame at time t (visuals only, or with lyrics burned in when r.ass is set)."""
    cancel = cancel or Cancel()
    fps = r.fps
    i = an.frame_index(t, fps)
    try:
        feats = load_features(r, i + 1)
    except (RuntimeError, OSError) as e:
        return False, str(e)
    rend = VizRenderer(r.settings, feats, r.w, r.h, fps)
    src = BgSource(r.ffmpeg, r.settings, r.bg, r.w, r.h, fps, ff.looped_time(t, r.bg_duration), cancel)
    try:
        frame = rend.render(src.frame(), i)
    finally:
        src.close()
    if cancel.cancelled:
        return False, "Cancelled"
    if not r.ass:
        frame.save(out_png)
        return True, ""
    base = str(Path(out_png).with_name("viz_base.png"))
    frame.save(base)
    cmd = ff.build_preview_cmd(r.ffmpeg, base, r.ass, out_png, r.w, r.h, t, None, r.fontsdir)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WIN)
    if p.returncode != 0:
        return False, (p.stderr or "FFmpeg failed").strip()[-400:]
    return True, ""
