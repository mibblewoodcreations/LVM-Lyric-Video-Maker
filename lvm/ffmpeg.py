"""FFmpeg discovery, command building, and process running (no Qt)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

RESOLUTIONS = {
    "1920x1080 (YouTube)": (1920, 1080),
    "1080x1920 (TikTok / Shorts)": (1080, 1920),
    "1080x1080 (Square)": (1080, 1080),
}
FPS = 30
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ffmpeg() -> str | None:
    cands = []
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).parent / "bin" / "ffmpeg.exe")
        if hasattr(sys, "_MEIPASS"):
            cands.append(Path(sys._MEIPASS) / "bin" / "ffmpeg.exe")
    cands.append(Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe")
    for c in cands:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg")


def escape_filter_path(path: str) -> str:
    """Escape a path for use inside subtitles='...' on Windows."""
    p = str(path).replace("\\", "/")
    p = p.replace("'", "'\\\\\\''")
    return p.replace(":", "\\:")


def ass_filter(ass: str, fontsdir: str | None = None) -> str:
    """ass filter with an optional fontsdir, so rendering never depends on installed fonts."""
    f = f"ass='{escape_filter_path(ass)}'"
    return f + (f":fontsdir='{escape_filter_path(fontsdir)}'" if fontsdir else "")


def bg_kind(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".png", ".jpg", ".jpeg"):
        return "image"
    return "gif" if ext == ".gif" else "video"


def _fill_filter(w: int, h: int) -> str:
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"


def _bg_input(bg: str | None, w: int, h: int, seek: float = 0.0) -> list[str]:
    if not bg:
        return ["-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={FPS}"]
    kind = bg_kind(bg)
    if kind == "image":
        return ["-loop", "1", "-framerate", str(FPS), "-i", bg]
    ss = ["-ss", f"{seek:.3f}"] if seek > 0 else []
    return [*ss, "-stream_loop", "-1", "-i", bg]  # GIF / MP4 looped for the whole song


def looped_time(t: float, bg_duration: float | None) -> float:
    """Position inside a looping background clip at song time t (0 if unknown / still image)."""
    if not bg_duration or bg_duration <= 0 or t <= 0:
        return 0.0
    return t % bg_duration


ENCODERS = {"libx264": "CPU (libx264)", "h264_nvenc": "NVIDIA NVENC"}


def _video_codec_args(encoder: str) -> list[str]:
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"]


def build_render_cmd(ffmpeg: str, audio: str, bg: str, ass: str, out: str,
                     w: int, h: int, duration: float | None = None, encoder: str = "libx264",
                     fontsdir: str | None = None) -> list[str]:
    vf = f"{_fill_filter(w, h)},fps={FPS},{ass_filter(ass, fontsdir)},format=yuv420p"
    cmd = [ffmpeg, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1", *_bg_input(bg, w, h), "-i", audio,
           "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, *_video_codec_args(encoder),
           "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart"]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    return cmd + [out]


def build_preview_cmd(ffmpeg: str, bg: str | None, ass: str, out_png: str,
                      w: int, h: int, t: float, bg_duration: float | None = None,
                      fontsdir: str | None = None) -> list[str]:
    # Seek the background to its looped position for time t, then shift the frame's PTS to t
    # so the subtitle renders exactly as it would at that moment of the render.
    vf = f"{_fill_filter(w, h)},setpts=PTS+{t:.3f}/TB,{ass_filter(ass, fontsdir)},format=rgb24"
    return [ffmpeg, "-y", "-hide_banner", *_bg_input(bg, w, h, looped_time(t, bg_duration)),
            "-vf", vf, "-frames:v", "1", "-update", "1", out_png]


def build_clip_cmd(ffmpeg: str, audio: str | None, bg: str | None, ass: str, out: str, w: int, h: int,
                   start: float, length: float = 5.0, bg_duration: float | None = None,
                   fontsdir: str | None = None) -> list[str]:
    """Short MP4 of [start, start+length] with audio, for the in-app animation preview."""
    vf = (f"{_fill_filter(w, h)},fps={FPS},setpts=PTS+{start:.3f}/TB,{ass_filter(ass, fontsdir)},"
          f"setpts=PTS-STARTPTS,format=yuv420p")
    cmd = [ffmpeg, "-y", "-hide_banner", "-v", "error", *_bg_input(bg, w, h, looped_time(start, bg_duration))]
    if audio:
        cmd += ["-ss", f"{start:.3f}", "-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-map", "0:v:0", "-an"]
    return cmd + ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                  "-t", f"{length:.3f}", "-movflags", "+faststart", out]


_nvenc_cache: dict[str, tuple[bool, str]] = {}


def detect_nvenc(ffmpeg: str) -> tuple[bool, str]:
    """(available, reason). `ffmpeg -encoders` check plus a 1 s test encode; result is cached."""
    if ffmpeg in _nvenc_cache:
        return _nvenc_cache[ffmpeg]
    kw = dict(capture_output=True, text=True, encoding="utf-8", errors="replace",
              creationflags=_NOWIN, timeout=20)
    try:
        enc = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], **kw).stdout
        if "h264_nvenc" not in enc:
            res = (False, "This FFmpeg build has no h264_nvenc encoder.")
        else:
            r = subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-f", "lavfi", "-i",
                                "color=c=black:s=320x240:r=30:d=1", "-c:v", "h264_nvenc", "-f", "null", "-"], **kw)
            last = (r.stderr.strip().splitlines() or ["unknown error"])[-1]
            res = (True, "") if r.returncode == 0 else (False, f"NVENC test encode failed: {last}")
    except (OSError, subprocess.SubprocessError) as e:
        res = (False, f"NVENC detection failed: {e}")
    _nvenc_cache[ffmpeg] = res
    return res


def resolve_encoder(choice: str, nvenc_ok: bool) -> str:
    """choice: 'auto' | 'nvenc' | 'cpu'."""
    if choice == "nvenc" or (choice == "auto" and nvenc_ok):
        return "h264_nvenc"
    return "libx264"


def probe_duration(ffmpeg: str, path: str) -> float | None:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=_NOWIN)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


class Runner:
    """Runs one FFmpeg process, reporting progress 0..1; cancel() kills it."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def run(self, cmd: list[str], duration: float | None = None, on_progress=None) -> tuple[bool, str]:
        tail: list[str] = []
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", creationflags=_NOWIN)
        except OSError as e:
            return False, f"Could not start FFmpeg: {e}"
        if self.cancelled:
            self.proc.kill()
        for line in self.proc.stdout:
            line = line.strip()
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m:
                if duration and on_progress:
                    on_progress(min(int(m[1]) / 1e6 / duration, 1.0))
            elif "=" not in line or line.startswith(("Error", "[")):
                tail = (tail + [line])[-12:]
        code = self.proc.wait()
        if self.cancelled:
            return False, "Cancelled"
        return code == 0, "\n".join(tail)


def thumbnail(ffmpeg: str, src: str, out_png: str, width: int = 192) -> bool:
    r = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", src, "-frames:v", "1", "-vf", f"scale={width}:-2", out_png],
                       capture_output=True, creationflags=_NOWIN, timeout=30)
    return r.returncode == 0 and os.path.isfile(out_png)
