#!/usr/bin/env python3
"""Dispatch the Shorts pipeline to the persistent InstaBox cloud machine.

GitHub Actions is only the scheduler: this script asks the InstaBox API to run
``/data/shorts/run_pipeline.sh`` on the always-available cloud machine, prints
its output into the Actions log, and exits with the pipeline's exit code.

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

import requests

BASE = "https://api.instabox.sh"
EXEC_TIMEOUT_SEC = 600  # InstaBox caps one exec call at 10 minutes
REMOTE_SCRIPT = "/data/shorts/run_pipeline.sh"


def log(msg: str) -> None:
    print(msg, flush=True)


def build_remote_command() -> str:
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
    return " ".join([REMOTE_SCRIPT] + [shlex.quote(a) for a in args])


class Instabox:
    def __init__(self, api_key: str, machine: str):
        self.base = f"{BASE}/v1/machines/{machine}"
        self.headers = {"X-API-Key": api_key, "Content-Type": "application/json"}
        self.needs_start = False

    @staticmethod
    def _error(resp: requests.Response) -> dict:
        try:
            return resp.json().get("error") or {}
        except ValueError:
            return {"code": f"http_{resp.status_code}", "message": resp.text[:300]}

    def wake(self) -> None:
        try:
            resp = requests.post(f"{self.base}/wake", headers=self.headers, json={}, timeout=60)
        except requests.RequestException as exc:
            log(f"wake request failed ({exc}); trying exec anyway")
            return
        if resp.status_code >= 400:
            err = self._error(resp)
            log(f"wake: HTTP {resp.status_code} {err.get('code')} ({err.get('message', '')[:120]}); trying exec anyway")

    def start(self) -> bool:
        try:
            resp = requests.post(f"{self.base}/start", headers=self.headers, json={}, timeout=60)
        except requests.RequestException as exc:
            log(f"start request failed: {exc}")
            return False
        if resp.status_code >= 400:
            err = self._error(resp)
            log(f"start: HTTP {resp.status_code} {err.get('code')}: {err.get('message', '')[:160]}")
            return False
        return True

    def wait_running(self, timeout_sec: int = 180) -> bool:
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

    def _exec_once(self, cmd: str) -> dict | None:
        """POST the command once (with retries for transient errors)."""
        headers = dict(self.headers)
        headers["X-Instabox-Exec-Keepalive"] = "1"
        body = {"cmd": cmd, "timeoutSeconds": EXEC_TIMEOUT_SEC}
        for attempt in range(1, 4):
            try:
                resp = requests.post(
                    f"{self.base}/exec", headers=headers, json=body, timeout=EXEC_TIMEOUT_SEC + 90
                )
            except requests.RequestException as exc:
                log(f"exec attempt {attempt}: network error: {exc}")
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
            code = err.get("code") or f"http_{resp.status_code}"
            message = err.get("message") or ""
            if code == "machine_not_running":
                self.needs_start = True
                return None
            retryable = bool(err.get("retryable")) or resp.status_code == 503
            if retryable and attempt < 3:
                log(f"exec attempt {attempt}: {code} (retryable); retrying in 10s")
                time.sleep(10)
                continue
            if code != "machine_not_running":
                log(f"exec failed: HTTP {resp.status_code} {code}: {message[:300]}")
            return None
        return None

    def run(self, cmd: str) -> int:
        self.wake()
        result = self._exec_once(cmd)
        if result is None and self.needs_start:
            log("instabox: machine is not running; starting it")
            if not self.start() or not self.wait_running():
                log("instabox: machine did not become ready in time")
                return 1
            result = self._exec_once(cmd)
        if result is None:
            return 1
        stdout = result.get("stdout") or ""
        stderr = result.get("stderr") or ""
        if stdout:
            sys.stdout.write(stdout)
            if not stdout.endswith("\n"):
                sys.stdout.write("\n")
        if stderr:
            sys.stderr.write(stderr)
            if not stderr.endswith("\n"):
                sys.stderr.write("\n")
        sys.stdout.flush()
        sys.stderr.flush()
        if result.get("truncated"):
            log("[instabox] command output was truncated at 1 MiB")
        code = int(result.get("exitCode", 1))
        if result.get("timedOut"):
            log(f"[instabox] command timed out after {EXEC_TIMEOUT_SEC}s")
            code = code or 124
        log(f"[instabox] pipeline exited with code {code}")
        return code


def main() -> int:
    api_key = os.environ.get("INSTABOX_API_KEY", "").strip()
    if not api_key:
        log("INSTABOX_API_KEY repository secret is not set")
        return 2
    machine = os.environ.get("INSTABOX_MACHINE", "").strip() or "shorts-probe"
    cmd = build_remote_command()
    log(f"dispatching to InstaBox machine '{machine}': {cmd}")
    return Instabox(api_key, machine).run(cmd)


if __name__ == "__main__":
    sys.exit(main())
