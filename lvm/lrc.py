"""LRC parsing (line + enhanced word timestamps) and timeline resolution."""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_LINE_SECONDS = 8.0

_LINE_TS = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
_WORD_TS = re.compile(r"<(\d+):(\d+(?:[.:]\d+)?)>")
_META = re.compile(r"^\[([A-Za-z#][A-Za-z0-9_#-]*):(.*)\]\s*$")


class LrcError(Exception):
    pass


@dataclass
class LrcLine:
    start: float
    text: str
    words: list[tuple[float, str]] | None = None  # (start, text) if enhanced


@dataclass
class Word:
    text: str
    start: float
    end: float


@dataclass
class Event:
    start: float
    end: float
    text: str
    words: list[Word]
    next_text: str = ""


def _secs(m: str, s: str) -> float:
    return int(m) * 60 + float(s.replace(":", "."))


def read_lrc_file(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as e:
        raise LrcError(f"Cannot read lyrics file:\n{path}\n\n{e.strerror or e}") from e
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode("latin-1")


def parse_lrc(text: str) -> list[LrcLine]:
    offset_ms = 0
    out: list[LrcLine] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        stamps = []
        pos = 0
        while (m := _LINE_TS.match(line, pos)):
            stamps.append(_secs(m.group(1), m.group(2)))
            pos = m.end()
        if not stamps:
            meta = _META.match(line)
            if meta and meta.group(1).lower() == "offset":
                try:
                    offset_ms = int(meta.group(2).strip())
                except ValueError:
                    pass
            continue
        body = line[pos:]
        parts = _WORD_TS.split(body)  # [text0, m, s, text1, m, s, ...]
        words: list[tuple[float, str]] | None = None
        if len(parts) > 1:
            words = []
            first = stamps[0]
            if parts[0].strip():
                words.append((first, parts[0]))
            for i in range(1, len(parts), 3):
                t = _secs(parts[i], parts[i + 1])
                seg = parts[i + 2]
                if seg.strip():
                    words.append((t, seg))
            if not words:
                words = None
        plain = re.sub(r"\s+", " ", "".join(w for _, w in words) if words else _WORD_TS.sub("", body)).strip()
        for st in stamps:
            w = None
            if words:
                d = st - stamps[0]
                w = [(t + d, s) for t, s in words]
            out.append(LrcLine(st, plain, w))
    shift = offset_ms / 1000.0  # positive offset = lyrics appear earlier
    for l in out:
        l.start = max(0.0, l.start - shift)
        if l.words:
            l.words = [(max(0.0, t - shift), s) for t, s in l.words]
    out.sort(key=lambda l: l.start)
    if not any(l.text for l in out):
        raise LrcError("No timed lyrics found. Expected lines like [01:23.45] text")
    return out


def check_fits_audio(lines: list[LrcLine], audio_duration: float) -> None:
    last = max(l.start for l in lines if l.text)
    if last >= audio_duration:
        raise LrcError(
            f"Lyrics are longer than the audio: last lyric starts at {last:.1f}s "
            f"but the audio is only {audio_duration:.1f}s long. "
            "Check the [offset:] tag or that you picked the right files."
        )


def _split_words(text: str) -> list[str]:
    toks = text.split()
    if len(toks) == 1 and len(text) > 1 and any(ord(c) > 0x2E80 for c in text):
        toks = list(text)  # CJK: fill per character
        return toks
    return [t + " " for t in toks[:-1]] + toks[-1:]


def resolve(lines: list[LrcLine], audio_duration: float | None = None,
            max_len: float = MAX_LINE_SECONDS) -> list[Event]:
    events: list[Event] = []
    for i, l in enumerate(lines):
        if not l.text:
            continue
        nxt = lines[i + 1].start if i + 1 < len(lines) else float("inf")
        end = min(nxt, l.start + max_len)
        if audio_duration:
            end = min(end, audio_duration)
        if end <= l.start:
            continue
        words: list[Word] = []
        if l.words:
            for j, (ws, wt) in enumerate(l.words):
                we = l.words[j + 1][0] if j + 1 < len(l.words) else end
                ws = min(max(ws, l.start), end)
                we = min(max(we, ws), end)
                words.append(Word(wt, ws, we))
        else:
            toks = _split_words(l.text)
            weights = [max(len(t.strip()), 1) for t in toks]
            total = sum(weights)
            t = l.start
            for tok, wgt in zip(toks, weights):
                d = (end - l.start) * wgt / total
                words.append(Word(tok, t, t + d))
                t += d
        nt = lines[i + 1].text if i + 1 < len(lines) else ""
        events.append(Event(l.start, end, l.text, words, nt))
    return events
