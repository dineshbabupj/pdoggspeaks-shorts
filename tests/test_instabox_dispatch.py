"""Tests for the GitHub Actions -> InstaBox dispatcher (no network)."""
from __future__ import annotations

import importlib.util
import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load_dispatch():
    spec = importlib.util.spec_from_file_location("instabox_dispatch", ROOT / "scripts" / "instabox_dispatch.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


dispatch = _load_dispatch()


class BuildArgsTests(unittest.TestCase):
    def test_defaults_are_empty(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(dispatch.build_args(), [])

    def test_dry_run_channel_video(self):
        env = {"DRY_RUN": "True", "CHANNEL": "savukku", "VIDEO": "c_DcqxX0NVg"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(dispatch.build_args(), ["--dry-run", "--channel", "savukku", "--video", "c_DcqxX0NVg"])

    def test_video_url_allowed(self):
        with mock.patch.dict(os.environ, {"VIDEO": "https://www.youtube.com/watch?v=c_DcqxX0NVg"}, clear=True):
            self.assertEqual(dispatch.build_args(), ["--video", "https://www.youtube.com/watch?v=c_DcqxX0NVg"])

    def test_invalid_channel_rejected(self):
        with mock.patch.dict(os.environ, {"CHANNEL": "bad name;rm"}, clear=True):
            with self.assertRaises(SystemExit):
                dispatch.build_args()

    def test_invalid_video_rejected(self):
        with mock.patch.dict(os.environ, {"VIDEO": "not a video!"}, clear=True):
            with self.assertRaises(SystemExit):
                dispatch.build_args()

    def test_remote_command_quotes_arguments(self):
        cmd = dispatch.build_remote_command("--start", ["--channel", "savukku", "--video", "a b"])
        self.assertEqual(cmd, "/data/shorts/run_pipeline.sh --start --channel savukku --video 'a b'")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.ib = dispatch.Instabox("test-key", "shorts-probe")
        self.ib.resolve = mock.Mock(return_value=True)
        self.ib.wake = mock.Mock()

    def test_run_stops_when_machine_cannot_be_resolved(self):
        self.ib.resolve = mock.Mock(return_value=False)
        self.assertEqual(self.ib.run([]), 1)
        self.ib.wake.assert_not_called()

    def test_resolve_switches_to_machine_id(self):
        ib = dispatch.Instabox("test-key", "shorts-probe")
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {"id": "m_abc123", "name": "shorts-probe"}
        with mock.patch.object(dispatch.requests, "get", return_value=resp) as get:
            self.assertTrue(ib.resolve())
        self.assertEqual(ib.base, f"{dispatch.BASE}/v1/machines/m_abc123")
        self.assertEqual(get.call_args.args[0], f"{dispatch.BASE}/v1/machines/shorts-probe")

    def test_start_sends_idempotency_key(self):
        resp = mock.Mock(status_code=202)
        with mock.patch.object(dispatch.requests, "post", return_value=resp) as post:
            self.assertTrue(self.ib.start_machine())
        headers = post.call_args.kwargs["headers"]
        self.assertTrue(headers.get("Idempotency-Key"))
        self.assertEqual(post.call_args.args[0], f"{self.ib.base}/start")

    def test_run_streams_log_and_returns_pipeline_exit_code(self):
        self.ib.exec_cmd = mock.Mock(side_effect=[
            {"exitCode": 0, "stdout": "STARTED pid=42", "stderr": ""},
            {"exitCode": 0, "stdout": "line 1\nline 2\n", "stderr": "STATE=RUNNING"},
            {"exitCode": 0, "stdout": "line 1\nline 2\nline 3\n", "stderr": "STATE=DONE EXIT=3"},
        ])
        buf = io.StringIO()
        with mock.patch.object(dispatch.time, "sleep", lambda *_: None), redirect_stdout(buf):
            code = self.ib.run(["--channel", "savukku"])
        self.assertEqual(code, 3)
        out = buf.getvalue()
        self.assertIn("STARTED pid=42", out)
        self.assertEqual(out.count("line 1"), 1)
        self.assertIn("line 3", out)
        self.assertEqual(self.ib.exec_cmd.call_args_list[0].args[0],
                         "/data/shorts/run_pipeline.sh --start --channel savukku")
        self.assertEqual(self.ib.exec_cmd.call_args_list[1].args[0], "/data/shorts/run_pipeline.sh --status")

    def test_start_failure_returns_1(self):
        self.ib.exec_cmd = mock.Mock(return_value={"exitCode": 9, "stdout": "BUSY", "stderr": ""})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.ib.run([]), 1)
        self.assertIn("BUSY", buf.getvalue())

    def test_start_exec_error_returns_1(self):
        self.ib.exec_cmd = mock.Mock(side_effect=dispatch.ExecError("machine_cooldown", "nope", 409))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.ib.run([]), 1)
        self.assertIn("machine_cooldown", buf.getvalue())

    def test_unknown_state_gives_up_after_three_polls(self):
        self.ib.exec_cmd = mock.Mock(side_effect=[
            {"exitCode": 0, "stdout": "STARTED", "stderr": ""},
            {"exitCode": 0, "stdout": "", "stderr": "STATE=UNKNOWN"},
            {"exitCode": 0, "stdout": "", "stderr": "STATE=UNKNOWN"},
            {"exitCode": 0, "stdout": "", "stderr": "STATE=UNKNOWN"},
        ])
        buf = io.StringIO()
        with mock.patch.object(dispatch.time, "sleep", lambda *_: None), redirect_stdout(buf):
            self.assertEqual(self.ib.run([]), 1)
        self.assertIn("state unknown", buf.getvalue())

    def test_status_exec_error_returns_1(self):
        self.ib.exec_cmd = mock.Mock(side_effect=[
            {"exitCode": 0, "stdout": "STARTED", "stderr": ""},
            dispatch.ExecError("network_error", "down", 0),
        ])
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.ib.run([]), 1)
        self.assertIn("status check failed", buf.getvalue())


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.ib = dispatch.Instabox("test-key", "shorts-probe")
        self.ib.resolve = mock.Mock(return_value=True)

    def test_runs_command_with_long_timeout_and_streams_output(self):
        self.ib.exec_cmd = mock.Mock(return_value={"exitCode": 0, "stdout": "hello\n", "stderr": ""})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.ib.run_maintenance("echo hello"), 0)
        self.ib.exec_cmd.assert_called_once_with("echo hello", timeout_sec=dispatch.MAINTENANCE_TIMEOUT_SEC)
        self.assertIn("hello", buf.getvalue())

    def test_returns_remote_exit_code_and_reports_errors(self):
        self.ib.exec_cmd = mock.Mock(return_value={"exitCode": 7, "stdout": "", "stderr": "boom"})
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", err):
            self.assertEqual(self.ib.run_maintenance("false"), 7)
        self.assertIn("boom", err.getvalue())

    def test_exec_error_returns_1(self):
        self.ib.exec_cmd = mock.Mock(side_effect=dispatch.ExecError("machine_cooldown", "later", 409))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(self.ib.run_maintenance("true"), 1)
        self.assertIn("machine_cooldown", buf.getvalue())

    def test_main_prefers_maintenance_cmd(self):
        env = {"INSTABOX_API_KEY": "k", "INSTABOX_MACHINE": "shorts-probe", "MAINTENANCE_CMD": "uptime"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(dispatch.Instabox, "run_maintenance", return_value=0) as maint, \
                mock.patch.object(dispatch.Instabox, "run") as run:
            self.assertEqual(dispatch.main(), 0)
        maint.assert_called_once_with("uptime")
        run.assert_not_called()


class CooldownTests(unittest.TestCase):
    def test_short_cooldown_waits(self):
        ib = dispatch.Instabox("k", "m")
        wake_at = datetime.now(timezone.utc) + timedelta(seconds=30)
        msg = f"cooling down; it can wake again at {wake_at.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        slept: list[float] = []
        with mock.patch.object(dispatch.time, "sleep", lambda s: slept.append(s)):
            self.assertTrue(ib._handle_cooldown(msg))
        self.assertEqual(len(slept), 1)
        self.assertGreater(slept[0], 0)
        self.assertLess(slept[0], 60)

    def test_long_cooldown_gives_up(self):
        ib = dispatch.Instabox("k", "m")
        wake_at = datetime.now(timezone.utc) + timedelta(hours=2)
        msg = f"it can wake again at {wake_at.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        self.assertFalse(ib._handle_cooldown(msg))

    def test_unparseable_cooldown_gives_up(self):
        ib = dispatch.Instabox("k", "m")
        self.assertFalse(ib._handle_cooldown("machine_cooldown"))

    def test_main_requires_api_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(dispatch.main(), 2)


if __name__ == "__main__":
    unittest.main()
