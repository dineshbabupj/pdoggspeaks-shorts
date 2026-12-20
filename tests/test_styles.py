"""Tests for the visual edit-style library, rotation, fonts and pipeline wiring."""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import (
    FIXTURES,
    HAVE_FFMPEG,
    TempDirMixin,
    default_pipeline_llm,
    make_project,
    make_synthetic_video,
    minimal_channel_yaml,
)

from shorts_auto import ass as assmod
from shorts_auto import cli, dashboard, metadata, poster, render, styles
from shorts_auto.captions import parse_json3
from shorts_auto.config import AttrDict, load_config, validate_config
from shorts_auto.db import DB
from shorts_auto.pipeline import Pipeline
from shorts_auto.probe import format_check_report, probe_media
from shorts_auto.transcript import Word

UTC = timezone.utc
REAL_TR = parse_json3(
    (FIXTURES / "sample.json3").read_text(encoding="utf-8"),
    video_id="iiYEKPnGQpU",
    language="en",
    source="manual",
)
MAIN_CHANNEL_ID = "UCalpha00000000000000000"

OVERLAY = {
    "spoken_hook": "Six bowlers and still no depth? When will you all learn?",
    "on_screen_hook": "Six bowlers. Zero depth?",
    "stat_line": "6 bowlers and 3 batters needed",
    "question_hook": "When will you all learn?",
    "commentary": "India picked six bowlers and lost their batting depth.",
    "pull_quote": "Six bowlers and still no depth?",
}

SAMPLE_WORDS = [
    Word(0.0, 0.4, "India"), Word(0.4, 0.8, "picked"), Word(0.8, 1.2, "six"),
    Word(1.2, 1.6, "bowlers"), Word(1.8, 2.3, "but"), Word(2.3, 2.8, "lost"),
    Word(2.8, 3.4, "batting"), Word(3.4, 4.0, "depth"),
]


def style_channel_yaml(name: str = "alpha", styles_block: str = "") -> str:
    return minimal_channel_yaml(name, MAIN_CHANNEL_ID, extra=styles_block)


class StyleRegistryTests(TempDirMixin, unittest.TestCase):
    def test_at_least_three_named_styles_with_required_spec_fields(self):
        names = styles.style_names()
        self.assertGreaterEqual(len(names), 3)
        for expected in ("news_clean", "behindwoods_quote", "gallata_headline", "podcast_highlight", "arasiyal_poster"):
            self.assertIn(expected, names)
        self.assertEqual(styles.get_style(None)["label"].lower().startswith("news clean"), True)
        self.assertEqual(styles.get_style("")["label"], styles.get_style("news_clean")["label"])
        for name in names:
            spec = styles.get_style(name)
            self.assertIn("caption", spec)
            self.assertIn("framing_bars", spec)
            self.assertIn("zoom", spec)
            self.assertIn("transition", spec)
            self.assertIn("overlays", spec)
            self.assertIn("audio", spec)
            cap = spec["caption"]
            for key in ("font_size_panel", "font_size_cover", "margin_v_panel", "outline_colour", "max_chars"):
                self.assertIn(key, cap, f"{name}: missing caption.{key}")
            trans = spec["transition"]["type"]
            self.assertIn(trans, ("cut", "dip_black", "flash_white"))
            aud = spec["audio"]
            self.assertEqual(aud["lufs"], -14.0)
            self.assertEqual(aud["true_peak_db"], -1.5)
            self.assertEqual(aud["lra"], 11)

    def test_unknown_style_raises_value_error(self):
        with self.assertRaises(ValueError):
            styles.get_style("does_not_exist")
        with self.assertRaises(ValueError):
            styles.resolve_style(AttrDict({"name": "x"}), None, override="nope")

    def test_copy_spec_is_deep_copy(self):
        one = styles.copy_spec("gallata_headline")
        one["caption"]["font_size_panel"] = 1
        one["zoom"]["pattern"].append(9.0)
        two = styles.copy_spec("gallata_headline")
        self.assertNotEqual(two["caption"]["font_size_panel"], 1)
        self.assertNotIn(9.0, two["zoom"]["pattern"])

    def test_bundled_tamil_font_and_licence_shipped(self):
        self.assertTrue(styles.BUNDLED_TAMIL_FONT.is_file())
        self.assertGreater(styles.BUNDLED_TAMIL_FONT.stat().st_size, 10_000)
        self.assertEqual(styles.BUNDLED_TAMIL_FONT.suffix.lower(), ".ttf")
        self.assertTrue(styles.bundled_font_available())
        licence = styles.BUNDLED_TAMIL_LICENSE.read_text(encoding="utf-8")
        self.assertIn("SIL OPEN FONT LICENSE", licence.upper())
        self.assertIn("Noto", licence)

    def test_prepare_fonts_copies_bundled_font_for_styled_templates(self):
        work = self.tmp / "work_fonts"
        self.assertFalse(styles.prepare_fonts("news_clean", work))
        self.assertFalse((work / "fonts").exists())
        self.assertTrue(styles.prepare_fonts("behindwoods_quote", work))
        copied = work / "fonts" / styles.BUNDLED_TAMIL_FONT.name
        self.assertTrue(copied.is_file())
        self.assertEqual(copied.stat().st_size, styles.BUNDLED_TAMIL_FONT.stat().st_size)

    def test_font_falls_back_safely_when_bundled_font_is_missing(self):
        cfg = AttrDict({"caption_font_tamil": "Noto Sans Tamil", "caption_font_latin": "DejaVu Sans"})
        self.assertEqual(
            styles.caption_font("behindwoods_quote", "ta", cfg, "Noto Sans Tamil"),
            styles.BUNDLED_TAMIL_FAMILY,
        )
        # Non-Indic language keeps the existing Latin caption font.
        self.assertEqual(styles.caption_font("behindwoods_quote", "en", cfg, "DejaVu Sans"), "DejaVu Sans")
        # news_clean never switches fonts.
        self.assertEqual(styles.caption_font("news_clean", "ta", cfg, "Noto Sans Tamil"), "Noto Sans Tamil")
        missing = self.tmp / "missing" / "NotoSansTamil-Bold.ttf"
        with mock.patch.object(styles, "BUNDLED_TAMIL_FONT", missing):
            self.assertFalse(styles.bundled_font_available())
            self.assertEqual(styles.caption_font("behindwoods_quote", "ta", cfg, "Noto Sans Tamil"), "Noto Sans Tamil")
            self.assertFalse(styles.prepare_fonts("behindwoods_quote", self.tmp / "wf_missing"))
        self.assertFalse((self.tmp / "wf_missing" / "fonts" / "NotoSansTamil-Bold.ttf").exists())

    def test_validate_style_config_reports_bad_values(self):
        self.assertEqual(styles.validate_style_config("a", None), [])
        self.assertEqual(styles.validate_style_config("a", {"enabled": False, "default": "news_clean"}), [])
        self.assertTrue(styles.validate_style_config("a", "not-a-map"))
        issues = styles.validate_style_config("a", {
            "default": "unknown",
            "slot_rotation": {"25:99": "nope", "12:00": "fine"},
            "weights": {"ghost": 1, "news_clean": 0, "behindwoods_quote": "x"},
        })
        joined = "\n".join(issues)
        self.assertIn("styles.default 'unknown'", joined)
        self.assertIn("not HH:MM", joined)
        self.assertIn("is not a known style", joined)
        self.assertIn("must be > 0", joined)
        self.assertIn("not a number", joined)

    def test_project_channels_enable_owner_approved_rotation(self):
        app = load_config(make_project(self.tmp / "proj"))
        self.assertEqual(validate_config(app), [])
        # Pdoggspeaks stays exactly on the previously approved two-style rotation.
        dog = app.channels["pdoggspeaks"]
        dog_st = dog.get("styles")
        self.assertIsInstance(dog_st, dict)
        self.assertTrue(bool(dog_st.get("enabled")), "pdoggspeaks: live rotation must be enabled")
        self.assertEqual(dog_st.get("default"), "news_clean")
        self.assertEqual(dog_st.get("slot_rotation"), {"12:00": "news_clean", "19:00": "behindwoods_quote"})
        self.assertEqual(dog_st.get("weights"), {"news_clean": 0.5, "behindwoods_quote": 0.5})
        self.assertEqual(dog.min_duration, 30)
        self.assertEqual(dog.max_duration, 60)
        self.assertEqual(styles.validate_style_config("pdoggspeaks", dog_st), [])
        # Savukku moved to the free poster-panel look on both slots.
        sav = app.channels["savukku"]
        sav_st = sav.get("styles")
        self.assertIsInstance(sav_st, dict)
        self.assertTrue(bool(sav_st.get("enabled")), "savukku: rotation must be enabled")
        self.assertEqual(sav_st.get("default"), "arasiyal_poster")
        self.assertEqual(sav_st.get("slot_rotation"), {"12:00": "arasiyal_poster", "19:00": "arasiyal_poster"})
        self.assertEqual(sav_st.get("weights"), {"arasiyal_poster": 1.0})
        self.assertEqual(sav.min_duration, 30)
        self.assertEqual(sav.max_duration, 60)
        self.assertEqual(styles.validate_style_config("savukku", sav_st), [])
        # all other styles are off for Pdoggspeaks; Savukku only enables the poster style.
        self.assertEqual(set(dog_st.get("weights") or {}), {"news_clean", "behindwoods_quote"})
        self.assertEqual(set(sav_st.get("weights") or {}), {"arasiyal_poster"})

    def test_arasiyal_poster_spec_matches_free_poster_contract(self):
        spec = styles.get_style("arasiyal_poster")
        self.assertEqual(spec["layout"], "poster_panel")
        self.assertFalse(spec["caption"]["enabled"])
        self.assertEqual(spec["caption"]["max_chars"], 96)
        self.assertEqual(spec["caption"]["max_words"], 16)
        self.assertEqual(spec["zoom"]["pattern"][0], 1.0)
        self.assertEqual(spec["transition"]["type"], "cut")
        self.assertEqual(spec["overlays"], {"arrow": False, "stickers": False, "pull_quote": False})
        poster = spec["poster"]
        self.assertTrue(poster["enabled"])
        self.assertEqual(poster["height"], 578)  # measured Variant A split: poster 0-578, video 578-1920
        self.assertEqual(poster["brand"], "சவுக்கு வகையறா")
        self.assertEqual(poster["handle"], "@SavukkuVagayara")
        self.assertTrue(poster["watermark"])
        self.assertTrue(poster["cutout"])
        self.assertTrue(spec["uses_bundled_font"])
        self.assertEqual(styles.resolve_layout("arasiyal_poster", "blur_frame"), "poster_panel")
        self.assertEqual(styles.resolve_layout("arasiyal_poster", "cover"), "poster_panel")
        # other styles keep resolving to the channel layout
        self.assertEqual(styles.resolve_layout("news_clean", "blur_frame"), "blur_frame")

    def test_on_screen_rule_is_style_aware(self):
        default = styles.on_screen_hook_rule("news_clean", 24, 4)
        self.assertIn("first 2 seconds", default)
        self.assertIn("24 characters", default)
        self.assertIn("4 words", default)
        poster = styles.on_screen_hook_rule("arasiyal_poster", 96, 16)
        self.assertIn("poster headlines", poster)
        self.assertIn("96 characters", poster)
        self.assertIn("16 words", poster)
        self.assertNotIn("first 2 seconds", poster)


class RotationTests(TempDirMixin, unittest.TestCase):
    def _app(self, styles_block: str, name: str = "rot"):
        root = make_project(
            self.tmp / name,
            channels={"alpha.yaml": style_channel_yaml("alpha", styles_block)},
        )
        return load_config(root), load_config(root).channels["alpha"]

    def test_disabled_rotation_always_uses_default(self):
        app, ch = self._app(
            "styles:\n  enabled: false\n  default: news_clean\n"
            "  slot_rotation:\n    '12:00': news_clean\n    '19:00': behindwoods_quote\n",
            "disabled",
        )
        slot_12 = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
        slot_19 = datetime(2026, 12, 17, 13, 30, tzinfo=UTC)
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_12), "news_clean")
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_19), "news_clean")
        # CLI override still works while rotation is disabled.
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_19, override="gallata_headline"), "gallata_headline")

    def test_enabled_slot_rotation_picks_style_from_local_publish_time(self):
        app, ch = self._app(
            "styles:\n  enabled: true\n  default: news_clean\n"
            "  slot_rotation:\n    '12:00': news_clean\n    '19:00': behindwoods_quote\n",
            "slotrot",
        )
        slot_12 = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)   # 12:00 IST
        slot_19 = datetime(2026, 12, 17, 13, 30, tzinfo=UTC)  # 19:00 IST
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_12), "news_clean")
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_19), "behindwoods_quote")
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_12, override="gallata_headline"), "gallata_headline")

    def test_enabled_weights_are_deterministic_and_cover_both_styles(self):
        app, ch = self._app(
            "styles:\n  enabled: true\n  default: news_clean\n"
            "  weights:\n    news_clean: 0.7\n    behindwoods_quote: 0.3\n",
            "weights",
        )
        base = datetime(2026, 12, 17, 8, 0, tzinfo=UTC)
        seen = set()
        for day in range(40):
            slot = base + timedelta(days=day)
            first = styles.resolve_style(ch, app, slot=slot)
            second = styles.resolve_style(ch, app, slot=slot)
            self.assertEqual(first, second)
            self.assertIn(first, ("news_clean", "behindwoods_quote"))
            seen.add(first)
        self.assertEqual(seen, {"news_clean", "behindwoods_quote"})

    def test_default_style_used_when_no_rule_matches(self):
        app, ch = self._app(
            "styles:\n  enabled: true\n  default: podcast_highlight\n"
            "  slot_rotation:\n    '12:00': news_clean\n",
            "fallback",
        )
        slot_other = datetime(2026, 12, 17, 13, 30, tzinfo=UTC)  # 19:00 IST, not in rotation
        self.assertEqual(styles.resolve_style(ch, app, slot=slot_other), "podcast_highlight")
        self.assertEqual(styles.resolve_style(ch, app, slot=None), "podcast_highlight")

    def test_shot_plans_follow_style_and_keep_default_unchanged(self):
        news = styles.plan_shots_for_style(14.0, "news_clean")
        self.assertEqual(news, styles.plan_shots_for_style(14.0))
        self.assertEqual([s["zoom"] for s in news], [1.0, 1.09, 1.04, 1.11][: len(news)])
        self.assertEqual(len(news), len(render.plan_shots(14.0)))
        bw = styles.plan_shots_for_style(20.0, "behindwoods_quote")
        self.assertGreater(len(bw), len(styles.plan_shots_for_style(20.0, "news_clean")))
        self.assertTrue(any(s["zoom"] >= 1.14 for s in bw))
        gal = styles.plan_shots_for_style(14.0, "gallata_headline")
        self.assertGreater(len(gal), len(news))
        self.assertEqual(gal[-1]["end"], 14.0)
        for a, b in zip(gal, gal[1:]):
            self.assertAlmostEqual(a["end"], b["start"], places=3)


class AssStyleTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)

    def test_news_clean_captions_identical_to_legacy_output(self):
        legacy = assmod.build_captions_ass(
            SAMPLE_WORDS, "en", "0xFFC107", margin_v=235, font_size=70, render_cfg=self.app.render
        )
        styled = assmod.build_captions_ass(
            SAMPLE_WORDS, "en", "0xFFC107", margin_v=235, font_size=70, render_cfg=self.app.render, style="news_clean"
        )
        self.assertEqual(styled, legacy)
        self.assertIn("Style: Caption,DejaVu Sans,70,", legacy)
        self.assertIn("Dialogue:", legacy)
        self.assertNotIn("fontsdir", legacy)

    def test_behindwoods_quote_uses_bundled_yellow_tamil_caption(self):
        ass = assmod.build_captions_ass(
            SAMPLE_WORDS, "ta", "0xFFC107", margin_v=300, font_size=86,
            render_cfg=self.app.render, style="behindwoods_quote",
        )
        self.assertIn("Style: Caption,Noto Sans Tamil,86,", ass)
        self.assertIn("&H0000E6FF", ass)  # bright yellow primary
        self.assertIn("&H00101010", ass)  # dark outline
        self.assertIn(",8,3,2,", ass)

    def test_caption_font_falls_back_when_bundled_missing(self):
        with mock.patch.object(styles, "BUNDLED_TAMIL_FONT", self.tmp / "missing.ttf"):
            ass = assmod.build_captions_ass(
                SAMPLE_WORDS, "ta", "0xFFC107", margin_v=300, font_size=86,
                render_cfg=self.app.render, style="behindwoods_quote",
            )
            ass_en = assmod.build_captions_ass(
                SAMPLE_WORDS, "en", "0xFFC107", margin_v=235, font_size=70,
                render_cfg=self.app.render, style="gallata_headline",
            )
        self.assertIn("Style: Caption,Noto Sans Tamil,86,", ass)
        self.assertIn("Style: Caption,DejaVu Sans,70,", ass_en)

    def test_extras_ass_is_empty_for_news_clean(self):
        shots = render.plan_shots(12.0)
        self.assertEqual(
            assmod.build_extras_ass("news_clean", OVERLAY, "0xFFC107", "en", self.app.render, 12.0, "blur_frame", shots),
            "",
        )

    def test_behindwoods_extras_include_pull_quote_and_red_arrow(self):
        shots = render.plan_shots(12.0, "behindwoods_quote")
        ass = assmod.build_extras_ass(
            "behindwoods_quote", OVERLAY, "0xFFC107", "ta", self.app.render, 12.0, "cover", shots
        )
        self.assertIn("Style: PullQuote,Noto Sans Tamil,58,", ass)
        self.assertIn("Dialogue: 2,", ass)
        self.assertIn("PullQuote", ass)
        self.assertIn("ArrowAccent", ass)
        self.assertIn(r"\p1", ass)
        self.assertIn("&H000000FF", ass)  # red arrow

    def test_gallata_extras_include_headline_strip_and_stickers(self):
        shots = render.plan_shots(12.0, "gallata_headline")
        ass = assmod.build_extras_ass(
            "gallata_headline", OVERLAY, "0xFFC107", "ta", self.app.render, 12.0, "blur_frame", shots
        )
        self.assertIn("Style: HeadlineStrip,Noto Sans Tamil,64,", ass)
        self.assertIn("Six bowlers. Zero", ass)
        self.assertIn("depth?", ass)
        self.assertIn("StickerSpark", ass)
        self.assertIn("StickerBolt", ass)
        self.assertGreaterEqual(ass.count("Dialogue: 3,"), 2 * len(shots))

    def test_podcast_extras_include_cyan_headline_only(self):
        shots = render.plan_shots(12.0, "podcast_highlight")
        ass = assmod.build_extras_ass(
            "podcast_highlight", OVERLAY, "0xFFC107", "en", self.app.render, 12.0, "blur_frame", shots
        )
        self.assertIn("HeadlineStrip", ass)
        self.assertIn("&H00FFE500", ass)  # cyan box
        self.assertNotIn("Sticker", ass)
        self.assertNotIn("ArrowAccent", ass)

    def test_hook_card_overlay_still_renders_with_styled_font(self):
        ass = assmod.build_hook_overlay_ass(
            "stat_card", OVERLAY, "0xFFC107", "ta", "blur_frame", 2.8, self.app.render, style="gallata_headline"
        )
        self.assertIn("StatCard", ass)
        self.assertIn("Noto Sans Tamil", ass)

    def test_poster_ass_files_carry_own_brand_and_tamil_art(self):
        lines = poster.choose_headline_lines(
            {"on_screen_hook": "விஜய் கட்சியில் அதிகாரம் யாருக்கு? 78% புகார் விசாரணை"},
            max_lines=4,
        )
        self.assertGreaterEqual(len(lines), 2)
        self.assertLessEqual(len(lines), 4)
        self.assertEqual(" ".join(lines), "விஜய் கட்சியில் அதிகாரம் யாருக்கு? 78% புகார் விசாரணை")
        bg = poster.build_background_ass(1080, 578, seed=7)
        self.assertIn("PlayResX: 1080", bg)
        self.assertIn("PlayResY: 578", bg)
        self.assertIn(r"\p1", bg)
        art = poster.build_poster_ass(lines, width=1080, height=578, seed=7)
        self.assertIn("Noto Sans Tamil", art)
        self.assertIn("சவுக்கு வகையறா", art)
        self.assertIn("@SavukkuVagayara", art)
        self.assertIn(r"\p1", art)  # vector scales/gavel/brush strips/sparkles
        self.assertLessEqual(art.count("Style: Headline"), 1)
        self.assertEqual(art.count("Style: Headline,Noto Sans Tamil"), 1)
        headline_events = [
            ln for ln in art.splitlines() if ln.startswith("Dialogue:") and ",Headline," in ln
        ]
        self.assertGreaterEqual(len(headline_events), 2)
        # Dark text on the yellow strip gets a white keyline and no shadow.
        self.assertIn(r"\c&H101010&\3c&HFFFFFF&\bord2.4\shad0\b1", headline_events[1])
        brand = poster.build_brand_ass(duration=42.5)
        self.assertIn("@SavukkuVagayara", brand)
        self.assertIn("சவுக்கு வகையறா", brand)
        self.assertIn("\\1a&H3A&", brand)
        for text in (art, brand):
            lowered = text.lower()
            self.assertNotIn("arasiyalx", lowered)
            self.assertNotIn("thanks savukku media", lowered)
        # unsafe override characters from model text are neutralised
        dirty = poster.build_poster_ass(poster.choose_headline_lines({"on_screen_hook": "பாதுகாப்பு {\\b1} சோதனை"}))
        self.assertNotIn("{\\b1}", dirty)
        self.assertIn("பாதுகாப்பு", dirty)

    def test_poster_headline_wraps_long_grounded_hook_and_respects_max_lines(self):
        hook = "தமிழ்நாடு அரசியலில் விஜய் கட்சி மீது லஞ்ச ஒழிப்பு துறையில் புகார் மற்றும் போரூர் நில விவகாரம் குறித்து முழு விவரம்"
        lines = poster.choose_headline_lines({"on_screen_hook": hook}, max_lines=4)
        self.assertLessEqual(len(lines), 4)
        self.assertEqual(" ".join(lines), hook)
        self.assertTrue(all(len(ln) > 0 for ln in lines))
        two = poster.choose_headline_lines({"on_screen_hook": "விஜய் மீது புகார்"}, max_lines=2)
        self.assertEqual(len(two), 1)

    def test_poster_short_hook_pulls_grounded_companion_fields_only(self):
        overlay = {
            "on_screen_hook": "அதிகாரம் யாருக்கு?",
            "question_hook": "கட்சியில் இருந்து நீக்க யாருக்கு அதிகாரம் உள்ளது?",
            "stat_line": "2025",
            "spoken_hook": "எப்படி நீங்கள் ஏப்ரல் 2025 விதியை இழக்கிறீர்கள்?",
        }
        lines = poster.choose_headline_lines(overlay, max_lines=4)
        joined = " ".join(lines)
        self.assertIn("அதிகாரம் யாருக்கு?", joined)
        self.assertIn("2025", joined)
        self.assertLessEqual(len(lines), 4)


class RenderCommandStyleTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")})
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
        return render.build_render_command(**args)

    def _filter(self, cmd):
        return cmd[cmd.index("-filter_complex") + 1]

    def test_news_clean_filter_graph_is_unchanged(self):
        default = self._cmd()
        explicit = self._cmd(style="news_clean")
        self.assertEqual(default, explicit)
        f = self._filter(explicit)
        self.assertNotIn("fade=", f)
        self.assertNotIn("fontsdir", f)
        self.assertNotIn("extras.ass", f)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", f)

    def test_behindwoods_command_uses_cover_dip_to_black_and_fontsdir(self):
        cmd = self._cmd(
            style="behindwoods_quote", layout="cover", captions_file="captions.ass", overlay_file=None,
            extras_file="extras.ass", fonts_dir="fonts",
        )
        f = self._filter(cmd)
        self.assertNotIn("boxblur", f)
        self.assertNotIn("drawbox", f)
        self.assertIn("fade=t=in:st=0:d=0.070:color=black", f)
        self.assertIn("fade=t=out:st=", f)
        self.assertIn("ass=filename=captions.ass:fontsdir=fonts", f)
        self.assertIn("ass=filename=extras.ass:fontsdir=fonts", f)
        self.assertNotIn("overlay.ass", f)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", f)
        # shorter shots than news_clean -> more concat segments over a 20 s clip
        bw_shots = self._filter(self._cmd(layout="cover", style="behindwoods_quote", clip_dur=20.0)).count("trim=start=")
        news_shots = self._filter(self._cmd(layout="cover", clip_dur=20.0)).count("trim=start=")
        self.assertGreater(bw_shots, news_shots)

    def test_gallata_command_has_headline_framing_bars_and_flash(self):
        cmd = self._cmd(
            style="gallata_headline", layout="blur_frame", overlay_file="overlay.ass",
            extras_file="extras.ass", fonts_dir="fonts",
        )
        f = self._filter(cmd)
        self.assertIn("boxblur=12:2", f)
        self.assertIn("drawbox=x=0:y=0:w=iw:h=120:color=0x000000:t=fill", f)
        self.assertIn("drawbox=x=0:y=ih-120:w=iw:h=120:color=0x000000:t=fill", f)
        self.assertIn("drawbox=x=0:y=120:w=iw:h=8:color=0xFFC107:t=fill", f)
        self.assertIn("fade=t=in:st=0:d=0.060:color=white", f)
        self.assertIn("ass=filename=overlay.ass:fontsdir=fonts", f)
        self.assertIn("ass=filename=extras.ass:fontsdir=fonts", f)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", f)

    def test_audio_normalisation_reads_style_spec(self):
        custom = styles.copy_spec("podcast_highlight")
        custom["audio"] = {"lufs": -15.5, "true_peak_db": -2.0, "lra": 9}
        with mock.patch.dict(styles.STYLE_SPECS, {"test_audio_style": custom}):
            f = self._filter(self._cmd(style="test_audio_style"))
        self.assertIn("loudnorm=I=-15.5:TP=-2.0:LRA=9", f)

    def test_poster_panel_command_builds_top_poster_and_bottom_video(self):
        cmd = self._cmd(
            style="arasiyal_poster", layout="poster_panel", clip_dur=14.0, total_dur=14.0,
            overlay_file=None, captions_file=None, extras_file="brand.ass",
            fonts_dir="fonts", poster_file="poster.png",
        )
        f = self._filter(cmd)
        # source input + looped poster input (no voice input for stat_card)
        self.assertIn("poster.png", cmd)
        self.assertIn("-loop", cmd)
        # bottom video panel: 1920 - 578 = 1342 px tall, cover-cropped
        self.assertIn("scale=1080:1342:force_original_aspect_ratio=increase,crop=1080:1342", f)
        # poster is overlaid at the top-left over a full-frame canvas, video below
        self.assertIn("color=c=black:s=1080x1920:r=30:d=14.000[pcanvas]", f)
        self.assertIn("[pcanvas][basev]overlay=x=0:y=578:shortest=1[vpan]", f)
        self.assertIn("scale=1080:578:flags=lanczos,format=yuv420p[pimg]", f)
        self.assertIn("[vpan][pimg]overlay=x=0:y=0:shortest=1,format=yuv420p[pbase]", f)
        # own-brand watermark applied over the composed frame
        self.assertIn("[pbase]ass=filename=brand.ass:fontsdir=fonts[vout]", f)
        # no hook card, no captions, no blur panel, no framing boxes/fades
        self.assertNotIn("overlay.ass", f)
        self.assertNotIn("captions.ass", f)
        self.assertNotIn("boxblur", f)
        self.assertNotIn("drawbox", f)
        self.assertNotIn("fade=", f)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11", f)
        # default news_clean graph is untouched by the new layout code
        default_f = self._filter(self._cmd())
        self.assertNotIn("pcanvas", default_f)
        self.assertNotIn("brand.ass", default_f)

    def test_poster_panel_dynamic_height_and_no_poster_solid_fallback(self):
        f = self._filter(self._cmd(
            style="arasiyal_poster", layout="poster_panel", poster_file=None,
            overlay_file=None, captions_file=None, extras_file=None,
        ))
        self.assertIn("color=c=0x7A0B18:s=1080x578:r=30:d=14.000,format=yuv420p[pimg]", f)
        self.assertIn("overlay=x=0:y=578:shortest=1[vpan]", f)
        self.assertIn("[pbase]null[vout]", f)
        self.assertNotIn("pimg", f.split("color=c=0x7A0B18")[0])

    def test_tag_fallbacks_are_channel_aware_and_keep_cricket_default(self):
        legacy = metadata.normalize_tags(
            [], "IND vs SL", ["cricket"],
        )
        self.assertEqual(legacy, metadata.normalize_tags([], "IND vs SL", ["cricket"], generics=None))
        # legacy filler list stays cricket/sports for channels without tag_fallbacks
        self.assertIn("cricket analysis", legacy)
        sav = load_config(make_project(self.tmp / "tags_proj")).channels["savukku"]
        generics = list(sav.get_path("metadata.tag_fallbacks", []) or [])
        self.assertTrue(generics)
        self.assertNotIn("cricket analysis", generics)
        sav_tags = metadata.normalize_tags([], "Savukku Shankar", ["tamilnews"], generics=generics)
        self.assertNotIn("cricket analysis", sav_tags)
        self.assertIn("tamil news", sav_tags)
        self.assertGreaterEqual(len(sav_tags), metadata.MIN_TAGS)


class StylePipelineTests(TempDirMixin, unittest.TestCase):
    def _setup_pipe(self, styles_block: str = "", name: str = "proj"):
        root = make_project(
            self.tmp / name,
            channels={"alpha.yaml": style_channel_yaml("alpha", styles_block)},
        )
        self.app = load_config(root)
        self.ch = self.app.channels["alpha"]
        self.db = DB(self.app.db_path)
        self.db.set_kv("bootstrapped:alpha", "1")
        self.render_calls: list[dict] = []
        source = self.tmp / f"{name}_source.mp4"
        source.write_bytes(b"0" * 2048)

        def fake_render(**kw):
            out = Path(kw["output_path"])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"x" * 4096)
            self.render_calls.append(kw)
            fmt = kw["format_name"]
            return {
                "path": str(out), "duration": kw["duration"], "clip_duration": kw["duration"],
                "intro_duration": 0.0, "format": fmt, "style": kw.get("style", "news_clean"),
                "shots": [{"start": 0, "end": 4}], "qc": {"passed": True},
            }

        self.pipe = Pipeline(
            self.app, self.db,
            llm=default_pipeline_llm(),
            tts_fn=lambda text, out_path, voice, rate, pitch: Path(out_path),
            fetch_info_fn=lambda url, cache_dir=None, **_kw: {
                "video_id": "vidSTYLE001",
                "title": "IND vs SL 2nd ODI Review",
                "description": "Review of the second ODI.",
                "channel_id": MAIN_CHANNEL_ID,
                "tags": ["cricket"],
                "webpage_url": "https://www.youtube.com/watch?v=vidSTYLE001",
                "duration": 1777,
            },
            transcript_fn=lambda *a, **k: REAL_TR,
            download_audio_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no whisper")),
            fetch_clip_fn=lambda *a, **k: (source, 0.0),
            render_fn=fake_render,
            qc_fn=lambda path, **kw: {"passed": True, "rows": [], "media": {"width": 1080, "height": 1920}},
            yt_client_factory=lambda ch: None,
            rss_fn=lambda _cid: [{"video_id": "vidSTYLE001", "title": "New", "published_at": "2026-12-16T10:00:00+00:00"}],
            alert_fn=lambda subject, text: True,
        )
        return self.pipe

    def tearDown(self):
        if hasattr(self, "db"):
            self.db.close()
        super().tearDown()

    def test_cli_override_is_passed_to_renderer_and_persisted_everywhere(self):
        self._setup_pipe()
        now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        res = self.pipe.run_channel(self.ch, dry_run=True, now=now, style="behindwoods_quote")
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(self.render_calls[0]["style"], "behindwoods_quote")
        clip = res["clips"][0]
        self.assertEqual(clip["style"], "behindwoods_quote")
        # sidecar JSON
        side = json.loads(Path(clip["file"]).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(side["style"], "behindwoods_quote")
        # DB clip row + joined upload row
        row = self.db.get_clip(clip["clip_id"])
        self.assertEqual(row["style"], "behindwoods_quote")
        meta = json.loads(row["meta_json"])
        self.assertEqual(meta["render"]["style"], "behindwoods_quote")
        uploads = self.db.uploads_with_clips("alpha")
        self.assertEqual(uploads[0]["style"], "behindwoods_quote")
        # dashboard recent + planned_today carry the style
        data = dashboard.build_dashboard_data(self.app, self.db, now)
        ch_data = data["channels"][0]
        self.assertEqual(ch_data["recent"][0]["style"], "behindwoods_quote")
        self.assertEqual(ch_data["recent"][0]["style_label"], "Behindwoods-style quote")
        self.assertEqual(ch_data["planned_today"][0]["style"], "behindwoods_quote")
        self.assertEqual(ch_data["styles"]["default"], "news_clean")
        self.assertFalse(ch_data["styles"]["enabled"])

    def test_disabled_rotation_render_uses_news_clean_default(self):
        self._setup_pipe(
            "styles:\n  enabled: false\n  default: news_clean\n"
            "  slot_rotation:\n    '12:00': news_clean\n    '19:00': behindwoods_quote\n",
            "disabled_pipe",
        )
        now = datetime(2026, 12, 17, 7, 0, tzinfo=UTC)  # 12:30 IST -> next slot 19:00 IST
        res = self.pipe.run_channel(self.ch, dry_run=True, now=now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(self.render_calls[0]["style"], "news_clean")
        self.assertEqual(res["clips"][0]["style"], "news_clean")

    def test_enabled_slot_rotation_uses_1900_style_for_1900_slot(self):
        self._setup_pipe(
            "styles:\n  enabled: true\n  default: news_clean\n"
            "  slot_rotation:\n    '12:00': news_clean\n    '19:00': behindwoods_quote\n",
            "rot_pipe",
        )
        now = datetime(2026, 12, 17, 7, 0, tzinfo=UTC)  # 12:30 IST -> next slot 19:00 IST
        res = self.pipe.run_channel(self.ch, dry_run=True, now=now)
        self.assertEqual(res["outcome"], "ok", res)
        self.assertEqual(self.render_calls[0]["style"], "behindwoods_quote")
        clip = res["clips"][0]
        # 19:00 IST = 13:30Z
        self.assertEqual(clip["publish_at"], "2026-12-17T13:30:00Z")


class DashboardStyleTests(TempDirMixin, unittest.TestCase):
    def test_legacy_rows_default_to_news_clean_and_completed_run_keeps_style(self):
        root = make_project(self.tmp / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        app = load_config(root)
        db = DB(app.db_path)
        now = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
        try:
            cid = db.add_clip(
                channel="alpha", video_id="v1", start_sec=0.0, end_sec=15.0, duration_sec=15.0,
                quote="A legacy clip", format="hook_card", score=1.0, dedupe_hash="h1",
                meta_json=json.dumps({"render": {"style": "gallata_headline"}}),
            )
            db.add_upload(
                clip_id=cid, channel="alpha", video_id="v1", title="Legacy row",
                youtube_video_id="YTLEGACY1", publish_at="2026-12-18T06:30:00Z", status="scheduled",
                quota_units=1600, uploaded_at="2026-12-17T10:00:00Z",
            )
            data = dashboard.build_dashboard_data(app, db, now)
            recent = data["channels"][0]["recent"][0]
            self.assertEqual(recent["style"], "gallata_headline")
            self.assertEqual(recent["style_label"], "Gallata-style headline")
            # clip row without style column still resolves from meta, then default
            cid2 = db.add_clip(
                channel="alpha", video_id="v2", start_sec=1.0, end_sec=16.0, duration_sec=15.0,
                quote="Older clip", format="stat_card", score=1.0, dedupe_hash="h2",
            )
            db.add_upload(
                clip_id=cid2, channel="alpha", video_id="v2", title="Older row",
                youtube_video_id="YTOLD2", publish_at="2026-12-17T13:30:00Z", status="scheduled",
                quota_units=1600, uploaded_at="2026-12-17T09:00:00Z",
            )
            data = dashboard.build_dashboard_data(app, db, now)
            styles_seen = {r["title"]: r["style"] for r in data["channels"][0]["recent"]}
            self.assertEqual(styles_seen["Older row"], "news_clean")
        finally:
            db.close()

    def test_legacy_db_without_style_column_is_migrated(self):
        import sqlite3

        legacy = self.tmp / "legacy.sqlite"
        conn = sqlite3.connect(legacy)
        conn.execute(
            "CREATE TABLE clips (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
            "video_id TEXT NOT NULL, start_sec REAL NOT NULL, end_sec REAL NOT NULL, "
            "duration_sec REAL NOT NULL, quote TEXT, hook_text TEXT, hook_voice TEXT, "
            "on_screen_hook TEXT, format TEXT, score REAL, dedupe_hash TEXT NOT NULL, "
            "file_path TEXT, status TEXT NOT NULL DEFAULT 'rendered', meta_json TEXT, "
            "created_at TEXT NOT NULL, UNIQUE(channel, dedupe_hash))"
        )
        conn.execute(
            "INSERT INTO clips(channel, video_id, start_sec, end_sec, duration_sec, quote, "
            "format, score, dedupe_hash, created_at) VALUES ('alpha', 'oldvid', 0, 12, 12, "
            "'Old quote', 'hook_card', 1.0, 'oldhash', '2026-12-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()
        db = DB(legacy)
        try:
            cols = {r[1] for r in db.conn.execute("PRAGMA table_info(clips)")}
            self.assertIn("style", cols)
            old = db.conn.execute("SELECT style FROM clips WHERE dedupe_hash='oldhash'").fetchone()
            self.assertIsNone(old["style"])
            cid = db.add_clip(
                channel="alpha", video_id="newvid", start_sec=0.0, end_sec=12.0, duration_sec=12.0,
                quote="New quote", format="hook_card", score=1.0, dedupe_hash="newhash",
                style="behindwoods_quote",
            )
            self.assertEqual(db.get_clip(cid)["style"], "behindwoods_quote")
        finally:
            db.close()

    def test_unknown_persisted_style_falls_back_to_news_clean(self):
        root = make_project(self.tmp / "proj_bad", channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        app = load_config(root)
        db = DB(app.db_path)
        now = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
        try:
            cid = db.add_clip(
                channel="alpha", video_id="vb", start_sec=0.0, end_sec=12.0, duration_sec=12.0,
                quote="Bad style clip", format="hook_card", score=1.0, dedupe_hash="hb",
                style="removed_style",
            )
            db.add_upload(
                clip_id=cid, channel="alpha", video_id="vb", title="Bad style row",
                youtube_video_id="YTBAD1", publish_at="2026-12-17T13:30:00Z", status="scheduled",
                quota_units=1600, uploaded_at="2026-12-17T09:00:00Z",
            )
            data = dashboard.build_dashboard_data(app, db, now)
            recent = data["channels"][0]["recent"][0]
            self.assertEqual(recent["style"], "news_clean")
            self.assertEqual(recent["style_label"], "News clean (default)")
        finally:
            db.close()


class CliStyleFlagTests(TempDirMixin, unittest.TestCase):
    def test_parser_accepts_style_and_cmd_run_forwards_override(self):
        parser = cli.build_parser()
        args = parser.parse_args(["run", "--dry-run", "--style", "gallata_headline"])
        self.assertEqual(args.style, "gallata_headline")
        fake_app = mock.MagicMock()
        fake_app.enabled_channels.return_value = [object()]
        fake_out = {"results": [], "stats": None, "crossposts": None}
        buf = io.StringIO()
        with mock.patch.object(cli, "load_config", return_value=fake_app), \
             mock.patch.object(cli, "validate_config", return_value=[]), \
             mock.patch.object(cli, "run_all", return_value=fake_out) as run_all, \
             mock.patch.object(cli, "now_utc", return_value=datetime(2026, 12, 17, tzinfo=UTC)), \
             mock.patch.object(cli, "_root", return_value=self.tmp), \
             redirect_stdout(buf):
            # main() sets logging; call cmd_run directly with parsed args
            rc = cli.cmd_run(args)
        self.assertEqual(rc, 0)
        self.assertEqual(run_all.call_args.kwargs["style"], "gallata_headline")

    def test_unknown_style_rejected_before_running(self):
        parser = cli.build_parser()
        args = parser.parse_args(["run", "--style", "nope"])
        fake_app = mock.MagicMock()
        fake_app.enabled_channels.return_value = [object()]
        with mock.patch.object(cli, "load_config", return_value=fake_app), \
             mock.patch.object(cli, "validate_config", return_value=[]), \
             mock.patch.object(cli, "run_all") as run_all, \
             mock.patch.object(cli, "_root", return_value=self.tmp), \
             self.assertLogs("shorts_auto", level="ERROR"):
            rc = cli.cmd_run(args)
        self.assertEqual(rc, 2)
        run_all.assert_not_called()


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class StyleRenderIntegrationTests(TempDirMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        cls._shared = tempfile.TemporaryDirectory(prefix="shorts_style_render_")
        cls.shared = Path(cls._shared.name)
        cls.app = load_config(make_project(cls.shared / "proj", channels={"alpha.yaml": minimal_channel_yaml("alpha")}))
        cls.video = make_synthetic_video(cls.shared / "source.mp4", duration=16.0, width=1280, height=720)

    @classmethod
    def tearDownClass(cls):
        cls._shared.cleanup()

    def test_behindwoods_quote_real_render_with_bundled_tamil_font(self):
        tamil_words = []
        chunks = ["தமிழ் செய்தி", "பெரிய கேள்வி", "இன்று மட்டும்", "முக்கிய தகவல்"]
        for i in range(10):
            t = i * 1.0
            tamil_words.append(Word(t, t + 0.8, chunks[i % len(chunks)]))
        out = self.tmp / "bw.mp4"
        res = render.render_short(
            source_path=self.video, source_offset=0.0, duration=11.0, words=tamil_words,
            format_name="hook_card", overlay=OVERLAY, output_path=out, work_dir=self.tmp / "work_bw",
            language="ta", accent="0xFFC107", layout="blur_frame", brand="@test",
            render_cfg=self.app.render, style="behindwoods_quote",
        )
        self.assertEqual(res["style"], "behindwoods_quote")
        self.assertEqual(res["layout"], "cover")
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        media = probe_media(out)
        self.assertEqual((media["width"], media["height"]), (1080, 1920))
        self.assertEqual((media["vcodec"], media["acodec"]), ("h264", "aac"))
        self.assertAlmostEqual(media["duration"], 11.0, delta=0.3)
        work = self.tmp / "work_bw"
        self.assertTrue((work / "fonts" / styles.BUNDLED_TAMIL_FONT.name).is_file())
        self.assertFalse((work / "overlay.ass").exists())  # pull-quote replaces hook card
        self.assertTrue((work / "extras.ass").exists())
        self.assertIn("PullQuote", (work / "extras.ass").read_text(encoding="utf-8-sig"))
        self.assertIn("ArrowAccent", (work / "extras.ass").read_text(encoding="utf-8-sig"))
        self.assertIn("Noto Sans Tamil", (work / "captions.ass").read_text(encoding="utf-8-sig"))

    def test_arasiyal_poster_real_render_with_bundled_tamil_font(self):
        import os
        tamil_hook = "விஜய் கட்சியில் அதிகாரம் யாருக்கு? 78% புகார் விசாரணை"
        overlay = dict(OVERLAY, on_screen_hook=tamil_hook)
        out = self.tmp / "poster.mp4"
        with mock.patch.dict(os.environ, {"SHORTS_POSTER_CUTOUT": "0"}):
            res = render.render_short(
                source_path=self.video, source_offset=0.0, duration=11.0, words=SAMPLE_WORDS,
                format_name="question_hook", overlay=overlay, output_path=out,
                work_dir=self.tmp / "work_poster", language="ta", accent="0xFFC107",
                layout="blur_frame", brand="@test", render_cfg=self.app.render,
                style="arasiyal_poster",
            )
        self.assertEqual(res["style"], "arasiyal_poster")
        self.assertEqual(res["layout"], "poster_panel")
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        media = probe_media(out)
        self.assertEqual((media["width"], media["height"]), (1080, 1920))
        self.assertEqual((media["vcodec"], media["acodec"]), ("h264", "aac"))
        self.assertAlmostEqual(media["duration"], 11.0, delta=0.3)
        work = self.tmp / "work_poster"
        self.assertTrue((work / "fonts" / styles.BUNDLED_TAMIL_FONT.name).is_file())
        self.assertTrue((work / "poster.png").is_file())
        self.assertGreater((work / "poster.png").stat().st_size, 5000)
        poster_media = probe_media(work / "poster.png")
        self.assertEqual((poster_media["width"], poster_media["height"]), (1080, 578))
        self.assertFalse((work / "captions.ass").exists())
        self.assertFalse((work / "overlay.ass").exists())
        self.assertFalse((work / "extras.ass").exists())  # icon extras replaced by poster
        self.assertTrue((work / "brand.ass").is_file())
        brand_ass = (work / "brand.ass").read_text(encoding="utf-8-sig")
        self.assertIn("@SavukkuVagayara", brand_ass)
        self.assertIn("சவுக்கு வகையறா", brand_ass)
        art = (work / "poster_art.ass").read_text(encoding="utf-8-sig")
        self.assertIn("Noto Sans Tamil", art)
        self.assertNotIn("\\fsp", art)  # libass skips Tamil shaping when letter-spacing is set
        self.assertIn(tamil_hook.split()[0], art)
        self.assertTrue(res["poster"]["headline"])
        self.assertEqual(res["poster"]["height"], 578)

    def test_gallata_headline_real_render(self):
        out = self.tmp / "gal.mp4"
        res = render.render_short(
            source_path=self.video, source_offset=0.0, duration=11.0, words=SAMPLE_WORDS,
            format_name="stat_card", overlay=OVERLAY, output_path=out, work_dir=self.tmp / "work_gal",
            language="en", accent="0xFFC107", layout="blur_frame", brand="@test",
            render_cfg=self.app.render, style="gallata_headline",
        )
        self.assertEqual(res["style"], "gallata_headline")
        self.assertEqual(res["layout"], "blur_frame")
        self.assertTrue(res["qc"]["passed"], format_check_report(res["qc"]))
        media = probe_media(out)
        self.assertEqual((media["width"], media["height"]), (1080, 1920))
        self.assertAlmostEqual(media["duration"], 11.0, delta=0.3)
        work = self.tmp / "work_gal"
        self.assertTrue((work / "overlay.ass").exists())
        self.assertTrue((work / "extras.ass").exists())
        self.assertIn("HeadlineStrip", (work / "extras.ass").read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
