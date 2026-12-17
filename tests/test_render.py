"""Render tests: shot planning, FFmpeg command building, and real FFmpeg renders."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import (
    FIXTURES,
    HAVE_FFMPEG,
    TempDirMixin,
    make_project,
    make_synthetic_video,
    make_synthetic_voice,
    make_transcript,
    minimal_channel_yaml,
)

from shorts_auto import render
from shorts_auto.captions import parse_json3
from shorts_auto.config import load_config
from shorts_auto.probe import check_short, format_check_report, measure_loudness, probe_media
from shorts_auto.render import RenderError, build_render_command, plan_shots, render_short

OVERLAY = {
    "spoken_hook": "Six bowlers and still no depth? When will you all learn?",
    "on_screen_hook": "Six bowlers. Zero depth?",
    "stat_line": "6 bowlers and 3 batters needed",
    "question_hook": "When will you all learn?",
    "commentary": "India picked six bowlers and lost their batting depth. Here is why that balance is a problem.",
}


class ShotPlanTests(unittest.TestCase):
    def test_plan_shots_covers_clip_with_3_to_5s_shots(self):
        for dur in (10.0, 14.0, 27.3, 59.9):
            shots = plan_shots(dur)
            self.assertAlmostEqual(shots[0]["start"], 0.0, places=3)
            self.assertAlmostEqual(shots[-1]["end"], dur, places=2)
            for a, b in zip(shots, shots[1:]):
                self.assertAlmostEqual(a["end"], b["start"], places=3)
            for s in shots:
                length = s["end"] - s["start"]
                self.assertGreater(length, 1.5)
                self.assertLessEqual(length, 5.01)
                self.assertIn(s["zoom"], render.ZOOM_PATTERN)
            self.assertGreaterEqual(len(shots), int(dur // 5))

    def test_plan_shots_absorbs_tiny_tail_and_alternates_zoom(self):
        shots = plan_shots(3.6 + 0.5)
        self.assertEqual(len(shots), 1)
        self.assertAlmostEqual(shots[0]["end"], 4.1, places=3)
        shots = plan_shots(30.0)
        zooms = [s["zoom"] for s in shots]
        self.assertTrue(any(z == 1.0 for z in zooms) and any(z > 1.05 for z in zooms))
        # adjacent shots differ in zoom (punch-in changes)
        self.assertTrue(all(abs(a - b) > 1e-6 for a, b in zip(zooms, zooms[1:])))


class CommandTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)
        self.work = self.tmp / "work"
        self.work.mkdir()

    def _cmd(self, **kw):
        args = dict(
            work_dir=self.work, source_name="source.mp4", source_offset=10.0, clip_dur=14.0,
            format_name="stat_card", accent="0xFFC107", layout="blur_frame", render_cfg=self.app.render,
            voice_name=None, intro_voice_name=None, intro_dur=0.0, total_dur=14.0,
        )
        args.update(kw)
        return build_render_command(**args)

    def _filter(self, cmd):
        return cmd[cmd.index("-filter_complex") + 1]

    def test_blur_frame_command_structure(self):
        cmd = self._cmd()
        f = self._filter(cmd)
        self.assertEqual(cmd[0], "ffmpeg")
        # trim offset input then output settings
        self.assertIn("-ss", cmd)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "10.000")
        self.assertIn("libx264", cmd)
        self.assertIn("+faststart", cmd)
        self.assertEqual(cmd[cmd.index("-pix_fmt") + 1], "yuv420p")
        self.assertEqual(cmd[cmd.index("-r") + 1], "30")
        self.assertIn("ass=filename=overlay.ass", f)
        self.assertIn("ass=filename=captions.ass", f)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", f)
        self.assertIn("boxblur=12:2", f)
        self.assertIn("drawbox", f)
        self.assertIn("overlay=x=0:y=596", f)
        self.assertIn("concat=n=", f)
        self.assertEqual(f.count("ass=filename=captions.ass"), 1)
        self.assertEqual(cmd[cmd.index("-map") + 1], "[vout]")
        self.assertIn("-t", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "14.000")

    def test_cover_layout_has_no_panel_overlay(self):
        f = self._filter(self._cmd(layout="cover"))
        self.assertNotIn("boxblur", f)
        self.assertNotIn("drawbox", f)
        self.assertIn("force_original_aspect_ratio=increase", f)
        self.assertIn("crop=1080:1920", f)

    def test_hook_card_with_voice_ducks_original_audio(self):
        with mock.patch("shorts_auto.render.probe_media", return_value={"duration": 2.4}):
            cmd = self._cmd(format_name="hook_card", voice_name="hook_voice.mp3")
        f = self._filter(cmd)
        self.assertIn("hook_voice.mp3", cmd)
        self.assertIn("amix=inputs=2", f)
        self.assertIn("0.22", f)  # ducking level
        self.assertIn("adelay=120|120", f)
        self.assertIn("loudnorm", f)

    def test_commentary_intro_concats_gradient_card(self):
        cmd = self._cmd(format_name="commentary_intro", intro_voice_name="intro_voice.mp3", intro_dur=4.2, total_dur=17.8, overlay_file=None, intro_file="intro.ass")
        f = self._filter(cmd)
        self.assertIn("intro_voice.mp3", cmd)
        self.assertIn("gradients=s=1080x1920", f)
        self.assertIn("ass=filename=intro.ass", f)
        self.assertIn("concat=n=2:v=1:a=1[vout]", f)
        self.assertIn("atrim=0:4.200", f)
        self.assertNotIn("overlay.ass", f)

    def test_crlf_free_freeform_filters(self):
        cmd = self._cmd(format_name="hook_card", voice_name=None)
        f = self._filter(cmd)
        self.assertNotIn("amix", f)
        self.assertIn("[vout]", f)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class RenderIntegrationTests(TempDirMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        cls._shared = tempfile.TemporaryDirectory(prefix="shorts_render_shared_")
        cls.shared = Path(cls._shared.name)
        cls.app = load_config(make_project(cls.shared / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")}))
        cls.video = make_synthetic_video(cls.shared / "source.mp4", duration=16.0, width=1280, height=720)
        cls.voice = make_synthetic_voice(cls.shared / "voice.mp3", duration=1.8)

    @classmethod
    def tearDownClass(cls):
        cls._shared.cleanup()

    def test_render_hook_card_short_with_real_ffmpeg(self):
        tr = parse_json3((FIXTURES / "sample.json3").read_text(encoding="utf-8"), video_id="iiYEKPnGQpU", language="en", source="manual")
        words = tr.words_between(44.0, 58.0, rebase=False)
        words = [type(w)(w.start - 44.0, w.end - 44.0, w.text) for w in words]
        self.assertGreater(len(words), 20)
        out = self.tmp / "render_hook.mp4"
        res = render_short(
            source_path=self.video, source_offset=0.0, duration=14.0, words=words, format_name="hook_card",
            overlay=OVERLAY, output_path=out, work_dir=self.tmp / "work_hook", language="en", accent="0xFFC107",
            layout="blur_frame", voice_path=self.voice, brand="@test", render_cfg=self.app.render,
        )
        self.assertTrue(out.exists())
        self.assertEqual(res["format"], "hook_card")
        self.assertAlmostEqual(res["duration"], 14.0, delta=0.05)
        self.assertGreaterEqual(len(res["shots"]), 3)
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        media = probe_media(out)
        self.assertEqual((media["width"], media["height"]), (1080, 1920))
        self.assertEqual(media["vcodec"], "h264")
        self.assertEqual(media["acodec"], "aac")
        self.assertEqual(media["sample_rate"], 48000)
        self.assertEqual(media["channels"], 2)
        self.assertAlmostEqual(media["duration"], 14.0, delta=0.25)
        self.assertAlmostEqual(media["fps"], 30.0, delta=0.5)
        # karaoke captions + hook card were written into the work dir
        self.assertIn("Dialogue:", (self.tmp / "work_hook" / "captions.ass").read_text(encoding="utf-8-sig"))
        self.assertIn("HookCard", (self.tmp / "work_hook" / "overlay.ass").read_text(encoding="utf-8-sig"))

    def test_commentary_intro_real_render_and_loudness(self):
        words = [type(w)(w.start, w.end, w.text) for w in make_transcript(0.0, 12.0).words]
        out = self.tmp / "render_intro.mp4"
        res = render_short(
            source_path=self.video, source_offset=0.0, duration=12.0, words=words, format_name="commentary_intro",
            overlay=OVERLAY, output_path=out, work_dir=self.tmp / "work_intro", language="en", accent="0x00E5FF",
            layout="blur_frame", intro_voice_path=self.voice, brand="@test", render_cfg=self.app.render,
        )
        self.assertEqual(res["format"], "commentary_intro")
        self.assertGreater(res["intro_duration"], 1.0)
        self.assertAlmostEqual(res["duration"], res["intro_duration"] + 12.0, delta=0.05)
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        qc = check_short(out, max_duration=60, min_duration=8, loudness_target=-14, check_loudness=True)
        self.assertTrue(qc["passed"], format_check_report(qc))
        loud = measure_loudness(out)
        self.assertIsNotNone(loud)
        self.assertLess(abs(loud["integrated_lufs"] + 14.0), 2.0)
        self.assertIn("IntroBrand", (self.tmp / "work_intro" / "intro.ass").read_text(encoding="utf-8-sig"))

    def test_stat_card_cover_layout_and_qc_helpers(self):
        words = [type(w)(w.start, w.end, w.text) for w in make_transcript(0.0, 10.5).words]
        out = self.tmp / "render_stat.mp4"
        res = render_short(
            source_path=self.video, source_offset=1.0, duration=10.5, words=words, format_name="stat_card",
            overlay=OVERLAY, output_path=out, work_dir=self.tmp / "work_stat", language="en", accent="0x7CFF6B",
            layout="cover", brand="@test", render_cfg=self.app.render,
        )
        self.assertEqual(res["format"], "stat_card")
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        media = probe_media(out)
        self.assertEqual((media["width"], media["height"]), (1080, 1920))

    def test_render_rejects_overlong_commentary_intro(self):
        tiny = load_config(make_project(self.tmp / "p", channels={"a.yaml": minimal_channel_yaml("a")}))
        tiny.render["max_duration_sec"] = 12
        with self.assertRaises(RenderError):
            render_short(
                source_path=self.video, source_offset=0.0, duration=12.0, words=[], format_name="commentary_intro",
                overlay=OVERLAY, output_path=self.tmp / "x.mp4", work_dir=self.tmp / "work_x", intro_voice_path=self.voice,
                render_cfg=tiny.render,
            )


if __name__ == "__main__":
    unittest.main()
