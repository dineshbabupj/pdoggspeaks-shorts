"""Tests for fetcher cookie handling and yt-dlp client fallback (no network)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from shorts_auto import fetcher


def _env_without_cookies():
    env = dict(os.environ)
    env.pop("YT_COOKIES", None)
    env.pop("YT_COOKIES_FROM_BROWSER", None)
    return mock.patch.dict(os.environ, env, clear=True)


class BrowserCookieSpecTests(unittest.TestCase):
    def test_empty_returns_none(self):
        with _env_without_cookies():
            self.assertIsNone(fetcher._browser_cookie_spec())

    def test_browser_only(self):
        with mock.patch.dict(os.environ, {"YT_COOKIES_FROM_BROWSER": "chromium"}, clear=False):
            self.assertEqual(fetcher._browser_cookie_spec(), ("chromium", None, None, None))

    def test_browser_profile_keyring(self):
        with mock.patch.dict(os.environ, {"YT_COOKIES_FROM_BROWSER": "Chromium:Default:basic"}, clear=False):
            self.assertEqual(fetcher._browser_cookie_spec(), ("chromium", "Default", "basic", None))

    def test_blank_browser_returns_none(self):
        with mock.patch.dict(os.environ, {"YT_COOKIES_FROM_BROWSER": " :Default"}, clear=False):
            self.assertIsNone(fetcher._browser_cookie_spec())


class _FakeYDL:
    """Context manager capturing yt-dlp options and returning canned results."""

    calls: list[dict] = []
    results: list[object] = []

    def __init__(self, opts):
        self.opts = opts
        _FakeYDL.calls.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        result = _FakeYDL.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class ExtractInfoFallbackTests(unittest.TestCase):
    def setUp(self):
        _FakeYDL.calls = []
        _FakeYDL.results = []

    def test_browser_cookies_are_passed_to_ytdlp(self):
        _FakeYDL.results = [{"id": "abc"}]
        env = dict(os.environ)
        env.pop("YT_COOKIES", None)
        env["YT_COOKIES_FROM_BROWSER"] = "chromium:Default"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(fetcher.yt_dlp, "YoutubeDL", _FakeYDL):
            info = fetcher._extract_info_with_fallback("https://example.test/v", {"quiet": True}, None)
        self.assertEqual(info["id"], "abc")
        opts = _FakeYDL.calls[0]
        self.assertEqual(opts["cookiesfrombrowser"], ("chromium", "Default", None, None))
        self.assertNotIn("cookiefile", opts)

    def test_cookie_file_wins_over_browser_cookies(self):
        _FakeYDL.results = [{"id": "abc"}]
        env = dict(os.environ)
        env["YT_COOKIES_FROM_BROWSER"] = "chromium"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(fetcher.yt_dlp, "YoutubeDL", _FakeYDL):
            fetcher._extract_info_with_fallback("https://example.test/v", {"quiet": True}, "/tmp/cookies.txt")
        opts = _FakeYDL.calls[0]
        self.assertEqual(opts["cookiefile"], "/tmp/cookies.txt")
        self.assertNotIn("cookiesfrombrowser", opts)

    def test_rotates_player_client_on_bot_check(self):
        _FakeYDL.results = [
            Exception("ERROR: Sign in to confirm you're not a bot"),
            {"id": "ok"},
        ]
        with _env_without_cookies(), \
                mock.patch.object(fetcher.yt_dlp, "YoutubeDL", _FakeYDL), \
                mock.patch.object(fetcher.time, "sleep", lambda *_: None):
            info = fetcher._extract_info_with_fallback("https://example.test/v", {"quiet": True}, None)
        self.assertEqual(info["id"], "ok")
        self.assertNotIn("extractor_args", _FakeYDL.calls[0])
        self.assertEqual(_FakeYDL.calls[1]["extractor_args"], {"youtube": {"player_client": ["web_embedded"]}})

    def test_all_clients_blocked_raises(self):
        _FakeYDL.results = [Exception("Sign in to confirm you're not a bot") for _ in fetcher._PLAYER_CLIENT_FALLBACKS]
        with _env_without_cookies(), \
                mock.patch.object(fetcher.yt_dlp, "YoutubeDL", _FakeYDL), \
                mock.patch.object(fetcher.time, "sleep", lambda *_: None):
            with self.assertRaises(fetcher.FetchError):
                fetcher._extract_info_with_fallback("https://example.test/v", {"quiet": True}, None)

    def test_non_bot_error_is_not_retried(self):
        _FakeYDL.results = [ValueError("boom")]
        with _env_without_cookies(), mock.patch.object(fetcher.yt_dlp, "YoutubeDL", _FakeYDL):
            with self.assertRaises(ValueError):
                fetcher._extract_info_with_fallback("https://example.test/v", {"quiet": True}, None)
        self.assertEqual(len(_FakeYDL.calls), 1)


if __name__ == "__main__":
    unittest.main()
