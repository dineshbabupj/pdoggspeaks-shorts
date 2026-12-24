"""Tests for Facebook Page Reels + Instagram Reels cross-posting."""
from __future__ import annotations

import errno
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from shorts_auto import crosspost
from shorts_auto.config import AttrDict
from shorts_auto.db import DB

UTC = timezone.utc


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, text: str | None = None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self):
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def _next(self):
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def request(self, method, url, **kw):
        if hasattr(kw.get("data"), "read"):
            kw["body"] = kw["data"].read()
        self.calls.append({"method": method, "url": url, **kw})
        return self._next()

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


def _channel(**crosspost_cfg) -> AttrDict:
    cfg = {"enabled": True, "platforms": ["facebook", "instagram"], "retry_limit": 3}
    cfg.update(crosspost_cfg)
    return AttrDict({"name": "testchan", "enabled": True, "crosspost": cfg})


def _channel_named(name: str, suffix: str, platforms: list[str] | None = None) -> AttrDict:
    return AttrDict({
        "name": name,
        "enabled": True,
        "crosspost": {
            "enabled": True,
            "platforms": platforms or ["facebook", "instagram"],
            "retry_limit": 3,
            "facebook": {
                "page_id_secret": f"META_PAGE_ID_{suffix}",
                "token_secret": f"META_PAGE_ACCESS_TOKEN_{suffix}",
            },
            "instagram": {
                "user_id_secret": f"META_IG_USER_ID_{suffix}",
                "token_secret": f"META_PAGE_ACCESS_TOKEN_{suffix}",
            },
        },
    })


def _seed_clip(
    db: DB, path: Path, caption: str = "Hook line\n\n▶ Watch the full video: https://youtu.be/x\n#shorts",
    channel: str = "testchan",
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake-mp4-data" * 32)
    clip_id = db.add_clip(
        channel=channel, video_id="vid00000001", start_sec=0, end_sec=15, duration_sec=15,
        quote="q", hook_text="h", format="hook_card", dedupe_hash="h-" + path.name,
        file_path=str(path), status="scheduled",
        meta_json=json.dumps({"description": caption}),
    )
    assert clip_id is not None
    return clip_id


class FacebookReelTests(unittest.TestCase):
    def test_start_upload_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "short.mp4"
            path.write_bytes(b"0123456789")
            session = FakeSession([
                FakeResponse(200, {"video_id": "v123", "upload_url": "https://rupload.facebook.com/video-upload/v23.0/v123"}),
                FakeResponse(200, {"success": True}),
                FakeResponse(200, {"success": True}),
            ])
            remote = crosspost.publish_facebook_reel(
                session, page_id="page1", token="tok", video_path=path,
                description="Caption here", sleep=lambda _: None,
            )
            self.assertEqual(remote, "v123")
            self.assertEqual(len(session.calls), 3)
            start, upload, finish = session.calls
            self.assertTrue(start["url"].endswith("/v23.0/page1/video_reels"))
            self.assertEqual(start["data"]["upload_phase"], "start")
            self.assertEqual(upload["url"], "https://rupload.facebook.com/video-upload/v23.0/v123")
            self.assertEqual(upload["headers"]["Authorization"], "OAuth tok")
            self.assertEqual(upload["headers"]["offset"], "0")
            self.assertEqual(upload["headers"]["file_size"], "10")
            self.assertEqual(upload["body"], b"0123456789")
            self.assertTrue(finish["url"].endswith("/v23.0/page1/video_reels"))
            self.assertEqual(finish["data"]["upload_phase"], "finish")
            self.assertEqual(finish["data"]["video_id"], "v123")
            self.assertEqual(finish["data"]["video_state"], "PUBLISHED")
            self.assertEqual(finish["data"]["description"], "Caption here")
            self.assertEqual(finish["data"]["access_token"], "tok")

    def test_start_error_is_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "short.mp4"
            path.write_bytes(b"x")
            session = FakeSession([
                FakeResponse(400, {"error": {"message": "Invalid token", "code": 190, "fbtrace_id": "trace1"}}),
            ])
            with self.assertRaises(crosspost.MetaError) as ctx:
                crosspost.publish_facebook_reel(
                    session, page_id="page1", token="bad", video_path=path,
                    description="d", sleep=lambda _: None,
                )
            self.assertEqual(ctx.exception.code, 190)
            self.assertEqual(ctx.exception.fbtrace_id, "trace1")
            self.assertEqual(len(session.calls), 1)


class InstagramReelTests(unittest.TestCase):
    def test_poll_until_finished_then_publish(self):
        session = FakeSession([
            FakeResponse(200, {"id": "container1"}),
            FakeResponse(200, {"status_code": "IN_PROGRESS"}),
            FakeResponse(200, {"status_code": "FINISHED"}),
            FakeResponse(200, {"id": "media1"}),
        ])
        slept: list[float] = []
        remote = crosspost.publish_instagram_reel(
            session, ig_user_id="ig1", token="tok",
            video_url="https://pub.example/short.mp4", caption="hello",
            poll_interval=3, sleep=slept.append,
        )
        self.assertEqual(remote, "media1")
        self.assertEqual(slept, [3])
        self.assertEqual(len(session.calls), 4)
        create, poll1, poll2, publish = session.calls
        self.assertTrue(create["url"].endswith("/v23.0/ig1/media"))
        self.assertEqual(create["data"]["media_type"], "REELS")
        self.assertEqual(create["data"]["video_url"], "https://pub.example/short.mp4")
        self.assertEqual(create["data"]["caption"], "hello")
        self.assertEqual(create["data"]["share_to_feed"], "true")
        self.assertTrue(poll1["params"]["fields"].startswith("status_code"))
        self.assertEqual(publish["data"]["creation_id"], "container1")
        self.assertTrue(publish["url"].endswith("/v23.0/ig1/media_publish"))

    def test_error_status_raises_and_skips_publish(self):
        session = FakeSession([
            FakeResponse(200, {"id": "container1"}),
            FakeResponse(200, {"status_code": "ERROR", "status": "The video could not be downloaded"}),
        ])
        with self.assertRaises(crosspost.MetaError) as ctx:
            crosspost.publish_instagram_reel(
                session, ig_user_id="ig1", token="tok",
                video_url="https://pub.example/short.mp4", caption="hello",
                sleep=lambda _: None,
            )
        self.assertIn("could not be downloaded", str(ctx.exception))
        self.assertEqual(len(session.calls), 2)

    def test_timeout_raises(self):
        session = FakeSession([
            FakeResponse(200, {"id": "container1"}),
            FakeResponse(200, {"status_code": "IN_PROGRESS"}),
            FakeResponse(200, {"status_code": "IN_PROGRESS"}),
        ])
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds

        with self.assertRaises(crosspost.MetaError) as ctx:
            crosspost.publish_instagram_reel(
                session, ig_user_id="ig1", token="tok",
                video_url="https://pub.example/short.mp4", caption="hello",
                poll_timeout=5, poll_interval=3, sleep=sleep, clock=lambda: now[0],
            )
        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(len(session.calls), 3)

    def test_caption_is_truncated_to_instagram_limit(self):
        session = FakeSession([
            FakeResponse(200, {"id": "c1"}),
            FakeResponse(200, {"status_code": "FINISHED"}),
            FakeResponse(200, {"id": "m1"}),
        ])
        crosspost.publish_instagram_reel(
            session, ig_user_id="ig1", token="tok",
            video_url="https://pub.example/v.mp4", caption="x" * 5000,
            sleep=lambda _: None,
        )
        self.assertEqual(len(session.calls[0]["data"]["caption"]), crosspost.IG_CAPTION_LIMIT)


class GraphRequestTests(unittest.TestCase):
    def test_retries_rate_limit(self):
        slept: list[float] = []
        session = FakeSession([
            FakeResponse(429, {"error": {"message": "rate limited", "code": 4}}),
            FakeResponse(200, {"ok": True}),
        ])
        res = crosspost.graph_request(session, "GET", "https://graph.facebook.com/x", sleep=slept.append)
        self.assertEqual(res, {"ok": True})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(slept), 1)

    def test_non_retryable_error_has_details(self):
        session = FakeSession([
            FakeResponse(400, {"error": {"message": "Invalid OAuth access token", "code": 190,
                                         "error_subcode": 463, "fbtrace_id": "tr"}}),
        ])
        with self.assertRaises(crosspost.MetaError) as ctx:
            crosspost.graph_request(session, "POST", "https://graph.facebook.com/x", sleep=lambda _: None)
        err = ctx.exception
        self.assertEqual(err.code, 190)
        self.assertEqual(err.subcode, 463)
        self.assertEqual(err.http_status, 400)
        self.assertEqual(err.fbtrace_id, "tr")
        self.assertIn("Invalid OAuth", str(err))
        self.assertEqual(len(session.calls), 1)


class TokenResolutionTests(unittest.TestCase):
    def test_page_token_is_returned_without_extra_call(self):
        session = FakeSession([FakeResponse(200, {"id": "page1", "name": "Savukku Vagayara"})])
        token = crosspost.resolve_page_token(session, "page-tok", page_id="page1")
        self.assertEqual(token, "page-tok")
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].endswith("/me"))
        self.assertEqual(session.calls[0]["params"]["fields"], "id,name")

    def test_user_token_is_exchanged_for_matching_page_token(self):
        session = FakeSession([
            FakeResponse(200, {"id": "user1", "name": "Dinesh"}),
            FakeResponse(200, {"data": [
                {"id": "other", "name": "Other", "access_token": "other-tok"},
                {"id": "page1", "name": "Savukku Vagayara", "access_token": "page-tok"},
            ]}),
        ])
        token = crosspost.resolve_page_token(session, "user-tok", page_id="page1")
        self.assertEqual(token, "page-tok")
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(session.calls[1]["url"].endswith("/me/accounts"))
        self.assertIn("access_token", session.calls[1]["params"]["fields"])
        self.assertEqual(session.calls[1]["params"]["access_token"], "user-tok")

    def test_retry_with_page_token_recovers_from_user_token_error(self):
        session = FakeSession([
            FakeResponse(200, {"id": "user1", "name": "Dinesh"}),
            FakeResponse(200, {"data": [{"id": "page1", "access_token": "page-tok"}]}),
        ])
        seen: list[str] = []

        def action(tok: str) -> str:
            seen.append(tok)
            if tok == "user-tok":
                raise crosspost.MetaError("must be granted before impersonating a page", code=190)
            return "fb123"

        remote = crosspost._retry_with_page_token(
            action, session, "user-tok", page_id="page1", sleep=lambda _: None,
        )
        self.assertEqual(remote, "fb123")
        self.assertEqual(seen, ["user-tok", "page-tok"])

    def test_retry_keeps_original_error_when_token_cannot_be_resolved(self):
        def action(tok: str) -> str:
            raise crosspost.MetaError("Cannot call API for app 1 on behalf of user 2", code=200)

        with mock.patch.object(crosspost, "resolve_page_token",
                               side_effect=crosspost.MetaError("still blocked", code=200)):
            with self.assertRaises(crosspost.MetaError) as ctx:
                crosspost._retry_with_page_token(
                    action, object(), "user-tok", page_id="page1", sleep=lambda _: None,
                )
        self.assertIn("Cannot call API for app 1", str(ctx.exception))
        self.assertEqual(ctx.exception.code, 200)


class MediaServerTests(unittest.TestCase):
    def test_busy_port_falls_back_to_free_port_and_publishes_it(self):
        class FakeHTTPD:
            def __init__(self):
                self.server_address = ("0.0.0.0", 54321)
                self._stop = threading.Event()
                self.closed = False

            def serve_forever(self):
                self._stop.wait(5)

            def shutdown(self):
                self._stop.set()

            def server_close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "day"
            root.mkdir()
            fake = FakeHTTPD()
            published: list[int] = []
            unpublished: list[int] = []
            with mock.patch.object(
                crosspost, "ThreadingHTTPServer",
                side_effect=[OSError(errno.EADDRINUSE, "Address already in use"), fake],
            ):
                server = crosspost.MediaServer(
                    root, port=crosspost.DEFAULT_PORT,
                    publish_fn=lambda port: (published.append(port) or "https://pub.example"),
                    unpublish_fn=lambda port: unpublished.append(port),
                )
                server.start()
                try:
                    self.assertEqual(server.port, 54321)
                    self.assertEqual(published, [54321])
                finally:
                    server.stop()
            self.assertTrue(fake.closed)
            self.assertEqual(unpublished, [54321])

    def test_serves_full_and_range_requests_and_unpublishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "day"
            root.mkdir()
            (root / "clip one.mp4").write_bytes(b"0123456789")
            (base / "secret.txt").write_bytes(b"secret")
            published: list[int] = []
            unpublished: list[int] = []
            server = crosspost.MediaServer(
                root, port=0,
                publish_fn=lambda port: (published.append(port) or "https://pub.example"),
                unpublish_fn=lambda port: unpublished.append(port),
            )
            server.start()
            try:
                self.assertEqual(server.url_for(root / "clip one.mp4"), "https://pub.example/clip%20one.mp4")
                port = server._httpd.server_address[1]  # type: ignore[union-attr]
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/clip%20one.mp4")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("Content-Type"), "video/mp4")
                self.assertEqual(resp.getheader("Accept-Ranges"), "bytes")
                self.assertEqual(resp.read(), b"0123456789")

                conn.request("GET", "/clip%20one.mp4", headers={"Range": "bytes=2-5"})
                resp = conn.getresponse()
                self.assertEqual(resp.status, 206)
                self.assertEqual(resp.getheader("Content-Range"), "bytes 2-5/10")
                self.assertEqual(resp.getheader("Content-Length"), "4")
                self.assertEqual(resp.read(), b"2345")

                conn.request("HEAD", "/clip%20one.mp4")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("Content-Length"), "10")
                self.assertEqual(resp.read(), b"")

                conn.request("GET", "/../secret.txt")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 404)
                resp.read()
                conn.close()
            finally:
                server.stop()
            self.assertEqual(unpublished, [published[0]])
            self.assertEqual(server.base_url, "")


class VerifyCredentialsTests(unittest.TestCase):
    def test_verify_reports_linked_professional_account(self):
        session = FakeSession([
            FakeResponse(200, {"id": "page1", "name": "Dinesh",
                               "instagram_business_account": {"id": "ig1", "username": "dinesh.ig"}}),
            FakeResponse(200, {"id": "ig1", "username": "dinesh.ig", "account_type": "BUSINESS"}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "ptok", "META_IG_USER_ID": "ig1",
        }):
            info = crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)
        self.assertEqual(info["page_name"], "Dinesh")
        self.assertTrue(info["page_id_matches"])
        self.assertTrue(info["linked"])
        self.assertTrue(info["professional"])
        self.assertEqual(info["ig_username"], "dinesh.ig")
        self.assertEqual(len(session.calls), 2)
        self.assertIn("instagram_business_account", session.calls[0]["params"]["fields"])

    def test_personal_account_is_reported_as_not_professional(self):
        session = FakeSession([
            FakeResponse(200, {"id": "page1", "name": "Dinesh",
                               "instagram_business_account": {"id": "ig1", "username": "dinesh.ig"}}),
            FakeResponse(200, {"id": "ig1", "username": "dinesh.ig", "account_type": "PERSONAL"}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "ptok", "META_IG_USER_ID": "ig1",
        }):
            info = crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)
        self.assertFalse(info["professional"])
        self.assertTrue(info["linked"])

    def test_missing_account_type_field_falls_back_to_page_link_and_quota(self):
        session = FakeSession([
            FakeResponse(200, {"id": "page1", "name": "Dinesh",
                               "instagram_business_account": {"id": "ig1", "username": "dinesh.ig"}}),
            FakeResponse(400, {"error": {
                "message": "(#100) Tried accessing nonexisting field (account_type)",
                "code": 100,
            }}),
            FakeResponse(200, {"id": "ig1", "username": "dinesh.ig"}),
            FakeResponse(200, {"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "ptok", "META_IG_USER_ID": "ig1",
        }):
            info = crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)
        self.assertEqual(info["ig_username"], "dinesh.ig")
        self.assertEqual(info["ig_account_type"], "PROFESSIONAL")
        self.assertTrue(info["linked"])
        self.assertTrue(info["professional"])
        self.assertEqual(len(session.calls), 4)
        self.assertNotIn("account_type", session.calls[2]["params"]["fields"])
        self.assertTrue(session.calls[3]["url"].endswith("/ig1/content_publishing_limit"))

    def test_fallback_without_quota_is_not_professional(self):
        session = FakeSession([
            FakeResponse(200, {"id": "page1", "name": "Dinesh",
                               "instagram_business_account": {"id": "ig1", "username": "dinesh.ig"}}),
            FakeResponse(400, {"error": {
                "message": "(#100) Tried accessing nonexisting field (account_type)",
                "code": 100,
            }}),
            FakeResponse(200, {"id": "ig1", "username": "dinesh.ig"}),
            FakeResponse(200, {}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "ptok", "META_IG_USER_ID": "ig1",
        }):
            info = crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)
        self.assertTrue(info["linked"])
        self.assertFalse(info["professional"])

    def test_other_ig_errors_are_not_swallowed_by_fallback(self):
        session = FakeSession([
            FakeResponse(200, {"id": "page1", "name": "Dinesh",
                               "instagram_business_account": {"id": "ig1", "username": "dinesh.ig"}}),
            FakeResponse(400, {"error": {"message": "(#100) Some other invalid field", "code": 100}}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "ptok", "META_IG_USER_ID": "ig1",
        }):
            with self.assertRaises(crosspost.MetaError):
                crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)

    def test_wrong_page_token_check_raises(self):
        session = FakeSession([FakeResponse(401, {"error": {"message": "Error validating access token", "code": 190}})])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "bad", "META_IG_USER_ID": "ig1",
        }):
            with self.assertRaises(crosspost.MetaError):
                crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)

    def test_user_token_is_resolved_before_checking_page_and_ig(self):
        session = FakeSession([
            FakeResponse(400, {"error": {
                "message": "(#100) Tried accessing nonexisting field (instagram_business_account) on node type (User)",
                "code": 100,
            }}),
            FakeResponse(200, {"id": "user1", "name": "Dinesh"}),
            FakeResponse(200, {"data": [{
                "id": "page1", "name": "Savukku Vagayara", "access_token": "resolved-page-tok",
                "instagram_business_account": {"id": "ig1", "username": "savukkuvagayara"},
            }]}),
            FakeResponse(200, {
                "id": "page1", "name": "Savukku Vagayara",
                "instagram_business_account": {"id": "ig1", "username": "savukkuvagayara"},
            }),
            FakeResponse(200, {"id": "ig1", "username": "savukkuvagayara", "account_type": "BUSINESS"}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1", "META_PAGE_ACCESS_TOKEN": "user-tok", "META_IG_USER_ID": "ig1",
        }):
            info = crosspost.verify_credentials(_channel(), session=session, sleep=lambda _: None)
        self.assertTrue(info["page_id_matches"])
        self.assertTrue(info["linked"])
        self.assertTrue(info["professional"])
        self.assertEqual(info["ig_username"], "savukkuvagayara")
        self.assertEqual(len(session.calls), 5)
        self.assertEqual(session.calls[1]["params"]["access_token"], "user-tok")
        self.assertTrue(session.calls[2]["url"].endswith("/me/accounts"))
        self.assertEqual(session.calls[3]["params"]["access_token"], "resolved-page-tok")
        self.assertEqual(session.calls[4]["params"]["access_token"], "resolved-page-tok")


class QueueAndProcessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="crosspost_test_")
        self.tmp = Path(self._tmp.name)
        self.db = DB(":memory:")
        self.ch = _channel()
        self.env = mock.patch.dict(os.environ, {
            "META_PAGE_ID": "page1",
            "META_PAGE_ACCESS_TOKEN": "ptok",
            "META_IG_USER_ID": "ig1",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.db.close()
        self._tmp.cleanup()

    def _queue(self, due: datetime, name: str = "clip.mp4") -> tuple[int, int]:
        clip_id = _seed_clip(self.db, self.tmp / "day" / name)
        upload_id = self.db.add_upload(
            clip_id=clip_id, channel="testchan", video_id="vid00000001", title="t",
            publish_at=crosspost.iso(due), status="scheduled", uploaded_at=crosspost.iso(due - timedelta(hours=4)),
        )
        queued = crosspost.queue_crossposts(
            self.db, self.ch, clip_id=clip_id, upload_id=upload_id, publish_at=due
        )
        return clip_id, upload_id

    def test_queue_creates_one_row_per_platform_and_is_idempotent(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        clip_id, upload_id = self._queue(due)
        self.assertEqual(self.db.crosspost_summary("testchan"), {"pending": 2})
        # queueing the same clip again must not duplicate rows
        self.assertEqual(crosspost.queue_crossposts(
            self.db, self.ch, clip_id=clip_id, upload_id=upload_id, publish_at=due
        ), 0)
        self.assertEqual(len(self.db.crossposts_recent("testchan")), 2)
        self.assertEqual(self.db.due_crossposts("testchan", due - timedelta(seconds=1)), [])
        self.assertEqual(len(self.db.due_crossposts("testchan", due)), 2)

    def test_queue_skips_when_credentials_missing(self):
        with mock.patch.dict(os.environ, {"META_IG_USER_ID": ""}):
            self.assertEqual(crosspost.missing_secrets(self.ch), ["META_IG_USER_ID"])
            clip_id = _seed_clip(self.db, self.tmp / "day" / "c.mp4")
            upload_id = self.db.add_upload(
                clip_id=clip_id, channel="testchan", video_id="v", title="t",
                publish_at="2026-12-18T06:30:00Z", status="scheduled",
            )
            due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
            queued = crosspost.queue_crossposts(
                self.db, self.ch, clip_id=clip_id, upload_id=upload_id, publish_at=due
            )
            self.assertEqual(queued, 0)
            self.assertEqual(self.db.get_kv("crosspost_missing:testchan"), "META_IG_USER_ID")
            res = crosspost.process_due(self.db, self.ch, now=due)
            self.assertEqual(res["posted"], 0)
            self.assertTrue(any("META_IG_USER_ID" in e for e in res["errors"]))

    def test_process_due_posts_facebook_and_instagram_with_public_url(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        clip_id, _ = self._queue(due)
        servers: list[FakeMediaServer] = []

        def factory(root):
            srv = FakeMediaServer(root)
            servers.append(srv)
            return srv

        with mock.patch.object(crosspost, "publish_facebook_reel", return_value="fb123") as fb, \
                mock.patch.object(crosspost, "publish_instagram_reel", return_value="ig456") as ig:
            res = crosspost.process_due(
                self.db, self.ch, now=due + timedelta(minutes=2),
                session=object(), media_server_factory=factory,
            )

        self.assertEqual((res["posted"], res["failed"], res["pending"]), (2, 0, 0))
        self.assertEqual(self.db.crosspost_summary("testchan"), {"posted": 2})
        rows = {r["platform"]: r for r in self.db.crossposts_recent("testchan")}
        self.assertEqual(rows["facebook"]["remote_id"], "fb123")
        self.assertEqual(rows["facebook"]["status"], "posted")
        self.assertEqual(rows["instagram"]["remote_id"], "ig456")
        fb.assert_called_once()
        self.assertEqual(fb.call_args.kwargs["page_id"], "page1")
        self.assertEqual(fb.call_args.kwargs["token"], "ptok")
        self.assertIn("Watch the full video", fb.call_args.kwargs["description"])
        ig.assert_called_once()
        self.assertEqual(ig.call_args.kwargs["ig_user_id"], "ig1")
        self.assertEqual(ig.call_args.kwargs["video_url"], "https://pub.example/clip.mp4")
        self.assertTrue(ig.call_args.kwargs["share_to_feed"])
        self.assertEqual(len(servers), 1)
        self.assertTrue(servers[0].stopped)
        self.assertEqual(servers[0].root, (self.tmp / "day").resolve())

    def test_failures_retry_then_mark_failed(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        self._queue(due)
        self.ch["crosspost"]["platforms"] = ["facebook"]
        # the instagram row remains pending and will also fail/dispatch; filter to facebook below
        self.db.conn.execute("DELETE FROM crossposts WHERE platform='instagram'")
        self.db.conn.commit()
        with mock.patch.object(crosspost, "publish_facebook_reel", side_effect=crosspost.MetaError("boom")):
            r1 = crosspost.process_due(self.db, self.ch, now=due, session=object())
            r2 = crosspost.process_due(self.db, self.ch, now=due, session=object())
            r3 = crosspost.process_due(self.db, self.ch, now=due, session=object())
            r4 = crosspost.process_due(self.db, self.ch, now=due, session=object())
        self.assertEqual((r1["failed"], r1["pending"]), (1, 1))
        self.assertEqual((r2["failed"], r2["pending"]), (1, 1))
        self.assertEqual((r3["failed"], r3["pending"]), (1, 0))
        self.assertEqual((r4["failed"], r4["pending"]), (0, 0))
        row = self.db.crossposts_recent("testchan")[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"], 3)
        self.assertIn("boom", row["error"])
        self.assertEqual(self.db.reset_failed_crossposts("testchan"), 1)
        row = self.db.crossposts_recent("testchan")[0]
        self.assertEqual((row["status"], row["attempts"], row["error"]), ("pending", 0, None))

    def test_missing_rendered_file_fails_cleanly(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        clip_id, _ = self._queue(due)
        Path(self.db.get_clip(clip_id)["file_path"]).unlink()
        self.ch["crosspost"]["platforms"] = ["facebook"]
        self.db.conn.execute("DELETE FROM crossposts WHERE platform='instagram'")
        self.db.conn.commit()
        res = crosspost.process_due(self.db, self.ch, now=due, session=object())
        self.assertEqual(res["failed"], 1)
        self.assertIn("missing on the machine", res["errors"][0])

    def test_failed_instagram_stops_the_media_server(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        self._queue(due)
        self.db.conn.execute("DELETE FROM crossposts WHERE platform='facebook'")
        self.db.conn.commit()
        servers: list[FakeMediaServer] = []

        def factory(root):
            srv = FakeMediaServer(root)
            servers.append(srv)
            return srv

        with mock.patch.object(crosspost, "publish_instagram_reel",
                               side_effect=crosspost.MetaError("permission denied")):
            res = crosspost.process_due(
                self.db, self.ch, now=due + timedelta(minutes=2),
                session=object(), media_server_factory=factory,
            )
        self.assertEqual(res["failed"], 1)
        self.assertEqual(len(servers), 1)
        self.assertTrue(servers[0].started)
        self.assertTrue(servers[0].stopped)
        # The port/server must not stay leaked for the next channel in the same run.
        row = self.db.crossposts_recent("testchan")[0]
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["attempts"], 1)

    def test_publish_retries_with_page_token_resolved_from_user_token(self):
        due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
        self._queue(due)
        self.db.conn.execute("DELETE FROM crossposts WHERE platform='instagram'")
        self.db.conn.commit()
        session = FakeSession([
            FakeResponse(200, {"id": "user1", "name": "Dinesh"}),
            FakeResponse(200, {"data": [{"id": "page1", "access_token": "resolved-page-tok"}]}),
        ])
        with mock.patch.object(
            crosspost, "publish_facebook_reel",
            side_effect=[crosspost.MetaError("must be granted before impersonating a page", code=190), "fb123"],
        ) as fb:
            res = crosspost.process_due(
                self.db, self.ch, now=due + timedelta(minutes=2), session=session,
            )
        self.assertEqual((res["posted"], res["failed"]), (1, 0))
        self.assertEqual(fb.call_count, 2)
        self.assertEqual(fb.call_args_list[0].kwargs["token"], "ptok")
        self.assertEqual(fb.call_args_list[1].kwargs["token"], "resolved-page-tok")
        row = self.db.crossposts_recent("testchan")[0]
        self.assertEqual((row["status"], row["remote_id"]), ("posted", "fb123"))


class PerChannelSecretTests(unittest.TestCase):
    """Per-channel secret names from the YAML must be used, never global META_* fallbacks."""

    def test_required_and_missing_secrets_use_channel_names(self):
        ch = _channel_named("savukku", "SAVUKKU")
        self.assertEqual(
            crosspost.required_secrets(ch),
            ["META_PAGE_ID_SAVUKKU", "META_PAGE_ACCESS_TOKEN_SAVUKKU", "META_IG_USER_ID_SAVUKKU"],
        )
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID_SAVUKKU": "p1",
            "META_PAGE_ACCESS_TOKEN_SAVUKKU": "t1",
            # IG id missing; unrelated globals must not satisfy it
            "META_PAGE_ID": "global-page",
            "META_PAGE_ACCESS_TOKEN": "global-token",
            "META_IG_USER_ID": "global-ig",
        }, clear=True):
            self.assertEqual(crosspost.missing_secrets(ch), ["META_IG_USER_ID_SAVUKKU"])

    def test_verify_credentials_reads_per_channel_names(self):
        ch = _channel_named("savukku", "SAVUKKU")
        session = FakeSession([
            FakeResponse(200, {"id": "pageS", "name": "Savukku Vagayara",
                               "instagram_business_account": {"id": "igS", "username": "savukkuvagayara"}}),
            FakeResponse(200, {"id": "igS", "username": "savukkuvagayara", "account_type": "BUSINESS"}),
        ])
        with mock.patch.dict(os.environ, {
            "META_PAGE_ID_SAVUKKU": "pageS",
            "META_PAGE_ACCESS_TOKEN_SAVUKKU": "tokS",
            "META_IG_USER_ID_SAVUKKU": "igS",
            "META_PAGE_ID": "wrong-page",
            "META_PAGE_ACCESS_TOKEN": "wrong-token",
            "META_IG_USER_ID": "wrong-ig",
        }, clear=True):
            info = crosspost.verify_credentials(ch, session=session, sleep=lambda _: None)
        self.assertEqual(info["page_id"], "pageS")
        self.assertTrue(info["page_id_matches"])
        self.assertTrue(info["linked"])
        self.assertTrue(info["professional"])
        self.assertEqual(info["ig_username"], "savukkuvagayara")
        self.assertEqual(session.calls[0]["params"]["access_token"], "tokS")
        self.assertTrue(session.calls[1]["url"].endswith("/igS"))
        self.assertEqual(session.calls[1]["params"]["access_token"], "tokS")

    def test_process_due_uses_per_channel_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DB(":memory:")
            try:
                ch = _channel_named("savukku", "SAVUKKU")
                due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
                with mock.patch.dict(os.environ, {
                    "META_PAGE_ID_SAVUKKU": "pageS",
                    "META_PAGE_ACCESS_TOKEN_SAVUKKU": "tokS",
                    "META_IG_USER_ID_SAVUKKU": "igS",
                }, clear=True):
                    clip_id = _seed_clip(db, Path(tmp) / "day" / "clip.mp4", channel="savukku")
                    upload_id = db.add_upload(
                        clip_id=clip_id, channel="savukku", video_id="vid00000001", title="t",
                        publish_at=crosspost.iso(due), status="scheduled",
                        uploaded_at=crosspost.iso(due - timedelta(hours=4)),
                    )
                    self.assertEqual(
                        crosspost.queue_crossposts(db, ch, clip_id=clip_id, upload_id=upload_id, publish_at=due),
                        2,
                    )
                    servers: list[FakeMediaServer] = []
                    with mock.patch.object(crosspost, "publish_facebook_reel", return_value="fbS") as fb, \
                            mock.patch.object(crosspost, "publish_instagram_reel", return_value="igS-remote") as ig:
                        res = crosspost.process_due(
                            db, ch, now=due + timedelta(minutes=2), session=object(),
                            media_server_factory=lambda root: (servers.append(FakeMediaServer(root)) or servers[-1]),
                        )
                self.assertEqual((res["posted"], res["failed"], res["pending"]), (2, 0, 0))
                self.assertEqual(fb.call_args.kwargs["page_id"], "pageS")
                self.assertEqual(fb.call_args.kwargs["token"], "tokS")
                self.assertEqual(ig.call_args.kwargs["ig_user_id"], "igS")
                self.assertEqual(ig.call_args.kwargs["token"], "tokS")
            finally:
                db.close()

    def test_one_channel_missing_secrets_does_not_block_the_other(self):
        class FakeApp:
            def __init__(self, channels):
                self._channels = channels

            def enabled_channels(self, names=None):
                return [c for c in self._channels if not names or c.name in names]

        with tempfile.TemporaryDirectory() as tmp:
            db = DB(":memory:")
            try:
                missing = _channel_named("alpha_missing", "ALPHA", ["facebook"])
                ready = _channel_named("beta_ready", "BETA", ["facebook"])
                due = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)
                both_env = {
                    "META_PAGE_ID_ALPHA": "pageA", "META_PAGE_ACCESS_TOKEN_ALPHA": "tokA",
                    "META_IG_USER_ID_ALPHA": "igA",
                    "META_PAGE_ID_BETA": "pageB", "META_PAGE_ACCESS_TOKEN_BETA": "tokB",
                    "META_IG_USER_ID_BETA": "igB",
                }
                with mock.patch.dict(os.environ, both_env, clear=True):
                    for ch in (missing, ready):
                        clip_id = _seed_clip(db, Path(tmp) / "day" / f"{ch.name}.mp4", channel=ch.name)
                        upload_id = db.add_upload(
                            clip_id=clip_id, channel=ch.name, video_id="vid00000001", title="t",
                            publish_at=crosspost.iso(due), status="scheduled",
                            uploaded_at=crosspost.iso(due - timedelta(hours=4)),
                        )
                        self.assertEqual(
                            crosspost.queue_crossposts(db, ch, clip_id=clip_id, upload_id=upload_id, publish_at=due),
                            1,
                        )
                env_missing = {
                    "META_PAGE_ID_BETA": "pageB", "META_PAGE_ACCESS_TOKEN_BETA": "tokB",
                    "META_IG_USER_ID_BETA": "igB",
                }
                # Missing channel listed first: its failure must not stop beta_ready.
                with mock.patch.dict(os.environ, env_missing, clear=True), \
                        mock.patch.object(crosspost, "publish_facebook_reel", return_value="fbB") as fb:
                    res = crosspost.run_due(FakeApp([missing, ready]), db, now=due + timedelta(minutes=2), session=object())
                self.assertEqual((res["posted"], res["failed"], res["pending"]), (1, 0, 1))
                self.assertEqual(db.crosspost_summary("alpha_missing"), {"pending": 1})
                self.assertEqual(db.crosspost_summary("beta_ready"), {"posted": 1})
                fb.assert_called_once()
                self.assertEqual(fb.call_args.kwargs["page_id"], "pageB")
                self.assertEqual(fb.call_args.kwargs["token"], "tokB")
                self.assertTrue(any("META_PAGE_ID_ALPHA" in e for e in res["errors"]))
            finally:
                db.close()


class FakeMediaServer:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.base_url = "https://pub.example"
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True
        return self.base_url

    def url_for(self, path):
        return f"{self.base_url}/{Path(path).name}"

    def stop(self):
        self.stopped = True


if __name__ == "__main__":
    unittest.main()
