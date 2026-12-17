"""Tests for YouTube API helpers, quota charging, LLM client/JSON extraction and alerts."""
from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.helpers import TempDirMixin, make_project, minimal_channel_yaml

from shorts_auto import alerts, llm, youtube_api
from shorts_auto.config import ConfigError, load_config
from shorts_auto.db import DB
from shorts_auto.llm import LLMClient, LLMError, extract_json
from shorts_auto.scheduling import QuotaExceeded, QuotaTracker
from shorts_auto.youtube_api import (
    COMMENT_COST,
    UPLOAD_COST,
    UploadFailed,
    build_upload_body,
    build_youtube_client,
    fetch_video_stats,
    post_comment,
    resolve_channel_id,
    upload_short,
)

UTC = timezone.utc


class FakeUploadRequest:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def next_chunk(self):
        return self._chunks.pop(0)


class FakeResource:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeYouTube:
    def __init__(self, chunks=None, video_id="YT123", stats=None, comment_id="COMMENT1", handle_id="UCdest000000000000000000"):
        self.insert_calls = []
        self.list_calls = []
        self.comment_calls = []
        self.channel_calls = []
        self.chunks = chunks if chunks is not None else [(None, None), (None, {"id": video_id})]
        self.stats = stats or {}
        self.comment_id = comment_id
        self.handle_id = handle_id

    def videos(self):
        outer = self

        class Videos:
            def insert(self, **kw):
                outer.insert_calls.append(kw)
                return FakeUploadRequest(outer.chunks)

            def list(self, **kw):
                outer.list_calls.append(kw)
                return FakeResource(lambda: {"items": [
                    {"id": vid, "statistics": {"viewCount": str(outer.stats.get(vid, {}).get("views", 0)),
                                               "likeCount": str(outer.stats.get(vid, {}).get("likes", 0))}}
                    for vid in kw.get("id", "").split(",") if vid
                ]})

        return Videos()

    def commentThreads(self):
        outer = self

        class Comments:
            def insert(self, **kw):
                outer.comment_calls.append(kw)
                return FakeResource(lambda: {"id": outer.comment_id})

        return Comments()

    def channels(self):
        outer = self

        class Channels:
            def list(self, **kw):
                outer.channel_calls.append(kw)
                return FakeResource(lambda: {"items": [{"id": outer.handle_id}] if outer.handle_id else []})

        return Channels()


class YouTubeTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        root = make_project(self.tmp, channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        self.app = load_config(root)
        self.ch = self.app.channels["alpha"]
        self.db = DB(":memory:")
        self.quota = QuotaTracker(self.db, "alpha", 10000)
        self.now = datetime(2026, 12, 17, 1, 0, tzinfo=UTC)
        self.video = self.tmp / "short.mp4"
        self.video.write_bytes(b"0" * 2048)
        self.meta = {
            "title": "IND vs SL review: six bowlers and no depth",
            "description": "desc\n▶ Watch the full video: https://www.youtube.com/watch?v=x",
            "tags": ["cricket", "IND vs SL"], "language": "en",
            "pinned_comment": "Comment bait\n\n▶ Full video: https://www.youtube.com/watch?v=x",
        }

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def test_build_upload_body_scheduled_is_private_with_publish_at(self):
        publish = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
        body = build_upload_body(self.meta["title"], self.meta["description"], self.meta["tags"], publish, self.ch)
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["status"]["publishAt"], "2026-12-17T06:30:00Z")
        self.assertFalse(body["status"]["selfDeclaredMadeForKids"])
        self.assertEqual(body["snippet"]["categoryId"], "17")
        self.assertEqual(body["snippet"]["title"], self.meta["title"])
        self.assertEqual(body["snippet"]["tags"], ["cricket", "IND vs SL"])
        self.assertNotIn("publishAt", build_upload_body("t", "d", [], None, self.ch)["status"])

    def test_upload_short_success_spends_quota(self):
        yt = FakeYouTube(chunks=[(None, None), (None, None), (None, {"id": "YT123"})])
        publish = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
        res = upload_short(yt, self.video, self.meta, publish, self.ch, quota=self.quota, now=self.now)
        self.assertEqual(res["video_id"], "YT123")
        self.assertEqual(res["quota_units"], UPLOAD_COST)
        self.assertEqual(res["privacy"], "private")
        self.assertEqual(res["publish_at"], "2026-12-17T06:30:00Z")
        self.assertEqual(len(yt.insert_calls), 1)
        self.assertEqual(yt.insert_calls[0]["body"]["snippet"]["title"], self.meta["title"])
        self.assertEqual(self.quota.used(self.now), 1600)

    def test_upload_short_missing_file_and_no_video_id(self):
        with self.assertRaises(UploadFailed):
            upload_short(FakeYouTube(), self.tmp / "missing.mp4", self.meta, None, self.ch, quota=self.quota, now=self.now)
        self.assertEqual(self.quota.used(self.now), 0)  # nothing charged before the file check? file check is first
        yt = FakeYouTube(chunks=[(None, {})])
        with self.assertRaises(UploadFailed):
            upload_short(yt, self.video, self.meta, None, self.ch, quota=self.quota, now=self.now)

    def test_upload_short_refuses_when_quota_exhausted(self):
        poor = QuotaTracker(self.db, "alpha", 1000)
        yt = FakeYouTube()
        with self.assertRaises(QuotaExceeded):
            upload_short(yt, self.video, self.meta, None, self.ch, quota=poor, now=self.now)
        self.assertEqual(yt.insert_calls, [])
        self.assertEqual(poor.used(self.now), 0)

    def test_upload_retries_transient_http_errors(self):
        from googleapiclient.errors import HttpError
        from httplib2 import Response

        class FlakyRequest(FakeUploadRequest):
            def __init__(self, outer):
                super().__init__([(None, None), "fail", (None, {"id": "YTSLOW"})])
                self.outer = outer

            def next_chunk(self):
                chunk = self._chunks.pop(0)
                if chunk == "fail":
                    raise HttpError(Response({"status": 503}), b"unavailable")
                return chunk

        class Flaky(FakeYouTube):
            def videos(self):
                outer = self

                class Videos:
                    def insert(self, **kw):
                        outer.insert_calls.append(kw)
                        return FlakyRequest(outer)

                return Videos()

        yt = Flaky()
        with mock.patch("time.sleep", return_value=None):
            res = upload_short(yt, self.video, self.meta, None, self.ch, quota=self.quota, now=self.now, max_retries=2)
        self.assertEqual(res["video_id"], "YTSLOW")

    def test_post_comment(self):
        yt = FakeYouTube(comment_id="C9")
        self.assertIsNone(post_comment(yt, "YT1", "   ", quota=self.quota, now=self.now))
        cid = post_comment(yt, "YT1", self.meta["pinned_comment"], quota=self.quota, now=self.now)
        self.assertEqual(cid, "C9")
        self.assertEqual(self.quota.used(self.now), COMMENT_COST)
        body = yt.comment_calls[0]["body"]
        self.assertEqual(body["snippet"]["videoId"], "YT1")
        self.assertIn("Full video", body["snippet"]["topLevelComment"]["snippet"]["textOriginal"])

    def test_fetch_video_stats_chunks_50(self):
        ids = [f"v{i}" for i in range(55)]
        yt = FakeYouTube(stats={f"v{i}": {"views": i * 10, "likes": i} for i in range(55)})
        stats = fetch_video_stats(yt, ids, quota=self.quota, now=self.now)
        self.assertEqual(len(yt.list_calls), 2)
        self.assertEqual(len(stats), 55)
        self.assertEqual(stats["v10"], {"views": 100, "likes": 10})
        self.assertEqual(self.quota.used(self.now), 2)

    def test_resolve_channel_id(self):
        yt = FakeYouTube(handle_id="UCDEST")
        self.assertEqual(resolve_channel_id(yt, "https://www.youtube.com/@myshorts"), "UCDEST")
        self.assertEqual(yt.channel_calls[0]["forHandle"], "myshorts")
        self.assertIsNone(resolve_channel_id(FakeYouTube(handle_id=None), "@nope"))

    def test_build_youtube_client_requires_env(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError):
                build_youtube_client(self.ch)


class ExtractJsonTests(unittest.TestCase):
    def test_plain_and_fenced(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(extract_json('Here you go:\n```json\n{"a": [1, 2]}\n```\nDone'), {"a": [1, 2]})
        self.assertEqual(extract_json('prefix {"a": {"b": "}"}, "c": 2} suffix'), {"a": {"b": "}"}, "c": 2})

    def test_invalid_raises(self):
        with self.assertRaises(LLMError):
            extract_json(None)
        with self.assertRaises(LLMError):
            extract_json("no json here at all")


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append({"url": url, "headers": headers, "json": json})
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _ok(content):
    return FakeResponse(200, {"choices": [{"message": {"content": content}}]})


class LLMClientTests(unittest.TestCase):
    def _client(self, session, **kw):
        return LLMClient(
            base_url="https://llm.example/v1", api_key="k", model="primary", fallback_model="backup",
            max_retries=1, fallback={"base_url": "https://gem.example/v1", "api_key": "g", "model": "gemini"},
            session=session, **kw,
        )

    def test_chat_falls_back_to_backup_model_then_provider(self):
        session = FakeSession([
            FakeResponse(404, {"error": "no such model"}, text="not found"),
            FakeResponse(500, text="server error"),
            FakeResponse(503, text="still down"),
            _ok('{"ok": true}'),
        ])
        client = self._client(session)
        with mock.patch("time.sleep", return_value=None):
            out = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(out, '{"ok": true}')
        models = [p["json"]["model"] for p in session.posts]
        self.assertEqual(models, ["primary", "backup", "backup", "gemini"])
        self.assertEqual(session.posts[3]["url"], "https://gem.example/v1/chat/completions")

    def test_chat_json_repairs_invalid_json(self):
        session = FakeSession([_ok("not json"), _ok('{"a": 1}')])
        client = self._client(session)
        out = client.chat_json([{"role": "user", "content": "give json"}])
        self.assertEqual(out, {"a": 1})
        self.assertEqual(len(session.posts), 2)
        self.assertEqual(session.posts[1]["json"]["temperature"], 0.0)

    def test_chat_json_raises_after_all_attempts(self):
        session = FakeSession([FakeResponse(401, text="bad key")] * 10)
        client = self._client(session)
        with self.assertRaises(LLMError):
            client.chat_json([{"role": "user", "content": "x"}])

    def test_from_config_requires_key_and_sets_fallback(self):
        root = make_project(tempfile_dir(), channels={"alpha.yaml": minimal_channel_yaml("alpha")})
        app = load_config(root)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMError):
                LLMClient.from_config(app)
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "oc_sk_test", "GEMINI_API_KEY": "gem-key"}, clear=False):
            client = LLMClient.from_config(app)
        self.assertEqual(client.base_url, "https://opencode.ai/inference/openai/v1")
        self.assertEqual(client.model, "deepseek-v4.1-flash-free")
        self.assertEqual(client.fallback_model, "big-pickle")
        self.assertEqual(client.fallback.get("model"), "gemini-3.5-flash-lite")

    def test_hard_usage_limit_moves_to_next_provider_without_retrying(self):
        limit_body = '{"type":"error","error":{"type":"FreeUsageLimitError","message":"Free usage limit reached."}}'
        session = FakeSession([
            FakeResponse(429, text=limit_body),
            FakeResponse(429, text=limit_body),
            _ok("recovered"),
        ])
        client = self._client(session)
        with mock.patch("time.sleep", side_effect=AssertionError("hard limits must not sleep/retry")), \
                mock.patch("shorts_auto.llm.log.warning"):
            out = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(out, "recovered")
        models = [p["json"]["model"] for p in session.posts]
        self.assertEqual(models, ["primary", "backup", "gemini"])


class AlertTests(unittest.TestCase):
    def test_no_channels_configured_is_silent_noop(self):
        class Cfg(dict):
            pass

        cfg = Cfg(telegram_token_env="TELEGRAM_BOT_TOKEN", telegram_chat_env="TELEGRAM_CHAT_ID",
                  smtp_host_env="SMTP_HOST", smtp_port_env="SMTP_PORT", smtp_user_env="SMTP_USER",
                  smtp_pass_env="SMTP_PASS", email_to_env="ALERT_EMAIL_TO")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(alerts.send_telegram(cfg, "x"))
            self.assertFalse(alerts.send_email(cfg, "s", "b"))
            self.assertFalse(alerts.send_alert(type("A", (), {"alerts": cfg})(), "subj", "body"))

    def test_telegram_sent_when_configured(self):
        cfg = {"telegram_token_env": "TG", "telegram_chat_env": "TC"}
        env = {"TG": "token123", "TC": "999"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("shorts_auto.alerts.requests.post", return_value=FakeResponse(200, {"ok": True})) as post:
            self.assertTrue(alerts.send_telegram(cfg, "hello"))
        self.assertEqual(post.call_args[0][0], "https://api.telegram.org/bottoken123/sendMessage")
        self.assertEqual(post.call_args[1]["json"]["chat_id"], "999")


def tempfile_dir():
    import tempfile

    return tempfile.mkdtemp(prefix="shorts_llm_")


if __name__ == "__main__":
    unittest.main()
