import os
import sys
import tempfile
import time
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lvm import analysis as an
from lvm import ffmpeg as ff
from lvm import vizsettings as vs
from lvm import vizrender as vr

FPS = 30


def sine(freq, secs=1.0, amp=0.5):
    t = np.arange(int(an.SR * secs)) / an.SR
    return (np.sin(2 * np.pi * freq * t) * amp * 32767).astype(np.int16)


def click_track(n_clicks=8, gap=0.5, lead=0.5):
    pcm = np.zeros(int(an.SR * (lead + gap * n_clicks + 0.5)), np.float32)
    rng = np.random.default_rng(1)
    pos = []
    for k in range(n_clicks):
        s = int((lead + gap * k) * an.SR)
        pcm[s:s + 110] = rng.uniform(-1, 1, 110) * 0.9
        pos.append(s / an.SR)
    return (pcm * 32767).astype(np.int16), pos


def write_wav(path, pcm, sr=an.SR):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


class BandEnergy(unittest.TestCase):
    def test_bands_pick_the_right_range(self):
        freqs = np.fft.rfftfreq(an.NWIN, 1 / an.SR)
        for hz, want in ((100, "bass"), (1000, "mids"), (5000, "highs")):
            x = sine(hz, 0.2)[:an.NWIN].astype(np.float32) / 32768
            mag = np.abs(np.fft.rfft(x * np.hanning(an.NWIN)))
            e = {k: float(an.band_energy(mag, freqs, lo, hi)) for k, (lo, hi) in an.BAND_HZ.items()}
            self.assertEqual(max(e, key=e.get), want, (hz, e))
            others = [v for k, v in e.items() if k != want]
            self.assertGreater(e[want], 5 * max(others))

    def test_analysis_bands_follow_signal(self):
        a = an.analyse_pcm(np.concatenate([sine(80, 2), sine(4000, 2)]), FPS)
        self.assertEqual(a.n, 120)
        self.assertGreater(a.bass[30], a.highs[30])
        self.assertGreater(a.highs[90], a.bass[90])
        self.assertTrue(((a.loud >= 0) & (a.loud <= 1)).all())

    def test_silence_is_zero(self):
        a = an.analyse_pcm(np.zeros(an.SR * 2, np.int16), FPS)
        self.assertEqual(float(a.loud.max()), 0.0)
        self.assertEqual(float(a.beat.max()), 0.0)


class Beats(unittest.TestCase):
    def test_click_track(self):
        pcm, pos = click_track()
        a = an.analyse_pcm(pcm, FPS)
        found = np.flatnonzero(a.beat) / FPS
        self.assertEqual(len(found), len(pos), found)
        for t, f in zip(pos, found):
            self.assertLess(abs(t - f), 0.1)

    def test_no_beats_in_steady_tone(self):
        a = an.analyse_pcm(sine(200, 4), FPS)
        self.assertLessEqual(int((a.beat > 0).sum()), 1)

    def test_min_gap(self):
        flux = np.zeros(60, np.float32)
        flux[[10, 12, 30]] = 5
        b = an.detect_beats(flux, FPS)
        self.assertEqual(list(np.flatnonzero(b)), [10, 30])


class Smoothing(unittest.TestCase):
    def test_attack_fast_release_slow(self):
        x = np.concatenate([np.zeros(10), np.ones(30), np.zeros(60)]).astype(np.float32)
        y = an.smooth(x, 0.03, 0.4, FPS)
        self.assertGreater(y[14], 0.6)            # punches in within ~4 frames
        self.assertGreater(y[45], 0.3)            # still falling 5 frames after release
        self.assertLess(y[99], 0.05)
        self.assertTrue((np.diff(y[40:]) <= 1e-6).all())  # monotonic fall

    def test_zero_time_constant_is_passthrough(self):
        x = np.random.default_rng(0).random(50).astype(np.float32)
        np.testing.assert_allclose(an.smooth(x, 0, 0, FPS), x, atol=1e-6)

    def test_2d(self):
        y = an.smooth(np.ones((20, 5), np.float32), 0.05, 0.2, FPS)
        self.assertEqual(y.shape, (20, 5))

    def test_features_sensitivity(self):
        a = an.Analysis.silent(30, FPS)
        a.bass[:] = 0.4
        lo, hi = an.Features(a, 50, 0).level("bass", 20), an.Features(a, 200, 0).level("bass", 20)
        self.assertAlmostEqual(lo, 0.2, places=2)
        self.assertGreater(hi, 0.7)


class Cache(unittest.TestCase):
    def test_cache_roundtrip_and_invalidation(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "song.wav"
            write_wav(audio, sine(220, 1.5))
            cache = Path(d) / "cache"
            with mock.patch.object(an, "decode_pcm", wraps=lambda ff_, p: an.np.frombuffer(
                    sine(220, 1.5).tobytes(), dtype=np.int16)) as dec:
                a1 = an.get_analysis("ffmpeg", str(audio), FPS, cache)
                a2 = an.get_analysis("ffmpeg", str(audio), FPS, cache)
                self.assertEqual(dec.call_count, 1)
                self.assertEqual(len(list(cache.glob("*.npz"))), 1)
                np.testing.assert_allclose(a1.bass, a2.bass)
                np.testing.assert_allclose(a1.spec, a2.spec, atol=1 / 255)
                an.get_analysis("ffmpeg", str(audio), 24, cache)          # other fps -> own entry
                self.assertEqual(dec.call_count, 2)
                time.sleep(0.02)
                write_wav(audio, sine(330, 2.0))                           # file changed -> recompute
                os.utime(audio, None)
                an.get_analysis("ffmpeg", str(audio), FPS, cache)
                self.assertEqual(dec.call_count, 3)

    def test_corrupt_cache_recomputed(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "s.wav"
            write_wav(audio, sine(220, 1))
            cache = Path(d) / "c"
            cache.mkdir()
            (cache / f"{an.cache_key(str(audio), FPS)}.npz").write_bytes(b"garbage")
            with mock.patch.object(an, "decode_pcm", return_value=sine(220, 1)) as dec:
                an.get_analysis("ffmpeg", str(audio), FPS, cache)
                self.assertEqual(dec.call_count, 1)

    def test_default_dir_is_under_appdata(self):
        with mock.patch.dict(os.environ, {"APPDATA": "X:\\app"}):
            self.assertEqual(an.analysis_dir(), Path("X:\\app") / "LyricVideoMaker" / "analysis")


class FrameMapping(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(an.frame_count(3.0, 30), 90)
        self.assertEqual(an.frame_count(3.01, 30), 91)
        self.assertEqual(an.frame_count(300.0, 30), 9000)
        self.assertAlmostEqual(an.frame_time(45, 30), 1.5)
        self.assertEqual(an.frame_index(1.5, 30), 45)
        self.assertEqual(an.frame_index(an.frame_time(1234, 30), 30), 1234)
        self.assertEqual(an.frame_index(-1, 30), 0)

    def test_analysis_length_matches_frames(self):
        a = an.analyse_pcm(sine(100, 2.5), FPS)
        self.assertEqual(a.n, an.frame_count(2.5, FPS))


class Presets(unittest.TestCase):
    def test_eight_builtins(self):
        self.assertEqual(len(vs.BUILTIN), 8)
        self.assertEqual(len({p.name for p in vs.BUILTIN}), 8)

    def test_apply_keeps_logo_and_toggle(self):
        cur = vs.VizSettings(enabled=True, logo_path="x.png")
        out = vs.apply_preset(cur, vs.BUILTIN[0])
        self.assertTrue(out.enabled)
        self.assertEqual(out.logo_path, "x.png")
        self.assertEqual(out.name, vs.BUILTIN[0].name)

    def test_save_load_delete(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"APPDATA": d}):
            vs.save_preset(replace(vs.BUILTIN[1], name="Mine", group="Custom"))
            got = vs.load_user_presets()
            self.assertEqual([p.name for p in got], ["Mine"])
            self.assertEqual(got[0].logo_glow_amt, vs.BUILTIN[1].logo_glow_amt)
            vs.delete_preset("Mine")
            self.assertEqual(vs.load_user_presets(), [])

    def test_unknown_keys_ignored(self):
        self.assertEqual(vs.viz_from_dict({"bars": True, "nope": 1}).bars, True)


@unittest.skipUnless(ff.find_ffmpeg(), "ffmpeg not available")
class EndToEnd(unittest.TestCase):
    def test_three_second_clip(self):
        exe = ff.find_ffmpeg()
        from PIL import Image
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"APPDATA": d}):
            pcm, _ = click_track(5, 0.5, 0.3)
            audio = Path(d) / "a.wav"
            write_wav(audio, pcm)
            logo = Path(d) / "logo.png"
            im = Image.new("RGBA", (200, 120), (0, 0, 0, 0))
            for x in range(40, 160):
                for y in range(20, 100):
                    im.putpixel((x, y), (255, 80, 80, 255))
            im.save(logo)
            s = replace(vs.BUILTIN[0], logo_path=str(logo), enabled=True, logo_glow=True, logo_rot=True,
                        logo_shake=True, tint=True, border=True, ring=True, wave=True, parts=True,
                        bars_mirror=False, shake=True)
            out = str(Path(d) / "o.mp4")
            prog = []
            req = vr.VizRequest(exe, s, 640, 360, out, str(audio), None, None, None, None, "libx264",
                                FPS, 0.0, 3.0, 3.0, True)
            ok, msg = vr.render_video(req, prog.append)
            self.assertTrue(ok, msg)
            self.assertAlmostEqual(ff.probe_duration(exe, out), 3.0, delta=0.15)
            self.assertAlmostEqual(prog[-1], 1.0)
            self.assertGreater(os.path.getsize(out), 5000)
            # visuals really present: a bar/ring frame is not a flat colour
            png = str(Path(d) / "s.png")
            ok, msg = vr.render_still(req, 1.0, png)
            self.assertTrue(ok, msg)
            self.assertGreater(len(set(Image.open(png).convert("RGB").resize((64, 36)).get_flattened_data())), 30)

    def test_clip_with_lyrics_and_cancel(self):
        exe = ff.find_ffmpeg()
        from lvm.ass import generate_ass
        from lvm.lrc import parse_lrc, read_lrc_file, resolve
        from lvm.presets import BUILTIN
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"APPDATA": d}):
            audio = Path(d) / "a.wav"
            write_wav(audio, sine(200, 4))
            lines = resolve(parse_lrc(read_lrc_file(os.path.join(os.path.dirname(__file__), "..", "samples", "sample.lrc"))), 4.0)
            ass = Path(d) / "l.ass"
            ass.write_text(generate_ass(lines, BUILTIN[0], 640, 360), encoding="utf-8-sig")
            s = replace(vs.BUILTIN[2], bg_type="solid", enabled=True)
            out = str(Path(d) / "o.mp4")
            req = vr.VizRequest(exe, s, 640, 360, out, str(audio), None, None, str(ass), None, "libx264", FPS,
                                1.0, 2.0, 4.0, True)
            ok, msg = vr.render_video(req)
            self.assertTrue(ok, msg)
            self.assertAlmostEqual(ff.probe_duration(exe, out), 2.0, delta=0.15)
            c = vr.Cancel()
            c.cancel()
            ok, msg = vr.render_video(req, cancel=c)
            self.assertEqual((ok, msg), (False, "Cancelled"))

    def test_encode_cmd_no_audio_no_lyrics(self):
        r = vr.VizRequest("ffmpeg", vs.VizSettings(), 320, 180, "o.mp4", length=1.0)
        cmd = vr.build_encode_cmd(r, 1.0)
        self.assertIn("-an", cmd)
        self.assertNotIn("ass=", " ".join(cmd))


if __name__ == "__main__":
    unittest.main()
