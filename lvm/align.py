"""Optional auto-alignment: bring-your-own-key provider (Replicate WhisperX) + lyric word matching."""
from __future__ import annotations

import difflib
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .timing import EditLine, fill_missing

SERVICE = "LyricVideoMaker"
MODEL = "victor-upmeet/whisperx"   # version is looked up when a job runs, never hardcoded
API = "https://api.replicate.com/v1"
PROVIDERS = {"replicate": "Replicate (WhisperX)"}


class AlignError(Exception):
    """kind: no_key | bad_key | offline | provider | timeout | cancelled | storage"""

    def __init__(self, kind: str, msg: str):
        super().__init__(msg)
        self.kind = kind


# ---------------------------------------------------------------- key storage (Windows Credential Manager)
def _keyring():
    try:
        import keyring
        return keyring
    except Exception as e:  # noqa: BLE001
        raise AlignError("storage", "The 'keyring' library is not available, so a key can't be stored securely.") from e


def get_key(provider: str = "replicate") -> str | None:
    try:
        return _keyring().get_password(SERVICE, provider) or None
    except AlignError:
        return None
    except Exception:  # noqa: BLE001 - no usable backend
        return None


def set_key(key: str, provider: str = "replicate") -> None:
    try:
        _keyring().set_password(SERVICE, provider, key.strip())
    except AlignError:
        raise
    except Exception as e:  # noqa: BLE001
        raise AlignError("storage", f"Could not store the key in Windows Credential Manager: {type(e).__name__}") from e


def delete_key(provider: str = "replicate") -> None:
    try:
        _keyring().delete_password(SERVICE, provider)
    except Exception:  # noqa: BLE001 - nothing stored
        pass


# ---------------------------------------------------------------- Replicate
class Replicate:
    name = PROVIDERS["replicate"]
    poll_seconds = 2.0
    timeout_seconds = 15 * 60

    def _send(self, method: str, url: str, key: str, body: bytes | None = None,
              content_type: str | None = None, timeout: float = 60) -> tuple[int, dict]:
        """One HTTP call -> (status, json). Network problems raise AlignError. Tests replace this method."""
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", f"Bearer {key}")
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw, status = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except socket.timeout as e:
            raise AlignError("timeout", "The provider took too long to respond.") from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, socket.timeout):
                raise AlignError("timeout", "The provider took too long to respond.") from e
            raise AlignError("offline", "Could not reach the provider. Check your internet connection.") from e
        except OSError as e:
            raise AlignError("offline", "Could not reach the provider. Check your internet connection.") from e
        try:
            return status, json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            return status, {"detail": raw[:200].decode("utf-8", "replace")}

    def _check(self, status: int, data: dict, what: str) -> dict:
        if status in (401, 403):
            raise AlignError("bad_key", "Replicate rejected the API key. Check it in Settings.")
        if status >= 400:
            raise AlignError("provider", f"Replicate error while {what} ({status}): {data.get('detail') or data.get('title') or 'unknown'}")
        return data

    def test_key(self, key: str) -> str:
        if not key:
            raise AlignError("no_key", "No API key entered.")
        status, data = self._send("GET", f"{API}/account", key, timeout=20)
        data = self._check(status, data, "checking the key")
        return data.get("username") or "ok"

    def align(self, audio_path: str, key: str, language: str | None = None, on_progress=None,
              cancel: threading.Event | None = None) -> list[dict]:
        """Upload, run WhisperX with word alignment, return [{word, start, end}] (song time, seconds)."""
        if not key:
            raise AlignError("no_key", "No API key set.")
        say = on_progress or (lambda *_: None)
        cancel = cancel or threading.Event()

        def stop_check():
            if cancel.is_set():
                raise AlignError("cancelled", "Cancelled.")

        say("Looking up the current WhisperX version…")
        status, data = self._send("GET", f"{API}/models/{MODEL}", key)
        version = (self._check(status, data, "looking up the model").get("latest_version") or {}).get("id")
        if not version:
            raise AlignError("provider", "Replicate returned no version for the WhisperX model.")
        stop_check()
        say("Uploading the song to Replicate…")
        file_url = self._upload(audio_path, key)
        stop_check()
        say("Starting alignment…")
        inp = {"audio_file": file_url, "align_output": True}
        if language:
            inp["language"] = language
        status, data = self._send("POST", f"{API}/predictions", key,
                                  json.dumps({"version": version, "input": inp}).encode(), "application/json")
        pred = self._check(status, data, "starting the job")
        get_url = (pred.get("urls") or {}).get("get") or f"{API}/predictions/{pred.get('id')}"
        cancel_url = (pred.get("urls") or {}).get("cancel")
        deadline = time.monotonic() + self.timeout_seconds
        while pred.get("status") not in ("succeeded", "failed", "canceled"):
            if cancel.is_set():
                if cancel_url:
                    try:
                        self._send("POST", cancel_url, key, b"", timeout=15)
                    except AlignError:
                        pass
                raise AlignError("cancelled", "Cancelled.")
            if time.monotonic() > deadline:
                raise AlignError("timeout", "The alignment job took too long (over 15 minutes).")
            say(f"Aligning… ({pred.get('status', 'starting')})")
            time.sleep(self.poll_seconds)
            status, pred = self._send("GET", get_url, key)
            self._check(status, pred, "checking the job")
        if pred["status"] != "succeeded":
            raise AlignError("provider", f"Replicate job {pred['status']}: {pred.get('error') or 'no details'}")
        words = extract_words(pred.get("output"))
        if not words:
            raise AlignError("provider", "No word timestamps came back (the language may not support alignment).")
        return words

    def _upload(self, path: str, key: str) -> str:
        data = Path(path).read_bytes()
        boundary = uuid.uuid4().hex
        name = Path(path).name.replace('"', "")
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="content"; filename="{name}"\r\n'
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
        status, resp = self._send("POST", f"{API}/files", key, body, f"multipart/form-data; boundary={boundary}",
                                  timeout=300)
        resp = self._check(status, resp, "uploading the audio")
        url = (resp.get("urls") or {}).get("get")
        if not url:
            raise AlignError("provider", "Replicate did not return a file URL for the upload.")
        return url


def extract_words(output) -> list[dict]:
    """Flatten WhisperX output -> [{word, start, end}], skipping words without a timestamp."""
    out = []
    segs = output.get("segments") if isinstance(output, dict) else output
    for seg in segs or []:
        for w in (seg.get("words") or []) if isinstance(seg, dict) else []:
            try:
                out.append({"word": str(w["word"]), "start": float(w["start"]), "end": float(w.get("end", w["start"]))})
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(out, key=lambda w: w["start"])


# ---------------------------------------------------------------- matching
def norm(w: str) -> str:
    return re.sub(r"[\W_]+", "", w.lower())


def match_words(lines: list[EditLine], asr: list[dict], slack: float = 0.3, cutoff: float = 0.72,
                only_missing: bool = True) -> dict[str, int]:
    """Fill EditLine.starts from transcribed words, per line, constrained to the line's time window.

    Lyric words are the truth: transcribed words that match nothing are ignored, lyric words with no
    match get a character-weighted spread inside the line and are flagged for review. Returns counts.
    """
    stats = {"matched": 0, "unmatched": 0}
    for l in lines:
        if not l.editable or (only_missing and l.done):
            continue
        lyr = [norm(t) for t in l.tokens]
        cand = [w for w in asr if l.start - slack <= w["start"] < l.end + slack and norm(w["word"])]
        known = {x for x in lyr if x}
        heard = []
        for w in cand:
            n = norm(w["word"])
            if n not in known:  # misspelled by the recogniser: snap to the closest lyric word if similar enough
                close = difflib.get_close_matches(n, [x for x in lyr if x], n=1, cutoff=cutoff)
                n = close[0] if close else "\0" + n
            heard.append(n)
        sm = difflib.SequenceMatcher(None, lyr, heard, autojunk=False)
        starts: list[float | None] = [None] * len(lyr)
        last = l.start - 1.0
        for a, b, size in sm.get_matching_blocks():
            for k in range(size):
                t = min(max(cand[b + k]["start"], l.start), l.end - 0.01)
                if t > last + 0.005 and lyr[a + k]:
                    starts[a + k] = t
                    last = t
        if starts and starts[0] is not None:
            starts[0] = l.start if starts[0] - l.start < 0.3 else starts[0]
        l.flagged = {i for i, s in enumerate(starts) if s is None}
        l.starts = fill_missing(starts, l.tokens, l.start, l.end)   # unmatched words: character-weighted spread
        stats["matched"] += len(starts) - len(l.flagged)
        stats["unmatched"] += len(l.flagged)
    return stats
