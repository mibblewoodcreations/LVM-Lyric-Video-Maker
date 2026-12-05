import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lvm.ass import ass_color, ass_time, generate_ass
from lvm.ffmpeg import (build_preview_cmd, build_render_cmd, escape_filter_path, looped_time,
                        resolve_encoder)
from lvm.lrc import LrcError, check_fits_audio, parse_lrc, read_lrc_file, resolve
from lvm.presets import BUILTIN

SAMPLE = os.path.join(os.path.dirname(__file__), "..", "samples", "sample.lrc")


class Core(unittest.TestCase):
    def setUp(self):
        self.lines = parse_lrc(read_lrc_file(SAMPLE))

    def test_offset_and_metadata(self):
        self.assertAlmostEqual(self.lines[0].start, 1.5)  # 2.0 - 0.5s offset
        self.assertFalse(any("Test Artist" in l.text for l in self.lines))

    def test_enhanced_words(self):
        l = next(l for l in self.lines if l.words)
        self.assertEqual(len(l.words), 6)
        self.assertAlmostEqual(l.words[1][0], 6.0)  # 6.5 - 0.5

    def test_line_timing_weighted_and_capped(self):
        ev = resolve(self.lines)
        first = ev[0]  # ends at next line start (5.5)
        self.assertAlmostEqual(first.end, 5.5)
        self.assertAlmostEqual(sum(w.end - w.start for w in first.words), first.end - first.start)
        long_ = next(e for e in ev if e.text.startswith("Instrumental"))
        self.assertAlmostEqual(long_.end - long_.start, 8.0)  # capped
        w = first.words
        self.assertGreater(w[-1].end - w[-1].start, w[0].end - w[0].start)  # "friend" > "Hello"? chars 6 vs 5

    def test_empty_line_terminates_previous(self):
        ev = resolve(self.lines)
        enh = next(e for e in ev if e.text.startswith("I've"))
        self.assertAlmostEqual(enh.end, 10.0)

    def test_ass(self):
        ev = resolve(self.lines)
        ass = generate_ass(ev, BUILTIN[0], 1920, 1080, show_next=True)
        self.assertIn("PlayResX: 1920", ass)
        self.assertIn("{" + chr(92) + "kf", ass)
        self.assertEqual(sum(l.startswith("Dialogue: 0") for l in ass.splitlines()), 2)  # next-line events
        self.assertIn("Dialogue: 1,0:00:01.50,0:00:05.50,Cur", ass)
        self.assertEqual(ass_color("#FFD400"), "&H0000D4FF")
        self.assertEqual(ass_time(3725.5), "1:02:05.50")

    def test_lyrics_longer_than_audio(self):
        with self.assertRaises(LrcError):
            check_fits_audio(self.lines, 30.0)
        check_fits_audio(self.lines, 60.0)

    def test_bad_lrc(self):
        with self.assertRaises(LrcError):
            parse_lrc("just text\nno stamps")

    def test_escape_and_cmd(self):
        self.assertEqual(escape_filter_path(r"C:\Users\me\a b\x.ass"), r"C\:/Users/me/a b/x.ass")
        cmd = build_render_cmd("ffmpeg", "a.mp3", "bg.gif", r"C:\t\l.ass", "o.mp4", 1920, 1080, 100.0)
        s = " ".join(cmd)
        for needle in ("-stream_loop -1", "-shortest", "libx264", "aac", "yuv420p", r"C\:/t/l.ass",
                       "force_original_aspect_ratio=increase", "crop=1920:1080"):
            self.assertIn(needle, s)
        self.assertIn("setpts=PTS+12.500/TB", " ".join(build_preview_cmd("f", None, "x.ass", "o.png", 10, 10, 12.5)))

    def test_looped_time(self):
        self.assertAlmostEqual(looped_time(7.5, 2.0), 1.5)
        self.assertAlmostEqual(looped_time(4.0, 2.0), 0.0)   # exact multiple wraps to 0
        self.assertAlmostEqual(looped_time(1.2, 2.0), 1.2)   # before first wrap
        self.assertEqual(looped_time(50, None), 0.0)         # unknown / still image
        self.assertEqual(looped_time(50, 0), 0.0)
        self.assertEqual(looped_time(-3, 2.0), 0.0)
        cmd = build_preview_cmd("f", "bg.gif", "x.ass", "o.png", 10, 10, 7.5, 2.0)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "1.500")
        self.assertLess(cmd.index("-ss"), cmd.index("-i"))   # input seek, before the background input

    def test_encoder_choice(self):
        self.assertEqual(resolve_encoder("auto", True), "h264_nvenc")
        self.assertEqual(resolve_encoder("auto", False), "libx264")
        self.assertEqual(resolve_encoder("cpu", True), "libx264")
        self.assertEqual(resolve_encoder("nvenc", True), "h264_nvenc")
        nv = build_render_cmd("f", "a.mp3", "b.gif", "x.ass", "o.mp4", 10, 10, None, "h264_nvenc")
        self.assertIn("h264_nvenc", nv)
        self.assertNotIn("libx264", nv)
        self.assertIn("yuv420p", nv)


if __name__ == "__main__":
    unittest.main()
