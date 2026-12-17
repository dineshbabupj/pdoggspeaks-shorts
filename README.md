# Auto Shorts Channel

Turns new videos from **your own** main YouTube channel into original vertical Shorts and
uploads 1–2 per day to a second Shorts channel — running entirely on **GitHub Actions**,
with no always-on computer, and with a static dashboard on GitHub Pages.

Configured out of the box for **@Pdoggspeaks** → a new Shorts channel. Adding more
channels needs one YAML file + one GitHub secret, no code changes.

- **Source channel:** `@Pdoggspeaks` (`UCDA9RcW2ftEWIh5wS6dkhJA`)
- **Destination:** the Shorts channel **Pdoggspeaks Shorts** (`UCyW8Dh8yICriRekbwvBGjqg`, configured in `channels/pdoggspeaks.yaml`)
- **Daily cap:** 2 Shorts per channel, publish slots 12:00 and 19:00 IST
- **Length:** 10–60 seconds, 1080×1920, H.264/AAC, −14 LUFS
- **LLM:** OpenCode Console key (`oc_sk_...`) → `deepseek-v4.1-flash-free`, fallback
  `big-pickle`, then optional Gemini fallback — all configurable in `config.yaml`
- **TTS:** `edge-tts` (free, keyless) for hook / commentary voices; automatic text-only
  fallback if the voice service is unavailable
- **Tests:** 134 passing unit/integration tests (`python -m unittest discover -s tests -t .`)

---

## 1. What a run does

| Step | What happens | Module |
|---|---|---|
| 1. Detect | Polls the main channel RSS feed; records new videos in SQLite. First sight of a channel marks existing videos as `skipped` so old uploads are never mined. | `detect.py` |
| 2. Fetch info + transcript | yt-dlp metadata (must belong to the configured source channel ID, or the clip is refused); YouTube captions (auto/manual, word-level) first, `faster-whisper` (`small`) only if no captions exist. | `fetcher.py`, `transcript.py`, `captions.py` |
| 3. Analyse | LLM finds 8–12 candidate moments (start/end, exact quote, hook, why it works), scored with the clipwise-style 0–3 rubric and hook formulas; near-duplicate quotes are rejected. | `analyse.py`, `scoring.py`, `hookscore.py` |
| 4. Select | Best 1–2 clips for this run; the daily cap (2) and the 6-slot weekly format mix are enforced in code. | `analyse.py`, `formats.py`, `scheduling.py` |
| 5. Edit | Downloads only the needed video section (yt-dlp `download_ranges`), renders a 9:16 Short in a single FFmpeg pass: layout, new hook card, karaoke captions, zooms/cuts every 3–5 s, ducked audio mix, loudness normalisation. | `render.py`, `ass.py`, `tts.py` |
| 6. QC gate | ffprobe + EBU R128 check before anything is uploaded: 1080×1920, H.264/yuv420p, AAC 48 kHz stereo, duration 10–60 s, loudness within ±2 LU of −14 LUFS. A failed gate blocks the upload. | `probe.py` |
| 7. Metadata | LLM writes 3 title options (scored and linted), a hook-first description with search phrase + summary + credit + full-video link + disclosure + hashtags, 10–15 tags, and a first comment. | `metadata.py`, `analyse.py` |
| 8. Schedule + upload | Picks the next free slot for the channel's local day, uploads as `private` with `publishAt`, posts the comment with the full-video link, records quota. | `scheduling.py`, `youtube_api.py` |
| 9. Log + report | Every run, clip, upload, quota spend and error is stored in `state/db.sqlite`; `docs/data.json`, `docs/weekly-report.md` and the dashboard are rewritten; stats (views/likes) refresh once a day. | `db.py`, `dashboard.py`, `pipeline.py` |
| 10. Persist | On live runs the workflow commits `state/` and `docs/` back to the repo (optionally mirrors the dashboard to a public repo). | `.github/workflows/pipeline.yml` |

### Short formats (rotated by weekly mix, never the same format twice in a row)

| Format | What it looks like | AI voice? |
|---|---|---|
| `hook_card` | Bold on-screen hook card at the top + AI voice hook line over ducked original audio (first ~2 s) | yes |
| `stat_card` | Big figure card built from a number **actually said in the clip**; text hook, original audio | no |
| `question_hook` | A question card the clip answers; text hook, original audio | no |
| `commentary_intro` | Short branded AI voiceover intro card explaining why the clip matters, then the clip | yes |

Formats that need a real stat line or question are skipped automatically when the clip
doesn't have one. If TTS is unavailable, voice formats are skipped and the pipeline falls
back to text-only cards. Shorts with an AI voice carry a clear disclosure line in the
description.

### Layouts

- `blur_frame` (default) — full 16:9 video in a centred panel over a blurred backdrop, hook
  card above it, captions below it. Built for Pdoggspeaks' split-screen two-person podcast
  (a plain 9:16 crop would land on the seam between the speakers).
- `cover` — centre-crop to fill 1080×1920, for single-speaker channels.

Set per channel under `reframe.layout`.

---

## 2. Repository layout

```
config.yaml                     root settings: LLM, TTS, render, quota, format rotation, channel defaults
channels/pdoggspeaks.yaml       the @Pdoggspeaks → Shorts channel config
channels/_template.yaml         copy this to add a channel (no code changes)
shorts_auto/                    the pipeline package (CLI: python -m shorts_auto ...)
  analyse.py                    LLM prompts: moment finder, hook writer, metadata writer
  hookscore.py + data/hooks.json  21 hook formulas, five-property hook scorer (adapted, MIT)
  formats.py                    four Short formats + weekly mix rotation
  metadata.py                   title/description/tags composer and lints
  render.py, ass.py, tts.py     FFmpeg filtergraph, ASS cards/captions, edge-tts
  probe.py                      ffprobe + loudness delivery gate
  scheduling.py                 slots (per-channel timezone), daily cap, quota tracker
  youtube_api.py                OAuth refresh, resumable upload, comment, stats
  pipeline.py                   orchestration (detect → … → commit-ready state)
  dashboard.py                  docs/data.json + docs/weekly-report.md
  db.py, config.py, detect.py, fetcher.py, captions.py, transcript.py, scoring.py, alerts.py, llm.py
scripts/oauth_setup.py          one-time OAuth helper for the owner's laptop
scripts/make_demo.py            real end-to-end demo Short using a sample clip (no keys needed)
tests/                          134 unit + integration tests (unittest, fakes for LLM/YouTube)
docs/index.html                 static dashboard (vanilla HTML/CSS/JS, reads data.json)
docs/data.json                  dashboard data, rewritten after every run
docs/weekly-report.md           weekly report, rewritten after every run
state/db.sqlite                 persistent state (seen videos, clips, uploads, runs, quota) — committed
.github/workflows/pipeline.yml  every-4-hours schedule + manual run with dry-run switch
.github/workflows/keepalive.yml monthly commit so GitHub never disables the schedule
.github/workflows/tests.yml     runs the test suite on push / PR
```

---

## 3. Try it locally first (no keys needed)

Requirements: Python 3.12, FFmpeg 6.1+ (with `ffprobe`, `libass`, `libx264`), `yt-dlp` is
installed via pip. On Windows use PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1) Test suite (134 tests, ~35 s)
python -m unittest discover -s tests -t .

# 2) Real end-to-end demo Short: real clip section, real captions, real FFmpeg,
#    real QC gate, real metadata composer, real SQLite state, real dashboard JSON.
python scripts/make_demo.py
```

`make_demo.py` produces:

| File under `output/demo/` | What it is |
|---|---|
| `demo_short.mp4` | Rendered 1080×1920 Short (a 15 s section of the real sample video) |
| `demo_short.json` | Upload metadata sidecar: title, description, tags, pinned comment, QC checks |
| `report.txt` | Human-readable run report |
| `project/` | Throw-away project with its own state DB, `docs/data.json`, `docs/weekly-report.md` |

What is **real** in the demo: the source section of the main-channel video
(`iiYEKPnGQpU`, "INDIA SQUARE THE SERIES | 2nd ODI Review"), the transcript (a real
manual-caption fixture from that video), FFmpeg rendering, karaoke captions, the hook card,
the delivery QC gate (ffprobe + EBU R128 loudness), metadata composition, state and
dashboard. What is **scripted**: the LLM replies (a deterministic fixture so no API key is
needed) and the hook voice only if `edge-tts` is unreachable.

Useful options:

```powershell
python scripts/make_demo.py --tts edge                  # fail if edge-tts is unreachable
python scripts/make_demo.py --format question_hook      # force one format
python scripts/make_demo.py --format commentary_intro   # AI voice intro card
python scripts/make_demo.py --format stat_card          # no-voice text-only variant
python scripts/make_demo.py --clip path\to\section.mp4 --clip-origin 43.8
```

On the reference machine the demo rendered `hook_card` at 1080×1920, 30 fps, H.264/AAC
48 kHz stereo, 14.73 s, **−14.40 LUFS**, true peak **−1.50 dBFS**, with all 10 QC checks
passing. All four formats were also rendered and QC-passed on the same real sample clip
during the build.

### CLI

```text
python -m shorts_auto run [--channel NAME] [--dry-run] [--video ID_OR_URL]
python -m shorts_auto detect            # poll RSS only, record new videos
python -m shorts_auto stats             # refresh views/likes now
python -m shorts_auto dashboard         # rebuild docs/data.json + docs/weekly-report.md
python -m shorts_auto check-config      # validate config, report missing env vars / binaries
python -m shorts_auto list-channels
python -m shorts_auto init-db
```

Global flags: `--root PATH` (project root; default `.` or `$SHORTS_ROOT`), `-v/--verbose`.

A **local** `run --dry-run` still writes to your local `state/db.sqlite`: the video is
marked processed and the clip is recorded so it is never posted twice. In GitHub Actions a
dry-run dispatch is read-only (nothing is committed). To preview locally without touching
your real state, use `scripts/make_demo.py` (separate throw-away project) or a scratch copy.

---

## 4. Go live on GitHub — owner setup

After this one-time setup, **nothing runs on your laptop**. GitHub Actions does every run.

### 4.1 What you need

1. A Google account with the **destination Shorts channel** (a brand account is fine).
2. A **Google Cloud project** with the YouTube Data API v3 enabled — one project per
   channel, because each project gets its own 10,000 quota units/day.
3. An **OpenCode Console** key (`oc_sk_...`). For automation, create a **service-account key**
   in the Console rather than a personal key.
4. Optionally a free **Gemini API key** for the secondary LLM fallback.
5. A GitHub account (private repo is fine; public repos get unlimited Actions minutes and
   can serve Pages directly).

### 4.2 Create the destination channel

Create the second YouTube channel (e.g. "Pdoggspeaks Shorts") linked to your Google
account. Copy its channel ID (`UC...`) from YouTube Studio → Settings → Channel → Advanced
settings, and put it in `channels/pdoggspeaks.yaml`:

```yaml
destination:
  channel_id: "UCxxxxxxxxxxxxxxxxxxxxxx"   # for the dashboard link
  handle: "@PdoggspeaksShorts"             # optional, shown on the dashboard
```

### 4.3 Google Cloud project + OAuth client

1. Create a project at <https://console.cloud.google.com/> (e.g. `pdoggspeaks-shorts`).
2. **APIs & Services → Library → YouTube Data API v3 → Enable.**
3. **OAuth consent screen**: External, app name, your email. Add the destination channel's
   Google account as a **test user** while testing. When everything works, click
   **Publish app** — apps left in "Testing" get refresh tokens that expire after 7 days
   (Google shows an "unverified app" warning; that is expected for a personal app).
4. **Credentials → Create credentials → OAuth client ID → Desktop app.** Download the JSON
   (`client_secret_*.json`). It contains the client ID and client secret.

### 4.4 Get the refresh token (once, on your laptop)

```powershell
pip install google-auth-oauthlib
python scripts/oauth_setup.py --client-secrets path\to\client_secret_xxx.json --channel pdoggspeaks
```

A browser opens. **Sign in with the destination Shorts channel's Google account** and
approve. The script prints the values to paste into GitHub Secrets:

- `YT_REFRESH_TOKEN_PDOGGSPEAKS` = the refresh token
- `YT_CLIENT_ID` = the client ID
- `YT_CLIENT_SECRET` = the client secret

Keep these private; never commit them. Re-run the script only if Google revokes the token
or you change the OAuth client.

### 4.5 Required YouTube API audit (do this right after the first test)

Google restricts videos uploaded through the YouTube Data API by projects that have not
passed the **YouTube API Services audit**: until the audit is approved, API uploads are
locked to **private** regardless of `publishAt`. Submit the *YouTube API Services – Audit
and Quota Extension Form* from the YouTube API compliance page for your project (describe
the use: clipping and republishing **your own** channel's videos to your own Shorts
channel, with credit and links). Until it is approved, use dry runs to validate.

### 4.6 Create the GitHub repository and secrets

1. Create a repository (private is fine), then push this project from the project folder:

   ```powershell
   git remote add origin https://github.com/<you>/<repo>.git   # skip if already set
   git push -u origin main
   ```

   If the folder has no git history yet: `git init -b main`, `git add .`,
   `git commit -m "Initial commit: Auto Shorts pipeline"`, then the two commands above.
   Do **not** commit `.env`, client-secret JSON or tokens (`.gitignore` already excludes
   them).
2. **Settings → Actions → General → Workflow permissions → Read and write permissions**
   (the workflow commits `state/` and `docs/` back to the repo).
3. **Settings → Secrets and variables → Actions → New repository secret** for each value:

| Secret | Required | Used for |
|---|---|---|
| `OPENCODE_API_KEY` | yes | LLM calls (`oc_sk_...` from OpenCode Console; `llm.api_key_env` in `config.yaml`) |
| `GEMINI_API_KEY` | optional | Secondary LLM fallback (`llm.fallback` in `config.yaml`) |
| `YT_CLIENT_ID` | yes | OAuth client ID (`destination.client_id_secret`) |
| `YT_CLIENT_SECRET` | yes | OAuth client secret (`destination.client_secret_secret`) |
| `YT_REFRESH_TOKEN_PDOGGSPEAKS` | yes | Refresh token for the destination channel (`destination.refresh_token_secret`) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional | Failure alerts via a Telegram bot |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `ALERT_EMAIL_TO` | optional | Failure alerts via email (`SMTP_PORT=465` uses SSL, otherwise STARTTLS) |
| `DASHBOARD_REPO`, `DASHBOARD_PAT` | optional | Mirror `docs/` to a public dashboard repo (section 6) |

All repository secrets are exported as environment variables inside the pipeline job, so a
new channel only needs its own secret name (see section 8).

### 4.7 First dry run in GitHub Actions, then go live

1. **Actions tab → Shorts pipeline → Run workflow**:
   - `dry_run` = **true**
   - `video` = a video ID or URL from your main channel (e.g. `iiYEKPnGQpU`) to test one
     specific video immediately, or leave empty to process the next new video in the feed.
2. When it finishes, open the run → **Artifacts → `shorts-preview-<n>.zip`**. It contains
   `output/` (rendered MP4 + JSON sidecar per Short) and `docs/` (dashboard snapshot). Check
   the hook, captions, loudness, title, description and tags.
3. When you are happy, run the workflow again with `dry_run` = **false** (or wait for the
   every-4-hours schedule). New videos are picked up automatically.

> The very first RSS poll of a channel marks every video already in the feed as `skipped`
> (so the pipeline never mines old uploads). Only videos published after that poll are
> processed, unless you pass `video` explicitly. Set `process_backlog: true` in the channel
> YAML if you want the current feed processed.

Live runs commit `state/` and `docs/` with `[skip ci]`; the dashboard is updated in the
same commit.

---

## 5. Dry-run mode

- **GitHub Actions:** Run workflow with `dry_run` checked. Renders Shorts, runs the QC
  gate, composes metadata, plans the next free publish slots and writes a dashboard
  snapshot — **no upload, no state commit**. Rendered files and the dashboard snapshot are
  uploaded as the `shorts-preview-<n>` artifact (kept 7 days).
- **CLI:** `python -m shorts_auto run --dry-run [--channel NAME] [--video URL]`. Uploads
  are recorded as `dry_run` rows: they never count toward the daily cap or quota and never
  block a real slot. Dry-run previews pick the next free preview slots without colliding
  with each other or booked uploads.
- **Demo:** `python scripts/make_demo.py` (section 3) — a complete dry run in a throw-away
  project with a scripted LLM, no keys needed.

---

## 6. Dashboard (GitHub Pages)

`docs/index.html` is a static, dependency-free page that reads `docs/data.json`. The
workflow rewrites `data.json` after every run and commits it. The page shows:

- stat cards: Shorts today vs cap, uploads all time, views/likes (all time and this week),
  Actions minutes this month, channels; a dry-run banner when the latest run was a dry run
- **7-day chart** of uploads (with views per day)
- **weekly report** summary (uploads, views, likes, failures, runs, Actions minutes used,
  top Shorts) and a link to `docs/weekly-report.md`
- **per channel:** source / destination links, enabled + language badges, Shorts today vs
  cap, total uploads/views/likes/clips, slots and the next slots marked
  free / booked / dry-run plan, today's quota meter, last-checked time, recent Shorts
  (title, format, status, publish time, views, likes, AI-voice badge, source title, quote,
  errors), planned dry-run items, and failures
- **quota** table per Google Cloud project (units used / limit / remaining; resets midnight
  Pacific)
- **recent runs** table: mode (live/dry run), outcome, duration, new videos, clips made,
  uploads, clip formats/statuses, error
- **failures** list and **guardrails & policy** cards

### Public repo (simplest)

Make the repository public (no keys are stored in it — secrets live only in GitHub
Secrets), then **Settings → Pages → Source: Deploy from a branch → `main` / `/docs` → Save**.
The dashboard is served at `https://<user>.github.io/<repo>/` within a minute or two.
`docs/.nojekyll` stops Jekyll from touching the files. Public repos also get unlimited
Actions minutes.

### Private repo + public dashboard repo

Free GitHub Pages needs a public repo. Keep the pipeline repo private and:

1. Create a public repo, e.g. `shorts-dashboard`, with **Add a README** so `main` exists.
2. Create a fine-grained PAT limited to that repo with **Contents: Read and write**
   (or a classic PAT with `public_repo`).
3. Add repository secrets `DASHBOARD_REPO` = `yourname/shorts-dashboard` and
   `DASHBOARD_PAT` = the token.
4. After each live run the workflow copies `index.html`, `data.json`, `weekly-report.md`
   and `.nojekyll` to the root of that repo and pushes. Enable Pages there from `main` /
   `/(root)`.

### View/like refresh

The first live run of each day (UTC date) calls `videos.list` for uploaded Shorts and
updates views/likes (1 quota unit per 50 videos). You can force a refresh any time with
`python -m shorts_auto stats` (or the `stats` CLI command on your own machine with the
OAuth secrets in the environment, or **Run workflow** on a live run).

### Weekly report

`docs/weekly-report.md` is regenerated with the dashboard after every run and covers the
rolling last 7 days: uploads, views, likes, failures, workflow runs and GitHub Actions
minutes used (overall and per channel), top Shorts this week with links, and the week's
failures with reasons. It is also embedded in the dashboard.

---

## 7. Guardrails & policy (enforced in code)

| Rule | How it is enforced |
|---|---|
| Only the owner's own main-channel videos | Video metadata must report the configured `source.channel_id`; anything else raises `SourceMismatchError` and the video is refused. Config validation rejects duplicate source channels across enabled channels. |
| Every Short adds real value | New hook line/card, word-by-word karaoke captions, per-3–5 s zooms/cuts, layout treatment, format variety, and AI commentary/voice on some formats. No plain crop + re-upload path exists. |
| No duplicate or near-identical Shorts | Exact + fuzzy quote similarity against all previous clips of the channel (selection stage) and a dedupe-hash uniqueness constraint at render time. |
| Daily cap 2 per channel | Scheduled slot picking counts real uploads on the channel's **publish local day** (`max_shorts_per_day`, default 2); dry-run rows never count. |
| Weekly format mix | Least-used eligible format in the last 7 days, never repeating the last format back-to-back; rotation and enabled list in config. |
| Credit + link to the full video | Description: credit line + "▶ Watch the full video" URL + source title; first comment repeats the question hook + full-video link. Pinning that comment is **not exposed by the YouTube Data API** — it is posted automatically; open YouTube Studio and pin it if you want it at the top. |
| Quota tracking | Every spending call goes through `QuotaTracker` per Google Cloud project (10,000 units/day, Pacific reset; upload 1,600 + comment 50 + stats 1). Uploads are refused when the remaining budget cannot cover them. At 2 Shorts/day a channel uses ≈ 3,300 units/day (< 35%). |
| No invented numbers | Prompts require exact spoken player/team names and numbers; hook and metadata candidates containing numbers not present in the clip text are rejected by grounding checks; the stat-card format only appears when a real figure was spoken. |
| AI disclosure | Formats that use an AI voice add "AI voice was used for the opening hook in this Short." (or the commentary variant) to the description, and the dashboard marks them with an `AI voice` badge. |
| Delivery QC | Uploads are blocked unless ffprobe/loudness checks pass (vertical 1080×1920, H.264/yuv420p, AAC 48 kHz stereo, 10–60 s, −14 LUFS ±2, true peak ≤ −1.5 dBFS). |
| Failure alerts + retries | LLM calls retry and fall through model → fallback model → secondary provider; uploads retry transient 5xx/429 errors; failed steps are logged in the DB and sent to Telegram/email when configured. |

---

## 8. Adding another channel (no code changes)

1. Copy `channels/_template.yaml` to `channels/<name>.yaml` and fill it in:
   - `name` (must match the filename), `display_name`, `language` (`en`, `ta`, `hi`, …)
   - `source.channel_id` — your own main channel (must be different from other channels'
     sources)
   - `destination.refresh_token_secret: YT_REFRESH_TOKEN_<NAME>` — the env-var name of
     this channel's refresh token secret
   - `destination.quota_project` — **a different Google Cloud project per channel** so each
     gets its own 10,000 units/day (config validation flags duplicates)
   - `schedule.slots`, `limits.max_shorts_per_day` (≤ 2 recommended on Actions; hard
     ceiling from quota is about 6 uploads/day/project), `reframe.layout`
     (`blur_frame` or `cover`), `captions.languages`, `formats.enabled`, `metadata.*`,
     `prompts.*` (extra instructions, voice profile, forbidden claims)
2. Get the destination channel's OAuth refresh token:
   `python scripts/oauth_setup.py --client-secrets client_secret.json --channel <name>`
   (or set `client_id_secret` / `client_secret_secret` in the YAML if that channel uses a
   different OAuth client project).
3. In GitHub: add the secret(s) it names (e.g. `YT_REFRESH_TOKEN_<NAME>`, plus
   `YT_CLIENT_ID` / `YT_CLIENT_SECRET` if different). The workflow exports every repository
   secret into the job environment, so nothing else needs editing.
4. Set `enabled: true`, then check: **Actions → Shorts pipeline → Run workflow** with
   `dry_run` = true and `channel` = `<name>`, or run
   `python -m shorts_auto check-config` / `list-channels` locally with the env vars set.
5. The workflow loops over all enabled channels; each has its own DB rows, slots, quota
   project and dashboard section.

**Content rule for multiple channels:** never post the same clip to several channels. Give
each channel a different source channel or a different niche, and different prompts so
hooks, edits and commentary differ. Duplicate clips across channels are a YouTube
spam/reused-content risk. (`validate_config` blocks reusing one source channel for two
enabled channels.)

**OAuth per channel:** each destination channel needs its own refresh token secret, e.g.
`YT_REFRESH_TOKEN_NEWCHANNEL`.

**Monetization:** every channel is reviewed separately (1,000 subscribers + 10M Shorts
views in 90 days). Start with one channel, prove it, then add more.

---

## 9. Configuration reference (`config.yaml`)

| Key | Meaning |
|---|---|
| `app.*` | paths (`state/db.sqlite`, `cache/`, `output/`, `docs/`), default timezone `Asia/Kolkata` |
| `limits.max_shorts_per_day` | hard cap per channel (default 2) |
| `limits.max_duration_sec` / `min_duration_sec` | clip length limits (60 / 10) |
| `limits.max_clips_per_run` | clips made per channel per run (2) — keeps each Actions run under ~10 min |
| `limits.max_moments_candidates` | candidate moments requested from the LLM (8–12) |
| `limits.daily_quota_units`, `upload_quota_units`, `comment_quota_units`, `stats_quota_units` | quota accounting (10,000 / 1,600 / 50 / 1) |
| `llm.base_url`, `llm.api_key_env`, `llm.model`, `llm.fallback_model` | OpenCode Console endpoint (`https://opencode.ai/inference/openai/v1`), `OPENCODE_API_KEY`, `deepseek-v4.1-flash-free`, `big-pickle` |
| `llm.fallback.*` | optional secondary OpenAI-compatible provider (`GEMINI_API_KEY`, `gemini-3.5-flash-lite`) used only if the primary path fails; account-level limits (free-tier 429, empty balance) skip to the next provider immediately |
| `tts.voices` | `en-IN-PrabhatNeural`, `ta-IN-ValluvarNeural`, `hi-IN-MadhurNeural`; `rate`, `pitch` |
| `render.*` | 1080×1920, 30 fps, x264 CRF 20 `veryfast`, AAC 160k, loudness target −14 LUFS / −1.5 dBFS true peak, fonts, accent colours, panel geometry |
| `reframe.default_layout` | `blur_frame` or `cover` |
| `formats.rotation`, `formats.mix_window_days` | format order and weekly mix window |
| `alerts.*` | env-var names for Telegram/SMTP |
| `channel_defaults.*` | defaults merged into every `channels/<name>.yaml` (including captions, formats, metadata, prompts, policy) |

Per-channel YAML overrides any of these (same keys). `prompts.extra_instructions`,
`prompts.voice_profile` and `prompts.forbidden_claims` are appended to the LLM system
prompts, so a channel can sound like its host without touching code.

**Swapping the LLM:** change `llm.model` / `llm.fallback_model` in `config.yaml` (and the
matching key secret name if needed). Any OpenAI-compatible chat-completions endpoint works
through `llm.base_url`.

**Language:** metadata and hooks are written in the language you put in the channel YAML
(via prompt instructions), captions use the configured caption languages, and the voice is
picked from `tts.voices[language]`.

---

## 10. Schedule, Actions minutes & keep-alive

- `pipeline.yml` runs on cron **`0 */4 * * *`** (00:00, 04:00, 08:00, 12:00, 16:00, 20:00
  UTC = 05:30, 09:30, 13:30, 17:30, 21:30, 01:30 IST) and on manual dispatch. The 09:30
  IST and 13:30 IST runs land before the 12:00 and 19:00 IST publish slots; YouTube's
  `publishAt` holds each upload until its slot.
- Runs with no new video and nothing to do exit in a couple of minutes. Runs that make
  Shorts take roughly 4–8 minutes. Rough usage: 15–25 min/day, well inside the Free plan's
  2,000 private-repo minutes/month; public repos are unlimited.
- GitHub disables scheduled workflows after 60 days without repository activity.
  `keepalive.yml` commits `.github/keepalive.txt` on the 1st of every month (shares the
  `shorts-state` concurrency group with the pipeline, so it never races a state commit).
  If a schedule is ever disabled, re-enable it from the Actions tab.
- `tests.yml` runs the unit tests on pushes and pull requests.
- **Concurrency:** pipeline runs are serialized (`shorts-state`), never cancelled mid-run.
  Before pushing, the workflow rebases on the latest branch head. If you enable branch
  protection that blocks GitHub Actions from pushing, allow the bot or use a PAT.

---

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| Uploads say "Scheduled"/"Published" on the dashboard but stay **private** on YouTube | YouTube API audit (section 4.5) not approved yet. Until it is, API uploads are locked private. |
| `OAuth refresh failed for channel ...` alert | Refresh token revoked/expired or client ID/secret wrong. Re-run `scripts/oauth_setup.py --channel <name>` and update the `YT_REFRESH_TOKEN_<NAME>` secret (also client ID/secret if changed). Publish the OAuth app to stop 7-day token expiry. |
| `Not enough YouTube quota left on project ...` | The daily 10,000-unit budget is spent (e.g. many manual uploads). Wait for midnight Pacific or check that each channel has its own `quota_project`. |
| Video has no captions | Pipeline downloads the audio and transcribes with `faster-whisper` `small` (~460 MB, cached under `cache/whisper` in Actions). Works with no extra secrets. |
| Voice hook missing / text-only card | `edge-tts` needs internet access to Microsoft's TTS service; if synthesis fails the pipeline logs a warning and renders a text-only format instead. Re-run `python scripts/make_demo.py --tts edge` locally to test connectivity. |
| `No eligible moments found` | The LLM returned nothing usable for that video (or all moments failed scoring/quote checks). It is marked done with a note; a later `--video <id>` run retries analysis, while already-made quotes stay blocked as duplicates. |
| Dry-run artifact missing | Artifacts are uploaded for dry runs and failed runs only, named `shorts-preview-<run_number>`, kept 7 days. Check the run log for `python -m shorts_auto run ...`. |
| Dashboard blank or "Could not load data.json" | Pages must serve it over HTTP — enable Pages with folder `/docs`, wait a minute, hard-refresh. Opening `docs/index.html` from disk blocks `fetch`. |
| Public dashboard mirror step says "skipping" | Set both `DASHBOARD_REPO` (`owner/repo`) and `DASHBOARD_PAT` secrets; the dashboard repo must already have a commit on its default branch. |
| `check-config` says MISSING | That env var/secret is not visible to the process. In Actions, add the repo secret; the workflow loads all secrets automatically. |
| Import error `googleapiclient` / `edge_tts` | `pip install -r requirements.txt` in the active environment. |

---

## 12. Upgrade path (later, optional)

The pipeline is host-agnostic: GitHub Actions just runs `python -m shorts_auto run` and
commits `state/` + `docs/`. If you later move to an always-on server (e.g. Oracle Cloud
Always Free ARM VM, 2 OCPU / 12 GB RAM, or any small VPS/home server):

1. Clone this repo, install Python 3.12, FFmpeg and `pip install -r requirements.txt`.
2. Provide the secrets as environment variables (`.env` loaded by your shell or a systemd
   `EnvironmentFile`; `.env` is git-ignored).
3. Run `python -m shorts_auto run` from cron/systemd every 15 minutes (RSS detection can
   then be near-real-time).
4. To raise output to 6 Shorts/day, increase `limits.max_shorts_per_day` and add slots.
   Quota math: 6 uploads × 1,600 = 9,600 units + 6 comments × 50 = 300 → 9,900 of 10,000
   units per project/day, so one Google Cloud project per channel is mandatory at that
   rate.

No code changes are needed for the move; the same `state/db.sqlite` keeps dedupe and slots
consistent across hosts.

---

## 13. What was validated

- **134 automated tests** (`tests/`): config + validation, captions parsing (json3, srv3,
  VTT, SRT, overlapping events), transcript, hook scoring (21 formulas), moment
  selection + dedupe + grounding, format rotation, metadata lints and byte limits, slot
  picking / daily cap / quota (including Pacific reset), YouTube upload + comment + stats
  with fakes, FFmpeg render integration tests (all formats, layouts, ASS escaping), full
  pipeline with injected fakes (dry run, slot previews, caps, TTS fallback, source
  mismatch refusal, failures + alerts, multi-channel), dashboard and CLI.
- **Real sample video:** a 15 s section of @Pdoggspeaks' "INDIA SQUARE THE SERIES | 2nd ODI
  Review" (`iiYEKPnGQpU`) with real manual captions; all four formats rendered with real
  FFmpeg/edge-tts and passed the delivery QC gate. `output/demo/` (git-ignored) holds the
  latest demo Short and its sidecar.
- **End-to-end demo:** `scripts/make_demo.py` exercises detect-bypass (`--video`), state,
  analyse (deterministic LLM fixture), format selection, hook voice via edge-tts, render,
  QC gate, metadata composition, slot booking, dashboard JSON and weekly report.
- Not exercised without owner credentials: live LLM calls with a real `OPENCODE_API_KEY`,
  live OAuth refresh/upload/comment/stats against YouTube. Those paths are covered by
  tests with fakes and follow the documented API shapes.

---

## 14. Attribution & licence

Prompt logic, scoring rubrics and editing guidelines are adapted, with credit, from
MIT-licensed open-source YouTube creator skills (Jakeschincariol/youtube-agent-skill,
kajisho5/ffmpeg-skill, AgriciDaniel/claude-youtube, nateherkai/herk-edit-kit,
RajkumarDake/clipwise, social-media-skills/youtube-skill, ravsau/youtuber-skills,
ahmedsakri/youtube-agent-pro, and others). Claude Code is **not** called in GitHub Actions.
The hook scorer and the 21 hook formulas come from Jakeschincariol/youtube-agent-skill
(MIT); its licence text is included as `LICENSE-youtube-agent-skill.txt`. Full details and
the list of runtime dependencies are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

This project's own code is provided as-is for the owner's personal use. You are responsible
for the content you publish and for complying with the YouTube API Services Terms and
YouTube's reuse/spam and disclosure policies.
