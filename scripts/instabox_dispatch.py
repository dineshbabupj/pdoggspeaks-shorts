#!/usr/bin/env python3
"""Dispatch the Shorts pipeline to the persistent InstaBox cloud machine.

GitHub Actions is only the scheduler: this script asks the InstaBox API to start
``/data/shorts/run_pipeline.sh --start`` on the cloud machine, then polls its
``--status`` endpoint (InstaBox caps a single exec call at 10 minutes, while a
multi-channel pipeline run can take longer) and streams the log into the Actions
log. It exits with the pipeline's exit code.

The machine keeps the repo clone, Python venv, caches, logged-in YouTube
browser profile and pipeline secrets on its persistent disk, so neither the
owner's PC nor a fresh GitHub runner needs YouTube access.

Environment:
  INSTABOX_API_KEY   required; InstaBox API key (repository secret)
  INSTABOX_MACHINE   machine name or id (repository variable; default shorts-probe)
  DRY_RUN, CHANNEL, VIDEO   optional workflow_dispatch inputs
"""
from __future__ import annotations

import os
import re
import shlex
import sys
import time
import uuid
from datetime import datetime, timezone

import requests

BASE = "https://api.instabox.sh"
REMOTE_SCRIPT = "/data/shorts/run_pipeline.sh"
POLL_INTERVAL_SEC = 15
EXEC_TIMEOUT_SEC = 120          # start/status calls are quick
MAINTENANCE_TIMEOUT_SEC = 540    # one-off maintenance commands via workflow_dispatch
JOB_BUDGET_SEC = 55 * 60        # stay inside the 60-minute Actions timeout
MAX_COOLDOWN_WAIT_SEC = 25 * 60  # idle/runtime cooldown: wait if it ends soon
STATE_RE = re.compile(r"STATE=(RUNNING|DONE|UNKNOWN)(?:\s+EXIT=(-?\d+))?")
COOLDOWN_RE = re.compile(r"can wake again at (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")


def log(msg: str) -> None:
    print(msg, flush=True)


def build_args() -> list[str]:
    args: list[str] = []
    if os.environ.get("DRY_RUN", "").strip().lower() == "true":
        args.append("--dry-run")
    channel = os.environ.get("CHANNEL", "").strip()
    if channel:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", channel):
            raise SystemExit(f"invalid channel name: {channel!r}")
        args += ["--channel", channel]
    video = os.environ.get("VIDEO", "").strip()
    if video:
        if not (re.fullmatch(r"[A-Za-z0-9_-]{11}", video) or re.match(r"^https?://\S+$", video)):
            raise SystemExit(f"invalid video id/url: {video!r}")
        args += ["--video", video]
    return args


def build_remote_command(flag: str, args: list[str]) -> str:
    return " ".join([REMOTE_SCRIPT, flag] + [shlex.quote(a) for a in args])


class ExecError(Exception):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status


class Instabox:
    def __init__(self, api_key: str, machine: str):
        self.machine = machine
        # Lifecycle endpoints (wake/start) only resolve the immutable machine id,
        # not the display name, so resolve once via GET and use the id everywhere.
        self.base = f"{BASE}/v1/machines/{machine}"
        self.headers = {"X-API-Key": api_key, "Content-Type": "application/json"}
        self.deadline = time.time() + JOB_BUDGET_SEC

    @staticmethod
    def _error(resp: requests.Response) -> dict:
        try:
            data = resp.json()
            err = data.get("error") if isinstance(data, dict) else None
            return err if isinstance(err, dict) else {}
        except ValueError:
            return {"code": f"http_{resp.status_code}", "message": resp.text[:300]}

    def _remaining(self) -> float:
        return self.deadline - time.time()

    def resolve(self) -> bool:
        """Resolve machine name/id -> canonical machine id for the API base URL."""
        try:
            resp = requests.get(self.base, headers=self.headers, timeout=30)
        except requests.RequestException as exc:
            log(f"instabox: machine lookup failed ({exc})")
            return False
        if resp.status_code != 200:
            err = self._error(resp)
            log(f"instabox: machine lookup failed: HTTP {resp.status_code} {err.get('code')} ({str(err.get('message', ''))[:160]})")
            return False
        machine_id = str(resp.json().get("id") or "")
        if machine_id:
            self.base = f"{BASE}/v1/machines/{machine_id}"
        return True

    def wake(self) -> None:
        try:
            resp = requests.post(f"{self.base}/wake", headers=self.headers, json={}, timeout=60)
        except requests.RequestException as exc:
            log(f"wake request failed ({exc}); trying exec anyway")
            return
        if resp.status_code >= 400:
            err = self._error(resp)
            log(f"wake: HTTP {resp.status_code} {err.get('code')} ({str(err.get('message', ''))[:160]})")

    def start_machine(self) -> bool:
        headers = dict(self.headers, **{"Idempotency-Key": f"actions-start-{uuid.uuid4().hex}"})
        try:
            resp = requests.post(f"{self.base}/start", headers=headers, json={}, timeout=60)
        except requests.RequestException as exc:
            log(f"start request failed: {exc}")
            return False
        if resp.status_code >= 400:
            err = self._error(resp)
            log(f"start: HTTP {resp.status_code} {err.get('code')}: {str(err.get('message', ''))[:200]}")
            return False
        return True

    def wait_running(self, timeout_sec: int = 240) -> bool:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            try:
                resp = requests.get(self.base, headers=self.headers, timeout=30)
            except requests.RequestException:
                resp = None
            if resp is not None and resp.status_code == 200:
                machine = resp.json()
                if machine.get("state") == "running" and (machine.get("runtime") or {}).get("ready"):
                    return True
            time.sleep(5)
        return False

    def _handle_cooldown(self, message: str) -> bool:
        """Wait for a short InstaBox cooldown; return True if waking should be retried."""
        m = COOLDOWN_RE.search(message or "")
        if not m:
            log("instabox cooldown active and no wake time in message; giving up")
            return False
        try:
            wake_at = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            log("instabox cooldown: could not parse wake time; giving up")
            return False
        wait = wake_at - time.time() + 5
        if wait <= 0:
            return True
        if wait > MAX_COOLDOWN_WAIT_SEC or wait > self._remaining():
            log(f"instabox cooldown lasts {int(wait)}s (wakes {m.group(1)}); too long for this run")
            return False
        log(f"instabox cooldown: sleeping {int(wait)}s until {m.group(1)}")
        time.sleep(wait)
        return True

    def exec_cmd(self, cmd: str, timeout_sec: int = EXEC_TIMEOUT_SEC) -> dict:
        """Run one remote command, handling wake/start/cooldown/retries."""
        headers = dict(self.headers)
        headers["X-Instabox-Exec-Keepalive"] = "1"
        body = {"cmd": cmd, "timeoutSeconds": timeout_sec}
        transient_left = 4
        while True:
            if self._remaining() <= 0:
                raise ExecError("job_timeout", "job time budget exhausted", 0)
            try:
                resp = requests.post(
                    f"{self.base}/exec", headers=headers, json=body, timeout=timeout_sec + 60
                )
            except requests.RequestException as exc:
                transient_left -= 1
                if transient_left <= 0:
                    raise ExecError("network_error", str(exc), 0)
                log(f"exec network error ({exc}); retrying in 10s")
                time.sleep(10)
                continue
            try:
                data = resp.json() if resp.content else {}
            except ValueError:
                data = {}
            if resp.status_code < 300 and isinstance(data, dict) and "exitCode" in data:
                return data
            err = data.get("error") if isinstance(data, dict) else None
            err = err if isinstance(err, dict) else {}
            code = str(err.get("code") or f"http_{resp.status_code}")
            message = str(err.get("message") or "")
            if code == "machine_not_running":
                log("instabox: machine is not running; waking/starting it")
                self.wake()
                if not self.start_machine() or not self.wait_running():
                    # It may have auto-resumed from wake; try exec once more regardless.
                    log("instabox: start/wait_running did not confirm ready; retrying exec")
                continue
            if code == "machine_cooldown":
                if self._handle_cooldown(message):
                    continue
                raise ExecError(code, message, resp.status_code)
            retryable = bool(err.get("retryable")) or resp.status_code in (429, 502, 503, 504)
            if retryable and transient_left > 0:
                transient_left -= 1
                log(f"exec: {code} (retryable); retrying in 10s")
                time.sleep(10)
                continue
            raise ExecError(code, message, resp.status_code)

    def run_maintenance(self, cmd: str) -> int:
        """Run one shell command on the cloud machine and stream its output.

        Triggered only by the owner via workflow_dispatch (maintenance_cmd input).
        Never run commands that print secrets: machine logs are stored in Actions.
        """
        if not self.resolve():
            return 1
        log(f"instabox: maintenance command on {self.machine} (timeout {MAINTENANCE_TIMEOUT_SEC}s)")
        try:
            res = self.exec_cmd(cmd, timeout_sec=MAINTENANCE_TIMEOUT_SEC)
        except ExecError as exc:
            log(f"instabox: maintenance exec failed: {exc.code} ({exc.message[:300]})")
            return 1
        out = (res.get("stdout") or "").rstrip()
        err = (res.get("stderr") or "").rstrip()
        if out:
            log(out)
        if err:
            sys.stderr.write(err + "\n")
        code = int(res.get("exitCode", 1))
        log(f"[instabox] maintenance command exited with code {code}")
        return code

    def run(self, args: list[str]) -> int:
        if not self.resolve():
            return 1
        log(f"instabox: waking cloud machine ({self.machine})")
        self.wake()
        start_cmd = build_remote_command("--start", args)
        log(f"instabox: dispatching {start_cmd}")
        try:
            res = self.exec_cmd(start_cmd)
        except ExecError as exc:
            log(f"instabox: could not start pipeline: {exc.code} ({exc.message[:300]})")
            return 1
        out = (res.get("stdout") or "").strip()
        err = (res.get("stderr") or "").strip()
        if err:
            sys.stderr.write(err + "\n")
        if out:
            log(out)
        if int(res.get("exitCode", 1)) != 0:
            log(f"instabox: start failed with exit code {res.get('exitCode')}")
            return 1

        status_cmd = build_remote_command("--status", [])
        printed = 0
        unknown_polls = 0
        final_code: int | None = None
        while final_code is None:
            if self._remaining() <= 0:
                log("instabox: pipeline still running when the job time budget ran out")
                return 124
            try:
                res = self.exec_cmd(status_cmd)
            except ExecError as exc:
                log(f"instabox: status check failed: {exc.code} ({exc.message[:200]})")
                return 1
            state_text = res.get("stderr") or ""
            m = STATE_RE.search(state_text)
            state = m.group(1) if m else "UNKNOWN"
            code = int(m.group(2)) if (m and m.group(2) is not None) else None
            lines = (res.get("stdout") or "").splitlines()
            if len(lines) < printed:
                printed = 0  # log rotated/restarted
            if len(lines) > printed:
                sys.stdout.write("\n".join(lines[printed:]) + "\n")
                sys.stdout.flush()
                printed = len(lines)
            if state == "DONE":
                final_code = code if code is not None else 1
                break
            if state == "UNKNOWN":
                unknown_polls += 1
                if unknown_polls >= 3:
                    log("instabox: worker state unknown (vanished before writing an exit code)")
                    return 1
            else:
                unknown_polls = 0
            time.sleep(POLL_INTERVAL_SEC)
        if res.get("truncated"):
            log("[instabox] status output was truncated at 1 MiB")
        log(f"[instabox] pipeline exited with code {final_code}")
        return final_code


def main() -> int:
    api_key = os.environ.get("INSTABOX_API_KEY", "").strip()
    if not api_key:
        log("INSTABOX_API_KEY repository secret is not set")
        return 2
    machine = os.environ.get("INSTABOX_MACHINE", "").strip() or "shorts-probe"
    maintenance = os.environ.get("MAINTENANCE_CMD", "").strip()
    if maintenance:
        return Instabox(api_key, machine).run_maintenance(maintenance)
    args = build_args()
    return Instabox(api_key, machine).run(args)


if __name__ == "__main__":
    sys.exit(main())
