"""Tests for channel optimisation helpers and the savukku channel config."""
from __future__ import annotations

import importlib.util
import unittest

from tests.helpers import ROOT

from shorts_auto.channel_optimization import (
    canonical_keywords,
    find_playlist,
    keywords_equal,
    keywords_too_long,
    merge_branding_channel,
    normalize_keywords,
    section_exists,
)
from shorts_auto.config import load_config


def _load_optimize_script():
    spec = importlib.util.spec_from_file_location("optimize_channel", ROOT / "scripts" / "optimize_channel.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class KeywordTests(unittest.TestCase):
    def test_normalize_list_quotes_phrases(self):
        out = normalize_keywords(["Savukku Shankar", "Tamil news", "DMK"])
        self.assertEqual(out, '"Savukku Shankar" "Tamil news" DMK')

    def test_normalize_string_variants(self):
        self.assertEqual(normalize_keywords("Savukku Shankar, Tamil news, DMK"), '"Savukku Shankar" "Tamil news" DMK')
        self.assertEqual(normalize_keywords("DMK,AIADMK"), "DMK AIADMK")
        self.assertEqual(normalize_keywords('"Savukku Shankar" DMK'), '"Savukku Shankar" DMK')
        # newline separated list items also work
        self.assertEqual(normalize_keywords("Savukku Shankar\nTamil news"), '"Savukku Shankar" "Tamil news"')
        self.assertEqual(normalize_keywords("   "), "")
        self.assertEqual(normalize_keywords(None), "")

    def test_normalize_strips_embedded_quotes(self):
        self.assertEqual(normalize_keywords(['Sa"vukku Shankar']), '"Savukku Shankar"')

    def test_keywords_limit(self):
        self.assertFalse(keywords_too_long(normalize_keywords(["Tamil news", "DMK"])))
        self.assertTrue(keywords_too_long("x" * 501))

    def test_canonical_and_equality(self):
        self.assertEqual(canonical_keywords('"Savukku Shankar" "Tamil news" DMK'), ("Savukku Shankar", "Tamil news", "DMK"))
        self.assertEqual(canonical_keywords(["Savukku Shankar", "Tamil news", "DMK"]), ("Savukku Shankar", "Tamil news", "DMK"))
        self.assertEqual(canonical_keywords("Savukku Shankar Tamil news DMK"), ("Savukku", "Shankar", "Tamil", "news", "DMK"))
        self.assertTrue(keywords_equal('"Savukku Shankar" "Tamil news" DMK', ["Savukku Shankar", "Tamil news", "DMK"]))
        self.assertTrue(keywords_equal('savukku  "Tamil news" DMK', ['savukku', 'Tamil news', 'DMK']))
        self.assertFalse(keywords_equal('"Savukku Shankar" DMK', 'DMK "Savukku Shankar"'))
        self.assertFalse(keywords_equal(None, "DMK"))


class MergeBrandingTests(unittest.TestCase):
    def test_merge_preserves_untouched_fields(self):
        current = {
            "title": "Dinesh",
            "description": "old",
            "keywords": "old",
            "country": "US",
            "defaultLanguage": "en",
            "unsubscribedTrailer": "oldvid",
            "trackingAnalyticsAccountId": "keep-me",
        }
        merged = merge_branding_channel(
            current,
            description="new desc",
            keywords=["Savukku Shankar", "DMK"],
            country="in",
            default_language="ta",
            unsubscribed_trailer="abc123",
        )
        self.assertEqual(merged["title"], "Dinesh")
        self.assertEqual(merged["description"], "new desc")
        self.assertEqual(merged["keywords"], '"Savukku Shankar" DMK')
        self.assertEqual(merged["country"], "IN")
        self.assertEqual(merged["defaultLanguage"], "ta")
        self.assertEqual(merged["unsubscribedTrailer"], "abc123")
        self.assertEqual(merged["trackingAnalyticsAccountId"], "keep-me")
        # original mapping not mutated
        self.assertEqual(current["description"], "old")

    def test_merge_leaves_unspecified_fields(self):
        merged = merge_branding_channel({"title": "Dinesh", "description": "old"}, country="IN")
        self.assertEqual(merged, {"title": "Dinesh", "description": "old", "country": "IN"})


class PlaylistAndSectionTests(unittest.TestCase):
    def test_find_playlist_case_and_space_insensitive(self):
        pls = [{"id": "PL1", "snippet": {"title": "  Savukku   Shankar "}}]
        self.assertEqual(find_playlist(pls, "savukku shankar")["id"], "PL1")
        self.assertIsNone(find_playlist(pls, "Tamil Nadu Politics"))

    def test_section_exists(self):
        # The API returns lowercase section types regardless of insert casing.
        sections = [
            {"snippet": {"type": "recentuploads"}, "contentDetails": {}},
            {"snippet": {"type": "singleplaylist"}, "contentDetails": {"playlists": ["PL1"]}},
        ]
        self.assertTrue(section_exists(sections, {"type": "recentUploads"}))
        self.assertFalse(section_exists(sections, {"type": "popularUploads"}))
        ids = {"Savukku Shankar": "PL1"}
        self.assertTrue(section_exists(sections, {"type": "singlePlaylist", "playlist": "Savukku Shankar"}, ids))
        self.assertFalse(section_exists(sections, {"type": "singlePlaylist", "playlist": "Other"}, ids))

    def test_build_section_body(self):
        mod = _load_optimize_script()
        playlists = [{"id": "PL1", "snippet": {"title": "Savukku Shankar"}}]
        body, part = mod.build_section_body({"type": "singlePlaylist", "playlist": "Savukku Shankar"}, 2, playlists)
        self.assertEqual(part, "snippet,contentDetails")
        self.assertEqual(body["snippet"]["type"], "singlePlaylist")
        self.assertEqual(body["snippet"]["position"], 2)
        self.assertEqual(body["contentDetails"]["playlists"], ["PL1"])
        self.assertNotIn("title", body["snippet"])

        body2, part2 = mod.build_section_body({"type": "recentUploads", "title": "Latest Shorts"}, 0, playlists)
        self.assertEqual(part2, "snippet")
        self.assertEqual(body2["snippet"]["title"], "Latest Shorts")
        with self.assertRaises(mod.OptimizeError):
            mod.build_section_body({"type": "singlePlaylist", "playlist": "Missing"}, 0, playlists)


class SavukkuConfigTests(unittest.TestCase):
    def test_savukku_channel_has_optimization_block(self):
        app = load_config(ROOT)
        ch = app.channels["savukku"]
        self.assertEqual(ch.destination.handle, "@SavukkuVagayara")
        self.assertEqual(ch.destination.channel_id, "UCDPrvNpzQQduk80bJdcI0cQ")
        opt = ch.optimization
        self.assertEqual(opt.country, "IN")
        self.assertEqual(opt.default_language, "ta")
        kw = normalize_keywords(opt.keywords)
        self.assertFalse(keywords_too_long(kw))
        self.assertIn('"Savukku Shankar"', kw)
        self.assertIn('"Tamil Nadu politics"', kw)
        desc = str(opt.description)
        self.assertIn("Savukku Shankar", desc)
        self.assertIn("AI voice-over", desc)
        self.assertIn("https://www.youtube.com/@savukkumedianetwork", desc)
        self.assertEqual(str(opt.banner), "assets/branding/savukku/banner.png")
        self.assertEqual(str(opt.watermark), "assets/branding/savukku/watermark.png")
        self.assertTrue((ROOT / str(opt.banner)).is_file())
        self.assertTrue((ROOT / str(opt.watermark)).is_file())
        titles = [p["title"] for p in opt.playlists]
        self.assertEqual(titles, ["Savukku Shankar", "Tamil Nadu Politics"])
        types = [s["type"] for s in opt.sections]
        self.assertEqual(types, ["recentUploads", "popularUploads", "singlePlaylist", "singlePlaylist"])


if __name__ == "__main__":
    unittest.main()
