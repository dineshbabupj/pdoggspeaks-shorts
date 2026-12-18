"""Pipeline orchestration: detect -> transcribe -> analyse -> render -> schedule/upload."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import alerts, analyse, crosspost, dashboard, fetcher, formats, metadata, render, styles
from .config import AppConfig, ChannelConfig
from .db import DB, REAL_UPLOAD_STATUSES
from .detect import detect_new_videos, fetch_rss
from .llm import LLMClient, LLMError
from .probe import check_short, format_check_report
from .scheduling import QuotaExceeded, QuotaTracker, choose_publish_slot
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
            "clips": [],
        }
        details: dict[str, Any] = {"clips": []}
        try:
            self.db.promote_due_uploads(now)
            # 1) detect new uploads via RSS (cheap; keeps idle runs around a minute)
            try:
                entries = self.rss_fn(channel["source"]["channel_id"])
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
                    for v in pending:
                        made_so_far = sum(1 for c in res["clips"] if c.get("status") != "failed")
                        budget = min(max_clips_run - made_so_far, channel.max_per_day - len(real_today))
                        if budget <= 0:
                            break
                        vres = self._process_video(channel, v, budget, dry_run, now, style=style)
                        res["clips"].extend(vres["clips"])
                        res["shorts_made"] += vres["made"]
                        res["shorts_uploaded"] += vres["uploaded"]
                        res["errors"].extend(vres["errors"])
                        # account for dry-run too so a single run never exceeds the cap
                        if not dry_run and vres["uploaded"] > 0:
                            real_today.append({})
                    res["outcome"] = "ok" if res["shorts_made"] > 0 else ("failed" if res["errors"] and not res["clips"] else "no_clips")
        except Exception as exc:  # channel-level failure
            log.exception("Channel %s failed", name)
            res["outcome"] = "failed"
            res["errors"].append(f"{type(exc).__name__}: {exc}")
        finally:
            res["clips"] = res["clips"]
            details["clips"] = res["clips"]
            details["errors"] = res["errors"]
            details["remaining_today"] = res.get("remaining_today")
            self.db.finish_run(
                run_id,
                finished_at=iso(now_utc()),
                outcome=res["outcome"],
                new_videos=res["new_videos"],
                shorts_made=res["shorts_made"],
                shorts_uploaded=res["shorts_uploaded"],
                error="; ".join(res["errors"])[:2000] if res["errors"] else None,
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
    ) -> dict[str, Any]:
        name = channel.name
        vid = video["video_id"]
        url = f"https://www.youtube.com/watch?v={vid}"
        out: dict[str, Any] = {"clips": [], "made": 0, "uploaded": 0, "errors": []}
        attempts = int(video.get("attempts") or 0) + 1
        self.db.update_video(name, vid, status="processing", attempts=attempts, error=None)
        try:
            info = self.fetch_info_fn(url, self.app.cache_dir)
            expected = str(channel["source"]["channel_id"])
            if info.get("channel_id") and info["channel_id"] != expected:
                raise fetcher.SourceMismatchError(
                    f"Video {vid} belongs to channel {info['channel_id']}, not the owned source {expected}; refusing to clip it"
                )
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
            min_dur = float(self.app.limits.get("min_duration_sec", 10))
            moments = analyse.find_moments(
                self.llm, transcript, info, channel,
                max_candidates=int(channel.get_path("limits.max_moments_candidates", self.app.limits.get("max_moments_candidates", 12))),
                existing_quotes=existing_quotes,
                max_duration=channel.max_duration,
                min_duration=min_dur,
            )
            selected = analyse.select_moments(moments, existing_quotes, limit=max_clips)
            if not selected:
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error="no eligible moments found")
                log.info("%s: no eligible moments", vid)
                return out

            for idx, moment in enumerate(selected):
                try:
                    clip_res = self._make_clip(channel, info, transcript, moment, idx, dry_run, now, quota, style=style)
                    if clip_res:
                        out["clips"].append(clip_res)
                        if clip_res.get("status") in ("dry_run", "scheduled", "uploaded"):
                            out["made"] += 1
                        if clip_res.get("status") in ("scheduled", "uploaded"):
                            out["uploaded"] += 1
                        if clip_res.get("error"):
                            out["errors"].append(f"{vid} @{int(moment['start'])}s: {clip_res['error']}")
                except QuotaExceeded as exc:
                    out["errors"].append(str(exc))
                    break
                except Exception as exc:
                    log.exception("Clip failed for %s @%ss", vid, int(moment["start"]))
                    out["errors"].append(f"{vid} @{int(moment['start'])}s [{type(exc).__name__}]: {exc}")
            if out["made"] > 0:
                self.db.update_video(name, vid, status="done", processed_at=iso(now), error="; ".join(out["errors"])[:1000] or None)
            else:
                self.db.update_video(name, vid, status="failed", error="; ".join(out["errors"])[:1000] or "no clips produced")
        except Exception as exc:
            log.exception("Video %s failed", vid)
            out["errors"].append(f"{vid}: {type(exc).__name__}: {exc}")
            self.db.update_video(name, vid, status="failed", error=f"{type(exc).__name__}: {exc}"[:1000])
        return out

    def _get_transcript(self, channel: ChannelConfig, info: dict[str, Any], vid: str, url: str):
        caps = channel.get("captions") or {}
        langs = list(caps.get("languages") or [channel.language])
        prefer = str(caps.get("prefer", "auto"))
        try:
            return self.transcript_fn(url, langs, prefer, self.app.cache_dir, info=info, channel_id=str(channel["source"]["channel_id"]))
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
        preview_booked = self.db.booked_publish_times(name, ("dry_run",)) if dry_run else ()
        slot = choose_publish_slot(self.db, channel, now, extra_booked=preview_booked)
        if slot is None:
            raise RuntimeError("No free publish slot in the next 14 days (raise limits.max_shorts_per_day or add slots)")
        style_name = styles.resolve_style(channel, self.app, slot=slot, override=style)

        # --- hooks + commentary (LLM with deterministic fallback)
        source_text = f"{quote} {info.get('title', '')}"
        try:
            hook_pack = analyse.write_hook_pack(self.llm, moment, transcript, channel, info)
        except Exception as exc:
            log.warning("Hook writer failed (%s); using moment hooks", str(exc)[:150])
            hook_pack = analyse.hook_pack_from_raw({}, moment, source_text)
        m2 = dict(moment)
        m2["hook_text"] = hook_pack["on_screen_hook"]
        m2["hook_voice"] = hook_pack["spoken_hook"]
        m2["on_screen_hook"] = hook_pack["on_screen_hook"]

        # --- format from the weekly mix
        ctx = {"stat_line": hook_pack["stat_line"], "question_hook": hook_pack["question_hook"]}
        fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=self._tts_ok(), now=now)
        if not self._tts_ok():
            fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=False, now=now)

        # --- metadata (LLM with fallback)
        try:
            raw_meta = analyse.write_metadata_raw(self.llm, m2, hook_pack, transcript, info, channel, fmt)
            meta_fallback = False
        except Exception as exc:
            log.warning("Metadata writer failed (%s); using fallback metadata", str(exc)[:150])
            raw_meta, meta_fallback = {}, True

        # --- work dir
        rel_day = local_date(now, channel.timezone)
        work_dir = self.app.cache_dir / "work" / name / vid / f"{int(start)}_{fmt}"
        work_dir.mkdir(parents=True, exist_ok=True)
        accent_list = list(self.app.render.get("accent_colors") or ["0xFFC107"])
        accent = accent_list[int(sha1_short(f"{vid}:{int(start)}", 4), 16) % len(accent_list)]
        language = channel.language
        voice = voice_for(channel, self.app, language)
        rate, pitch = tts_settings(self.app, channel)

        # --- TTS (hook voice or commentary intro); fall back to a text-only format on failure
        voice_path: Path | None = None
        intro_voice_path: Path | None = None
        has_voice = False
        if fmt == "hook_card":
            try:
                voice_path = Path(self.tts_fn(hook_pack["spoken_hook"], work_dir / "hook_voice.mp3", voice, rate, pitch))
                has_voice = True
            except Exception as exc:
                log.warning("Hook TTS failed (%s); rendering text-only hook card", str(exc)[:150])
                fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=False, now=now)
        elif fmt == "commentary_intro":
            try:
                intro_voice_path = Path(self.tts_fn(hook_pack["commentary"], work_dir / "intro_voice.mp3", voice, rate, pitch))
                has_voice = True
            except Exception as exc:
                log.warning("Intro TTS failed (%s); falling back to a card format", str(exc)[:150])
                fmt = formats.pick_format(self.db, channel, self.app, ctx, tts_available=False, now=now)

        meta = metadata.build_metadata(raw_meta, m2, info, channel, main_url, has_voice, fallback=meta_fallback)
        for issue in meta.get("issues", []):
            log.warning("Metadata lint (%s): %s", vid, issue)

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
            min_duration=float(self.app.limits.get("min_duration_sec", 10)),
            loudness_target=float(self.app.render.get("loudness_lufs", -14)),
            check_loudness=True,
        )
        if not qc.get("passed"):
            raise render.RenderError(f"Final QC gate failed: {format_check_report(qc)}")

        full_meta = metadata.metadata_for_dashboard(meta)
        full_meta["hook_pack"] = {
            k: hook_pack.get(k) for k in ("spoken_hook", "on_screen_hook", "spoken_verdict", "stat_line", "question_hook", "commentary", "comment_bait")
        }
        full_meta["render"] = {
            "format": used_format,
            "requested_format": fmt,
            "style": style_name,
            "layout": layout,
            "duration": render_info.get("duration", clip_dur),
            "intro_duration": render_info.get("intro_duration", 0.0),
            "shots": len(render_info.get("shots", [])),
            "accent": accent,
            "qc": {"passed": qc.get("passed"), "media": qc.get("media", {})},
            "voice": has_voice,
        }
        clip_id = self.db.add_clip(
            channel=name,
            video_id=vid,
            start_sec=start,
            end_sec=end,
            duration_sec=float(render_info.get("duration", clip_dur)),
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
            "source": {"video_id": vid, "title": info.get("title"), "url": main_url, "start": start, "end": end},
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
        }
        if dry_run:
            self.db.add_upload(
                clip_id=clip_id, channel=name, video_id=vid, title=meta["title"],
                publish_at=iso(slot), status="dry_run", quota_units=0, uploaded_at=iso(now_utc()),
            )
            self.db.update_clip(clip_id, status="rendered")
            log.info("[dry-run] %s [%s] | %s | would schedule at %s", used_format, style_name, meta["title"], iso(slot))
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
