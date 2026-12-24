"""Cross-post rendered Shorts to a Facebook Page Reel and an Instagram Reel.

Both platforms use the Meta Graph API:

* Facebook Page Reels accept a direct file upload (start -> upload -> finish),
  so the rendered MP4 is sent straight from the machine.
* Instagram Reels only accept a publicly reachable ``video_url``. The machine
  serves the file over a temporary HTTP server and publishes that port with
  ``instabox-port``; the port is unpublished as soon as Meta has processed the
  video.

Cross-posts are queued in the DB at upload time and processed when the YouTube
``publishAt`` slot is due (the scheduler wakes the machine a few minutes after
each slot). Every failure is non-fatal for the YouTube run and is retried on the
next run up to ``retry_limit`` attempts.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urlparse

import requests

from .db import DB
from .util import iso, now_utc

log = logging.getLogger("shorts_auto.crosspost")

GRAPH_URL = "https://graph.facebook.com"
DEFAULT_GRAPH_VERSION = "v23.0"
DEFAULT_PORT = 8791
DEFAULT_RETRY_LIMIT = 3
PLATFORMS = ("facebook", "instagram")
IG_CAPTION_LIMIT = 2200


class MetaError(RuntimeError):
    """A Graph API or media-hosting failure with the useful Meta fields."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        subcode: int | None = None,
        http_status: int | None = None,
        fbtrace_id: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.http_status = http_status
        self.fbtrace_id = fbtrace_id

    def __str__(self) -> str:  # keep logs short but specific
        bits = [super().__str__()]
        if self.code is not None:
            bits.append(f"code={self.code}")
        if self.subcode:
            bits.append(f"subcode={self.subcode}")
        if self.http_status:
            bits.append(f"http={self.http_status}")
        if self.fbtrace_id:
            bits.append(f"fbtrace={self.fbtrace_id}")
        return " | ".join(bits)


# --------------------------------------------------------------------- config
def channel_crosspost_config(channel: Any) -> dict[str, Any]:
    cfg = channel.get_path("crosspost", {}) or {}
    return dict(cfg) if isinstance(cfg, dict) else {}


def crosspost_enabled(channel: Any) -> bool:
    return bool(channel_crosspost_config(channel).get("enabled"))


def crosspost_platforms(channel: Any) -> list[str]:
    cfg = channel_crosspost_config(channel)
    wanted = cfg.get("platforms") or list(PLATFORMS)
    return [str(p).lower() for p in wanted if str(p).lower() in PLATFORMS]


def _secret_name(channel: Any, platform: str, key: str, default: str) -> str:
    spec = channel_crosspost_config(channel).get(platform) or {}
    return str(spec.get(key) or default)


def required_secrets(channel: Any) -> list[str]:
    """Environment variable names the enabled platforms need."""
    names: list[str] = []
    for platform in crosspost_platforms(channel):
        if platform == "facebook":
            names.append(_secret_name(channel, platform, "page_id_secret", "META_PAGE_ID"))
            names.append(_secret_name(channel, platform, "token_secret", "META_PAGE_ACCESS_TOKEN"))
        elif platform == "instagram":
            names.append(_secret_name(channel, platform, "user_id_secret", "META_IG_USER_ID"))
            names.append(_secret_name(channel, platform, "token_secret", "META_PAGE_ACCESS_TOKEN"))
    return list(dict.fromkeys(names))


def missing_secrets(channel: Any) -> list[str]:
    return [name for name in required_secrets(channel) if not str(os.environ.get(name, "")).strip()]


def _graph_version(channel: Any, platform: str) -> str:
    spec = channel_crosspost_config(channel).get(platform) or {}
    return str(spec.get("graph_version") or channel_crosspost_config(channel).get("graph_version") or DEFAULT_GRAPH_VERSION)


def _retry_limit(channel: Any) -> int:
    try:
        return max(1, int(channel_crosspost_config(channel).get("retry_limit") or DEFAULT_RETRY_LIMIT))
    except (TypeError, ValueError):
        return DEFAULT_RETRY_LIMIT


# ------------------------------------------------------------------ graph HTTP
def _meta_error(resp: requests.Response) -> MetaError:
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    err = payload.get("error") if isinstance(payload, dict) else None
    err = err if isinstance(err, dict) else {}
    message = str(err.get("error_user_msg") or err.get("message") or resp.text[:400] or f"HTTP {resp.status_code}")
    return MetaError(
        message,
        code=err.get("code"),
        subcode=err.get("error_subcode"),
        http_status=resp.status_code,
        fbtrace_id=err.get("fbtrace_id"),
    )


def graph_request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    retries: int = 3,
    timeout: float = 60,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Call the Graph API, retrying rate limits and transient server errors."""
    last: MetaError | None = None
    for attempt in range(max(1, retries)):
        try:
            resp = session.request(method, url, params=params, data=data, timeout=timeout)
        except requests.RequestException as exc:
            last = MetaError(f"network error: {exc}")
            if attempt + 1 >= retries:
                break
            sleep(5 * (2**attempt))
            continue
        if resp.ok:
            try:
                payload = resp.json()
            except ValueError:
                return {}
            return payload if isinstance(payload, dict) else {}
        err = _meta_error(resp)
        last = err
        retryable = resp.status_code in (429, 500, 502, 503, 504) or err.code in (4, 17, 32, 613)
        if retryable and attempt + 1 < retries:
            sleep(5 * (2**attempt))
            continue
        raise err
    raise last or MetaError("Graph API request failed")


# --------------------------------------------------------- token resolution
def _accounts_for_token(
    session: requests.Session,
    token: str,
    *,
    version: str = DEFAULT_GRAPH_VERSION,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """List the Pages visible to a User token via ``/me/accounts``."""
    payload = graph_request(
        session, "GET", f"{GRAPH_URL}/{version}/me/accounts",
        params={
            "fields": "id,name,access_token,instagram_business_account{id,username}",
            "limit": 100,
            "access_token": token,
        },
        sleep=sleep,
    )
    data = payload.get("data")
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def resolve_page_token(
    session: requests.Session,
    token: str,
    *,
    version: str = DEFAULT_GRAPH_VERSION,
    page_id: str = "",
    ig_user_id: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Return a Page access token for publishing.

    The secrets are documented as Page access tokens. If a long-lived User token
    was stored instead (a common Graph API Explorer mix-up), exchange it for the
    matching Page token via ``/me/accounts``. A Page token is returned unchanged.
    """
    token = str(token or "").strip()
    page_id = str(page_id or "").strip()
    ig_user_id = str(ig_user_id or "").strip()
    if not page_id and not ig_user_id:
        return token
    me = graph_request(
        session, "GET", f"{GRAPH_URL}/{version}/me",
        params={"fields": "id,name", "access_token": token},
        sleep=sleep,
    )
    me_id = str(me.get("id") or "")
    if page_id and me_id == page_id:
        return token
    if not page_id and ig_user_id:
        try:
            node = graph_request(
                session, "GET", f"{GRAPH_URL}/{version}/{me_id}",
                params={"fields": "id,instagram_business_account{id}", "access_token": token},
                sleep=sleep,
            )
        except MetaError:
            node = {}
        linked = node.get("instagram_business_account") or {}
        if isinstance(linked, dict) and str(linked.get("id") or "") == ig_user_id:
            return token
    target = f"Page {page_id}" if page_id else f"Instagram account {ig_user_id}"
    try:
        pages = _accounts_for_token(session, token, version=version, sleep=sleep)
    except MetaError as exc:
        raise MetaError(
            f"stored Meta token is not the {target} Page token and /me/accounts failed: {exc}",
            code=exc.code, subcode=exc.subcode, http_status=exc.http_status, fbtrace_id=exc.fbtrace_id,
        ) from exc
    for page in pages:
        if page_id and str(page.get("id") or "") == page_id and page.get("access_token"):
            log.info("stored Meta value is a User token; using the Page token for %s", page_id)
            return str(page["access_token"])
        if not page_id and ig_user_id:
            linked = page.get("instagram_business_account") or {}
            linked_id = str(linked.get("id") or "") if isinstance(linked, dict) else ""
            if linked_id == ig_user_id and page.get("access_token"):
                log.info("stored Meta value is a User token; using the Page token linked to IG %s", ig_user_id)
                return str(page["access_token"])
    raise MetaError(
        f"stored Meta token is not a {target} Page token and no matching Page was found in /me/accounts"
    )


def _retry_with_page_token(
    action: Callable[[str], str],
    session: requests.Session,
    token: str,
    *,
    version: str = DEFAULT_GRAPH_VERSION,
    page_id: str = "",
    ig_user_id: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Run a publish call; on an auth/token error retry once with a Page token.

    No extra Graph call is made when the stored token works directly. This only
    rescues a stored User token that Meta rejected while impersonating the Page;
    expired/revoked tokens and missing app permissions still raise the original
    error.
    """
    try:
        return action(token)
    except MetaError as exc:
        if exc.code not in (190, 200):
            raise
        try:
            resolved = resolve_page_token(
                session, token, version=version, page_id=page_id,
                ig_user_id=ig_user_id, sleep=sleep,
            )
        except MetaError as resolve_exc:
            log.warning("could not resolve a Page token from the stored Meta token: %s", resolve_exc)
            raise exc from resolve_exc
        if not resolved or resolved == token:
            raise
        log.info("retrying Meta publish with the resolved Page access token")
        return action(resolved)


# --------------------------------------------------------------- publishing
def publish_facebook_reel(
    session: requests.Session,
    *,
    page_id: str,
    token: str,
    video_path: str | Path,
    description: str,
    version: str = DEFAULT_GRAPH_VERSION,
    timeout: float = 600,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Upload and publish a Reel on a Facebook Page. Returns the video id."""
    path = Path(video_path)
    size = path.stat().st_size
    if size <= 0:
        raise MetaError(f"empty video file: {path}")
    base = f"{GRAPH_URL}/{version}/{page_id}/video_reels"
    start = graph_request(
        session, "POST", base,
        data={"upload_phase": "start", "access_token": token},
        sleep=sleep,
    )
    video_id = str(start.get("video_id") or "")
    upload_url = str(start.get("upload_url") or "")
    if not video_id or not upload_url:
        raise MetaError(f"Facebook did not return an upload session: {start}")

    headers = {
        "Authorization": f"OAuth {token}",
        "offset": "0",
        "file_size": str(size),
        "Content-Type": "application/octet-stream",
    }
    with path.open("rb") as fh:
        try:
            resp = session.post(upload_url, headers=headers, data=fh, timeout=timeout)
        except requests.RequestException as exc:
            raise MetaError(f"Facebook upload failed: {exc}") from exc
    if not resp.ok:
        raise _meta_error(resp)

    finish = graph_request(
        session, "POST", base,
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": description,
            "access_token": token,
        },
        sleep=sleep,
    )
    if finish.get("success") is False:
        raise MetaError(f"Facebook rejected the Reel publish: {finish}")
    return video_id


def publish_instagram_reel(
    session: requests.Session,
    *,
    ig_user_id: str,
    token: str,
    video_url: str,
    caption: str,
    share_to_feed: bool = True,
    version: str = DEFAULT_GRAPH_VERSION,
    poll_timeout: float = 600,
    poll_interval: float = 10,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Create, wait for processing, and publish an Instagram Reel. Returns media id."""
    container = graph_request(
        session, "POST", f"{GRAPH_URL}/{version}/{ig_user_id}/media",
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption[:IG_CAPTION_LIMIT],
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": token,
        },
        sleep=sleep,
    )
    creation_id = str(container.get("id") or "")
    if not creation_id:
        raise MetaError(f"Instagram did not return a container id: {container}")

    deadline = clock() + poll_timeout
    last_code = ""
    while True:
        if clock() >= deadline:
            raise MetaError(
                f"timed out waiting for Instagram to process the Reel (last status {last_code or 'unknown'})"
            )
        status = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/{creation_id}",
            params={"fields": "status_code,status", "access_token": token},
            sleep=sleep,
        )
        code = str(status.get("status_code") or "")
        last_code = code
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            detail = status.get("status") or code
            raise MetaError(f"Instagram could not process the Reel ({code}): {detail}")
        sleep(poll_interval)

    published = graph_request(
        session, "POST", f"{GRAPH_URL}/{version}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": token},
        sleep=sleep,
    )
    media_id = str(published.get("id") or "")
    if not media_id:
        raise MetaError(f"Instagram did not return a published media id: {published}")
    return media_id


def verify_credentials(
    channel: Any,
    *,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Read-only check that the Page token works and the IG account is linked."""
    cfg = channel_crosspost_config(channel)
    page_id = str(os.environ.get(_secret_name(channel, "facebook", "page_id_secret", "META_PAGE_ID"), "")).strip()
    fb_token_name = _secret_name(channel, "facebook", "token_secret", "META_PAGE_ACCESS_TOKEN")
    token = str(os.environ.get(fb_token_name, "")).strip()
    ig_id = str(os.environ.get(_secret_name(channel, "instagram", "user_id_secret", "META_IG_USER_ID"), "")).strip()
    ig_token_name = _secret_name(channel, "instagram", "token_secret", "META_PAGE_ACCESS_TOKEN")
    ig_token = str(os.environ.get(ig_token_name, "") or token).strip()
    if not token:
        raise MetaError(f"{fb_token_name} is not set")
    if ig_id and not ig_token:
        raise MetaError(f"{ig_token_name} is not set")
    version = str(cfg.get("graph_version") or DEFAULT_GRAPH_VERSION)
    session = session or requests.Session()
    page_fields = "id,name,instagram_business_account{id,username}"
    original_token = token
    token_resolved = False
    try:
        page = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/me",
            params={"fields": page_fields, "access_token": token},
            sleep=sleep,
        )
    except MetaError as exc:
        # A User token rejects Page-only fields with code 100. Try exchanging
        # the stored token for the target Page token before giving up.
        if exc.code != 100:
            raise
        try:
            resolved = resolve_page_token(session, token, version=version, page_id=page_id, sleep=sleep)
        except MetaError:
            raise exc
        if not resolved or resolved == token:
            raise
        token = resolved
        token_resolved = True
        page = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/me",
            params={"fields": page_fields, "access_token": token},
            sleep=sleep,
        )
    if page_id and str(page.get("id") or "") != page_id and not token_resolved:
        try:
            resolved = resolve_page_token(session, token, version=version, page_id=page_id, sleep=sleep)
        except MetaError:
            resolved = token
        if resolved and resolved != token:
            token = resolved
            token_resolved = True
            page = graph_request(
                session, "GET", f"{GRAPH_URL}/{version}/me",
                params={"fields": page_fields, "access_token": token},
                sleep=sleep,
            )
    if ig_token == original_token:
        ig_token = token
    linked = page.get("instagram_business_account") or {}
    out: dict[str, Any] = {
        "page_id": str(page.get("id") or ""),
        "page_name": str(page.get("name") or ""),
        "page_id_matches": (not page_id) or str(page.get("id") or "") == page_id,
        "linked_ig_id": str(linked.get("id") or ""),
        "linked_ig_username": str(linked.get("username") or ""),
    }
    if not ig_id:
        out["error"] = f"{_secret_name(channel, 'instagram', 'user_id_secret', 'META_IG_USER_ID')} is not set"
        return out
    account_type = ""
    try:
        ig = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/{ig_id}",
            params={"fields": "id,username,account_type", "access_token": ig_token},
            sleep=sleep,
        )
        account_type = str(ig.get("account_type") or "")
    except MetaError as exc:
        # Meta removed ``account_type`` from the IG User node in current Graph API
        # versions. Fall back to the Page link plus a read-only publishing-quota
        # lookup, which only works for a linked Instagram Professional account.
        message = str(exc)
        if exc.code != 100 or "nonexisting field" not in message or "account_type" not in message:
            raise
        ig = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/{ig_id}",
            params={"fields": "id,username", "access_token": ig_token},
            sleep=sleep,
        )
        quota = graph_request(
            session, "GET", f"{GRAPH_URL}/{version}/{ig_id}/content_publishing_limit",
            params={"fields": "quota_usage", "access_token": ig_token},
            sleep=sleep,
        )
        linked_ok = bool(linked.get("id")) and str(ig.get("id") or "") == str(linked.get("id") or "")
        if linked_ok and isinstance(quota.get("data"), list):
            account_type = "PROFESSIONAL"
    out.update({
        "ig_id": str(ig.get("id") or ""),
        "ig_username": str(ig.get("username") or ""),
        "ig_account_type": account_type,
        "linked": str(ig.get("id") or "") == str(linked.get("id") or ""),
        "professional": account_type.upper() in ("BUSINESS", "CREATOR", "MEDIA_CREATOR", "PROFESSIONAL"),
    })
    return out


# ------------------------------------------------------------- media hosting
class _RangeRequestHandler(BaseHTTPRequestHandler):
    """Serve files from ``root`` with HTTP Range support (Meta's crawler likes it)."""

    protocol_version = "HTTP/1.1"
    root: Path = Path(".")

    def log_message(self, fmt: str, *args: Any) -> None:  # keep the run log quiet
        log.debug("media server: " + fmt, *args)

    def _target(self) -> Path | None:
        raw = unquote(urlparse(self.path).path)
        target = (self.root / raw.lstrip("/")).resolve()
        try:
            target.relative_to(self.root.resolve())
        except ValueError:
            return None
        return target if target.is_file() else None

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(head=True)

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head=False)

    def _serve(self, head: bool) -> None:
        target = self._target()
        if target is None:
            self.send_error(404)
            return
        size = target.stat().st_size
        start, end = 0, size - 1
        status = 200
        range_header = (self.headers.get("Range") or "").strip()
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if match and (match.group(1) or match.group(2)):
                if match.group(1):
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else size - 1
                else:
                    start = max(0, size - int(match.group(2)))
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head:
            return
        try:
            with target.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass


def publish_port(port: int = DEFAULT_PORT, *, timeout: float = 60) -> str:
    """Publish a machine port with the in-machine ``instabox-port`` tool."""
    exe = shutil.which("instabox-port")
    if not exe:
        raise MetaError(
            "instabox-port is not installed in the machine; run "
            "`instabox port setup <machine>` from the InstaBox CLI"
        )
    # A stale publication from a crashed run would make `publish` fail.
    subprocess.run([exe, "unpublish", str(port)], capture_output=True, text=True, timeout=timeout)
    proc = subprocess.run(
        [exe, "publish", str(port), "--name", "shorts-crosspost"],
        capture_output=True, text=True, timeout=timeout,
    )
    text = "\n".join(x for x in (proc.stdout, proc.stderr) if x)
    match = re.search(r"https://[^\s]+", text)
    if proc.returncode != 0 or not match:
        raise MetaError(f"could not publish port {port}: {text.strip()[:500]}")
    return match.group(0).rstrip("/")


def unpublish_port(port: int = DEFAULT_PORT, *, timeout: float = 60) -> None:
    exe = shutil.which("instabox-port")
    if not exe:
        return
    try:
        subprocess.run([exe, "unpublish", str(port)], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not unpublish port %s: %s", port, exc)


@dataclass
class MediaServer:
    """Temporary public HTTP server for the rendered file(s)."""

    root: str | Path
    port: int = DEFAULT_PORT
    publish_fn: Callable[[int], str] = publish_port
    unpublish_fn: Callable[[int], None] = unpublish_port
    base_url: str = ""
    _httpd: ThreadingHTTPServer | None = field(default=None, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def _bind(self, handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
        try:
            return ThreadingHTTPServer(("0.0.0.0", self.port), handler)
        except OSError as exc:
            if not self.port:
                raise MetaError(f"could not listen on port {self.port}: {exc}") from exc
            try:
                fallback = ThreadingHTTPServer(("0.0.0.0", 0), handler)
            except OSError:
                raise MetaError(f"could not listen on port {self.port}: {exc}") from exc
            log.warning(
                "cross-post media port %s is busy (%s); using free port %s",
                self.port, exc, fallback.server_address[1],
            )
            return fallback

    def start(self) -> str:
        self.root = Path(self.root).resolve()
        if not self.root.is_dir():
            raise MetaError(f"media root does not exist: {self.root}")
        handler = type("ScopedRangeHandler", (_RangeRequestHandler,), {"root": self.root})
        self._httpd = self._bind(handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="crosspost-media", daemon=True)
        self._thread.start()
        try:
            self.base_url = self.publish_fn(self.port).rstrip("/")
        except Exception:
            self.stop()
            raise
        log.info("cross-post media server: %s -> %s", self.root, self.base_url)
        return self.base_url

    def url_for(self, path: str | Path) -> str:
        rel = Path(path).resolve().relative_to(self.root)
        return f"{self.base_url}/{quote(rel.as_posix())}"

    def stop(self) -> None:
        if self.base_url:
            try:
                self.unpublish_fn(self.port)
            except Exception as exc:
                log.warning("could not unpublish cross-post port %s: %s", self.port, exc)
            self.base_url = ""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> "MediaServer":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


# ------------------------------------------------------------------- queue
def queue_crossposts(
    db: DB,
    channel: Any,
    *,
    clip_id: int,
    upload_id: int | None,
    publish_at: Any,
) -> int:
    """Queue one row per enabled platform at the YouTube publish slot."""
    if not crosspost_enabled(channel):
        return 0
    missing = missing_secrets(channel)
    if missing:
        db.set_kv(f"crosspost_missing:{channel.name}", ",".join(missing))
        log.info(
            "Cross-post for %s is waiting for Meta credentials (%s); "
            "add them to the machine secrets and restart the run",
            channel.name, ", ".join(missing),
        )
        return 0
    db.set_kv(f"crosspost_missing:{channel.name}", "")
    queued = 0
    for platform in crosspost_platforms(channel):
        row_id = db.add_crosspost(
            channel=channel.name,
            clip_id=clip_id,
            upload_id=upload_id,
            platform=platform,
            status="pending",
            due_at=iso(publish_at),
        )
        if row_id is not None:
            queued += 1
    return queued


# ----------------------------------------------------------------- process
def _caption_from_clip(clip: dict[str, Any], channel: Any) -> str:
    try:
        meta = json.loads(clip.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    caption = str(meta.get("description") or clip.get("title") or "").strip()
    suffix = str(channel_crosspost_config(channel).get("caption_suffix") or "").strip()
    if suffix:
        caption = f"{caption}\n\n{suffix}".strip()
    return caption[:IG_CAPTION_LIMIT]


def _process_one(
    db: DB,
    channel: Any,
    row: dict[str, Any],
    *,
    session: requests.Session,
    media_server: MediaServer | None,
    media_server_factory: Callable[[Path], MediaServer],
) -> tuple[MediaServer | None, str, str | None]:
    """Run one queued cross-post. Returns (media_server, status, remote_id)."""
    clip = db.get_clip(int(row["clip_id"]))
    if not clip:
        raise MetaError(f"clip {row['clip_id']} no longer exists")
    path = Path(str(clip.get("file_path") or ""))
    if not path.is_file():
        raise MetaError(f"rendered file is missing on the machine: {path}")
    caption = _caption_from_clip(clip, channel)
    # FB/IG captions inherit the validated description, but the caption suffix and
    # final composed text are re-checked against the channel glossary + Unicode rules.
    from . import terms

    caption_issues = terms.validate_fields(
        {"caption": caption},
        terms.load_glossary(channel),
        str(getattr(channel, "language", "en") or "en"),
    )
    if caption_issues:
        raise MetaError("cross-post caption failed glossary/spelling checks: " + "; ".join(caption_issues[:3]))
    platform = str(row["platform"])

    if platform == "facebook":
        page_id = os.environ[_secret_name(channel, platform, "page_id_secret", "META_PAGE_ID")].strip()
        token = os.environ[_secret_name(channel, platform, "token_secret", "META_PAGE_ACCESS_TOKEN")].strip()
        version = _graph_version(channel, platform)
        remote_id = _retry_with_page_token(
            lambda tok: publish_facebook_reel(
                session,
                page_id=page_id,
                token=tok,
                video_path=path,
                description=caption,
                version=version,
            ),
            session, token, version=version, page_id=page_id,
        )
        return media_server, remote_id, None

    if platform == "instagram":
        ig_user_id = os.environ[_secret_name(channel, platform, "user_id_secret", "META_IG_USER_ID")].strip()
        token = os.environ[_secret_name(channel, platform, "token_secret", "META_PAGE_ACCESS_TOKEN")].strip()
        version = _graph_version(channel, platform)
        page_id = os.environ.get(
            _secret_name(channel, "facebook", "page_id_secret", "META_PAGE_ID"), ""
        ).strip()
        created_server = False
        if media_server is None:
            media_server = media_server_factory(path.parent)
            try:
                media_server.start()
            except Exception:
                media_server = None
                raise
            created_server = True
        try:
            video_url = media_server.url_for(path)
            spec = channel_crosspost_config(channel).get(platform) or {}
            remote_id = _retry_with_page_token(
                lambda tok: publish_instagram_reel(
                    session,
                    ig_user_id=ig_user_id,
                    token=tok,
                    video_url=video_url,
                    caption=caption,
                    share_to_feed=bool(spec.get("share_to_feed", True)),
                    version=version,
                ),
                session, token, version=version, page_id=page_id, ig_user_id=ig_user_id,
            )
        except Exception:
            if created_server:
                media_server.stop()
            raise
        return media_server, remote_id, None

    raise MetaError(f"unknown cross-post platform: {platform}")


def process_due(
    db: DB,
    channel: Any,
    *,
    now: Any = None,
    session: requests.Session | None = None,
    media_server_factory: Callable[[Path], MediaServer] | None = None,
    limit: int = 4,
) -> dict[str, Any]:
    """Post every due cross-post row for one channel (best effort, retries)."""
    out: dict[str, Any] = {"channel": channel.name, "posted": 0, "failed": 0, "pending": 0, "errors": []}
    if not crosspost_enabled(channel):
        return out
    missing = missing_secrets(channel)
    if missing:
        out["pending"] = len(db.due_crossposts(channel.name, now, limit=limit))
        out["errors"].append(f"missing Meta credentials: {', '.join(missing)}")
        return out

    session = session or requests.Session()
    factory = media_server_factory or (lambda root: MediaServer(root))
    retry_limit = _retry_limit(channel)
    rows = db.due_crossposts(channel.name, now, limit=limit, max_attempts=retry_limit)
    media_server: MediaServer | None = None
    try:
        for row in rows:
            try:
                media_server, remote_id, _ = _process_one(
                    db, channel, row,
                    session=session, media_server=media_server, media_server_factory=factory,
                )
                db.update_crosspost(
                    int(row["id"]),
                    status="posted",
                    remote_id=remote_id,
                    error=None,
                    posted_at=iso(now_utc()),
                )
                out["posted"] += 1
                log.info("cross-posted %s %s -> %s", channel.name, row["platform"], remote_id)
            except Exception as exc:
                attempts = int(row.get("attempts") or 0) + 1
                status = "failed" if attempts >= retry_limit else "pending"
                db.update_crosspost(
                    int(row["id"]),
                    status=status,
                    attempts=attempts,
                    error=f"{type(exc).__name__}: {exc}"[:1000],
                )
                out["failed"] += 1
                out["errors"].append(f"{row['platform']}: {exc}")
                log.warning("cross-post %s %s failed (attempt %s/%s): %s",
                            channel.name, row["platform"], attempts, retry_limit, exc)
    finally:
        if media_server is not None:
            media_server.stop()
    out["pending"] = len(db.due_crossposts(channel.name, now, limit=limit, max_attempts=retry_limit))
    return out


def run_due(
    app: Any,
    db: DB,
    *,
    names: list[str] | None = None,
    now: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Process due cross-posts for every enabled channel (used by the pipeline/CLI)."""
    now = now or now_utc()
    totals: dict[str, Any] = {"posted": 0, "failed": 0, "pending": 0, "channels": [], "errors": []}
    for channel in app.enabled_channels(names):
        if not crosspost_enabled(channel):
            continue
        try:
            res = process_due(db, channel, now=now, **kwargs)
        except Exception as exc:  # never let a cross-post take down the run
            log.warning("cross-post processing failed for %s: %s", channel.name, exc)
            res = {"channel": channel.name, "posted": 0, "failed": 0, "pending": 0,
                   "errors": [f"{type(exc).__name__}: {exc}"]}
        totals["channels"].append(res)
        totals["posted"] += res["posted"]
        totals["failed"] += res["failed"]
        totals["pending"] += res["pending"]
        totals["errors"].extend(f"{channel.name}: {e}" for e in res["errors"])
    return totals
