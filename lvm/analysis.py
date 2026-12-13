"""Audio analysis for the visualizer (Qt-free, numpy only).

FFmpeg decodes the song to mono 22.05 kHz PCM; per video frame we compute loudness, bass / mids / highs,
a 96-band log spectrum, a short waveform slice and beat onsets. Results are cached per audio file.
"""
from __future__ import annotations

import hashlib
import math
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SR = 22050
NWIN = 2048          # band / spectrum window
NONSET = 1024        # onset window (tighter in time)
NSPEC = 96
NWAVE = 128
VERSION = 1
BAND_HZ = {"bass": (20.0, 150.0), "mids": (150.0, 2000.0), "highs": (2000.0, 8000.0)}
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- frame <-> time ----------
def frame_time(i: int, fps: float) -> float:
    return i / fps


def frame_index(t: float, fps: float) -> int:
    return max(int(round(t * fps)), 0)


def frame_count(duration: float, fps: float) -> int:
    return max(int(math.ceil(duration * fps - 1e-6)), 0)


# ---------- cache ----------
def analysis_dir() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home())) / "LyricVideoMaker" / "analysis"


def cache_key(path: str, fps: float) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{fps}|{VERSION}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@dataclass
class Analysis:
    loud: np.ndarray      # (n,) 0..1
    bass: np.ndarray
    mids: np.ndarray
    highs: np.ndarray
    spec: np.ndarray      # (n, NSPEC) 0..1
    wave: np.ndarray      # (n, NWAVE) -1..1
    beat: np.ndarray      # (n,) 0 = none, else onset strength 0.35..1
    fps: float

    @property
    def n(self) -> int:
        return len(self.loud)

    @staticmethod
    def silent(n: int, fps: float) -> "Analysis":
        z = np.zeros(n, np.float32)
        return Analysis(z, z.copy(), z.copy(), z.copy(), np.zeros((n, NSPEC), np.float32),
                        np.zeros((n, NWAVE), np.float32), z.copy(), fps)


def _save(path: Path, a: Analysis) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, loud=a.loud, bass=a.bass, mids=a.mids, highs=a.highs,
                        spec=(a.spec * 255).round().astype(np.uint8),
                        wave=(a.wave * 127).round().astype(np.int8), beat=a.beat, fps=np.float64(a.fps))
    os.replace(tmp, path)


def _load(path: Path) -> Analysis | None:
    try:
        with np.load(path) as z:
            return Analysis(z["loud"], z["bass"], z["mids"], z["highs"], z["spec"].astype(np.float32) / 255,
                            z["wave"].astype(np.float32) / 127, z["beat"], float(z["fps"]))
    except (OSError, ValueError, KeyError):
        return None


# ---------- DSP ----------
def decode_pcm(ffmpeg: str, path: str) -> np.ndarray:
    """Whole song as mono int16 at SR (13 MB for 5 minutes)."""
    r = subprocess.run([ffmpeg, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                       capture_output=True, creationflags=_NOWIN)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("FFmpeg could not decode the audio: " + r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout[: len(r.stdout) // 2 * 2], dtype=np.int16)


def band_energy(mag: np.ndarray, freqs: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """RMS magnitude inside [lo, hi) Hz. mag: (bins,) or (frames, bins)."""
    sel = (freqs >= lo) & (freqs < hi)
    if not sel.any():
        return np.zeros(mag.shape[:-1], np.float32)
    return np.sqrt(np.mean(np.square(mag[..., sel]), axis=-1))


def _band_matrix(freqs: np.ndarray, nb: int) -> np.ndarray:
    """(bins, nb) averaging weights for log-spaced bands; sub-bin bands interpolate between two bins."""
    edges = np.geomspace(30.0, 10000.0, nb + 1)
    w = np.zeros((len(freqs), nb), np.float32)
    for k in range(nb):
        sel = np.flatnonzero((freqs >= edges[k]) & (freqs < edges[k + 1]))
        if len(sel):
            w[sel, k] = 1.0 / len(sel)
        else:
            fc = math.sqrt(edges[k] * edges[k + 1])
            j = int(np.clip(np.searchsorted(freqs, fc) - 1, 0, len(freqs) - 2))
            t = (fc - freqs[j]) / (freqs[j + 1] - freqs[j])
            w[j, k], w[j + 1, k] = 1 - t, t
    return w


def _norm_db(x: np.ndarray, lo_pct=5, hi_pct=99) -> np.ndarray:
    """Magnitude -> 0..1 by percentile-scaled dB (robust to song loudness). Silence stays 0."""
    db = 20 * np.log10(np.asarray(x, np.float64) + 1e-9)
    lo, hi = np.percentile(db, lo_pct, axis=0), np.percentile(db, hi_pct, axis=0)
    return np.clip((db - lo) / np.maximum(hi - lo, 6.0), 0, 1).astype(np.float32)


def detect_beats(flux: np.ndarray, fps: float, min_gap: float = 0.18, window: float = 0.6) -> np.ndarray:
    """Peak-pick an onset-strength curve. Returns (n,) with strength 0.35..1 at beat frames, else 0."""
    n = len(flux)
    out = np.zeros(n, np.float32)
    if n < 3 or flux.max() <= 0:
        return out
    f = flux / max(float(np.percentile(flux, 95)), 4.0)   # floor: steady tones / noise never count as beats
    k = max(int(window * fps) | 1, 3)
    thr = 1.5 * np.convolve(f, np.ones(k) / k, mode="same") + 0.25
    gap = max(int(min_gap * fps), 1)
    last = -10 ** 9
    for i in range(1, n - 1):
        lo, hi = max(i - 2, 0), min(i + 3, n)
        if f[i] > thr[i] and flux[i] > 2.0 and f[i] >= f[lo:hi].max():
            if i - last < gap:
                if f[i] > f[last]:
                    out[last] = 0
                else:
                    continue
            out[i] = float(np.clip(f[i] / 2.0, 0.35, 1.0))
            last = i
    return out


def analyse_pcm(pcm: np.ndarray, fps: float, chunk: int = 256) -> Analysis:
    x = np.asarray(pcm, np.float32) / 32768.0
    n = frame_count(len(x) / SR, fps)
    if n == 0:
        return Analysis.silent(0, fps)
    pad = NWIN
    xp = np.pad(x, (pad, pad + NWIN))
    centers = np.round(np.arange(n) * SR / fps).astype(np.int64)
    win, win_o = np.hanning(NWIN).astype(np.float32), np.hanning(NONSET).astype(np.float32)
    freqs, freqs_o = np.fft.rfftfreq(NWIN, 1 / SR), np.fft.rfftfreq(NONSET, 1 / SR)
    wmat = _band_matrix(freqs, NSPEC)
    ob = int(np.searchsorted(freqs_o, 6000))
    off = np.arange(NWIN)
    off_o = np.arange(NONSET)
    rms, bands, spec, wave, lm = (np.zeros(n, np.float32), {k: np.zeros(n, np.float32) for k in BAND_HZ},
                                  np.zeros((n, NSPEC), np.float32), np.zeros((n, NWAVE), np.float32),
                                  np.zeros((n, ob), np.float32))
    for s in range(0, n, chunk):
        c = centers[s:s + chunk] + pad
        seg = xp[(c - NWIN // 2)[:, None] + off]
        rms[s:s + chunk] = np.sqrt(np.mean(seg * seg, axis=1))
        mag = np.abs(np.fft.rfft(seg * win, axis=1)) / (NWIN / 4)
        for k, (lo, hi) in BAND_HZ.items():
            bands[k][s:s + chunk] = band_energy(mag, freqs, lo, hi)
        spec[s:s + chunk] = np.sqrt((mag * mag) @ wmat)
        wave[s:s + chunk] = seg.reshape(len(c), NWAVE, NWIN // NWAVE).mean(axis=2)
        so = xp[(c - NONSET // 2)[:, None] + off_o]
        mo = np.abs(np.fft.rfft(so * win_o, axis=1))[:, :ob] / (NONSET / 4)
        lm[s:s + chunk] = np.log1p(mo * 10)
    flux = np.zeros(n, np.float32)
    flux[1:] = np.maximum(np.diff(lm, axis=0), 0).sum(axis=1)
    peak = float(np.abs(wave).max())
    return Analysis(_norm_db(rms), _norm_db(bands["bass"]), _norm_db(bands["mids"]), _norm_db(bands["highs"]),
                    _norm_db(spec), (wave / peak if peak > 1e-6 else wave).astype(np.float32),
                    detect_beats(flux, fps), fps)


def get_analysis(ffmpeg: str, audio: str, fps: float, cache_dir: Path | None = None) -> Analysis:
    """Cached analysis of an audio file (cache is keyed on path + size + mtime + fps)."""
    folder = Path(cache_dir) if cache_dir else analysis_dir()
    f = folder / f"{cache_key(audio, fps)}.npz"
    if f.is_file():
        a = _load(f)
        if a is not None:
            return a
    a = analyse_pcm(decode_pcm(ffmpeg, audio), fps)
    try:
        _save(f, a)
    except OSError:
        pass  # read-only profile: just recompute next time
    return a


# ---------- smoothing / sensitivity ----------
def smooth(x: np.ndarray, attack: float, release: float, fps: float) -> np.ndarray:
    """One-pole envelope follower with separate attack / release time constants (seconds; 0 = instant).
    Works on (n,) or (n, k). Rises follow the attack, falls follow the release."""
    x = np.asarray(x, np.float32)
    if len(x) == 0:
        return x.copy()
    a = 1.0 if attack <= 0 else 1 - math.exp(-1 / (attack * fps))
    r = 1.0 if release <= 0 else 1 - math.exp(-1 / (release * fps))
    y = np.empty_like(x)
    prev = x[0].copy() if x.ndim > 1 else x[0]
    for i in range(len(x)):
        d = x[i] - prev
        prev = prev + d * np.where(d > 0, a, r)
        y[i] = prev
    return y


class Features:
    """Analysis with sensitivity + smoothing applied; what the renderer reads."""

    def __init__(self, a: Analysis, sensitivity: float = 100, smoothing: float = 50):
        self.fps = a.fps
        g = max(sensitivity, 0) / 100.0
        s = min(max(smoothing, 0), 100) / 100.0
        att, rel = 0.004 + 0.05 * s, 0.04 + 0.45 * s

        def sm(v):
            return smooth(np.clip(v * g, 0, 1), att, rel, a.fps)

        self.levels = {"bass": sm(a.bass), "mids": sm(a.mids), "highs": sm(a.highs), "overall": sm(a.loud)}
        self.spec = smooth(np.clip(a.spec * g, 0, 1), att, rel, a.fps)
        self.wave = np.clip(a.wave * g, -1, 1)
        self.beat_strength = np.clip(a.beat * (0.4 + 0.6 * min(g, 1.5)), 0, 1)
        self.beat_env = smooth(self.beat_strength, 0.0, 0.08 + 0.25 * s, a.fps)
        self.beat_frames = np.flatnonzero(a.beat > 0)
        self.n = a.n

    def _i(self, i: int) -> int:
        return min(max(i, 0), self.n - 1)

    def level(self, band: str, i: int) -> float:
        return float(self.levels[band][self._i(i)]) if self.n else 0.0

    def env(self, i: int) -> float:
        return float(self.beat_env[self._i(i)]) if self.n else 0.0

    def spec_at(self, i: int) -> np.ndarray:
        return self.spec[self._i(i)] if self.n else np.zeros(NSPEC, np.float32)

    def wave_at(self, i: int) -> np.ndarray:
        return self.wave[self._i(i)] if self.n else np.zeros(NWAVE, np.float32)
