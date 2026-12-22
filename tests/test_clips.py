"""Clips & Shorts: range maths, timing offsets, end card, naming, trim commands, and end-to-end renders."""
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lvm import analysis as an
from lvm import clips
from lvm import ffmpeg as ff
from lvm import vizrender as vr
from lvm import vizsettings as vs
from lvm.ass import generate_ass
from lvm.lrc import Event, Word, parse_lrc, read_lrc_file, resolve
from lvm.presets import BUILTIN

SAMPLE = str(Path(__file__).resolve().parent.parent / "samples" / "sample.lrc")
EXE = ff.find_ffmpeg()


def events(dur=60.0):
    # sample.lrc ([offset:500]): 1.5-5.5, 5.5-10.0 (word timed), 19.5-27.5, 39.5-47.5
    return resolve(parse_lrc(read_lrc_file(SAMPLE)), dur)


def write_wav(path, secs=4.0, freq=220.0):
    t = np.arange(int(an.SR * secs)) / an.SR
    pcm = (np.sin(2 * np.pi * freq * t) * 0.4 * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(an.SR)
        w.writeframes(pcm.tobytes())


class Times(unittest.TestCase):
    def test_parse(self):
        self.assertAlmostEqual(clips.parse_time("01:02.50"), 62.5)
        self.assertAlmostEqual(clips.parse_time("12.3"), 12.3)
        self.assertAlmostEqual(clips.parse_time("1:00:01"), 3601)
        self.assertAlmostEqual(clips.parse_time(" 0:05 "), 5)
        for bad in ("", "abc", "1:75", "-3", "1::2", "1:2:3:4"):
            with self.assertRaises(ValueError, msg=bad):
                clips.parse_time(bad)

    def test_fmt_roundtrip(self):
        self.assertEqual(clips.fmt_time(62.5), "01:02.50")
        self.assertEqual(clips.fmt_time(-1), "00:00.00")
        for t in (0, 1.23, 59.99, 61.07, 754.3):
            self.assertAlmostEqual(clips.parse_time(clips.fmt_time(t)), t, places=2)


class Ticklist(unittest.TestCase):
    def test_single_and_run(self):
        ev = events()
        self.assertEqual(clips.ticks_to_range(ev, [1]), (5.5, 10.0))
        self.assertEqual(clips.ticks_to_range(ev, [0, 1]), (1.5, 10.0))

    def test_non_adjacent_selects_between(self):
        ev = events()
        self.assertEqual(clips.tick_span([3, 1]), [1, 2, 3])
        self.assertEqual(clips.ticks_to_range(ev, [1, 3]), (5.5, 47.5))

    def test_empty_and_out_of_range(self):
        self.assertIsNone(clips.ticks_to_range(events(), []))
        self.assertIsNone(clips.ticks_to_range([], [0]))
        self.assertEqual(clips.tick_span([]), [])


class PaddingSnapping(unittest.TestCase):
    def test_padding(self):
        self.assertEqual(clips.pad_range(5.5, 10.0, 0.5, 0.5), (5.0, 10.5))
        self.assertEqual(clips.pad_range(0.2, 3.0, 0.5, 0.5), (0.0, 3.5))        # never before 0
        self.assertEqual(clips.pad_range(5.0, 9.8, 0.5, 0.5, dur=10.0), (4.5, 10.0))  # never past the song
        self.assertEqual(clips.pad_range(5.0, 6.0, -1, -1), (5.0, 6.0))

    def test_snap_to_nearest_line_end(self):
        ev = events()                                       # line ends: 5.5, 10, 27.5, 47.5
        self.assertEqual(clips.snap_end(ev, 1.5 + 15, 1.5), 10.0)     # 16.5: 10 is nearer than 27.5
        self.assertEqual(clips.snap_end(ev, 1.5 + 30, 1.5), 27.5)
        self.assertEqual(clips.snap_end(ev, 100, 50), 100)            # no line end after start -> unsnapped

    def test_quick_lengths(self):
        ev = events()
        self.assertEqual(clips.quick_range(ev, 1.0, 30, post=0.5), (1.0, 28.0))
        self.assertEqual(clips.quick_range([], 3.0, 15), (3.0, 18.0))           # no lyrics: exact length
        self.assertEqual(clips.quick_range([], 50.0, 30, dur=60.0), (50.0, 60.0))
        self.assertEqual(clips.QUICK_LENGTHS, (15, 30, 60, 90))

    def test_clamp(self):
        self.assertEqual(clips.clamp_range(-2, 5, None), (0.0, 5))
        self.assertEqual(clips.clamp_range(8, 3, 10), (8, 8))
        self.assertEqual(clips.clamp_range(5, 70, 60), (5, 60))


class Naming(unittest.TestCase):
    def test_default_name(self):
        self.assertEqual(clips.clip_filename(r"C:\music\My Song.mp3", 45.2, 75.6), "My Song - clip 0m45s-1m16s.mp4")
        self.assertEqual(clips.clip_filename("a/b/Track.flac", 0, 125), "Track - clip 0m00s-2m05s.mp4")

    def test_unsafe_chars_and_empty(self):
        name = clips.clip_filename('What? "Now": a|b.mp3', 1, 2)
        self.assertFalse(set('<>:"/\\|?*') & set(name.replace(" - clip ", "")))
        self.assertTrue(clips.clip_filename("", 0, 15).startswith("clip - clip "))


class TimingOffsets(unittest.TestCase):
    """The clip must look exactly like the same moment of the full video."""

    def test_lyrics_pts_shift_and_audio_seek(self):
        fx = clips.ClipFx(0.5, 1.0)
        cmd = clips.build_clip_render_cmd("ffmpeg", "a.mp3", "bg.mp4", "l.ass", "o.mp4", 1080, 1920, 12.5, 30.0, fx,
                                          bg_duration=10.0)
        j = " ".join(cmd)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("setpts=PTS+12.500/TB", graph)                 # ASS sees absolute song time
        self.assertLess(graph.index("setpts=PTS+12.500/TB"), graph.index("ass="))
        self.assertLess(graph.index("ass="), graph.index("setpts=PTS-STARTPTS"))
        self.assertIn("-ss 12.500 -t 30.000 -i a.mp3", j)             # audio from the clip start
        self.assertIn("-ss 2.500", j)                                 # looped background: 12.5 % 10
        self.assertEqual(cmd[cmd.index("-t", cmd.index("-filter_complex")) + 1], "30.000")

    def test_fades(self):
        g = clips.clip_graph(10, 20, clips.ClipFx(0.5, 1.0), None, None, 1080, 1920, [], None, 1)
        self.assertIn("fade=t=in:st=0:d=0.500", g)
        self.assertIn("fade=t=out:st=19.000:d=1.000", g)
        self.assertIn("afade=t=in:st=0:d=0.500", g)
        self.assertIn("afade=t=out:st=19.000:d=1.000", g)
        g0 = clips.clip_graph(10, 20, clips.ClipFx(0, 0), None, None, 1080, 1920, [], None, 1)
        self.assertNotIn("fade=", g0)

    def test_end_card_graph(self):
        fx = clips.ClipFx(0.5, 1.0, card=3.0, card_text="Full song on YouTube")
        g = clips.clip_graph(10, 20, fx, "l.ass", None, 1080, 1920, [], 2, 1)
        self.assertIn("enable='gte(t,30.000)'", g)          # dim + logo from the absolute clip end
        self.assertIn("overlay=", g)
        self.assertIn("fade=t=out:st=22.000", g)            # video fades at the end of the card
        self.assertIn("afade=t=out:st=19.000", g)           # music fades at the clip end
        self.assertIn("apad", g)

    def test_viz_encode_cmd_clip(self):
        fx = clips.ClipFx(0.5, 1.0)
        r = vr.VizRequest("ffmpeg", vs.VizSettings(), 1080, 1920, "o.mp4", "a.wav", None, None, "l.ass",
                          start=42.0, length=15.0, clip=fx)
        j = " ".join(vr.build_encode_cmd(r, 15.0))
        self.assertIn("setpts=PTS+42.000/TB", j)
        self.assertIn("-ss 42.000 -t 15.000 -i a.wav", j)
        # without clip the old command is unchanged
        self.assertNotIn("filter_complex", " ".join(vr.build_encode_cmd(replace(r, clip=None), 15.0)))

    def test_analysis_frames_offset(self):
        rng = clips.frame_range(10.0, 2.0, 30)
        self.assertEqual((rng.start, len(rng)), (300, 60))
        self.assertEqual(rng.start, an.frame_index(10.0, 30))

    @unittest.skipUnless(EXE, "ffmpeg not available")
    def test_render_reads_analysis_from_clip_start(self):
        seen = []
        orig = vr.VizRenderer.render

        def spy(self, bg, i):
            seen.append(i)
            return orig(self, bg, i)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"APPDATA": d}), \
                mock.patch.object(vr.VizRenderer, "render", spy):
            audio = Path(d) / "a.wav"
            write_wav(audio, 3.0)
            r = vr.VizRequest(EXE, replace(vs.BUILTIN[0], enabled=True), 160, 90, str(Path(d) / "o.mp4"),
                              str(audio), start=1.0, length=1.0, audio_dur=3.0, fast=True,
                              clip=clips.ClipFx(0.2, 0.2, card=2.0))
            ok, msg = vr.render_video(r)
            self.assertTrue(ok, msg)
        self.assertEqual(seen[0], 30)                           # frame of the full video at 1.0 s
        self.assertEqual(seen, list(range(30, 30 + 90)))        # 1 s clip + 2 s end card, continuous


class MidLine(unittest.TestCase):
    def test_line_in_progress_keeps_original_timing(self):
        ev = events()
        start = 7.0                                   # inside "I've come to talk with you" (5.5-10)
        i = clips.line_at(ev, start)
        self.assertEqual(i, 1)
        self.assertGreater(clips.line_progress(ev[i], start), 0.2)
        ass = generate_ass(clips.trim_events(ev, start + 10), BUILTIN[0], 1080, 1920)
        # the dialogue for that line still starts at its real time (before the clip start), so with the PTS
        # shifted by +start libass draws it mid-fill instead of restarting it at 0
        dl = [l for l in ass.splitlines() if l.startswith("Dialogue") and "come" in l]
        self.assertTrue(dl)
        self.assertTrue(all(clips.parse_time(l.split(",")[1]) < start for l in dl))

    def test_trim_events(self):
        ev = clips.trim_events(events(), 8.0)
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[1].end, 8.0)
        self.assertTrue(all(w.end <= 8.0 and w.start <= 8.0 for w in ev[1].words))
        self.assertEqual(ev[1].start, 5.5)


class EndCard(unittest.TestCase):
    def test_card_added_with_style(self):
        p = BUILTIN[0]
        base = generate_ass(events(), p, 1080, 1920)
        fx = clips.ClipFx(card=3.0, card_text="Full song on YouTube", card_handle="@me")
        out = clips.add_end_card(base, p, 1080, 1920, 20.0, fx)
        head, ev = out.split("[Events]")
        self.assertIn("Style: Card," + p.font, head)
        self.assertIn("Style: CardSub,", head)
        self.assertIn("Dialogue: 2,0:00:20.00,0:00:23.00,Card,", ev)
        self.assertIn("Full song on YouTube", ev)
        self.assertIn("@me", ev)
        self.assertTrue(out.startswith(base.split("[Events]")[0].rstrip("\n")))

    def test_card_without_lyrics_and_disabled(self):
        out = clips.add_end_card(None, BUILTIN[0], 1080, 1920, 5.0, clips.ClipFx(card=2.0, card_text="Hi"))
        self.assertIn("[Events]", out)
        self.assertIn("Hi", out)
        base = clips.blank_ass(100, 100)
        self.assertEqual(clips.add_end_card(base, BUILTIN[0], 100, 100, 5, clips.ClipFx(card=0, card_text="x")), base)
        self.assertEqual(clips.card_seconds(9), 6.0)            # card length 2-6 s
        self.assertEqual(clips.card_seconds(1), 2.0)


class TrimCommands(unittest.TestCase):
    def test_fast_is_stream_copy(self):
        cmd = clips.build_trim_cmd("ffmpeg", "in.mp4", "out.mp4", 5.0, 20.0, "fast")
        j = " ".join(cmd)
        self.assertIn("-ss 5.000 -i in.mp4 -t 15.000", j)
        self.assertIn("-c copy", j)
        self.assertNotIn("-vf", cmd)
        self.assertNotIn("libx264", j)
        with self.assertRaises(ValueError):
            clips.build_trim_cmd("ffmpeg", "in.mp4", "out.mp4", 5, 20, "fast", fade_in=1)
        with self.assertRaises(ValueError):
            clips.build_trim_cmd("ffmpeg", "in.mp4", "out.mp4", 5, 20, "fast", crop=0.5)
        with self.assertRaises(ValueError):
            clips.build_trim_cmd("ffmpeg", "in.mp4", "out.mp4", 20, 5, "fast")

    def test_precise_reencodes_with_encoder(self):
        cmd = clips.build_trim_cmd("ffmpeg", "in.mp4", "out.mp4", 5.0, 20.0, "precise", 0.5, 1.0, 0.25,
                                   encoder="h264_nvenc")
        j = " ".join(cmd)
        self.assertIn("-c:v h264_nvenc", j)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertTrue(vf.startswith("crop="))
        self.assertIn("scale=1080:1920", vf)
        self.assertIn("fade=t=out:st=14.000:d=1.000", vf)
        self.assertIn("afade=t=in:st=0:d=0.500", cmd[cmd.index("-af") + 1])
        self.assertNotIn("-c copy", j)
        cpu = clips.build_trim_cmd("ffmpeg", "in.mp4", "o.mp4", 0, 3, "precise", has_audio=False)
        self.assertIn("libx264", cpu)
        self.assertIn("-an", cpu)
        self.assertNotIn("-vf crop", " ".join(cpu))

    def test_crop_rect(self):
        self.assertEqual(clips.crop_rect(1920, 1080, 0.0), (0.0, 0.0, 607.5, 1080))
        x, y, w, h = clips.crop_rect(1920, 1080, 1.0)
        self.assertAlmostEqual(x + w, 1920)
        self.assertEqual(clips.crop_rect(1080, 1920, 0.5), (0.0, 0.0, 1080, 1920))

    def test_media_info(self):
        err = ("  Duration: 00:01:02.50, start: 0.0\n  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, "
               "1920x1080 [SAR 1:1 DAR 16:9], 30 fps\n  Stream #0:1[0x2](und): Audio: aac, 44100 Hz\n")
        self.assertEqual(clips.parse_media_info(err), {"duration": 62.5, "w": 1920, "h": 1080, "audio": True})


@unittest.skipUnless(EXE, "ffmpeg not available")
class EndToEnd(unittest.TestCase):
    def _frame(self, src, t, png):
        subprocess.run([EXE, "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", src, "-frames:v", "1", png], check=True)
        from PIL import Image
        return np.asarray(Image.open(png).convert("RGB"), np.float32)

    def test_lyric_clip_with_end_card_matches_full_video(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "a.wav"
            write_wav(audio, 12.0)
            bg = Path(d) / "bg.png"
            Image.new("RGB", (64, 64), (30, 60, 90)).save(bg)
            p, w, h = BUILTIN[0], 360, 640
            ev = events(12.0)
            start, length = 7.0, 2.0                               # starts mid-line
            fx = clips.ClipFx(0.0, 0.5, card=2.0, card_text="Full song on YouTube", card_handle="@me")
            ass = Path(d) / "l.ass"
            txt = clips.add_end_card(generate_ass(clips.trim_events(ev, start + length), p, w, h), p, w, h,
                                     start + length, fx)
            ass.write_text(txt, encoding="utf-8-sig")
            out = str(Path(d) / "clip.mp4")
            cmd = clips.build_clip_render_cmd(EXE, str(audio), str(bg), str(ass), out, w, h, start, length, fx)
            ok, msg = ff.Runner().run(cmd)
            self.assertTrue(ok, msg)
            info = clips.probe_media(EXE, out)
            self.assertAlmostEqual(info["duration"], length + fx.card, delta=0.15)
            self.assertEqual((info["w"], info["h"]), (w, h))
            self.assertTrue(info["audio"])
            # first clip frame == the full video's still preview at the clip start (lyric mid-fill, no restart)
            full_ass = Path(d) / "full.ass"
            full_ass.write_text(generate_ass(ev, p, w, h), encoding="utf-8-sig")
            ref = str(Path(d) / "ref.png")
            r = subprocess.run(ff.build_preview_cmd(EXE, str(bg), str(full_ass), ref, w, h, start), capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            a = self._frame(out, 0, str(Path(d) / "c0.png"))
            b = np.asarray(Image.open(ref).convert("RGB"), np.float32)
            self.assertLess(np.abs(a - b).mean(), 4.0)
            # the end card shows text over a dimmed background
            card = self._frame(out, length + 1.0, str(Path(d) / "card.png"))
            self.assertLess(card[:40].mean(), b[:40].mean())       # top strip is dimmed

    def test_trim_fast_and_precise(self):
        with tempfile.TemporaryDirectory() as d:
            src = str(Path(d) / "src.mp4")
            subprocess.run([EXE, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x360:r=30:d=4", "-f", "lavfi",
                            "-i", "sine=f=440:d=4", "-c:v", "libx264", "-g", "30", "-pix_fmt", "yuv420p", "-c:a", "aac",
                            "-shortest", src], check=True)
            fast = str(Path(d) / "fast.mp4")
            ok, msg = ff.Runner().run(clips.build_trim_cmd(EXE, src, fast, 1.0, 2.5, "fast"))
            self.assertTrue(ok, msg)
            fi = clips.probe_media(EXE, fast)
            self.assertEqual((fi["w"], fi["h"]), (640, 360))
            self.assertGreaterEqual(fi["duration"], 1.4)
            prec = str(Path(d) / "precise.mp4")
            ok, msg = ff.Runner().run(clips.build_trim_cmd(EXE, src, prec, 1.0, 2.5, "precise", 0.3, 0.3, 0.5))
            self.assertTrue(ok, msg)
            pi = clips.probe_media(EXE, prec)
            self.assertEqual((pi["w"], pi["h"]), (1080, 1920))
            self.assertAlmostEqual(pi["duration"], 1.5, delta=0.1)
            self.assertTrue(pi["audio"])


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self):
        from lvm.clip_ui import ClipPanel
        seen = []
        p = ClipPanel(lambda s, e: seen.append((s, e)), lambda on: None, lambda: None, lambda: None)
        p.set_duration(60.0)
        p.set_lines(events())
        return p, seen

    def test_ticks_set_padded_range(self):
        from PySide6.QtCore import Qt
        p, seen = self._panel()
        p.lines.item(1).setCheckState(Qt.Checked)
        self.assertEqual((p.start, p.end), (5.0, 10.5))
        p.lines.item(3).setCheckState(Qt.Checked)                     # non-adjacent: 2 is ticked too
        self.assertEqual(p.lines.item(2).checkState(), Qt.Checked)
        self.assertEqual((p.start, p.end), (5.0, 48.0))
        self.assertEqual(seen[-1], (5.0, 48.0))
        p.pad_pre.setValue(0)
        self.assertEqual(p.start, 5.5)

    def test_typed_quick_and_name(self):
        p, _ = self._panel()
        p.set_song(r"C:\m\Song.mp3", r"C:\out")
        p.t_start.setText("00:01.00")
        p.t_end.setText("00:20.00")
        p._typed()
        self.assertEqual((p.start, p.end), (1.0, 20.0))
        self.assertTrue(p.out_path().endswith("Song - clip 0m01s-0m20s.mp4"))
        p.t_start.setText("nonsense")
        p._typed()
        self.assertEqual(p.t_start.text(), "00:01.00")              # reverted
        p._quick(30)
        self.assertEqual((p.start, p.end), (1.0, 28.0))

    def test_no_lyrics_and_state_roundtrip(self):
        from lvm.clip_ui import ClipPanel
        p, _ = self._panel()
        p.set_lines([])
        self.assertTrue(p.lines.isHidden())
        p.card.setChecked(True)
        p.card_text.setText("Out now")
        p.fade_out.setValue(2.0)
        st = p.state()
        q = ClipPanel(lambda *a: None, lambda on: None, lambda: None, lambda: None)
        q.restore(st)
        self.assertEqual(q.state(), st)
        self.assertEqual(q.fx().card, 3.0)
        self.assertEqual(q.fx().card_text, "Out now")


if __name__ == "__main__":
    unittest.main()
