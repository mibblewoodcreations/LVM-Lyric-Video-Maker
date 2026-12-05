"""Timing-editor logic (no Qt): calibration, tap handling, enhanced-LRC writing, sessions, helper audio."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import struct
import wave
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from .lrc import MAX_LINE_SECONDS, LrcLine, _split_words

TAP_MERGE = 0.040        # taps closer than this to the previous one are merged (ignored)
FIRST_TAP_EARLY = 0.15   # first word may be tapped this much before the line start
CAL_BPM = 100
CAL_BEATS = 16
CAL_IGNORE = 4
CAL_MAX_DIST = 0.18      # a tap further than this from every click is an outlier


# ---------------------------------------------------------------- model
@dataclass
class EditLine:
    start: float
    text: str
    tokens: list[str]
    starts: list[float | None]
    end: float = 0.0
    flagged: set[int] = field(default_factory=set)   # words timed by fallback spread (review in orange)

    @property
    def editable(self) -> bool:
        return bool(self.tokens)

    @property
    def done(self) -> bool:
        return self.editable and all(s is not None for s in self.starts)


def build_lines(lrc_lines: list[LrcLine], audio_duration: float | None = None) -> list[EditLine]:
    """One EditLine per LRC line (blank instrumental lines included so they survive saving)."""
    out: list[EditLine] = []
    for i, l in enumerate(lrc_lines):
        nxt = lrc_lines[i + 1].start if i + 1 < len(lrc_lines) else float("inf")
        end = min(nxt, l.start + MAX_LINE_SECONDS)
        if audio_duration:
            end = min(end, audio_duration)
        if l.words:
            toks, starts = [s for _, s in l.words], [t for t, _ in l.words]
        elif l.text:
            toks = _split_words(l.text)
            starts = [None] * len(toks)
        else:
            toks, starts = [], []
        out.append(EditLine(l.start, l.text, toks, starts, max(end, l.start + 0.05)))
    return out


# ---------------------------------------------------------------- calibration / taps
def median_offset(taps: list[float], clicks: list[float], ignore: int = CAL_IGNORE,
                  max_dist: float = CAL_MAX_DIST) -> float | None:
    """Median (tap - nearest click) in seconds over the taps after the first `ignore`; None if unusable."""
    diffs = []
    for t in sorted(taps)[ignore:]:
        c = min(clicks, key=lambda c: abs(c - t))
        if abs(t - c) <= max_dist:
            diffs.append(t - c)
    return median(diffs) if len(diffs) >= 3 else None


def apply_offset(raw: float, offset: float) -> float:
    """Latency calibration: a user who taps `offset` late has it subtracted from every tap."""
    return raw - offset


def add_tap(line_start: float, line_end: float, taps: list[float], raw: float, offset: float,
            nwords: int, lock_start: bool = True) -> tuple[list[float], str]:
    """Register one tap. Returns (new taps, status) with status ok | merged | rejected | full."""
    if len(taps) >= nwords:
        return taps, "full"
    t = apply_offset(raw, offset)
    first = not taps
    if t >= line_end or t < line_start - (FIRST_TAP_EARLY if first else 0.0):
        return taps, "rejected"
    if first:
        t = line_start if lock_start else max(t, line_start)   # a locked line start is never moved
    elif t - taps[-1] < TAP_MERGE:
        return taps, "merged"
    return [*taps, t], "ok"


def fill_missing(starts: list[float | None], tokens: list[str], line_start: float,
                 line_end: float) -> list[float]:
    """Give untimed words a character-weighted spread between their timed neighbours (or the line ends)."""
    n = len(starts)
    out = list(starts)
    w = [max(len(t.strip()), 1) for t in tokens]
    i = 0
    while i < n:
        if out[i] is not None:
            i += 1
            continue
        j = i
        while j < n and out[j] is None:
            j += 1
        first = i - 1 if i > 0 else i               # the timed word before the gap shares the gap's time
        lo = out[i - 1] if i > 0 else line_start
        hi = out[j] if j < n else line_end
        hi = max(hi, lo)
        total = sum(w[first:j])
        acc = 0.0
        for k in range(first, j):
            if out[k] is None:
                out[k] = lo + (hi - lo) * acc / total
            acc += w[k]
        i = j
    return out  # type: ignore[return-value]


# ---------------------------------------------------------------- enhanced LRC
def stamp(t: float) -> str:
    cs = round(max(t, 0) * 100)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{m:02d}:{s:02d}.{cs:02d}"


def write_enhanced_lrc(lines: list[EditLine], meta: list[str] | None = None) -> str:
    out = list(meta or [])
    for l in lines:
        if not l.editable:
            out.append(f"[{stamp(l.start)}]{l.text}")
        elif all(s is None for s in l.starts):
            out.append(f"[{stamp(l.start)}]{l.text}")           # untimed: stays a plain line
        else:
            st = fill_missing(l.starts, l.tokens, l.start, l.end)
            parts = []
            for k, (t, tok) in enumerate(zip(st, l.tokens)):
                if k == len(l.tokens) - 1:
                    tok = tok.rstrip()
                elif not tok.endswith(" "):
                    tok += " "
                parts.append(f"<{stamp(t)}>{tok}")
            out.append(f"[{stamp(l.start)}]" + "".join(parts))
    return "\n".join(out) + "\n"


def meta_lines(original_text: str) -> list[str]:
    """Header tags of the original ([ti:], [ar:] ...) except [offset:], which is baked into the times."""
    keep = []
    for raw in original_text.splitlines():
        s = raw.strip().lstrip("﻿")
        if re.match(r"^\[[A-Za-z#][A-Za-z0-9_#-]*:.*\]\s*$", s) and not s.lower().startswith("[offset"):
            keep.append(s)
    return keep


def timed_path(lrc_path: str) -> str:
    """<name>_timed.lrc beside the original; never the original itself."""
    p = Path(lrc_path)
    out = p.with_name(p.stem + "_timed.lrc")
    n = 2
    while out.resolve() == p.resolve():
        out = p.with_name(f"{p.stem}_timed{n}.lrc")
        n += 1
    return str(out)


# ---------------------------------------------------------------- sessions (autosave)
def sessions_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "LyricVideoMaker" / "sessions"


def session_file(audio: str, lrc: str) -> Path:
    key = hashlib.sha1((os.path.abspath(audio) + "|" + os.path.abspath(lrc)).lower().encode()).hexdigest()[:16]
    return sessions_dir() / f"{key}.json"


def save_session(path: Path, lines: list[EditLine], locked: bool, current: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"locked": locked, "current": current,
            "lines": [{"start": l.start, "starts": l.starts, "flagged": sorted(l.flagged)} for l in lines]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)  # atomic, so a crash mid-write never corrupts the last good copy


def load_session(path: Path, lines: list[EditLine]) -> tuple[bool, int] | None:
    """Apply a saved session onto freshly built lines. None if absent/unusable."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        saved = d["lines"]
        if len(saved) != len(lines) or any(len(s["starts"]) != len(l.tokens) for s, l in zip(saved, lines)):
            return None
        for s, l in zip(saved, lines):
            l.start, l.starts, l.flagged = s["start"], list(s["starts"]), set(s["flagged"])
        return bool(d["locked"]), int(d["current"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------- helper audio
def write_click_track(path: str, bpm: int = CAL_BPM, beats: int = CAL_BEATS, lead: float = 1.5,
                      rate: int = 44100) -> list[float]:
    """Mono WAV of `beats` clicks; returns the click times in seconds."""
    step = 60.0 / bpm
    total = lead + beats * step + 0.5
    buf = [0] * int(total * rate)
    clicks = [lead + i * step for i in range(beats)]
    for c in clicks:
        for k in range(int(0.025 * rate)):
            i = int(c * rate) + k
            buf[i] = int(24000 * math.sin(2 * math.pi * 1500 * k / rate) * (1 - k / (0.025 * rate)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(buf)}h", *buf))
    return clicks


def build_slow_cmd(ffmpeg: str, audio: str, speed: float, out: str) -> list[str]:
    """Pitch-preserving slow-down (atempo) pre-render; atempo accepts 0.5-2.0."""
    return [ffmpeg, "-y", "-hide_banner", "-v", "error", "-i", audio, "-vn", "-filter:a", f"atempo={speed:g}",
            "-ac", "2", "-ar", "44100", out]


def build_pcm_cmd(ffmpeg: str, audio: str, rate: int = 8000) -> list[str]:
    """Whole song as mono 16-bit PCM on stdout, for the waveform view."""
    return [ffmpeg, "-v", "error", "-i", audio, "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]


def build_upload_cmd(ffmpeg: str, audio: str, out: str) -> list[str]:
    """Small mono mp3 for upload (alignment doesn't need full quality)."""
    return [ffmpeg, "-y", "-hide_banner", "-v", "error", "-i", audio, "-vn", "-ac", "1", "-ar", "16000",
            "-b:a", "64k", out]
