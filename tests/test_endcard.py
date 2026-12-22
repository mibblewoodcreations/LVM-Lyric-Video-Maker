"""End card style: independence from the lyric style, layout, staggered entrances, music under the card,
presets, panel round trip, and an end-to-end clip with a custom card."""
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
from lvm import endcard as ec
from lvm import ffmpeg as ff
from lvm.ass import generate_ass
from lvm.lrc import parse_lrc, read_lrc_file, resolve
from lvm.presets import BUILTIN

SAMPLE = str(Path(__file__).resolve().parent.parent / "samples" / "sample.lrc")
EXE = ff.find_ffmpeg()
TEXTS = ("Full song on YouTube", "@channel", "Link in bio")


def custom(**kw):
    return replace(ec.CardStyle(match_lyrics=False), **kw)


def fx_for(style, card=3.0, logo=None, **kw):
    return clips.ClipFx(0.5, 1.0, card, *TEXTS[:2], logo, TEXTS[2], style, **kw)


def dialogues(ass):
    return [l for l in ass.splitlines() if l.startswith("Dialogue")]


class Independence(unittest.TestCase):
    def test_lyric_style_does_not_change_custom_card(self):
        st = custom(main=ec.CardLine(font="Bangers", size=120, color="#00FF00"))
        a = ec.card_ass(st, TEXTS, 1080, 1920, 20, 3)
        p1, p2 = BUILTIN[0], replace(BUILTIN[0], font="Pacifico", size=20, sung="#123456", unsung="#654321")
        ev = resolve(parse_lrc(read_lrc_file(SAMPLE)), 60)
        for p in (p1, p2):
            fx = fx_for(st)
            lyr = generate_ass(ev, p, 1080, 1920)
            self.assertEqual(clips.add_end_card(lyr, p, 1080, 1920, 20, fx), lyr)   # nothing from the lyric style
            with tempfile.TemporaryDirectory() as d:
                out = clips.prepare_fx(fx, 1080, 1920, 17, 3, d)
                self.assertEqual(Path(out.card_ass).read_text(encoding="utf-8-sig"), a)
        self.assertIn("Style: Card_main,Bangers,120,&H0000FF00", a)
        self.assertNotIn("Pacifico", a)

    def test_match_on_follows_lyric_style(self):
        fx = fx_for(ec.CardStyle(match_lyrics=True))
        base = clips.blank_ass(1080, 1920)
        a = clips.add_end_card(base, BUILTIN[0], 1080, 1920, 20, fx)
        b = clips.add_end_card(base, replace(BUILTIN[0], font="Pacifico"), 1080, 1920, 20, fx)
        self.assertNotEqual(a, b)
        self.assertIn("Pacifico", b)
        self.assertIn("Link in bio", a)                    # note line in match mode too
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(clips.prepare_fx(fx, 1080, 1920, 17, 3, d).card_ass)


class Layout(unittest.TestCase):
    def centre(self, st, w=1080, h=1920, logo=False):
        lay = ec.layout(st, TEXTS, w, h, logo)
        top, height = lay["block"]
        return lay, top + height / 2

    def test_position_presets(self):
        for pos, frac in ec.POS_Y.items():
            if pos in ("top", "bottom"):
                continue
            _, c = self.centre(custom(position=pos))
            self.assertAlmostEqual(c, 1920 * frac, delta=1, msg=pos)
        lay, _ = self.centre(custom(position="top"))
        self.assertLess(lay["lines"][0][2], 1920 * 0.25)
        lay, _ = self.centre(custom(position="bottom"))
        self.assertGreater(lay["lines"][-1][2], 1920 * 0.75)

    def test_offsets(self):
        base = ec.layout(custom(), TEXTS, 1080, 1920)["lines"]
        moved = ec.layout(custom(off_x=10, off_y=-5), TEXTS, 1080, 1920)["lines"]
        for (_, x0, y0, _, _), (_, x1, y1, _, _) in zip(base, moved):
            self.assertEqual(x1 - x0, 108)
            self.assertEqual(y1 - y0, -96)

    def test_stays_on_screen(self):
        top, height = ec.layout(custom(position="bottom", off_y=50), TEXTS, 1080, 1920, True)["block"]
        self.assertLessEqual(top + height, 1920)
        self.assertGreaterEqual(top, 0)

    def test_alignment_and_spacing(self):
        left = ec.layout(custom(align="left"), TEXTS, 1080, 1920)["lines"]
        right = ec.layout(custom(align="right"), TEXTS, 1080, 1920)["lines"]
        self.assertEqual({l[3] for l in left}, {4})
        self.assertEqual({l[3] for l in right}, {6})
        self.assertLess(left[0][1], 200)
        self.assertGreater(right[0][1], 880)
        tight = ec.layout(custom(line_spacing=60), TEXTS, 1080, 1920)["lines"]
        wide = ec.layout(custom(line_spacing=200), TEXTS, 1080, 1920)["lines"]
        self.assertGreater(wide[1][2] - wide[0][2], tight[1][2] - tight[0][2])

    def test_logo_above_or_below_and_scaling(self):
        lay = ec.layout(custom(logo_pos="above"), TEXTS, 1080, 1920, True)
        self.assertLess(lay["logo"][1] + lay["logo"][3], lay["lines"][0][2])
        lay = ec.layout(custom(logo_pos="below"), TEXTS, 1080, 1920, True)
        self.assertGreater(lay["logo"][1], lay["lines"][-1][2])
        self.assertIsNone(ec.layout(custom(), TEXTS, 1080, 1920, False)["logo"])
        big = ec.layout(custom(), TEXTS, 1080, 1920)["lines"][0][4]
        small = ec.layout(custom(), TEXTS, 540, 960)["lines"][0][4]
        self.assertEqual(big, 2 * small)

    def test_empty_lines_skipped(self):
        lay = ec.layout(custom(), ("Only main", "", "  "), 1080, 1920)
        self.assertEqual([l[0] for l in lay["lines"]], ["main"])


class Animation(unittest.TestCase):
    def test_stagger_timing(self):
        st = custom(stagger=True, stagger_s=0.3, enter_ms=400)
        self.assertEqual([round(t, 3) for t, _ in ec.entrance_times(st, 3, 10, 3)], [10, 10.3, 10.6])
        self.assertEqual([t for t, _ in ec.entrance_times(replace(st, stagger=False), 3, 10, 3)], [10] * 3)
        ev = dialogues(ec.card_ass(st, TEXTS, 1080, 1920, 10, 3))
        firsts = {}
        for l in ev:
            firsts.setdefault(l.split(",")[3], clips.parse_time(l.split(",")[1]))
        self.assertEqual([firsts["Card_main"], firsts["Card_handle"], firsts["Card_note"]], [10.0, 10.3, 10.6])

    def test_entrances_and_exit(self):
        for kind, tag in (("fade", "\\fad(400,0)"), ("pop", "\\fscx115"), ("slide_up", "\\move("),
                          ("slide_side", "\\move("), ("zoom", "\\fscx170")):
            st = custom(enter_ms=400, main=replace(ec.CardLine(), enter=kind), exit_fade=0.6)
            ev = [l for l in dialogues(ec.card_ass(st, TEXTS[:1], 1080, 1920, 10, 3))]
            self.assertIn(tag, ev[0], kind)
            self.assertIn("\\fad(0,600)", ev[-1])
            self.assertTrue(ev[-1].split(",")[2].startswith("0:00:13.00"))
        st = custom(enter_ms=500, main=replace(ec.CardLine(), enter="typewriter"))
        ev = dialogues(ec.card_ass(st, ("ABCD",), 1080, 1920, 10, 3))
        self.assertEqual(len(ev), 5)                         # 4 reveal steps + hold
        self.assertIn("A{\\alpha&HFF&}BCD", ev[0])
        none = dialogues(ec.card_ass(custom(main=replace(ec.CardLine(), enter="none")), ("X",), 1080, 1920, 10, 3))
        self.assertEqual(len(none), 1)

    def test_idle_motion(self):
        ev = dialogues(ec.card_ass(custom(idle="float", enter_ms=0), ("X",), 1080, 1920, 10, 4))
        self.assertGreater(len(ev), 2)
        ends = [l.split(",")[2] for l in ev]
        starts = [l.split(",")[1] for l in ev]
        self.assertEqual(ends[:-1], starts[1:])               # contiguous segments
        self.assertTrue(all("\\move(" in l for l in ev))
        pulse = dialogues(ec.card_ass(custom(idle="pulse", enter_ms=0), ("X",), 1080, 1920, 10, 4))
        self.assertEqual(len(pulse), 1)
        self.assertIn("\\fscx104", pulse[0])


class MusicUnder(unittest.TestCase):
    def test_default_fades_at_clip_end(self):
        fx = fx_for(custom(music_under=False))
        args, a, _, _ = clips.clip_inputs("a.wav", 10, 20, fx)
        self.assertEqual(args[:4], ["-ss", "10.000", "-t", "20.000"])
        ch = ",".join(clips.audio_chain(20, fx))
        self.assertIn("afade=t=out:st=19.000:d=1.000", ch)
        self.assertIn("apad", ch)

    def test_music_continues_under_card(self):
        fx = fx_for(custom(music_under=True, music_vol=40), card=4.0)
        args, _, _, _ = clips.clip_inputs("a.wav", 10, 20, fx)
        self.assertEqual(args[:4], ["-ss", "10.000", "-t", "24.000"])     # audio continues from the clip end
        ch = clips.audio_chain(20, fx)
        j = ",".join(ch)
        self.assertNotIn("apad", j)
        self.assertNotIn("st=19.000", j)                                  # no fade at the clip end
        self.assertIn("volume='if(lt(t,20.000),1,if(lt(t,20.600),1-0.600*(t-20.000)/0.600,0.400))':eval=frame", j)
        self.assertEqual(ch[-1], "afade=t=out:st=23.000:d=1.000")         # fades out with the card
        # match mode ignores the style's music setting
        m = fx_for(ec.CardStyle(match_lyrics=True, music_under=True))
        self.assertIn("apad", ",".join(clips.audio_chain(20, m)))


class Background(unittest.TestCase):
    def graph(self, **kw):
        fx = fx_for(custom(**kw))
        return clips.clip_graph(10, 20, fx, None, None, 1080, 1920, [], None, 1, 2 if kw.get("bg") in
                                ("gradient", "image") else None)

    def test_kinds(self):
        self.assertIn("drawbox=c=black@0.30:t=fill:enable='gte(t,30.000)'", self.graph(bg="dim", dim=30))
        self.assertIn("boxblur=", self.graph(bg="blur", blur=50))
        self.assertIn("drawbox=c=0x123456@1:t=fill", self.graph(bg="solid", bg_color="#123456"))
        g = self.graph(bg="gradient")
        self.assertIn("[2:v]", g)
        self.assertIn("overlay=eof_action=repeat:enable='gte(t,30.000)'", g)
        g = self.graph(bg="dim", crossfade=0.5)
        self.assertIn("split[m][c]", g)
        self.assertIn("fade=t=in:st=30.000:d=0.500:alpha=1", g)


class Presets(unittest.TestCase):
    def test_builtins(self):
        self.assertEqual([p.name for p in ec.BUILTIN], ["Clean", "Bold Pop", "Neon", "Minimal"])
        self.assertTrue(all(not p.match_lyrics for p in ec.BUILTIN))

    def test_save_load_delete(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"APPDATA": d}):
            p = replace(ec.BUILTIN[1], name="Mine", group="Custom", off_y=7)
            path = ec.save_preset(p)
            self.assertTrue(str(path).startswith(str(Path(d) / "LyricVideoMaker" / "cardpresets")))
            self.assertFalse((Path(d) / "LyricVideoMaker" / "presets").exists())   # not with lyric presets
            got = ec.load_user_presets()
            self.assertEqual(got, [p])
            self.assertIsInstance(got[0].main, ec.CardLine)
            ec.delete_preset("Mine")
            self.assertEqual(ec.load_user_presets(), [])

    def test_apply_keeps_image_and_toggle(self):
        cur = custom(bg_image="C:/x.png", match_lyrics=False)
        out = ec.apply_preset(cur, ec.BUILTIN[2])
        self.assertEqual((out.bg_image, out.match_lyrics, out.name), ("C:/x.png", False, "Neon"))
        self.assertEqual(out.main, ec.BUILTIN[2].main)

    def test_dict_roundtrip_and_unknown_keys(self):
        s = ec.BUILTIN[3]
        self.assertEqual(ec.card_from_dict(ec.card_to_dict(s)), s)
        d = ec.card_to_dict(s)
        d["bogus"] = 1
        d["main"]["bogus"] = 2
        self.assertEqual(ec.card_from_dict(d), s)


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication, QWidget
        cls.app = QApplication.instance() or QApplication([])
        cls.parent = QWidget()

    def test_roundtrip_and_match_lock(self):
        from lvm.card_ui import CardPanel
        p = CardPanel(self.parent, lambda: None)
        p.set_fonts(["Arial", "Bangers", "Monoton"])
        self.assertFalse(p.box.isEnabled())                  # Match lyrics style on by default
        s = replace(ec.BUILTIN[1], match_lyrics=False, name="Custom", group="Custom", off_x=-12)
        p.restore(s)
        self.assertTrue(p.box.isEnabled())
        self.assertEqual(replace(p.style(), name="Custom", group="Custom"), s)
        q = CardPanel(self.parent, lambda: None)
        q.set_fonts(["Arial"])
        q.restore(p.style())
        self.assertEqual(q.style(), p.style())

    def test_preset_selection(self):
        from lvm.card_ui import CardPanel
        p = CardPanel(self.parent, lambda: None)
        p.match.setChecked(False)
        p.ctl["bg_image"].setText("C:/keep.png")
        p.preset.setCurrentIndex(p.preset.findText("Neon"))
        st = p.style()
        self.assertEqual((st.bg, st.idle, st.bg_image), ("solid", "float", "C:/keep.png"))
        self.assertEqual(st.main.font, "Monoton")


def write_wav(path, secs):
    t = np.arange(int(an.SR * secs)) / an.SR
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(an.SR)
        w.writeframes((np.sin(2 * np.pi * 220 * t) * 0.4 * 32767).astype(np.int16).tobytes())


@unittest.skipUnless(EXE, "ffmpeg not available")
class EndToEnd(unittest.TestCase):
    def test_clip_with_custom_card(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "a.wav"
            write_wav(audio, 10)
            bg = Path(d) / "bg.png"
            Image.new("RGB", (64, 64), (20, 120, 40)).save(bg)
            logo = Path(d) / "logo.png"
            Image.new("RGBA", (80, 80), (255, 255, 0, 255)).save(logo)
            w, h = 360, 640
            st = replace(ec.BUILTIN[1], match_lyrics=False, music_under=True, music_vol=50, crossfade=0.3,
                         stagger=True, logo_on=True, logo_pos="above")
            fx = clips.prepare_fx(clips.ClipFx(0.0, 0.5, 2.5, *TEXTS[:2], str(logo), TEXTS[2], st), w, h, 3.0, 1.5, d)
            out = str(Path(d) / "o.mp4")
            ok, msg = ff.Runner().run(clips.build_clip_render_cmd(EXE, str(audio), str(bg), None, out, w, h, 3.0,
                                                                   1.5, fx, fontsdir=None))
            self.assertTrue(ok, msg)
            info = clips.probe_media(EXE, out)
            self.assertAlmostEqual(info["duration"], 4.0, delta=0.15)
            self.assertTrue(info["audio"])
            png = str(Path(d) / "f.png")
            subprocess.run([EXE, "-y", "-v", "error", "-ss", "3.0", "-i", out, "-frames:v", "1", png], check=True)
            img = np.asarray(Image.open(png).convert("RGB"), np.int32)
            # gradient background replaced the green video; the logo sits where the layout put it
            self.assertGreater(abs(img[5, 5] - np.array([20, 120, 40])).sum(), 60)
            x, y, lw, box = ec.layout(st, TEXTS, w, h, True)["logo"]
            px = img[y + box // 2, x + lw // 2]
            self.assertTrue(px[0] > 200 and px[1] > 200 and px[2] < 80, px)
            # music under the card: audio is not silent during the card (default would be silence)
            pcm = subprocess.run([EXE, "-v", "error", "-ss", "2.0", "-t", "1.0", "-i", out, "-f", "s16le", "-ac", "1",
                                  "-"], capture_output=True, check=True).stdout
            rms = np.sqrt(np.mean(np.frombuffer(pcm, np.int16).astype(np.float64) ** 2))
            self.assertGreater(rms, 1000)


if __name__ == "__main__":
    unittest.main()
