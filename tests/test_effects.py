import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict, fields, replace
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lvm import fonts
from lvm import presets as pr
from lvm.ass import generate_ass
from lvm.ffmpeg import ass_filter, build_clip_cmd, build_preview_cmd, build_render_cmd, escape_filter_path, find_ffmpeg
from lvm.lrc import parse_lrc, read_lrc_file, resolve

SAMPLE = os.path.join(os.path.dirname(__file__), "..", "samples", "sample.lrc")
BS = chr(92)


def dialogues(ass: str, style: str | None = None) -> list[str]:
    return [l for l in ass.splitlines() if l.startswith("Dialogue:") and (style is None or f",{style}," in l)]


def ypos(line: str) -> int:
    return int(re.search(r"pos\(\d+,(\d+)\)", line).group(1))


def base(**kw) -> pr.Preset:
    return replace(pr.Preset(name="t", font="Bebas Neue", size=60, position="bottom"), **kw)


class Layouts(unittest.TestCase):
    def setUp(self):
        self.ev = resolve(parse_lrc(read_lrc_file(SAMPLE)), 60)  # 4 events: 1.5-5.5, 5.5-10, 19.5-27.5, 39.5-47.5

    def gen(self, **kw):
        return generate_ass(self.ev, base(**kw), 1920, 1080)

    def test_single_line_replaced_in_place(self):
        cur = dialogues(self.gen(layout="single"), "Cur")
        self.assertEqual(len(cur), 4)
        self.assertEqual(len(dialogues(self.gen(layout="single"), "Next")), 0)
        self.assertEqual(len({ypos(l) for l in cur}), 1)

    def test_stacked_dims_next_line(self):
        a = self.gen(layout="stacked")
        nxt, cur = dialogues(a, "Next"), dialogues(a, "Cur")
        self.assertEqual(len(nxt), 2)                       # lines followed by a blank / nothing have no "next"
        self.assertTrue(all(ypos(n) > ypos(cur[0]) for n in nxt))  # next sits below (bottom position)
        self.assertIn("Hello", cur[0])
        self.assertIn("I've come", nxt[0])

    def test_classic_karaoke_two_fixed_slots(self):
        cur = dialogues(self.gen(layout="karaoke", enter="none", exit="none"), "Cur")
        self.assertEqual(len(cur), 4)
        ys = [ypos(l) for l in cur]
        self.assertEqual(len(set(ys)), 2)                   # exactly two slots
        self.assertEqual(ys[0], ys[2])                      # alternate top / bottom
        self.assertEqual(ys[1], ys[3])
        self.assertLess(ys[0], ys[1])
        self.assertIn("0:00:00.00,0:00:05.50", cur[0])      # first pair shown before the first word
        self.assertIn("0:00:00.00,0:00:10.00", cur[1])
        self.assertIn("0:00:13.50,0:00:27.50", cur[2])      # waits up to PREROLL, takes the slot line 1 vacated
        # a line is never shown before the previous occupant of its slot has finished
        self.assertGreaterEqual(float(cur[2].split(",")[1].split(":")[2]), 5.5)

    def test_word_pop_reveals_one_word_at_a_time(self):
        cur = dialogues(self.gen(layout="wordpop", enter="none", exit="none"), "Cur")
        first_line = [l for l in cur if "Hello" in l or "darkness" in l]
        self.assertEqual(len(first_line), 5)                # "Hello darkness my old friend" -> 5 growing events
        self.assertNotIn("darkness", first_line[0])
        self.assertIn("Hello", first_line[1])
        self.assertIn("darkness", first_line[1])
        self.assertEqual(len(cur), 5 + 6 + 10 + 2)          # one event per word across all lines
        # the line clears when finished: last slice of line 1 ends at the line end
        self.assertIn(",0:00:05.50,Cur", first_line[-1])

    def test_layouts_never_scroll(self):
        for lay in pr.LAYOUTS:
            a = self.gen(layout=lay, enter="none", exit="none")
            self.assertNotIn(BS + "move", a)

    def test_legacy_show_next_override(self):
        a = generate_ass(self.ev, base(layout="single"), 1920, 1080, show_next=True)
        self.assertEqual(len(dialogues(a, "Next")), 2)


class Effects(unittest.TestCase):
    def setUp(self):
        self.ev = resolve(parse_lrc(read_lrc_file(SAMPLE)), 60)

    def gen(self, **kw):
        return generate_ass(self.ev, base(**kw), 1920, 1080)

    def test_entrance_and_exit_effects(self):
        self.assertIn(BS + "fad(250,250)", self.gen(enter="fade", exit="fade", anim_ms=250))
        up = self.gen(enter="slide_up", exit="none", anim_ms=300)
        self.assertIn(BS + "move(", up)
        self.assertGreater(len(dialogues(up, "Cur")), 4)   # moving phase gets its own event
        self.assertGreater(len(dialogues(self.gen(enter="drop", exit="drop"), "Cur")), 8)  # fall, rebound, settle
        self.assertIn(BS + "fs24" + BS + "t(0,300," + BS + "fs60)", self.gen(enter="zoom", exit="none", anim_ms=300))
        tw = self.gen(enter="typewriter", exit="none", anim_ms=600)
        self.assertIn(BS + "1a&HFF&", tw)
        side = self.gen(enter="slide_side", exit="slide_side")
        self.assertIn(BS + "move(", side)

    def test_slide_duration_follows_slider(self):
        short = dialogues(self.gen(enter="slide_up", exit="none", anim_ms=100), "Cur")[0]
        long_ = dialogues(self.gen(enter="slide_up", exit="none", anim_ms=900), "Cur")[0]
        self.assertIn("0:00:01.60", short)
        self.assertIn("0:00:02.40", long_)

    def test_highlights(self):
        self.assertIn(BS + "kf", self.gen(highlight="smooth"))
        inst = self.gen(highlight="instant")
        self.assertNotIn(BS + "kf", inst)
        self.assertIn("{" + BS + "k", inst)
        self.assertIn(BS + "fscx", self.gen(highlight="pop"))
        self.assertIn(BS + "fscy", self.gen(highlight="bounce"))
        self.assertIn(BS + "blur", self.gen(highlight="glow"))
        self.assertIn(BS + "frz", self.gen(highlight="shake"))
        weak, strong = self.gen(highlight="pop", intensity=0), self.gen(highlight="pop", intensity=100)
        self.assertNotEqual(weak, strong)

    def test_gradient_blends_colours(self):
        a = self.gen(gradient=True, sung="#FF0000", sung2="#0000FF")
        cols = re.findall(r"1c&H([0-9A-F]{6})&", a)
        self.assertGreater(len(set(cols)), 5)
        self.assertEqual(cols[0], "0000FF")                # BGR of first letter: pure red

    def test_text_style(self):
        a = self.gen(uppercase=True, italic=True, bold=False, letter_spacing=3, outline_width=4,
                     shadow=2, shadow_color="#FF0000", shadow_opacity=100, line_spacing=100)
        self.assertIn("HELLO", a)
        style = [l for l in a.splitlines() if l.startswith("Style: Cur")][0].split(",")
        self.assertEqual(style[3], "&H0000D4FF")           # sung colour = karaoke primary
        self.assertEqual(style[6], "&H000000FF")           # shadow colour red, fully opaque
        self.assertEqual((style[7], style[8]), ("0", "-1"))  # bold off, italic on
        self.assertEqual(style[13], "3")                   # letter spacing
        self.assertEqual(style[16], "4")                   # outline
        self.assertEqual(style[17], "2")                   # shadow distance

    def test_line_spacing_moves_second_slot(self):
        tight = dialogues(self.gen(layout="karaoke", line_spacing=80, enter="none", exit="none"), "Cur")
        wide = dialogues(self.gen(layout="karaoke", line_spacing=200, enter="none", exit="none"), "Cur")
        self.assertLess(ypos(tight[1]) - ypos(tight[0]), ypos(wide[1]) - ypos(wide[0]))

    def test_box_events(self):
        off = self.gen(layout="karaoke")
        self.assertEqual(len(dialogues(off, "Box")), 0)
        on = self.gen(layout="karaoke", box=True, box_color="#112233", box_opacity=50, box_padding=22)
        boxes = dialogues(on, "Box")
        self.assertEqual(len(boxes), len(dialogues(on, "Cur")))
        style = [l for l in on.splitlines() if l.startswith("Style: Box")][0].split(",")
        self.assertEqual(style[5], "&H80332211")             # 50% opacity, BGR colour
        self.assertEqual(style[15], "3")                   # BorderStyle 3 = opaque box
        self.assertEqual(style[16], "22")                  # padding
        # boxes are drawn first so they sit under the text
        lines = on.splitlines()
        self.assertLess(lines.index(boxes[-1]), lines.index(dialogues(on, "Cur")[0]))

    def test_every_builtin_preset_generates(self):
        for p in pr.BUILTIN:
            a = generate_ass(self.ev, p, 1080, 1920)
            self.assertTrue(dialogues(a, "Cur"), p.name)
            self.assertNotIn("{}", a)


class Fonts(unittest.TestCase):
    def test_bundled_fonts_and_licences(self):
        self.assertGreaterEqual(len(fonts.BUNDLED), 8)
        for fam, rel in fonts.BUNDLED:
            f = fonts.bundled_dir() / rel
            self.assertTrue(f.is_file(), rel)
            lic = f.parent / "OFL.txt"
            self.assertTrue(lic.is_file(), rel)
            self.assertIn("SIL OPEN FONT LICENSE", lic.read_text(encoding="utf-8", errors="replace").upper())

    def test_path_escaping(self):
        self.assertEqual(escape_filter_path(r"C:\Users\me\fonts"), r"C\:/Users/me/fonts")
        self.assertEqual(escape_filter_path(r"C:\My Fonts\a b"), r"C\:/My Fonts/a b")   # spaces stay literal
        self.assertNotIn(BS + BS, escape_filter_path(r"C:\a\b"))                      # no raw backslashes
        self.assertEqual(escape_filter_path("D:/x'y"), "D\\:/x'" + BS * 3 + "''y")    # close quote, escaped apostrophe, reopen
        f = ass_filter(r"C:\t\l.ass", r"C:\App Data\fonts")
        self.assertEqual(f, r"ass='C\:/t/l.ass':fontsdir='C\:/App Data/fonts'")
        self.assertEqual(ass_filter("x.ass"), "ass='x.ass'")

    def test_fontsdir_in_commands(self):
        d = r"C:\Users\Jo Smith\AppData\Roaming\LyricVideoMaker\fontcache"
        want = r"fontsdir='C\:/Users/Jo Smith/AppData/Roaming/LyricVideoMaker/fontcache'"
        render = " ".join(build_render_cmd("f", "a.mp3", "b.mp4", "x.ass", "o.mp4", 1920, 1080, 10, "libx264", d))
        prev = " ".join(build_preview_cmd("f", None, "x.ass", "o.png", 1920, 1080, 3.0, None, d))
        clip = " ".join(build_clip_cmd("f", "a.mp3", "b.mp4", "x.ass", "o.mp4", 1920, 1080, 12.0, 5.0, 3.0, d))
        for cmd in (render, prev, clip):
            self.assertIn(want, cmd)
            self.assertIn("ass='x.ass'", cmd)
            self.assertNotIn("subtitles=", cmd)
        self.assertIn("-t 5.000", clip)
        self.assertIn("setpts=PTS+12.000/TB", clip)
        self.assertIn("-ss 12.000", clip)                  # audio seek (12 s into a 3 s loop is the loop start)

    def test_flat_font_cache_includes_custom(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("APPDATA")
            os.environ["APPDATA"] = tmp
            try:
                src = tmp + os.sep + "MyFont.ttf"
                shutil.copy(fonts.bundled_dir() / fonts.BUNDLED[0][1], src)
                installed = fonts.install_custom_font(src)
                self.assertEqual(installed.parent, Path(tmp) / "LyricVideoMaker" / "fonts")
                with self.assertRaises(ValueError):
                    fonts.install_custom_font(tmp + os.sep + "x.txt")
                cache = Path(fonts.filter_fonts_dir())
                names = {p.name for p in cache.iterdir()}
                self.assertTrue(all(p.is_file() for p in cache.iterdir()))   # flat: ffmpeg's fontsdir isn't recursive
                self.assertIn("MyFont.ttf", names)
                self.assertEqual(len([n for n in names if n.endswith(".ttf")]), len(fonts.BUNDLED) + 1)
            finally:
                if old is None:
                    os.environ.pop("APPDATA")
                else:
                    os.environ["APPDATA"] = old

    @unittest.skipUnless(find_ffmpeg(), "ffmpeg not available")
    def test_ffmpeg_accepts_awkward_fontsdir(self):
        """Real FFmpeg run: a fonts folder with a space and an apostrophe, bundled font used by name."""
        ev = resolve(parse_lrc(read_lrc_file(SAMPLE)), 60)
        with tempfile.TemporaryDirectory() as tmp:
            fd = Path(tmp) / "Jo's Fonts"
            fd.mkdir()
            shutil.copy(fonts.bundled_dir() / "bebasneue" / "BebasNeue-Regular.ttf", fd)
            ass = Path(tmp) / "l.ass"
            ass.write_text(generate_ass(ev, base(font="Bebas Neue"), 640, 360), encoding="utf-8-sig")
            png = Path(tmp) / "o.png"
            cmd = build_preview_cmd(find_ffmpeg(), None, str(ass), str(png), 640, 360, 3.0, None, str(fd))
            r = subprocess.run([cmd[0], "-v", "warning", *cmd[1:]], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(png.is_file() and png.stat().st_size > 1000)
            self.assertNotIn("fopen failed", r.stderr)


class Presets(unittest.TestCase):
    def test_builtins_grouped(self):
        names = [p.name for p in pr.BUILTIN]
        self.assertEqual(len(names), len(set(names)))
        for old in ("Classic Karaoke", "Neon Glow", "Minimal White", "Bold Pop", "Retro"):
            self.assertIn(old, names)
        new = pr.BUILTIN[5:]
        self.assertEqual(len(new), 10)
        self.assertEqual({p.group for p in pr.BUILTIN}, {"Classic", "Flashy"})
        self.assertEqual(sum(p.group == "Classic" for p in new), 5)
        self.assertTrue(all(p.layout == "karaoke" or p.layout == "stacked" for p in new if p.group == "Classic"))
        self.assertTrue(any(p.layout == "wordpop" for p in new if p.group == "Flashy"))
        bundled = {f for f, _ in fonts.BUNDLED}
        self.assertTrue(all(p.font in bundled for p in new))

    def test_custom_preset_stores_every_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("APPDATA")
            os.environ["APPDATA"] = tmp
            try:
                # change every field away from its default
                ch = {}
                for f in fields(pr.Preset):
                    v = getattr(pr.Preset(), f.name)
                    if f.name == "name":
                        ch[f.name] = "Mine"
                    elif isinstance(v, bool):
                        ch[f.name] = not v
                    elif isinstance(v, int):
                        ch[f.name] = v + 7
                    elif isinstance(v, float):
                        ch[f.name] = v + 1.5
                    elif f.name == "layout":
                        ch[f.name] = "wordpop"
                    elif f.name in ("enter", "exit"):
                        ch[f.name] = "zoom"
                    elif f.name == "highlight":
                        ch[f.name] = "glow"
                    elif f.name == "position":
                        ch[f.name] = "top"
                    elif f.name == "group":
                        ch[f.name] = "Flashy"
                    elif f.name == "font":
                        ch[f.name] = "Anton"
                    else:
                        ch[f.name] = "#123456"
                p = pr.Preset(**ch)
                path = pr.save_preset(p)
                self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), {f.name for f in fields(pr.Preset)})
                (loaded,) = pr.load_user_presets()
                self.assertEqual(asdict(loaded), {**asdict(p), "group": "Custom"})   # user presets live in Custom
            finally:
                if old is None:
                    os.environ.pop("APPDATA")
                else:
                    os.environ["APPDATA"] = old

    def test_old_preset_files_still_load(self):
        old = {"name": "Old", "font": "Arial", "size": 50, "show_next": True, "unknown": 1}
        p = pr.preset_from_dict(old, "Custom")
        self.assertEqual(p.layout, "stacked")              # show_next migrated
        self.assertEqual(p.highlight, "smooth")            # new settings take defaults
        self.assertEqual(p.group, "Custom")
        self.assertEqual(pr.preset_from_dict({"name": "x", "show_next": False}).layout, "single")


if __name__ == "__main__":
    unittest.main()
