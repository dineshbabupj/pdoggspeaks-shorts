"""Pipeline orchestration: detect -> transcribe -> analyse -> render -> schedule/upload."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import alerts, analyse, crosspost, dashboard, fetcher, formats, metadata, render, skills, styles, terms
from .config import AppConfig, ChannelConfig, channel_source_ids
from .db import DB, REAL_UPLOAD_STATUSES
from .detect import detect_new_videos, fetch_channel_entries, fetch_rss
from .llm import LLMClient, LLMError
from .probe import check_short, format_check_report
from .scheduling import NoPublishSlot, QuotaExceeded, QuotaTracker, choose_publish_slot
from .scoring import quote_dedupe_hash
from .transcript import Word
from .tts import TTSError, synthesize_speech, tts_available, tts_settings, voice_for
from .util import iso, local_date, now_utc, sha1_short, to_utc, truncate_at_word
from .youtube_api import (
    COMMENT_COST,
    UPLOAD_COST,
    UploadFailed,
    build_youtube_client,
    fetch_video_stats,
    post_comment,
    upload_short,
)

log = logging.getLogger("shorts_auto.pipeline")


def extract_video_id(video_id_or_url: str) -> str:
    return fetcher._extract_id(video_id_or_url) or video_id_or_url


# --------------------------------------------------------------------------- proofs & gates
_PROOF_HOOK_KEYS = ("spoken_hook", "on_screen_hook", "commentary", "stat_line", "question_hook")


def pack_proofread_fields(hook_pack: dict[str, Any], raw_meta: dict[str, Any]) -> dict[str, str]:
    """Flatten hook + metadata fields into one proofread request (strings only)."""
    fields: dict[str, str] = {}
    for k in _PROOF_HOOK_KEYS:
        val = str(hook_pack.get(k) or "").strip()
        if val:
            fields[k] = val
    raw = raw_meta if isinstance(raw_meta, dict) else {}
    for k in ("search_phrase", "summary", "comment_bait"):
        val = str(raw.get(k) or "").strip()
        if val:
            fields[k] = val
    titles = [str(t).strip() for t in (raw.get("title_options") or []) if str(t or "").strip()]
    for i, t in enumerate(titles[:6], 1):
        fields[f"title_{i}"] = t
    hooks = raw.get("description_hook") or []
    if isinstance(hooks, str):
        hooks = [hooks]
    for i, line in enumerate([str(x).strip() for x in hooks if str(x or "").strip()][:2], 1):
        fields[f"description_hook_{i}"] = line
    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t or "").strip()]
    if tags:
        fields["tags"] = ", ".join(tags)
    hashtags = [str(h).strip() for h in (raw.get("hashtags") or []) if str(h or "").strip()]
    if hashtags:
        fields["hashtags"] = " ".join(hashtags)
    return fields


def apply_proofread_fields(
    hook_pack: dict[str, Any], raw_meta: dict[str, Any], corrected: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Write proofread-corrected strings back into the hook pack and raw metadata."""
    hp = dict(hook_pack or {})
    for k in _PROOF_HOOK_KEYS:
        if k in corrected and isinstance(corrected[k], str):
            hp[k] = corrected[k].strip()
    raw = dict(raw_meta or {})
    for k in ("search_phrase", "summary", "comment_bait"):
        if k in corrected and isinstance(corrected[k], str) and corrected[k].strip():
            raw[k] = corrected[k].strip()
    titles = [
        str(corrected[k]).strip()
        for k in sorted((x for x in corrected if str(x).startswith("title_")), key=lambda x: int(x.split("_", 1)[1]) if x.split("_", 1)[1].isdigit() else 99)
        if isinstance(corrected.get(k), str) and corrected[k].strip()
    ]
    if titles:
        raw["title_options"] = titles
    lines = [str(corrected[k]).strip() for k in ("description_hook_1", "description_hook_2") if isinstance(corrected.get(k), str) and corrected[k].strip()]
    if lines:
        raw["description_hook"] = lines
    if isinstance(corrected.get("tags"), str) and corrected["tags"].strip():
        parts = [x.strip() for x in corrected["tags"].replace("\n", ",").split(",") if x.strip()]
        if parts:
            raw["tags"] = parts
    if isinstance(corrected.get("hashtags"), str) and corrected["hashtags"].strip():
        parts = [x.strip() for x in corrected["hashtags"].split() if x.strip()]
        if parts:
            raw["hashtags"] = parts
    return hp, raw


def format_gate_feedback(
    gate: dict[str, Any], style_name: str | None = None, language: str = "en"
) -> str:
    """Spell out the strict gate's rejection reasons + exact rules for the one retry."""
    lines: list[str] = []
    for msg in list(gate.get("blocking") or []):
        lines.append(f"- {msg}")
    for msg in list(gate.get("caption") or []):
        lines.append(f"- {msg}")
    if not lines:
        return ""
    lines.extend([
        "Fix EVERY listed issue. Rules that will be checked literally by the unchanged strict gates:",
        "- Spoken hook: MAX 9 WORDS, one clear present-tense line, no long sentence, taken from or tightly tied to the clip.",
        "- Put 'you/your' (Tamil: நீங்கள்/உங்கள்/உன்னை) in the first 6 words.",
        "- Include one exact number WITH ITS UNIT that appears in the clip quote or main video title "
        "(e.g. 15 wickets, 6 years, 40%; bare numbers barely score) or a proper name; never invent.",
        "- Include one stake word: lose/lost/fail/wrong/mistake/risk/stop/never/waste/before "
        "(Tamil: இழக்க/தவறு/ஆபத்து/வேண்டாம்/நிறுத்து/தோற்க).",
        "- Make it a direct question ending with '?' using why/how/what (Tamil: ஏன்/எப்படி/என்ன/யார்); no 'because'.",
        "- On-screen hook must use DIFFERENT words from the spoken hook and fit the style's caption-size limit.",
        "- stat_line is optional: if its number cannot be written in the channel's allowed script "
        "(e.g. English channel with a Tamil clip quote), return \"stat_line\": \"\" instead of copying Tamil text.",
        "- Use only the channel's allowed script in EVERY field (English channel = Latin letters only, no Tamil anywhere; "
        "Tamil channel = Tamil + Latin only). Use the glossary spellings exactly.",
    ])
    return "\n".join(lines)


def corrected_text_view(hook_pack: dict[str, Any], meta: dict[str, Any]) -> dict[str, str]:
    return {
        "spoken_hook": str(hook_pack.get("spoken_hook") or ""),
        "on_screen_hook": str(hook_pack.get("on_screen_hook") or ""),
        "commentary": str(hook_pack.get("commentary") or ""),
        "title": str(meta.get("title") or ""),
        "description": str(meta.get("description") or ""),
    }


def preupload_gate(
    hook_pack: dict[str, Any],
    meta: dict[str, Any],
    glossary: dict[str, Any],
    language: str,
    style_name: str | None,
) -> dict[str, Any]:
    """Permanent checks on every generated field before upload.

    ``blocking``: wrong/misheard names from the glossary, non-NFC/mixed or
    unexpected script text, and spoken hooks below the hook panel's WORKABLE
    band.  ``caption``: on-screen hook exceeding the style's caption size.
    ``title_gate``: upstream title.py run on the chosen title + on-screen hook
    (and every title option).
    """
    fields: dict[str, Any] = {
        "spoken_hook": hook_pack.get("spoken_hook", ""),
        "on_screen_hook": hook_pack.get("on_screen_hook", ""),
        "commentary": hook_pack.get("commentary", ""),
        "stat_line": hook_pack.get("stat_line", ""),
        "question_hook": hook_pack.get("question_hook", ""),
        "title": meta.get("title", ""),
        "description": meta.get("description", ""),
        "tags": ", ".join(str(t) for t in (meta.get("tags") or [])),
        "hashtags": " ".join(str(h) for h in (meta.get("hashtags") or [])),
        "search_phrase": meta.get("search_phrase", ""),
        "comment_bait": meta.get("comment_bait", ""),
        "pinned_comment": meta.get("pinned_comment", ""),
    }
    for i, opt in enumerate(meta.get("title_options") or [], 1):
        if isinstance(opt, str) and opt.strip():
            fields[f"title_option_{i}"] = opt
    blocking = list(terms.validate_fields(fields, glossary, language))
    hook_gate = skills.hook_gate(str(hook_pack.get("spoken_hook") or ""), str(hook_pack.get("on_screen_hook") or ""))
    for msg in hook_gate.get("issues", []):
        blocking.append(f"hook gate: {msg}")
    caption = list(terms.caption_size_issues(str(hook_pack.get("on_screen_hook") or ""), style_name))
    title_gate = skills.title_gate(str(meta.get("title") or ""), str(hook_pack.get("on_screen_hook") or ""), str(meta.get("search_phrase") or ""))
    option_gates = [
        skills.title_gate(str(opt), str(hook_pack.get("on_screen_hook") or ""), str(meta.get("search_phrase") or ""))
        for opt in (meta.get("title_options") or [])
        if isinstance(opt, str) and opt.strip()
    ]
    return {
        "blocking": blocking,
        "caption": caption,
        "hook_gate": hook_gate,
        "title_gate": title_gate,
        "title_option_gates": option_gates,
        "ok": not blocking,
    }


class Pipeline:
    """One instance runs one process (one GitHub Actions job)."""

    def __init__(
        self,
        app: AppConfig,
        db: DB,
        llm: Any | None = None,
        tts_fn: Callable[..., Path] | None = None,
        fetch_info_fn: Callable[..., dict] | None = None,
        transcript_fn: Callable[..., Any] | None = None,
        download_audio_fn: Callable[..., Path] | None = None,
        whisper_fn: Callable[..., Any] | None = None,
        fetch_clip_fn: Callable[..., tuple[Path, float]] | None = None,
        render_fn: Callable[..., dict] | None = None,
        yt_client_factory: Callable[..., Any] | None = None,
        rss_fn: Callable[..., list] | None = None,
        alert_fn: Callable[..., bool] | None = None,
        qc_fn: Callable[..., dict] | None = None,
    ):
        self.app = app
        self.db = db
        self._llm = llm
        self.tts_fn = tts_fn or synthesize_speech
        self.fetch_info_fn = fetch_info_fn or fetcher.fetch_video_info
        self.transcript_fn = transcript_fn or fetcher.fetch_transcript
        self.download_audio_fn = download_audio_fn or fetcher.download_audio
        self.whisper_fn = whisper_fn or fetcher.transcribe_audio_with_whisper
        self.fetch_clip_fn = fetch_clip_fn or fetcher.fetch_clip_video
        self.render_fn = render_fn or render.render_short
        self.yt_client_factory = yt_client_factory or build_youtube_client
        self.rss_fn = rss_fn or fetch_rss
        self.alert_fn = alert_fn or ((lambda subject, text: alerts.send_alert(self.app, subject, text)))
        self.qc_fn = qc_fn or check_short
        self._yt_clients: dict[str, Any] = {}

    # ------------------------------------------------------------------ helpers
    @property
    def llm(self) -> Any:
        if self._llm is None:
            self._llm = LLMClient.from_config(self.app)
        return self._llm

    def _yt(self, channel: ChannelConfig) -> Any:
        if channel.name not in self._yt_clients:
            self._yt_clients[channel.name] = self.yt_client_factory(channel)
        return self._yt_clients[channel.name]

    def _tts_ok(self) -> bool:
        return tts_available(self.app)

    # ------------------------------------------------------------------ channel run
    def run_channel(
        self,
        channel: ChannelConfig,
        dry_run: bool = False,
        force_video: str | None = None,
        now: datetime | None = None,
        style: str | None = None,
    ) -> dict[str, Any]:
        now = to_utc(now or now_utc())
        name = channel.name
        run_id = self.db.start_run(name, dry_run)
        res: dict[str, Any] = {
            "channel": name,
            "dry_run": dry_run,
            "outcome": "idle",
            "new_videos": 0,
            "shorts_made": 0,
            "shorts_uploaded": 0,
            "errors": [],
            "warnings": [],
            "clips": [],
        }
        details: dict[str, Any] = {"clips": []}
        try:
            self.db.promote_due_uploads(now)
            # 1) detect new uploads via RSS (cheap; keeps idle runs around a minute)
            try:
                entries = fetch_channel_entries(channel, rss_fn=self.rss_fn)
            except Exception as exc:
                log.warning("RSS fetch failed for %s: %s", name, exc)
                entries = None
            if entries is not None:
                det = detect_new_videos(self.db, channel, entries)
                self.db.mark_checked(name)
                res["new_videos"] = int(det["new_videos"])
                details["detect"] = {k: v for k, v in det.items() if k != "entries"}

            if force_video:
                vid = extract_video_id(force_video)
                if not self.db.get_video(name, vid):
                    self.db.add_seen(name, vid, "", None, status="new")
                self.db.update_video(name, vid, status="new", attempts=0, error=None, processed_at=None)

            # 2) daily cap (counted on the publish local day; dry-run rows never count)
            today = local_date(now, channel.timezone)
            real_today = self.db.uploads_on_local_day(name, today, channel.timezone, REAL_UPLOAD_STATUSES)
            remaining_today = max(0, channel.max_per_day - len(real_today))
            source_ids = channel_source_ids(channel)
            max_per_source = channel.max_per_source_per_day
            source_today: dict[str, int] = {}
            for row in real_today:
                sid = str(row.get("source_channel_id") or "").strip()
                if not sid and len(source_ids) == 1:
                    sid = source_ids[0]
                if sid:
                    source_today[sid] = source_today.get(sid, 0) + 1
            max_clips_run = int(channel.get_path("limits.max_clips_per_run", self.app.limits.get("max_clips_per_run", 2)))
            res["remaining_today"] = remaining_today
            if remaining_today <= 0:
                res["outcome"] = "daily_cap_reached"
                details["message"] = f"{len(real_today)}/{channel.max_per_day} Shorts already scheduled for {today}"
            else:
                pending = self.db.list_videos(name, ["new", "processing"])
                for v in pending:
                    if int(v.get("attempts") or 0) >= 3:
                        self.db.update_video(name, v["video_id"], status="failed", error="too many failed attempts")
                        res["errors"].append(f"{v['video_id']}: too many failed attempts")
                        continue
                pending = [v for v in self.db.list_videos(name, ["new", "processing"]) if int(v.get("attempts") or 0) < 3]
                if not pending:
                    res["outcome"] = "idle" if res["outcome"] == "idle" else res["outcome"]
                    details["message"] = details.get("message", "No new main-channel video to process")
                else:
                    skipped_for_source = 0
                    for v in pending:
                        made_so_far = sum(1 for c in res["clips"] if c.get("status") != "failed")
                        v_source = str(v.get("source_channel_id") or "").strip()
                        if not v_source and len(source_ids) == 1:
                            v_source = source_ids[0]
                        source_left: int | None = None
                        if max_per_source > 0 and v_source:
                            source_left = max(0, max_per_source - source_today.get(v_source, 0))
                        budget = min(
                            max_clips_run - made_so_far,
                            channel.max_per_day - len(real_today),
                            source_left if source_left is not None else max_clips_run,
                        )
                        if budget <= 0:
                            if source_left is not None and source_left <= 0:
                                skipped_for_source += 1
                            continue
                        vres = self._process_video(
                            channel, v, budget, dry_run, now, style=style, source_id=v_source or None
                        )
                        res["clips"].extend(vres["clips"])
                        res["shorts_made"] += vres["made"]
                        res["shorts_uploaded"] += vres["uploaded"]
                        res["errors"].extend(vres["errors"])
                        res["warnings"].extend(vres.get("warnings", []))
                        if vres.get("deferred") == "source_cap":
                            skipped_for_source += 1
                        # account for real uploads so one run never exceeds the caps
                        if not dry_run and vres["uploaded"] > 0:
                            uploaded_source = vres.get("source_channel_id") or v_source
                            for _ in range(int(vres["uploaded"])):
                                real_today.append({})
                                if uploaded_source:
                                    source_today[uploaded_source] = source_today.get(uploaded_source, 0) + 1
                    if res["shorts_made"] > 0:
                        res["outcome"] = "ok"
                    elif res["errors"]:
                        res["outcome"] = "failed"
                    elif skipped_for_source and skipped_for_source == len(pending):
                        res["outcome"] = "source_cap_reached"
                        details["message"] = (
                            f"Every pending source reached limits.max_per_source_per_day={max_per_source} for {today}"
                        )
                    else:
                        res["outcome"] = "no_clips"
        except Exception as exc:  # channel-level failure
            log.exception("Channel %s failed", name)
            res["outcome"] = "failed"
            res["errors"].append(f"{type(exc).__name__}: {exc}")
        finally:
            res["clips"] = res["clips"]
            details["clips"] = res["clips"]
            details["errors"] = res["errors"]
            details["warnings"] = res.get("warnings", [])
            details["remaining_today"] = res.get("remaining_today")
            # Warnings (skipped runs: no usable transcript / no 30-60 s sentence-boundary
            # clip / blocked upload) are stored in the run error field too so the
            # dashboard runs table shows them clearly next to the outcome.
            shown = res["errors"] + list(res.get("warnings", []))
            self.db.finish_run(
                run_id,
                finished_at=iso(now_utc()),
                outcome=res["outcome"],
                new_videos=res["new_videos"],
                shorts_made=res["shorts_made"],
                shorts_uploaded=res["shorts_uploaded"],
                error="; ".join(shown)[:2000] if shown else None,
                details_json=json.dumps(details, ensure_ascii=False),
            )
        if res["errors"] and res["outcome"] in ("failed", "ok", "no_clips"):
            try:
                subject = f"{'DRY RUN ' if dry_run else ''}{name}: {len(res['errors'])} issue(s)"
                self.alert_fn(subject, "\n".join(res["errors"])[:3500])
            except Exception:
                log.exception("Alert failed")
        return res

    # ------------------------------------------------------------------ one video
    def _process_video(
        self,
        channel: ChannelConfig,
        video: dict[str, Any],
        max_clips: int,
        dry_run: bool,
        now: datetime,
        style: str | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any]:
        name = channel.name
        vid = video["video_id"]
        url = f"https://www.youtube.com/watch?v={vid}"
        out: dict[str, Any] = {
            "clips": [], "made": 0, "uploaded": 0, "errors": [], "warnings": [],
            "source_channel_id": source_id or video.get("source_channel_id") or "",
        }
        source_ids = channel_source_ids(channel)
        max_per_source = channel.max_per_source_per_day
        today = local_date(now, channel.timezone)
        video_status = str(video.get("status") or "new")
        attempts = int(video.get("attempts") or 0) + 1
        self.db.update_video(name, vid, status="processing", attempts=attempts, error=None)

        def _source_count_today(sid: str) -> int:
            rows = self.db.uploads_on_local_day(name, today, channel.timezone, REAL_UPLOAD_STATUSES)
            return sum(
                1 for r in rows
                if r.get("source_channel_id") == sid
                or (len(source_ids) == 1 and not r.get("source_channel_id"))
            )

        def _defer(reason: str, kind: str) -> dict[str, Any]:
            """Put the video back in the queue without burning an attempt."""
            self.db.update_video(
                name, vid,
                status=video_status if video_status in ("new", "processing") else "new",
                attempts=max(0, attempts - 1), processed_at=None, error=None,
            )
            out["warnings"].append(reason)
            out["deferred"] = kind
            return out

        def _source_cap_reason(sid: str | None) -> str | None:
            if not (max_per_source > 0 and sid):
                return None
            used = _source_count_today(sid)
            if used < max_per_source:
                return None
            return (
                f"{vid}: source {sid} already has {used}/{max_per_source} Shorts scheduled for {today}; "
                "skipping this source until a later day"
            )

        initial_source = str(source_id or video.get("source_channel_id") or "").strip()
        if not initial_source and len(source_ids) == 1:
            initial_source = source_ids[0]
        out["source_channel_id"] = initial_source
        reason = _source_cap_reason(initial_source)
        if reason:
            return _defer(reason, "source_cap")
        try:
            info = self.fetch_info_fn(url, self.app.cache_dir)
            expected_ids = source_ids
            if info.get("channel_id") and expected_ids and str(info["channel_id"]) not in expected_ids:
                raise fetcher.SourceMismatchError(
                    f"Video {vid} belongs to channel {info['channel_id']}, not an owned source channel "
                    f"({', '.join(expected_ids)}); refusing to clip it"
                )
            resolved_source = str(info.get("channel_id") or "").strip() or initial_source
            if resolved_source:
                out["source_channel_id"] = resolved_source
                if str(video.get("source_channel_id") or "") != resolved_source:
                    self.db.update_video(name, vid, source_channel_id=resolved_source)
                self.db.backfill_source_for_video(name, vid, resolved_source)
            reason = _source_cap_reason(resolved_source or None)
            if reason:
                return _defer(reason, "source_cap")
            if max_per_source > 0 and resolved_source:
                max_clips = max(1, min(max_clips, max_per_source - _source_count_today(resolved_source)))
            if info.get("title"):
                self.db.update_video(name, vid, title=info["title"][:500])

            transcript = self._get_transcript(channel, info, vid, url)
            log.info("%s: transcript %s (%s segments, %.0fs)", vid, transcript.source, len(transcript.segments), transcript.duration)

            # Quota gate before spending LLM/TTS/render/RSS minutes on uploads we cannot make.
            quota = QuotaTracker(self.db, channel.quota_project, int(self.app.limits.get("daily_quota_units", 10000)))
            if not dry_run and not quota.can_spend(UPLOAD_COST, now):
                raise QuotaExceeded(
                    f"YouTube quota for project '{channel.quota_project}' is exhausted today "
                    f"({quota.remaining(now)} units left; an upload costs {UPLOAD_COST})."
                )

            existing_quotes = self.db.clip_quotes(name)
            min_dur = float(channel.min_duration)
            max_dur = float(channel.max_duration)
            glossary = terms.load_glossary(channel)

            # Usable transcript gate: never pick from a missing / tiny transcript.
            words = list(getattr(transcript, "words", None) or [])
            speech_span = (max(float(w.end) for w in words) - min(float(w.start) for w in words)) if words else 0.0
            sentences = transcript.sentences() if hasattr(transcript, "sentences") else []
            if not words or not sentences or speech_span < min_dur - 0.01:
                msg = (
                    f"{vid}: skipped - no usable transcript for a {min_dur:.0f}-{max_dur:.0f}s Short "
                    f"({speech_span:.1f}s of speech in {len(words)} words); upload skipped with warning"
                )
                log.warning(msg)
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error=msg[:1000])
                out["warnings"].append(msg)
                return out

            rejected: list[dict[str, Any]] = []
            moments = analyse.find_moments(
                self.llm, transcript, info, channel,
                max_candidates=int(channel.get_path("limits.max_moments_candidates", self.app.limits.get("max_moments_candidates", 12))),
                existing_quotes=existing_quotes,
                max_duration=max_dur,
                min_duration=min_dur,
                glossary=glossary,
                rejected=rejected,
            )
            selected = analyse.select_moments(moments, existing_quotes, limit=max_clips)
            if not selected:
                why = "; ".join(
                    f"{r.get('start')}-{r.get('end')}s: {r.get('reason')}" for r in rejected[:4] if r.get("reason")
                )
                msg = (
                    f"{vid}: skipped - no eligible {min_dur:.0f}-{max_dur:.0f}s clip starting and ending on a "
                    f"complete sentence with an exact transcript quote"
                    + (f" ({why})" if why else "")
                    + "; upload skipped with warning"
                )
                log.warning(msg)
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error=msg[:1000])
                out["warnings"].append(msg)
                return out

            no_slot_reason: str | None = None
            for idx, moment in enumerate(selected):
                try:
                    clip_res = self._make_clip(
                        channel, info, transcript, moment, idx, dry_run, now, quota,
                        style=style, source_id=resolved_source or None,
                    )
                    if clip_res:
                        out["clips"].append(clip_res)
                        if clip_res.get("status") in ("dry_run", "scheduled", "uploaded"):
                            out["made"] += 1
                        if clip_res.get("status") in ("scheduled", "uploaded"):
                            out["uploaded"] += 1
                        if clip_res.get("error"):
                            out["errors"].append(f"{vid} @{int(moment['start'])}s: {clip_res['error']}")
                        for w in clip_res.get("warnings") or []:
                            if w and w not in out["warnings"]:
                                out["warnings"].append(str(w))
                        if clip_res.get("status") == "blocked" and clip_res.get("warning") and clip_res["warning"] not in out["warnings"]:
                            out["warnings"].append(str(clip_res["warning"]))
                except NoPublishSlot as exc:
                    no_slot_reason = str(exc)
                    break
                except QuotaExceeded as exc:
                    out["errors"].append(str(exc))
                    break
                except Exception as exc:
                    log.exception("Clip failed for %s @%ss", vid, int(moment["start"]))
                    out["errors"].append(f"{vid} @{int(moment['start'])}s [{type(exc).__name__}]: {exc}")
            if out["made"] == 0 and no_slot_reason:
                return _defer(no_slot_reason, "no_slot")
            if no_slot_reason:
                out["warnings"].append(no_slot_reason)
            if out["made"] > 0:
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error="; ".join(out["errors"])[:1000] or None)
            elif out["errors"]:
                self.db.update_video(name, vid, status="failed", error="; ".join(out["errors"])[:1000])
            elif out["warnings"]:
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error="; ".join(out["warnings"])[:1000])
            else:
                self.db.update_video(name, vid, status="failed", error="no clips produced")
        except Exception as exc:
            log.exception("Video %s failed", vid)
            out["errors"].append(f"{vid}: {type(exc).__name__}: {exc}")
            self.db.update_video(name, vid, status="failed", error=f"{type(exc).__name__}: {exc}"[:1000])
        return out

    def _get_transcript(self, channel: ChannelConfig, info: dict[str, Any], vid: str, url: str):
        caps = channel.get("captions") or {}
        langs = list(caps.get("languages") or [channel.language])
        prefer = str(caps.get("prefer", "auto"))
        source_ids = channel_source_ids(channel)
        source_id = str(info.get("channel_id") or "")
        if source_id not in source_ids:
            source_id = source_ids[0] if source_ids else str(channel.get_path("source.channel_id", ""))
        try:
            return self.transcript_fn(url, langs, prefer, self.app.cache_dir, info=info, channel_id=source_id)
        except fetcher.NoCaptionsError as exc:
            log.info("%s: no captions (%s); falling back to faster-whisper", vid, str(exc)[:120])
            model_size = str(caps.get("whisper_model", "small"))
            audio = self.download_audio_fn(url, self.app.cache_dir)
            tr = self.whisper_fn(audio, language=channel.language, model_size=model_size, cache_dir=self.app.cache_dir, video_id=vid)
            try:
                tr.save(str(self.app.cache_dir / "transcripts" / f"{vid}.json"))
            except Exception:
                pass
            return tr

    # ------------------------------------------------------------------ one clip
    def _make_clip(
        self,
        channel: ChannelConfig,
        info: dict[str, Any],
        transcript: Any,
        moment: dict[str, Any],
        idx: int,
        dry_run: bool,
        now: datetime,
        quota: QuotaTracker,
        style: str | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any] | None:
        name = channel.name
        vid = str(info.get("video_id") or "")
        main_url = str(info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}")
        start, end = float(moment["start"]), float(moment["end"])
        quote = moment["quote"]
        dedupe = quote_dedupe_hash(quote)
        if dedupe in self.db.clip_hashes(name):
            log.info("Skipping near-duplicate clip for %s @%ss", vid, int(start))
            return None

        # --- publish slot + edit style (slot-aware rotation / CLI --style override)
        if not source_id:
            source_cfg_ids = channel_source_ids(channel)
            source_id = source_cfg_ids[0] if len(source_cfg_ids) == 1 else None
        if channel.max_per_source_per_day > 0 and not source_id:
            raise NoPublishSlot("Cannot enforce limits.max_per_source_per_day without a source channel id")
        preview_booked = self.db.booked_publish_times(name, ("dry_run",)) if dry_run else ()
        preview_source_booked = (
            self.db.booked_publish_times(name, ("dry_run",), source_id=source_id)
            if dry_run and source_id else ()
        )
        slot = choose_publish_slot(
            self.db, channel, now, extra_booked=preview_booked,
            source_id=source_id, extra_source_booked=preview_source_booked,
        )
        if slot is None:
            if channel.max_per_source_per_day > 0 and source_id:
                raise NoPublishSlot(
                    f"No free publish slot for source {source_id} in the next 14 days "
                    f"(caps: {channel.max_per_day}/day total, {channel.max_per_source_per_day}/day per source; "
                    "add slots or raise the caps)"
                )
            raise NoPublishSlot("No free publish slot in the next 14 days (raise limits.max_shorts_per_day or add slots)")
        style_name = styles.resolve_style(channel, self.app, slot=slot, override=style)

        # --- glossary: every LLM prompt gets it, every output is validated against it
        glossary = terms.load_glossary(channel)
        language = channel.language
        min_dur, max_dur = float(channel.min_duration), float(channel.max_duration)

        # --- clipped length gate (before any LLM/TTS/render work)
        span_dur = end - start
        if span_dur < min_dur - 0.01 or span_dur > max_dur + 0.01:
            msg = (
                f"{vid} @{int(start)}s: skipped - clip length {span_dur:.2f}s is outside "
                f"{min_dur:.0f}-{max_dur:.0f}s; upload skipped with warning"
            )
            log.warning(msg)
            return {"video_id": vid, "style": style_name, "status": "blocked", "status_detail": "duration",
                    "error": None, "warning": msg, "warnings": [msg]}

        # --- work dir is created once the format is picked below
        rel_day = local_date(now, channel.timezone)
        work_dir: Path | None = None
        accent_list = list(self.app.render.get("accent_colors") or ["0xFFC107"])
        accent = accent_list[int(sha1_short(f"{vid}:{int(start)}", 4), 16) % len(accent_list)]
        voice = voice_for(channel, self.app, language)
        rate, pitch = tts_settings(self.app, channel)
        source_text = f"{quote} {info.get('title', '')}"

        def _generate_hooks(feedback: str = "") -> dict[str, Any]:
            """Hook pack from the LLM (deterministic fallback on error)."""
            try:
                return analyse.write_hook_pack(
                    self.llm, moment, transcript, channel, info,
                    style_name=style_name, glossary=glossary, feedback=feedback or None,
                )
            except Exception as exc:
                log.warning("Hook writer failed (%s); using moment hooks", str(exc)[:150])
                return analyse.hook_pack_from_raw(
                    {}, moment, source_text, style_name=style_name, language=language
                )

        def _generate_meta(hp: dict[str, Any], feedback: str = "") -> tuple[dict[str, Any], bool, dict[str, Any]]:
            """Raw metadata from the LLM (deterministic fallback on error)."""
            mm = dict(moment)
            mm["hook_text"] = hp["on_screen_hook"]
            mm["hook_voice"] = hp["spoken_hook"]
            mm["on_screen_hook"] = hp["on_screen_hook"]
            try:
                rm = analyse.write_metadata_raw(
                    self.llm, mm, hp, transcript, info, channel, fmt,
                    glossary=glossary, feedback=feedback or None,
                )
                return rm, False, mm
            except Exception as exc:
                log.warning("Metadata writer failed (%s); using fallback metadata", str(exc)[:150])
                return {}, True, mm

        def _proofread(hp: dict[str, Any], rm: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
            """Post-generation proofread LLM pass + deterministic glossary baseline."""
            fields = pack_proofread_fields(hp, rm)
            if not fields:
                return hp, rm, {"fields": {}, "changes": [], "ok": True}
            try:
                pr = terms.proofread_fields(self.llm, fields, glossary, language)
                for rej in pr.get("rejected") or []:
                    log.warning(
                        "Proofread guard rejected edit for %s field=%s reason=%s",
                        vid, rej.get("field"), rej.get("reason"),
                    )
            except Exception as exc:
                log.warning("Proofread LLM failed (%s); applying glossary/Unicode baseline", str(exc)[:150])
                base = {k: terms.correct_names(terms.normalize_text(v), glossary) for k, v in fields.items()}
                changes = [
                    {"field": k, "from": fields[k], "to": base[k], "reason": "glossary/Unicode normalisation"}
                    for k in fields if fields[k] != base.get(k)
                ]
                pr = {"fields": base, "changes": changes, "ok": False}
            hp2, rm2 = apply_proofread_fields(hp, rm, pr.get("fields") or {})
            return hp2, rm2, pr

        def _synth(fmt_name: str, hp: dict[str, Any], ctx_local: dict[str, Any]):
            """Hook/intro voice TTS with the existing text-only fallback."""
            vp: Path | None = None
            ivp: Path | None = None
            hv = False
            if fmt_name == "hook_card":
                try:
                    vp = Path(self.tts_fn(hp["spoken_hook"], work_dir / "hook_voice.mp3", voice, rate, pitch))
                    hv = True
                except Exception as exc:
                    log.warning("Hook TTS failed (%s); rendering text-only hook card", str(exc)[:150])
                    fmt_name = formats.pick_format(self.db, channel, self.app, ctx_local, tts_available=False, now=now)
            elif fmt_name == "commentary_intro":
                try:
                    ivp = Path(self.tts_fn(hp["commentary"], work_dir / "intro_voice.mp3", voice, rate, pitch))
                    hv = True
                except Exception as exc:
                    log.warning("Intro TTS failed (%s); falling back to a card format", str(exc)[:150])
                    fmt_name = formats.pick_format(self.db, channel, self.app, ctx_local, tts_available=False, now=now)
            return fmt_name, vp, ivp, hv

        # --- generate -> proofread -> validate; regenerate once with the rejection reason
        gate_attempt = 0
        gate_feedback = ""
        fmt: str | None = None
        voice_path: Path | None = None
        intro_voice_path: Path | None = None
        has_voice = False
        while True:
            hook_pack = _generate_hooks(gate_feedback)
            ctx = {"stat_line": hook_pack["stat_line"], "question_hook": hook_pack["question_hook"]}
            if fmt is None:
                fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=self._tts_ok(), now=now)
                if not self._tts_ok():
                    fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=False, now=now)
                work_dir = self.app.cache_dir / "work" / name / vid / f"{int(start)}_{fmt}"
                work_dir.mkdir(parents=True, exist_ok=True)
            raw_meta, meta_fallback, m2 = _generate_meta(hook_pack, gate_feedback)
            hook_pack, raw_meta, proof = _proofread(hook_pack, raw_meta)
            # keep moment fields in sync with proofread-corrected hooks
            m2["hook_text"] = hook_pack["on_screen_hook"]
            m2["hook_voice"] = hook_pack["spoken_hook"]
            m2["on_screen_hook"] = hook_pack["on_screen_hook"]
            if gate_attempt == 0 or fmt in ("hook_card", "commentary_intro"):
                fmt, voice_path, intro_voice_path, has_voice = _synth(fmt, hook_pack, ctx)
            meta = metadata.build_metadata(
                raw_meta, m2, info, channel, main_url, has_voice, fallback=meta_fallback, style_name=style_name
            )
            gate = preupload_gate(hook_pack, meta, glossary, language, style_name)
            if gate["ok"] or gate_attempt >= 1:
                break
            log.warning(
                "Glossary/hook gate rejected draft for %s @%ss (%s); regenerating once with reasons",
                vid, int(start), "; ".join(gate["blocking"])[:240],
            )
            gate_feedback = format_gate_feedback(gate, style_name, language)
            gate_attempt += 1

        if not gate["ok"]:
            msg = (
                f"{vid} @{int(start)}s: upload blocked after regenerate - glossary/spelling/hook gate: "
                + "; ".join(gate["blocking"])[:500]
            )
            log.warning(msg)
            return {
                "video_id": vid, "style": style_name, "format": fmt, "start": start, "end": end,
                "title": meta.get("title", ""), "status": "blocked", "status_detail": "gate",
                "error": None, "warning": msg, "warnings": [msg],
                "proofread_changes": proof.get("changes", []),
                "corrected_text": corrected_text_view(hook_pack, meta),
            }
        for issue in meta.get("issues", []):
            log.warning("Metadata lint (%s): %s", vid, issue)
        preupload_warnings: list[str] = []
        for msg in gate.get("caption", []):
            line = f"{vid} @{int(start)}s: caption size warning - {msg}"
            log.warning(line)
            preupload_warnings.append(line)
        for opt_gate in gate.get("title_option_gates", []):
            if not opt_gate.get("ok"):
                log.info("Title lint (%s): %s", vid, "; ".join(opt_gate.get("issues", []))[:160])
        for msg in gate.get("title_gate", {}).get("issues", []):
            log.info("Title lint (%s): %s", vid, msg)

        # --- download only the needed seconds of the source
        clip_dur = min(end - start, float(channel.max_duration))
        section_path = self.app.cache_dir / "clips" / f"{vid}_{int(start)}_{int(end)}.mp4"
        source_media, offset = self.fetch_clip_fn(
            main_url, start, end, section_path, self.app.cache_dir,
            max_height=int(self.app.render.get("source_max_height", 1080)),
        )
        words_local = [
            Word(max(0.0, w.start - start), max(0.0, w.end - start), w.text)
            for w in transcript.words_between(start, start + clip_dur)
        ]

        layout = str(channel.get_path("reframe.layout", self.app.raw.get_path("reframe.default_layout", "blur_frame")) or "blur_frame")
        brand = str(channel.get_path("metadata.channel_handle", "") or channel.get("display_name") or name)
        out_file = self.app.output_dir / name / rel_day / f"{vid}_{int(start)}_{fmt}.mp4"
        overlay = {
            "spoken_hook": hook_pack["spoken_hook"],
            "on_screen_hook": hook_pack["on_screen_hook"],
            "stat_line": hook_pack["stat_line"],
            "question_hook": hook_pack["question_hook"],
            "commentary": hook_pack["commentary"],
        }
        render_info = self.render_fn(
            source_path=source_media,
            source_offset=offset,
            duration=clip_dur,
            words=words_local,
            format_name=fmt,
            overlay=overlay,
            output_path=out_file,
            work_dir=work_dir,
            language=language,
            accent=accent,
            layout=layout,
            voice_path=voice_path,
            intro_voice_path=intro_voice_path,
            brand=brand,
            render_cfg=self.app.render,
            style=style_name,
        ) or {}
        used_format = render_info.get("format", fmt)

        # --- final delivery gate (with loudness)
        qc = self.qc_fn(
            out_file,
            max_duration=float(channel.max_duration),
            min_duration=float(channel.min_duration),
            loudness_target=float(self.app.render.get("loudness_lufs", -14)),
            check_loudness=True,
        )
        if not qc.get("passed"):
            raise render.RenderError(f"Final QC gate failed: {format_check_report(qc)}")
        delivered = float(render_info.get("duration", clip_dur))
        if delivered < min_dur - 0.01 or delivered > max_dur + 0.01:
            msg = (
                f"{vid} @{int(start)}s: skipped - rendered Short is {delivered:.2f}s, outside "
                f"{min_dur:.0f}-{max_dur:.0f}s; upload skipped with warning"
            )
            log.warning(msg)
            return {"video_id": vid, "style": style_name, "format": used_format, "start": start, "end": end,
                    "duration": delivered, "title": meta.get("title", ""), "status": "blocked",
                    "status_detail": "duration", "error": None, "warning": msg, "warnings": [msg],
                    "proofread_changes": proof.get("changes", []),
                    "corrected_text": corrected_text_view(hook_pack, meta)}

        full_meta = metadata.metadata_for_dashboard(meta)
        full_meta["hook_pack"] = {
            k: hook_pack.get(k) for k in ("spoken_hook", "on_screen_hook", "spoken_verdict", "spoken_band", "stat_line", "question_hook", "commentary", "comment_bait")
        }
        full_meta["proofread"] = {"changes": proof.get("changes", []), "ok": proof.get("ok", True)}
        full_meta["title_gate"] = gate.get("title_gate", {})
        full_meta["render"] = {
            "format": used_format,
            "requested_format": fmt,
            "style": style_name,
            "layout": layout,
            "duration": delivered,
            "intro_duration": render_info.get("intro_duration", 0.0),
            "shots": len(render_info.get("shots", [])),
            "accent": accent,
            "qc": {"passed": qc.get("passed"), "media": qc.get("media", {})},
            "voice": has_voice,
        }
        clip_id = self.db.add_clip(
            channel=name,
            video_id=vid,
            source_channel_id=source_id,
            start_sec=start,
            end_sec=end,
            duration_sec=delivered,
            quote=quote,
            hook_text=hook_pack["on_screen_hook"],
            hook_voice=hook_pack["spoken_hook"],
            on_screen_hook=hook_pack["on_screen_hook"],
            format=used_format,
            style=style_name,
            score=float(moment.get("score", 0.0)),
            dedupe_hash=dedupe,
            file_path=str(out_file),
            status="rendered",
            meta_json=json.dumps(full_meta, ensure_ascii=False),
        )
        if clip_id is None:
            log.info("Clip already exists in DB (dedupe hash), skipping upload")
            return None

        corrected_text = corrected_text_view(hook_pack, meta)

        # sidecar JSON next to the rendered file for owner review / dry-run artifacts
        sidecar = out_file.with_suffix(".json")
        sidecar_data = {
            "title": meta["title"],
            "description": meta["description"],
            "tags": meta["tags"],
            "hashtags": meta["hashtags"],
            "search_phrase": meta["search_phrase"],
            "pinned_comment": meta["pinned_comment"],
            "format": used_format,
            "style": style_name,
            "source": {
                "video_id": vid, "channel_id": source_id or info.get("channel_id"),
                "title": info.get("title"), "url": main_url, "start": start, "end": end,
            },
            "clip": {"start_sec": start, "end_sec": end, "length_sec": delivered, "quote": quote},
            "corrected_text": corrected_text,
            "proofread_changes": proof.get("changes", []),
            "hook_score": {
                "spoken_verdict": hook_pack.get("spoken_verdict"),
                "spoken_band": hook_pack.get("spoken_band"),
                "min_verdict": hook_pack.get("hook_min_verdict"),
                "spoken_ok": hook_pack.get("spoken_ok"),
            },
            "title_gate": gate.get("title_gate", {}),
            "warnings": preupload_warnings,
            "hook": overlay,
            "metadata_issues": meta.get("issues", []),
            "qc_passed": bool(qc.get("passed")),
            "qc_checks": qc.get("rows", []),
            "qc": qc.get("media", {}),
        }
        try:
            sidecar.write_text(json.dumps(sidecar_data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

        # --- schedule + upload (slot was chosen above so the style could follow it)
        result: dict[str, Any] = {
            "clip_id": clip_id,
            "video_id": vid,
            "format": used_format,
            "style": style_name,
            "title": meta["title"],
            "publish_at": iso(slot),
            "file": str(out_file),
            "status": "dry_run" if dry_run else "scheduled",
            "youtube_video_id": None,
            "error": None,
            "start": start,
            "end": end,
            "length_sec": delivered,
            "quote": quote,
            "corrected_text": corrected_text,
            "proofread_changes": proof.get("changes", []),
            "hook_verdict": hook_pack.get("spoken_verdict"),
            "hook_ok": hook_pack.get("spoken_ok", False),
            "warnings": preupload_warnings,
        }
        if dry_run:
            self.db.add_upload(
                clip_id=clip_id, channel=name, video_id=vid, title=meta["title"],
                publish_at=iso(slot), status="dry_run", quota_units=0, uploaded_at=iso(now_utc()),
            )
            self.db.update_clip(clip_id, status="rendered")
            log.info(
                "[dry-run] %s [%s] | clip %.2f-%.2fs (%.2fs) | %s | would schedule at %s",
                used_format, style_name, start, end, delivered, meta["title"], iso(slot),
            )
            for k, v in corrected_text.items():
                log.info("[dry-run] corrected %s: %s", k, v)
            return result

        upload_id = self.db.add_upload(
            clip_id=clip_id, channel=name, video_id=vid, title=meta["title"],
            publish_at=iso(slot), status="pending", quota_units=0, uploaded_at=iso(now_utc()),
        )
        try:
            yt = self._yt(channel)
            resp = upload_short(yt, out_file, meta, publish_at=slot, channel=channel, quota=quota, now=now)
            self.db.update_upload(
                upload_id, status="scheduled", youtube_video_id=resp["video_id"], quota_units=resp["quota_units"], error=None,
            )
            self.db.update_clip(clip_id, status="scheduled")
            result["youtube_video_id"] = resp["video_id"]
            log.info("Uploaded %s -> https://youtube.com/shorts/%s (publishAt %s)", out_file.name, resp["video_id"], iso(slot))
            # Best-effort comment pointing to the full video (pinning itself is Studio-only).
            try:
                cid = post_comment(yt, resp["video_id"], meta["pinned_comment"], quota=quota, now=now)
                full_meta["comment_id"] = cid
                self.db.update_clip(clip_id, meta_json=json.dumps(full_meta, ensure_ascii=False))
            except Exception as exc:
                log.warning("Comment failed for %s: %s", resp["video_id"], str(exc)[:200])
                full_meta["comment_error"] = str(exc)[:300]
                self.db.update_clip(clip_id, meta_json=json.dumps(full_meta, ensure_ascii=False))
        except Exception as exc:
            log.exception("Upload failed for clip %s", clip_id)
            self.db.update_upload(upload_id, status="failed", error=f"{type(exc).__name__}: {exc}"[:1000])
            self.db.update_clip(clip_id, status="failed")
            result["status"] = "failed"
            result["error"] = f"{type(exc).__name__}: {exc}"
        if result["status"] == "scheduled":
            # Best-effort queue: the Short is already uploaded, so a cross-post
            # bookkeeping problem must never mark the YouTube upload as failed.
            try:
                queued = crosspost.queue_crossposts(
                    self.db, channel, clip_id=clip_id, upload_id=upload_id, publish_at=slot
                )
                if queued:
                    log.info("Queued %s cross-post(s) for %s at %s", queued, name, iso(slot))
            except Exception as exc:
                log.warning("Cross-post queue failed for clip %s: %s", clip_id, exc)
        return result

    # ------------------------------------------------------------------ stats refresh
    def refresh_stats(self, channels: list[ChannelConfig] | None = None, now: datetime | None = None) -> dict[str, Any]:
        now = to_utc(now or now_utc())
        targets = channels if channels is not None else [c for c in self.app.channels.values() if c.enabled]
        updated, errors = 0, []
        for ch in targets:
            rows = self.db.uploads_needing_stats(ch.name)
            if not rows:
                continue
            quota = QuotaTracker(self.db, ch.quota_project, int(self.app.limits.get("daily_quota_units", 10000)))
            try:
                yt = self._yt(ch)
                ids = [r["youtube_video_id"] for r in rows if r.get("youtube_video_id")]
                stats = fetch_video_stats(yt, ids, quota=quota, now=now)
                for r in rows:
                    s = stats.get(r["youtube_video_id"])
                    if s:
                        self.db.update_upload(r["id"], views=s["views"], likes=s["likes"], stats_updated_at=iso(now))
                        updated += 1
                self.db.set_kv(f"stats_refreshed:{ch.name}", iso(now))
            except Exception as exc:
                log.warning("Stats refresh failed for %s: %s", ch.name, str(exc)[:200])
                errors.append(f"{ch.name}: {exc}")
        return {"updated": updated, "errors": errors}

    def maybe_refresh_stats(self, now: datetime | None = None) -> dict[str, Any] | None:
        """Once per local day per channel, refresh views/likes."""
        now = to_utc(now or now_utc())
        due: list[ChannelConfig] = []
        for ch in self.app.channels.values():
            if not ch.enabled:
                continue
            last = self.db.get_kv(f"stats_refreshed:{ch.name}")
            if not last or str(last)[:10] != local_date(now, "UTC"):
                if self.db.uploads_needing_stats(ch.name):
                    due.append(ch)
        if not due:
            return None
        return self.refresh_stats(due, now)

    # ------------------------------------------------------------------ cross-posts
    def process_due_crossposts(
        self, names: list[str] | None = None, now: datetime | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        """Post queued Facebook/Instagram Reels whose publish time has arrived."""
        return crosspost.run_due(self.app, self.db, names=names, now=to_utc(now or now_utc()), **kwargs)


def run_all(
    app: AppConfig,
    names: list[str] | None = None,
    dry_run: bool = False,
    force_video: str | None = None,
    now: datetime | None = None,
    db: DB | None = None,
    pipeline_kwargs: dict[str, Any] | None = None,
    style: str | None = None,
) -> dict[str, Any]:
    """Run every enabled channel once, refresh stats if due, write the dashboard."""
    own_db = db is None
    db = db or DB(app.db_path)
    try:
        pipe = Pipeline(app, db, **(pipeline_kwargs or {}))
        cross = None
        if not dry_run:
            try:
                cross = pipe.process_due_crossposts(names, now)
            except Exception as exc:
                log.warning("Cross-post step skipped: %s", exc)
        results = []
        for ch in app.enabled_channels(names):
            log.info("=== Channel %s (%s) ===", ch.name, "dry-run" if dry_run else "live")
            results.append(pipe.run_channel(ch, dry_run=dry_run, force_video=force_video, now=now, style=style))
        stats = None
        if not dry_run:
            try:
                stats = pipe.maybe_refresh_stats(now)
            except Exception as exc:
                log.warning("Stats refresh skipped: %s", exc)
        data = dashboard.write_dashboard(app, db, now)
        return {"results": results, "stats": stats, "dashboard": data, "crossposts": cross}
    finally:
        if own_db:
            db.close()
