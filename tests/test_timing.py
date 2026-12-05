import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lvm import align, timing
from lvm.lrc import parse_lrc, resolve
from lvm.timing import EditLine, add_tap, apply_offset, build_lines, fill_missing, median_offset


def line(text, start=10.0, end=14.0, starts=None):
    toks = [w + " " for w in text.split()[:-1]] + text.split()[-1:]
    return EditLine(start, text, toks, starts or [None] * len(toks), end)


class Calibration(unittest.TestCase):
    def test_median_ignores_first_four_taps(self):
        clicks = [1.5 + i * 0.6 for i in range(16)]
        late = [0.5, 0.4, -0.2, 0.3] + [0.080, 0.090, 0.100, 0.085, 0.120, 0.095, 0.090, 0.082, 0.400, 0.088, 0.091, 0.087]
        taps = [c + d for c, d in zip(clicks, late)]
        off = median_offset(taps, clicks)
        self.assertAlmostEqual(off, 0.090, places=3)   # the wild first taps and the 0.4 outlier don't matter

    def test_too_few_usable_taps(self):
        clicks = [1.0 + i * 0.6 for i in range(16)]
        self.assertIsNone(median_offset([1.1, 1.7, 2.3], clicks))

    def test_click_track(self):
        with tempfile.TemporaryDirectory() as d:
            clicks = timing.write_click_track(os.path.join(d, "c.wav"))
            self.assertEqual(len(clicks), 16)
            self.assertAlmostEqual(clicks[1] - clicks[0], 0.6)   # 100 BPM
            self.assertTrue(os.path.getsize(os.path.join(d, "c.wav")) > 1000)


class Taps(unittest.TestCase):
    def test_offset_subtracted(self):
        self.assertAlmostEqual(apply_offset(10.5, 0.12), 10.38)
        taps, st = add_tap(10.0, 14.0, [10.0], 11.62, 0.12, 4)
        self.assertEqual(st, "ok")
        self.assertAlmostEqual(taps[-1], 11.5)

    def test_reject_outside_window(self):
        self.assertEqual(add_tap(10, 14, [], 9.5, 0, 3)[1], "rejected")      # way before the line
        self.assertEqual(add_tap(10, 14, [10.0], 14.0, 0, 3)[1], "rejected")  # at/after the line end
        self.assertEqual(add_tap(10, 14, [10.0], 9.9, 0, 3)[1], "rejected")   # later words can't be early
        self.assertEqual(add_tap(10, 14, [], 9.9, 0, 3)[1], "ok")             # first word: small early tolerance

    def test_merge_close_taps(self):
        taps, st = add_tap(10, 14, [10.0, 11.0], 11.03, 0, 4)
        self.assertEqual((st, taps), ("merged", [10.0, 11.0]))
        taps, st = add_tap(10, 14, [10.0, 11.0], 11.05, 0, 4)
        self.assertEqual(st, "ok")

    def test_locked_line_start_pins_first_word(self):
        self.assertEqual(add_tap(10, 14, [], 10.08, 0, 3, lock_start=True)[0], [10.0])
        self.assertEqual(add_tap(10, 14, [], 10.08, 0, 3, lock_start=False)[0], [10.08])

    def test_full_line(self):
        self.assertEqual(add_tap(10, 14, [10, 11], 12, 0, 2)[1], "full")


class EnhancedLrc(unittest.TestCase):
    def test_roundtrip(self):
        src = "[ti:Song]\n[offset:500]\n[00:02.00]Hello darkness my friend\n[00:06.00]\n[00:08.00]Plain line\n"
        lines = build_lines(parse_lrc(src), 60)
        self.assertEqual(lines[0].start, 1.5)                     # offset applied on read
        lines[0].starts = [1.5, 2.25, 3.0, 4.1]
        lines[0].flagged = {2}
        out = timing.write_enhanced_lrc(lines, timing.meta_lines(src))
        self.assertIn("[ti:Song]", out)
        self.assertNotIn("offset", out)                           # baked into the times
        self.assertIn("[00:01.50]<00:01.50>Hello <00:02.25>darkness <00:03.00>my <00:04.10>friend", out)
        self.assertIn("[00:05.50]\n", out)                         # blank instrumental line survives
        self.assertIn("[00:07.50]Plain line", out)                 # untimed line stays plain
        back = parse_lrc(out)
        self.assertEqual([w[1] for w in back[0].words], ["Hello ", "darkness ", "my ", "friend"])
        self.assertAlmostEqual(back[0].words[3][0], 4.1)
        ev = resolve(back, 60)
        self.assertAlmostEqual(ev[0].words[1].start, 2.25)

    def test_partial_line_is_filled(self):
        l = line("one two three four", 10, 14, [10.0, None, None, 13.0])
        out = timing.write_enhanced_lrc([l])
        self.assertEqual(out.count("<"), 4)

    def test_timed_path_never_original(self):
        self.assertTrue(timing.timed_path(r"C:\m\song.lrc").endswith("song_timed.lrc"))
        self.assertTrue(timing.timed_path(r"C:\m\song_timed.lrc").endswith("song_timed_timed.lrc"))

    def test_session_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("APPDATA")
            os.environ["APPDATA"] = d
            try:
                lines = [line("a b c"), line("d e", 20, 24)]
                lines[0].starts, lines[0].flagged = [10, 11.1, 12.2], {1}
                f = timing.session_file("a.mp3", "a.lrc")
                timing.save_session(f, lines, False, 1)
                fresh = [line("a b c"), line("d e", 20, 24)]
                self.assertEqual(timing.load_session(f, fresh), (False, 1))
                self.assertEqual((fresh[0].starts, fresh[0].flagged), ([10, 11.1, 12.2], {1}))
                self.assertIsNone(timing.load_session(f, [line("a b")]))   # different lyrics -> ignored
            finally:
                os.environ.pop("APPDATA") if old is None else os.environ.__setitem__("APPDATA", old)


class Matching(unittest.TestCase):
    def asr(self, words):
        return [{"word": w, "start": s, "end": s + 0.3} for w, s in words]

    def test_exact_match_with_extra_and_missing_words(self):
        l = line("hello darkness my old friend", 10, 15)
        heard = self.asr([("Hello,", 10.1), ("uh", 10.6), ("darkness", 11.0), ("old", 12.9), ("friend.", 13.6)])
        stats = align.match_words([l], heard)
        self.assertEqual(l.flagged, {2})                           # "my" never heard
        self.assertAlmostEqual(l.starts[0], 10.0)                  # first word snaps to the locked line start
        self.assertAlmostEqual(l.starts[1], 11.0)
        self.assertAlmostEqual(l.starts[3], 12.9)
        self.assertEqual(stats, {"matched": 4, "unmatched": 1})
        self.assertTrue(11.0 < l.starts[2] < 12.9)                 # fallback spread sits between its neighbours

    def test_misspelled_words_still_match(self):
        l = line("darkness my friend", 10, 14)
        heard = self.asr([("darknes", 10.2), ("my", 11.0), ("frend", 12.0)])
        align.match_words([l], heard)
        self.assertEqual(l.flagged, set())
        self.assertAlmostEqual(l.starts[2], 12.0)

    def test_window_constraint(self):
        a, b = line("hello world", 10, 14), line("hello world", 20, 24)
        heard = self.asr([("hello", 20.5), ("world", 21.5)])      # only inside line b's window
        align.match_words([a, b], heard)
        self.assertEqual(a.flagged, {0, 1})                        # nothing in a's window -> all fallback
        self.assertEqual(b.flagged, set())
        self.assertAlmostEqual(b.starts[1], 21.5)

    def test_all_unmatched_uses_character_weighted_spread(self):
        l = line("aa bbbbbb", 10, 18)                              # weights 2 and 6
        align.match_words([l], [])
        self.assertEqual(l.flagged, {0, 1})
        self.assertAlmostEqual(l.starts[0], 10.0)
        self.assertAlmostEqual(l.starts[1], 12.0)                  # 10 + 8 * 2/8

    def test_fill_missing_between_anchors(self):
        out = fill_missing([10.0, None, None, 16.0], ["a ", "bb ", "bb ", "c"], 10.0, 20.0)
        self.assertEqual(out[0], 10.0)
        self.assertEqual(out[3], 16.0)
        self.assertTrue(10.0 < out[1] < out[2] < 16.0)

    def test_skips_timed_lines_unless_asked(self):
        l = line("a b", 10, 14, [10.0, 12.0])
        align.match_words([l], self.asr([("a", 10), ("b", 13)]))
        self.assertEqual(l.starts, [10.0, 12.0])
        align.match_words([l], self.asr([("a", 10), ("b", 13)]), only_missing=False)
        self.assertEqual(l.starts[1], 13)


class FakeReplicate(align.Replicate):
    """Replicate with the network replaced by a scripted fake."""
    poll_seconds = 0.0

    def __init__(self, fail=None, statuses=("starting", "processing", "succeeded")):
        self.calls, self.fail, self.statuses = [], fail, list(statuses)

    def _send(self, method, url, key, body=None, content_type=None, timeout=60):
        self.calls.append((method, url.replace(align.API, ""), key))
        if self.fail == "offline":
            raise align.AlignError("offline", "no net")
        if self.fail == "badkey" or key == "bad":
            return 401, {"detail": "Unauthenticated"}
        if url.endswith("/account"):
            return 200, {"username": "me"}
        if url.endswith("/models/" + align.MODEL):
            return 200, {"latest_version": {"id": "VER123"}}
        if url.endswith("/files"):
            return 201, {"urls": {"get": "https://files/x.mp3"}}
        if method == "POST" and url.endswith("/predictions"):
            assert json.loads(body)["version"] == "VER123"
            assert json.loads(body)["input"]["align_output"] is True
            return 201, {"id": "p1", "status": "starting", "urls": {"get": align.API + "/predictions/p1",
                                                                  "cancel": align.API + "/predictions/p1/cancel"}}
        if url.endswith("/cancel"):
            return 200, {}
        st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if self.fail == "provider":
            return 200, {"status": "failed", "error": "CUDA OOM"}
        out = {"segments": [{"words": [{"word": "hi", "start": 1.0, "end": 1.2}, {"word": "x"}]}]}
        return 200, {"status": st, "output": out if st == "succeeded" else None}


class Provider(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.audio = os.path.join(self.tmp.name, "a.mp3")
        Path(self.audio).write_bytes(b"x" * 100)

    def tearDown(self):
        self.tmp.cleanup()

    def test_happy_path_resolves_version_at_runtime(self):
        p = FakeReplicate()
        msgs = []
        words = p.align(self.audio, "key", on_progress=msgs.append)
        self.assertEqual(words, [{"word": "hi", "start": 1.0, "end": 1.2}])   # untimed word dropped
        urls = [c[1] for c in p.calls]
        self.assertIn("/models/" + align.MODEL, urls)                         # version looked up, not hardcoded
        self.assertTrue(any("Uploading" in m for m in msgs))

    def test_errors(self):
        for fail, kind in (("offline", "offline"), ("badkey", "bad_key"), ("provider", "provider")):
            with self.assertRaises(align.AlignError) as c:
                FakeReplicate(fail=fail).align(self.audio, "key")
            self.assertEqual(c.exception.kind, kind, fail)
        with self.assertRaises(align.AlignError) as c:
            FakeReplicate().align(self.audio, "")
        self.assertEqual(c.exception.kind, "no_key")

    def test_timeout(self):
        p = FakeReplicate(statuses=("processing",))
        p.timeout_seconds = -1
        with self.assertRaises(align.AlignError) as c:
            p.align(self.audio, "key")
        self.assertEqual(c.exception.kind, "timeout")

    def test_cancel(self):
        ev = threading.Event()
        ev.set()
        p = FakeReplicate()
        with self.assertRaises(align.AlignError) as c:
            p.align(self.audio, "key", cancel=ev)
        self.assertEqual(c.exception.kind, "cancelled")

    def test_key_test(self):
        self.assertEqual(FakeReplicate().test_key("good"), "me")
        with self.assertRaises(align.AlignError) as c:
            FakeReplicate().test_key("bad")
        self.assertEqual(c.exception.kind, "bad_key")
        with self.assertRaises(align.AlignError):
            FakeReplicate().test_key("")

    def test_key_never_in_error_text(self):
        try:
            FakeReplicate(fail="provider").align(self.audio, "SECRET-KEY-123")
        except align.AlignError as e:
            self.assertNotIn("SECRET-KEY-123", str(e))


if __name__ == "__main__":
    unittest.main()
