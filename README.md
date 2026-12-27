# Auto Shorts Channel

Turns new videos from **your own** main YouTube channels into original vertical Shorts,
uploads 2–5 per day per channel to a Shorts channel, commits state + a static dashboard
for GitHub Pages, and cross-posts the same Short to a **Facebook Page Reel** and an
**Instagram Reel** at the publish slot.

The heavy lifting runs on a persistent **InstaBox cloud machine** that keeps the repo
clone, logged-in YouTube browser profile, Python venv and caches on its own disk.
**GitHub Actions is only the scheduler:** every scheduled or manual run asks the InstaBox
API to execute `/data/shorts/run_pipeline.sh` on the machine and polls its status.
Nothing runs on your PC, and a fresh GitHub runner never touches YouTube.

Configured channels (adding a channel = one YAML file + one machine secret, no code):

- **Savukku Media Network** (`UC3MiyqRMvE5GZm8mqmbOQBg`) → **Savukku Vagayara**
  (`UCDPrvNpzQQduk80bJdcI0cQ`), Tamil news & politics Shorts — `channels/savukku.yaml`
  (cross-posting enabled with its own `*_SAVUKKU` Meta secrets)
- **@Pdoggspeaks** (`UCDA9RcW2ftEWIh5wS6dkhJA`) → **Pdoggspeaks Shorts**
  (`UCyW8Dh8yICriRekbwvBGjqg`), English cricket Shorts — `channels/pdoggspeaks.yaml`
  (cross-posting enabled with its own `*_PDOGGSPEAKS` Meta secrets)
- **@letslearnrise7348** (LET'S LEARN, RISE), **@jeyasdo** (BattiEye) and
  **@rajtecinfotamil** (Rajtecinfo) → **Trichy360Students** (`UC2L_zDrZlaNqZL9WevDgcLQ`,
  `@trichy360_students`), Tamil education & current-affairs Shorts —
  `channels/trichy360students.yaml` (multi-source `sources:` list, 5 Shorts/day at
  09:00/11:30/14:00/17:00/20:00 IST, max 2/day per source, dedicated Google Cloud
  project `milk-feed-app`: 5 × 1,650 = 8,250 ≤ 10,000 units/day)

- **Daily cap:** 2 Shorts per single-source channel (12:00 and 19:00 IST); up to 5 Shorts
  per day on the dedicated-quota multi-source channel (with an optional per-source cap)
- **Length:** **30–60 seconds** (hard gate before and after render — a Short under
  30 s or over 60 s is never uploaded; the run is skipped with a warning in the
  log and dashboard), 1080×1920, H.264/AAC, −14 LUFS. Clips are cut only on
  complete sentence/topic boundaries from an exact transcript quote
  (full transcript + ±60 s context sent to the LLM); if the source cannot supply
  a 30 s span, or has no usable transcript, the run is skipped with a warning.
- **Edit styles:** template library in `shorts_auto/styles/` (`news_clean` default,
  `behindwoods_quote`, `gallata_headline`, optional `podcast_highlight`, plus the
  free Savukku poster look `arasiyal_poster`), per-slot style rotation in each
  channel YAML, bundled Noto Sans Tamil Bold (OFL) with safe fallback,
  `run --style` override; see [`docs/styles.md`](docs/styles.md). **Savukku only**
  uses `arasiyal_poster` on both slots (static crimson/Tamil poster top ~30% +
  zoomed source video below, optional local MODNet cutout, no burned-in captions,
  own-brand watermark); **Pdoggspeaks is untouched**: 12:00 IST → `news_clean`,
  19:00 IST → `behindwoods_quote` (50/50 weights).
- **Name/spelling accuracy:** channel glossaries at `channels/terms/<channel>.yaml`
  (canonical Tamil + English names, aliases, misheard forms) are sent to every LLM
  prompt; a proofread LLM pass (Tamil + English spelling/grammar/sandhi, corrected
  text + change list) plus deterministic NFC/glossary checks run before upload.
  Wrong/misspelled person names or mixed/unexpected scripts regenerate once, then
  block the upload with a warning. On-screen hooks are additionally checked against
  the edit style's caption-size budget.
- **Open-source skill gates:** `shorts_auto/skills/` carries MIT-licensed helpers
  from `Jakeschincariol/youtube-agent-skill` (`deadair.py` filler-only start guard,
  `hookscore.py` five-property hook panel run on every spoken hook, `title.py` title
  lint run on every title/title option and the on-screen hook); low-scoring hooks
  are rejected and regenerated once before the upload is blocked. Credits:
  [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md); thumbnail reference (manual
  long-form only — Shorts get no custom thumbnails): [`docs/thumbnail-guide.md`](docs/thumbnail-guide.md).
- **LLM:** OpenCode Console key (`oc_sk_...`) → `deepseek-v4.1-flash-free`, fallback
  `big-pickle`, then optional Gemini fallback — all configurable in `config.yaml`
- **TTS:** `edge-tts` (free, keyless) for hook / commentary voices; automatic text-only
  fallback if the voice service is unavailable
- **Cross-posting:** Facebook Page Reels (direct upload) + Instagram Reels (temporary
  public `video_url` via an InstaBox port), same MP4 and caption; one-time Meta setup
  in [`docs/crossposting.md`](docs/crossposting.md) (one Facebook Page + Instagram Professional
  account per channel, each with separate machine secret names)
- **Dashboard:** GitHub Pages (`https://dineshbabupj.github.io/pdoggspeaks-shorts/`),
  rebuilt from the state DB and committed after every live run
- **Tests:** 264 passing unit/integration tests (`python -m unittest discover -s tests -t .`)

---

## 1. What a run does

| Step | What happens | Module |
|---|---|---|
| 1. Detect | Polls the main channel RSS feed; records new videos in SQLite. First sight of a channel marks existing videos as `skipped` so old uploads are never mined. | `detect.py` |
| 2. Fetch info + transcript | yt-dlp metadata (must belong to the configured source channel ID, or the clip is refused); YouTube captions (auto/manual, word-level) first, `faster-whisper` (`small`) only if no captions exist. | `fetcher.py`, `transcript.py`, `captions.py` |
| 3. Analyse | LLM gets the **full timestamped transcript** + the channel name glossary and finds candidate moments with an **exact quote substring**, start/end, hook and why it works; code matches the quote against the transcript and word timecodes, rejects mid-sentence/mid-word/filler-only starts and non-exact quotes, enforces **30–60 s** sentence/topic spans, and scores candidates with the clipwise-style 0–3 rubric and hook formulas; near-duplicate quotes are rejected. | `analyse.py`, `scoring.py`, `skills/` |
| 4. Select | Best 1–2 clips for this run; the daily cap (2) and the 6-slot weekly format mix are enforced in code. If no usable 30–60 s moment exists, the run is skipped with a warning. | `analyse.py`, `formats.py`, `scheduling.py` |
| 5. Edit | Downloads only the needed video section (yt-dlp `download_ranges`), renders a 9:16 Short in a single FFmpeg pass: layout, new hook card, karaoke captions, zooms/cuts every 3–5 s, ducked audio mix, loudness normalisation. Before upload, the hook + metadata pass the glossary/proofread gate (regenerate once, then block). | `render.py`, `ass.py`, `tts.py`, `terms.py` |
| 6. QC gate | ffprobe + EBU R128 check before anything is uploaded: 1080×1920, H.264/yuv420p, AAC 48 kHz stereo, **duration 30–60 s**, loudness within ±2 LU of −14 LUFS. A failed gate blocks the upload and the run warns in the log + dashboard. | `probe.py` |
| 7. Metadata | LLM gets the glossary + ±60 s transcript context and writes 3 title options (scored by the hook/title skill lint), a hook-first description with search phrase + summary + credit + full-video link + disclosure + hashtags, 10–15 tags, and a first comment. Every person name/spelling is checked against the glossary; a proofread LLM pass returns corrected text + a change list without altering meaning. | `metadata.py`, `analyse.py`, `terms.py`, `skills/` |
| 8. Schedule + upload | Picks the next free slot for the channel's local day, uploads as `private` with `publishAt`, posts the comment with the full-video link, records quota, and queues the Facebook/Instagram cross-posts for the same publish time. | `scheduling.py`, `youtube_api.py`, `crosspost.py` |
| 9. Cross-post | On the first scheduler run after a slot, the due queue posts the same rendered MP4 + caption to the Facebook Page Reel and Instagram Reel (retries up to 3 runs; never fatal to the YouTube upload). | `crosspost.py` |
| 10. Log + report | Every run, clip, upload, cross-post, quota spend and error is stored in `state/db.sqlite`; `docs/data.json`, `docs/weekly-report.md` and the dashboard are rewritten; stats (views/likes) refresh once a day. | `db.py`, `dashboard.py`, `pipeline.py` |
| 11. Persist | On live runs the cloud worker commits `state/` and `docs/` and pushes to GitHub; a dry run renders only and commits nothing. | `scripts/cloud/run_pipeline.sh` |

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

### Edit styles (visual templates)

Independent of the format, a channel can pick a visual template from
`shorts_auto/styles/`: caption font/size/colours, headline strip, framing bars,
zoom plan, overlays (pull-quote, arrow, stickers), shot transitions and audio
normalisation. Styles: `news_clean` (default = unchanged look),
`behindwoods_quote`, `gallata_headline`, optional `podcast_highlight`, and the
free Savukku poster look `arasiyal_poster`. The bundled bold Tamil font is
copied into each render's `fonts/` folder for FFmpeg/libass, with a safe
fallback to the config/system font if missing. Pick per slot via
`styles.slot_rotation` (12:00 / 19:00 IST), override once with
`run --style <name>`, and see [`docs/styles.md`](docs/styles.md) for config,
persistence (DB `clips.style`, metadata, sidecar, dashboard) and demo clips.
**Live config:** Savukku uses `arasiyal_poster` on both slots (static free
crimson/Tamil poster top `0–578 px` with brush-strip headline, vector icons and
optional local ONNX cutout; cover-cropped source video `578–1920 px`; no
burned-in captions; own-brand `சவுக்கு வகையறா` / `@SavukkuVagayara` watermark).
**Pdoggspeaks is unchanged**: 12:00 IST → `news_clean`, 19:00 IST →
`behindwoods_quote`, 0.5/0.5 weights. `gallata_headline` and
`podcast_highlight` stay off. The 32.39 s fixture demos
(`43.66–76.05 s`) fit the 30–60 s contract.

**Accuracy gates before upload (both channels):** every clip is cut on sentence
boundaries from an exact transcript quote and must be 30–60 s; on-screen hooks
fit the style's caption-size budget (24 chars / 4 words for `news_clean`,
18 chars / 3 words for `behindwoods_quote`, 96 chars / 16 words for the poster
headline `arasiyal_poster`). Person names are checked against
`channels/terms/<channel>.yaml` plus a proofread LLM pass; spoken hooks and
titles run through the bundled open-source skill gates (`shorts_auto/skills/`).
Wrong names, mixed/unexpected scripts, low-scoring hooks or a failed delivered
duration regenerate once and then block the upload with a warning shown in the
log and dashboard.

---

## 2. Repository layout

```
config.yaml                     root settings: LLM, TTS, render, quota, formats, channel defaults (incl. crosspost; duration 30-60 s)
channels/savukku.yaml           Savukku Media Network → "Savukku Vagayara" (Tamil news/politics, cross-posting on)
channels/pdoggspeaks.yaml       @Pdoggspeaks → "Pdoggspeaks Shorts" (English cricket)
channels/trichy360students.yaml @letslearnrise7348 + @jeyasdo + @rajtecinfotamil → "Trichy360Students" (multi-source)
channels/_template.yaml         copy this to add a channel (no code changes)
channels/terms/<channel>.yaml   name/spelling glossary: canonical Tamil + English names, aliases, misheard forms
shorts_auto/                    the pipeline package (CLI: python -m shorts_auto ...)
  analyse.py                    LLM prompts: full-transcript moment finder (exact quote, 30-60 s sentence spans), hooks, metadata
  skills/                       MIT-adapted open-source gates: deadair.py (filler-only), hookscore.py (hook panel), title.py (title lint)
  terms.py                      glossary loading, NFC/Unicode/script checks, name auto-correct, caption-size budget, proofread pass
  hookscore.py + data/hooks.json  21 hook formulas, five-property hook scorer (compat shim -> skills/hookscore.py)
  formats.py                    four Short formats + weekly mix rotation
  metadata.py                   title/description/tags composer and lints (glossary + proofread + skill gates)
  render.py, ass.py, tts.py     FFmpeg filtergraph, ASS cards/captions, edge-tts
  styles/                       edit-style template registry, rotation, validation, bundled Noto Sans Tamil Bold + OFL.txt
  probe.py                      ffprobe + loudness delivery gate (30-60 s)
  scheduling.py                 slots (per-channel timezone), daily cap, quota tracker
  youtube_api.py                OAuth refresh, resumable upload, comment, stats
  crosspost.py                  Meta Graph API: FB Page Reels, IG Reels, public media port, queue worker (caption glossary check)
  pipeline.py                   orchestration (gates, proofread/regenerate-once, cross-post due queue → detect → … → queue cross-posts)
  dashboard.py                  docs/data.json + docs/weekly-report.md (incl. cross-post status)
  db.py, config.py, detect.py, fetcher.py, captions.py, transcript.py, scoring.py, alerts.py, llm.py
scripts/instabox_dispatch.py    GitHub Actions → InstaBox API dispatcher (machine id, wake/start, status poll)
scripts/cloud/run_pipeline.sh   machine-side worker: sync repo, run pipeline, commit + push state/docs
scripts/oauth_setup.py          one-time OAuth helper for the owner's laptop (prints refresh token)
scripts/update_channel.py       channel description/keywords/country/banner via YouTube Data API
scripts/optimize_channel.py     idempotent channel optimisation (metadata, banner, watermark, playlists, sections)
scripts/make_branding.py        generate a square avatar + banner image set
scripts/make_branding_news.py   legacy first-pass news avatar/banner generator (current owner assets under assets/branding/savukku/)
scripts/make_demo.py            real end-to-end 30-45 s demo Short (exact quote, glossary/proofread, skills gates; no keys needed)
tests/                          264 unit + integration tests (unittest, fakes for LLM/YouTube/Meta)
docs/index.html                 static dashboard (vanilla HTML/CSS/JS, reads data.json)
docs/data.json                  dashboard data, rewritten after every run
docs/weekly-report.md           weekly report, rewritten after every run
docs/styles.md                  edit-style library, rotation, bundled font, CLI/persistence, demos, accuracy gates and tests
docs/thumbnail-guide.md         manual long-form thumbnail reference (not used for Shorts; off by default)
docs/crossposting.md            one-time Meta setup (FB Pages/IG, Meta app, tokens) + cross-posting operations guide
docs/pdoggspeaks-ownership.md   Pdoggspeaks Shorts current owner, transfer steps and re-OAuth checklist
docs/channel-optimization.md    Savukku Vagayara channel audit, optimisation script guide, before/after and Studio checklist
LICENSE-youtube-agent-skill.txt MIT licence for copied skills/ helpers (Jakeschincariol/youtube-agent-skill)
LICENSE-youtube-clipper-skill.txt  MIT licence (op7418/Youtube-clipper-skill, sentence-boundary idea only)
LICENSE-claude-youtube.txt      MIT licence (AgriciDaniel/claude-youtube, prompt rules + thumbnail guide only)
assets/branding/savukku/        owner-provided logo.jpg + avatar.png (800×800), banner.jpg/banner.png (2560×1440),
                                cover-facebook-820x312.png, watermark.png (150×150); legacy dinesh/ generated set kept only for history
assets/branding/pdoggspeaks/    generated avatar.png (800×800), banner.png (2048×1152), cover-facebook-820x312.png
                                (from `scripts/make_branding.py`) for the Pdoggspeaks Shorts Facebook Page/Instagram
state/db.sqlite                 persistent state (videos, clips, uploads, crossposts, runs, quota) — committed
.github/workflows/pipeline.yml  scheduler: every 4 h + 06:35/13:35 UTC, manual run with dry-run switch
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

# 1) Test suite (264 tests, ~60 s)
python -m unittest discover -s tests -t .

# 2) Real end-to-end 30-45 s demo Short: real clip section, exact quote, glossary/proofread
#    + skill gates, real FFmpeg, real QC gate, real metadata composer, real SQLite state,
#    real dashboard JSON.
python scripts/make_demo.py

# 3) One demo per edit style (see docs/styles.md; real 32.39 s clip + real pipeline)
foreach ($s in @("news_clean","behindwoods_quote","arasiyal_poster")) {
  python scripts/make_demo.py --style $s --out "output/demo/styles/$s"
}
```

`make_demo.py` produces:

| File under `output/demo/` | What it is |
|---|---|
| `demo_short.mp4` / `demo_<style>.mp4` | Rendered 1080×1920 Short (a 32.39 s sentence-bounded section of the real sample video, `43.66–76.05 s`) |
| `demo_short.json` | Upload metadata sidecar: `style`, `clip` (start/end/length/exact quote), `corrected_text`, `proofread_changes`, `hook_score`, `title_gate`, `warnings`, title, description, tags, pinned comment, QC checks |
| `report.txt` | Human-readable run report: style, clip span + length, hook verdict, corrected text, QC rows, metadata |
| `project/` | Throw-away project with its own state DB, `docs/data.json`, `docs/weekly-report.md` |

What is **real** in the demo: the source section of the main-channel video
(`iiYEKPnGQpU`, "INDIA SQUARE THE SERIES | 2nd ODI Review"), the transcript (a real
manual-caption fixture from that video), the exact-quote/sentence-boundary moment gate,
the glossary + proofread + hook/title skill gates, FFmpeg rendering, karaoke captions,
the hook card, the delivery QC gate (ffprobe + EBU R128 loudness, 30–60 s), metadata
composition, state and dashboard. What is **scripted**: the LLM replies (a deterministic
fixture so no API key is needed) and the hook voice only if `edge-tts` is unreachable.

Useful options:

```powershell
python scripts/make_demo.py --tts edge                  # fail if edge-tts is unreachable
python scripts/make_demo.py --tts cached                # reuse cached sample hook voice
python scripts/make_demo.py --format question_hook      # force one format
python scripts/make_demo.py --format commentary_intro   # AI voice intro card
python scripts/make_demo.py --format stat_card          # no-voice text-only variant
python scripts/make_demo.py --style behindwoods_quote --out output/demo/styles/behindwoods_quote
python scripts/make_demo.py --clip path\to\section.mp4 --clip-origin 43.6
```

The demo moment uses sentences 12–17 of the fixture: padded span **43.66–76.05 s
(32.39 s)**, rendered at 32.40 s, 1080×1920, 30 fps, H.264/AAC 48 kHz stereo,
**−14.50 LUFS**, true peak **−1.40 dBFS**, all 10 QC checks passing; hook panel
verdict 63 (WORKABLE). `news_clean` used on-screen hook "Six bowlers. Zero depth?";
`behindwoods_quote` picked "No depth?" to fit its 18-char / 3-word caption budget.
A 32.7 s cached section of the sample video is needed (`--clip`/`--clip-origin`, or
let `make_demo.py` download the section with yt-dlp).

### CLI

```text
python -m shorts_auto run [--channel NAME] [--dry-run] [--video ID_OR_URL] [--style STYLE]
python -m shorts_auto detect            # poll RSS only, record new videos
python -m shorts_auto stats             # refresh views/likes now
python -m shorts_auto dashboard         # rebuild docs/data.json + docs/weekly-report.md
python -m shorts_auto crosspost [--channel NAME] [--retry-failed] [--check]
                                        # post due FB/IG cross-posts; --check verifies Meta credentials
python -m shorts_auto check-config      # validate config, report missing env vars / binaries / crosspost
python -m shorts_auto list-channels
python -m shorts_auto init-db
```

Global flags: `--root PATH` (project root; default `.` or `$SHORTS_ROOT`), `-v/--verbose`.

A **local** `run --dry-run` still writes to your local `state/db.sqlite`: the video is
marked processed and the clip is recorded so it is never posted twice. In GitHub Actions a
dry-run dispatch is read-only (nothing is committed). To preview locally without touching
your real state, use `scripts/make_demo.py` (separate throw-away project) or a scratch copy.

---

## 4. Go live — owner setup

After this one-time setup, **nothing runs on your laptop**. GitHub Actions only schedules;
the pipeline runs on the persistent **InstaBox cloud machine** (section 4.7).

### 4.1 What you need

1. Google accounts with the **destination Shorts channels** (brand accounts are fine).
2. A **Google Cloud project** with the YouTube Data API v3 enabled. Each project gets
   10,000 quota units/day; one project can be shared by channels while their combined
   worst-case daily spend fits (2 Shorts/day × (1,600 upload + 50 comment) = 3,300 units
   per channel; the current setup shares project `youtube` across Savukku and
   Pdoggspeaks = ~6,600 units worst case, while Trichy360Students uses its own project
   `milk-feed-app` at 5 × 1,650 = 8,250 units/day). `check-config` warns when a shared
   project exceeds the budget — give a channel its own project if you raise the cap.
3. An **OpenCode Console** key (`oc_sk_...`). For automation, create a **service-account key**
   in the Console rather than a personal key.
4. Optionally a free **Gemini API key** for the secondary LLM fallback.
5. A GitHub account — a **public** repo (free GitHub Pages, unlimited Actions minutes).
6. An **InstaBox** account with a machine and an API key (`ibk_...`). The Free plan
   (1 machine, 4 vCPU / 8 GiB, persistent `/data`) is enough.

### 4.2 Create the destination channel and brand it

Create the destination YouTube channel (e.g. "Savukku Vagayara" or "Pdoggspeaks Shorts") linked to your
Google account. Copy its channel ID (`UC...`) from YouTube Studio → Settings → Channel →
Advanced settings, and put it in `channels/<name>.yaml`:

```yaml
name: savukku                # must match the YAML filename
display_name: "Savukku Vagayara"
destination:
  channel_id: "UCxxxxxxxxxxxxxxxxxxxxxx"   # for the dashboard link
  handle: "@YourHandle"                    # optional, shown on the dashboard
```

**Branding limits:** the YouTube Data API can set the channel description, keywords and
country (`brandingSettings`) and upload a banner (`channelBanners.insert` +
`brandingSettings.image.bannerExternalUrl`), but it **cannot rename a channel or change
its avatar** — those are Studio-only (YouTube Studio → Customization → Basic info /
Branding). The handle is also Studio-only; new channels start with an auto-generated
handle until you pick one.

Helpers included:

```powershell
# Owner-provided Savukku Vagayara assets are already under assets/branding/savukku/:
# logo.jpg + avatar.png (800×800) + banner.jpg/banner.png (2560×1440) +
# cover-facebook-820x312.png + watermark.png (150×150). See docs/channel-optimization.md.
# Legacy generated-design helper (first pass only; not the current brand assets):
python scripts/make_branding_news.py --out output/branding_legacy --title "SAVUKKU VAGAYARA" --handle SavukkuVagayara
python scripts/make_branding.py      --out output/branding_other

# set metadata/keywords/country/description and banner (one-off; banner is already live)
python scripts/update_channel.py --channel savukku --description-file desc.txt --keywords-file keywords.txt --country IN --default-language ta --banner assets\branding\savukku\banner.png

# idempotent channel optimisation from the optimization: block in channels/savukku.yaml
# (description, keywords, country, defaultLanguage, banner, watermark, playlists, sections)
python scripts/optimize_channel.py --channel savukku --check
python scripts/optimize_channel.py --channel savukku --with-banner
python scripts/optimize_channel.py --channel savukku
```

The avatar, handle, links, contact email, Home tab toggle/layout and default upload settings
are Studio-only (see `docs/channel-optimization.md` for the exact steps and the current owner
verification handoff); the API cannot do them.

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
approve. The script prints the values to put into the machine's secrets file (section
4.6) under the secret names the channel YAML expects:

- `YT_REFRESH_TOKEN_SAVUKKU` = refresh token for Savukku Vagayara (`--channel savukku`)
- `YT_REFRESH_TOKEN_PDOGGSPEAKS` = refresh token for Pdoggspeaks Shorts (`--channel pdoggspeaks`)
- `YT_CLIENT_ID` = the client ID (shared)
- `YT_CLIENT_SECRET` = the client secret (shared)

Keep these private; never commit them. Re-run the script only if Google revokes the token
or you change the OAuth client.

### 4.5 Required YouTube API audit (do this right after the first test)

Google restricts videos uploaded through the YouTube Data API by projects that have not
passed the **YouTube API Services audit**: until the audit is approved, API uploads are
locked to **private** regardless of `publishAt`. Submit the *YouTube API Services – Audit
and Quota Extension Form* from the YouTube API compliance page for your project (describe
the use: clipping and republishing **your own** channel's videos to your own Shorts
channel, with credit and links). Until it is approved, use dry runs to validate.

### 4.6 GitHub repository, Pages and secrets

The Google/OpenCode/Meta secrets live on the **InstaBox machine**, not in GitHub. GitHub
only holds the InstaBox API key.

1. Create a **public** repository (the current one is
   `dineshbabupj/pdoggspeaks-shorts`; public gives free Pages and unlimited Actions
   minutes) and push this project. `.gitignore` excludes `.env`, client-secret JSON,
   `cache/`, `output/` and temp files. **Never commit tokens** — the repo is public.
2. **Settings → Pages → Source: Deploy from a branch → `main` / `/docs` → Save.** The
   dashboard appears at `https://<user>.github.io/<repo>/` within a minute or two;
   `docs/.nojekyll` stops Jekyll touching the files.
3. **Settings → Actions → General → Workflow permissions:** *Read repository contents*
   is enough. The Actions job only dispatches; the machine pushes state with its own SSH
   deploy key.
4. **Settings → Secrets and variables → Actions:**
   - Secret **`INSTABOX_API_KEY`** (required): InstaBox API key (`ibk_...`).
   - Variable **`INSTABOX_MACHINE`** (optional): machine name or id, default
     `shorts-probe`.
5. **Machine secrets** live in `/data/shorts/secrets.env` (`chmod 600`):

| Variable | Required | Used for |
|---|---|---|
| `OPENCODE_API_KEY` | yes | LLM calls (`oc_sk_...`; `llm.api_key_env`) |
| `GEMINI_API_KEY` | optional | secondary LLM fallback (`llm.fallback`) |
| `YT_CLIENT_ID`, `YT_CLIENT_SECRET` | yes | OAuth client (`destination.*_secret`) |
| `YT_REFRESH_TOKEN_SAVUKKU` | for Savukku Vagayara | refresh token (`channels/savukku.yaml`) |
| `YT_REFRESH_TOKEN_PDOGGSPEAKS` | for Pdoggspeaks Shorts | refresh token (`channels/pdoggspeaks.yaml`) |
| `META_PAGE_ID_SAVUKKU`, `META_PAGE_ACCESS_TOKEN_SAVUKKU`, `META_IG_USER_ID_SAVUKKU` | for Savukku Vagayara cross-posting | Facebook Page Reel + linked Instagram Reel ([`docs/crossposting.md`](docs/crossposting.md)) |
| `META_PAGE_ID_PDOGGSPEAKS`, `META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS`, `META_IG_USER_ID_PDOGGSPEAKS` | for Pdoggspeaks Shorts cross-posting | Facebook Page Reel + linked Instagram Reel ([`docs/crossposting.md`](docs/crossposting.md)) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional | failure alerts via Telegram |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `ALERT_EMAIL_TO` | optional | failure alerts via email (`SMTP_PORT=465` uses SSL, otherwise STARTTLS) |

The worker sources this file, so every value reaches the pipeline as an environment
variable. Adding a channel only needs its own refresh-token line (section 8).

### 4.7 Provision the InstaBox cloud machine (one-time)

The machine is a persistent Linux host with a 20 GiB `/data` disk. On the Free plan it
auto-suspends after 30 idle minutes and resumes on the next request (the dispatcher wakes
it by machine id). One-time provisioning:

1. Create the machine in the InstaBox dashboard/CLI (template `agent-browser`, name
   `shorts-probe`, 4 vCPU / 8 GiB is fine). `instabox-port` is preinstalled for public
   port publishing; if it is ever missing run `instabox port setup <machine>`.
2. Install system packages: FFmpeg/ffprobe, Chromium + a display, fonts for captions
   (`fonts-dejavu-core`, `fonts-noto-core`, `fonts-lohit-taml`). Start Chromium once and
   log in to YouTube so the profile at `/data/home/.config/chromium` has cookies; launch
   it on the display with `--remote-debugging-port=9222` so the pipeline can export
   cookies (`YT_COOKIES_FROM_BROWSER=chromium`). Cloud IPs are bot-checked without
   cookies.
3. Create the Python venv at `/data/shorts/venv` and install `requirements.txt` plus
   `playwright` and `yt-dlp-ejs`. Install **Deno** at `/data/home/.deno/bin/deno`.
   yt-dlp needs both Deno and `yt-dlp-ejs` to solve YouTube's JavaScript challenges —
   without them downloads fail with `Requested format is not available` even with valid
   cookies.
4. Clone this repo to `/data/shorts/repo`, create an SSH deploy key at
   `/data/home/.ssh/shorts_deploy` with **write access** to the repo (the worker pushes
   state commits with it), and set `git config user.name` / `user.email` in the clone.
5. Create `/data/shorts/secrets.env` (section 4.6) and install the worker:
   `cp scripts/cloud/run_pipeline.sh /data/shorts/run_pipeline.sh && chmod +x
   /data/shorts/run_pipeline.sh`. The worker pulls `origin/main`, runs
   `python -m shorts_auto run ...`, then commits `state/` + `docs/` and pushes (with
   rebase + retry).
6. Verify with a dry run (section 4.8). Nothing runs on the laptop after this.

### 4.8 First dry run, then go live

1. **Actions tab → Shorts pipeline → Run workflow**:
   - `dry_run` = **true**
   - `channel` = `savukku` (optional; leave empty for all enabled channels)
   - `video` = a video ID or URL from your main channel to test one specific video, or
     leave empty for the next new video in the feed.
   The Actions log streams the machine's run log (the dispatcher starts a detached worker
   and polls its status; see section 10). A dry run renders on the machine, plans free
   slots and **commits nothing**. Rendered files stay under
   `/data/shorts/repo/output/<channel>/<date>/` (MP4 + JSON sidecar) and can be fetched
   with InstaBox if you want to review them.
2. When you are happy, run the workflow again with `dry_run` = **false** (or wait for the
   schedule). New videos are picked up automatically; live runs upload, then the worker
   commits `state/` and `docs/` with `[skip ci]` and pushes, updating the dashboard.

> The very first RSS poll of a channel marks every video already in the feed as `skipped`
> (so the pipeline never mines old uploads). Only videos published after that poll are
> processed, unless you pass `video` explicitly. Set `process_backlog: true` in the channel
> YAML if you want the current feed processed (enabled for `savukku`).

---

## 5. Dry-run mode

- **GitHub Actions:** Run workflow with `dry_run` checked. On the cloud machine it
  renders Shorts, runs the QC gate, composes metadata and plans the next free publish
  slots — **no upload, no state commit, no cross-posts**. The summary is streamed into
  the Actions log; rendered MP4 + JSON sidecar stay under
  `/data/shorts/repo/output/<channel>/<date>/` on the machine (cleared after 45 days).
- **CLI:** `python -m shorts_auto run --dry-run [--channel NAME] [--video URL]`. Uploads
  are recorded as `dry_run` rows: they never count toward the daily cap or quota and never
  block a real slot. Dry-run previews pick the next free preview slots without colliding
  with each other or booked uploads.
- **Demo:** `python scripts/make_demo.py` (section 3) — a complete dry run in a throw-away
  project with a scripted LLM, no keys needed.

---

## 6. Dashboard (GitHub Pages)

`docs/index.html` is a static, dependency-free page that reads `docs/data.json`. The
cloud worker rewrites `data.json` after every live run and commits it. The page shows:

- stat cards: Shorts today vs cap, uploads all time, views/likes (all time and this week),
  Actions minutes this month, channels; a dry-run banner when the latest run was a dry run
- **7-day chart** of uploads (with views per day)
- **weekly report** summary (uploads, views, likes, failures, runs, Actions minutes used,
  top Shorts) and a link to `docs/weekly-report.md`
- **per channel:** source / destination links, enabled + language badges, Shorts today vs
  cap, total uploads/views/likes/clips, cross-post status (ready / waiting for Meta
  credentials, posted / pending / failed counts), slots and the next slots marked
  free / booked / dry-run plan, today's quota meter, last-checked time, recent Shorts
  (title, format, status, publish time, views, likes, AI-voice badge, **FB / IG
  cross-post pills with status and error tooltip**, source title, quote, errors), planned
  dry-run items, and failures
- **quota** table per Google Cloud project (units used / limit / remaining; resets midnight
  Pacific)
- **recent runs** table: mode (live/dry run), outcome, duration, new videos, clips made,
  uploads, clip formats/statuses, error
- **failures** list and **guardrails & policy** cards

### Public repo

The repo is public — no secrets are stored in it: the InstaBox API key is an Actions
secret and all other credentials live only in `/data/shorts/secrets.env` on the machine.
Enable **Settings → Pages → Source: Deploy from a branch → `main` / `/docs` → Save**. The
dashboard is served at `https://<user>.github.io/<repo>/` within a minute or two.
`docs/.nojekyll` stops Jekyll from touching the files. Public repos also get unlimited
Actions minutes.

(Free GitHub Pages needs a public repo, and the machine pushes `state/` + `docs/`
directly to `origin/main`, so a private pipeline repo would need a separate public
dashboard mirror — not wired up in this version.)

### View/like refresh

The first live run of each day (UTC date) calls `videos.list` for uploaded Shorts and
updates views/likes (1 quota unit per 50 videos). You can force a refresh any time on the
machine with `python -m shorts_auto stats` (or run the workflow live; the worker runs in
`/data/shorts/repo`).

### Weekly report

`docs/weekly-report.md` is regenerated with the dashboard after every run and covers the
rolling last 7 days: uploads, views, likes, failures, workflow runs and GitHub Actions
minutes used (overall and per channel), top Shorts this week with links, and the week's
failures with reasons. It is also embedded in the dashboard.

---

## 7. Guardrails & policy (enforced in code)

| Rule | How it is enforced |
|---|---|
| Only the owner's own main-channel videos | Video metadata must report one of the configured source channel IDs (`source.channel_id`, or any entry in the multi-source `sources:` list); anything else raises `SourceMismatchError` and the video is refused. Config validation rejects invalid or duplicate source channels within and across enabled channels. |
| Every Short adds real value | New hook line/card, word-by-word karaoke captions, per-3–5 s zooms/cuts, layout treatment, format variety, and AI commentary/voice on some formats. No plain crop + re-upload path exists. |
| No duplicate or near-identical Shorts | Exact + fuzzy quote similarity against all previous clips of the channel (selection stage) and a dedupe-hash uniqueness constraint at render time. |
| Daily caps | Scheduled slot picking counts real uploads on the channel's **publish local day** (`max_shorts_per_day`, default 2; Trichy360Students 5); channels that set `limits.max_per_source_per_day` (Trichy360Students: 2) also cap each source channel per local day. Dry-run rows never count. |
| Weekly format mix | Least-used eligible format in the last 7 days, never repeating the last format back-to-back; rotation and enabled list in config. |
| Credit + link to the full video | Description: credit line + "▶ Watch the full video" URL + source title; first comment repeats the question hook + full-video link. Pinning that comment is **not exposed by the YouTube Data API** — it is posted automatically; open YouTube Studio and pin it if you want it at the top. |
| Quota tracking | Every spending call goes through `QuotaTracker` per Google Cloud project (10,000 units/day, Pacific reset; upload 1,600 + comment 50 + stats 1). Uploads are refused when the remaining budget cannot cover them. At 2 Shorts/day a channel uses ≈ 3,300 units/day (< 35%); Trichy360Students at 5/day uses 8,250/day on its dedicated project (≤ 10,000). |
| No invented numbers | Prompts require exact spoken player/team names and numbers; hook and metadata candidates containing numbers not present in the clip text are rejected by grounding checks; the stat-card format only appears when a real figure was spoken. |
| 30–60 s only, sentence-boundary clips | Channel + root limits are `min_duration_sec: 30`, `max_duration_sec: 60`. Candidate moments are derived from an exact verbatim `quote` that must match the transcript's words and contiguous word timecodes, start/end on sentence boundaries (never mid-sentence/mid-word, never by loudness/motion/still seconds, never filler-only), and span 30–60 s. The rendered duration is checked again before upload; any failure skips the clip/run with a warning in the log and dashboard. No usable transcript or no 30 s span → skip with warning. |
| Name & spelling accuracy | `channels/terms/<channel>.yaml` (canonical Tamil/English names, aliases, misheard forms) is sent to every LLM prompt. A proofread pass checks Tamil + English spelling/grammar/sandhi and returns corrected text + change list; deterministic NFC/glossary correction is the baseline. Wrong/misheard names, non-NFC/mixed/unexpected scripts block upload; names regenerate once then block with a warning. Caption text over the style's size budget is flagged (warning). Applies to on-screen hook, spoken hook, commentary, title, description, tags, pinned comment, title options and the FB/IG caption. |
| Hook & title skill gates | MIT-adapted `shorts_auto/skills/` run on every clip: `deadair.is_filler_only` guards sentence starts, `hookscore.score_hook` + `hook_gate` require every spoken hook to reach WORKABLE (≥ 55) and reject weak/empty hooks, `title.py` lints every title/title option and the on-screen hook pairing (desktop 60 / mobile 40 / hard 100 chars, duplicate overlay words). A failing hook/title regenerates once, then blocks the upload with a warning. |
| AI disclosure | Formats that use an AI voice add "AI voice was used for the opening hook in this Short." (or the commentary variant) to the description, and the dashboard marks them with an `AI voice` badge. |
| Cross-post parity | Facebook/Instagram receive the **same rendered MP4 and caption** as the YouTube Short, queued at upload time and posted when the `publishAt` slot is due (`crossposts` table). The composed caption is re-checked against the channel glossary + Unicode rules before posting. Nothing is queued unless `crosspost.enabled` and the Meta credentials exist, so old clips are never posted by surprise. A cross-post failure never fails the YouTube run and retries up to 3 runs. |
| Delivery QC | Uploads are blocked unless ffprobe/loudness checks pass (vertical 1080×1920, H.264/yuv420p, AAC 48 kHz stereo, **30–60 s**, −14 LUFS ±2, true peak ≤ −1.5 dBFS); a failed gate or out-of-range delivered duration skips with a warning. |
| Failure alerts + retries | LLM calls retry and fall through model → fallback model → secondary provider; uploads retry transient 5xx/429 errors; failed steps are logged in the DB and sent to Telegram/email when configured. |

---

## 8. Adding another channel (no code changes)

1. Copy `channels/_template.yaml` to `channels/<name>.yaml` and fill it in:
   - `name` (must match the filename), `display_name`, `language` (`en`, `ta`, `hi`, …)
   - `source.channel_id` — your own main channel (must be different from other channels'
     sources). For a multi-source channel use a `sources:` list of
     `{channel_id, handle, url}` entries instead; RSS feeds are merged/deduped, ownership
     accepts any listed source, and `{handle}` / `{channel_id}` / `{url}` placeholders in
     `metadata.credit` / `channel_handle` resolve to the source of each video.
   - `destination.refresh_token_secret: YT_REFRESH_TOKEN_<NAME>` — the env-var name of
     this channel's refresh token secret
   - `destination.quota_project` — the Google Cloud project that pays for this channel's
     uploads/comments (10,000 units/day per project). Channels may share a project while
     their combined worst-case daily spend fits (config validation warns when it does not)
   - `schedule.slots`, `limits.max_shorts_per_day` (≤ 2 recommended on Actions; hard
     ceiling from quota is about 6 uploads/day/project), `reframe.layout`
     (`blur_frame` or `cover`), `captions.languages`, `formats.enabled`, `metadata.*`,
     `prompts.*` (extra instructions, voice profile, forbidden claims)
2. Get the destination channel's OAuth refresh token:
   `python scripts/oauth_setup.py --client-secrets client_secret.json --channel <name>`
   (or set `client_id_secret` / `client_secret_secret` in the YAML if that channel uses a
   different OAuth client project).
3. On the machine, add the secret(s) the YAML names to `/data/shorts/secrets.env` (e.g.
   `YT_REFRESH_TOKEN_<NAME>`, plus `YT_CLIENT_ID` / `YT_CLIENT_SECRET` if different). The
   worker sources that file on every run, so nothing else needs editing. (GitHub holds
   only `INSTABOX_API_KEY`.)
4. Optional cross-posting: add a `crosspost:` block with channel-specific secret names
   (see [`docs/crossposting.md`](docs/crossposting.md)), e.g.
   `facebook.page_id_secret: META_PAGE_ID_<NAME>`,
   `facebook.token_secret: META_PAGE_ACCESS_TOKEN_<NAME>`,
   `instagram.user_id_secret: META_IG_USER_ID_<NAME>`,
   `instagram.token_secret: META_PAGE_ACCESS_TOKEN_<NAME>`, and add the three values for
   that channel to `/data/shorts/secrets.env`. Each channel is checked and queued
   independently, so another channel's missing/failed Meta credentials never block it.
5. Set `enabled: true`, then check: **Actions → Shorts pipeline → Run workflow** with
   `dry_run` = true and `channel` = `<name>`, or on the machine run
   `python -m shorts_auto check-config` / `list-channels` / `crosspost --check`.
6. The pipeline loops over all enabled channels; each has its own DB rows, slots, quota
   project, cross-post queue and dashboard section.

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
| `limits.max_shorts_per_day` | hard cap per channel (default 2; Trichy360Students 5) |
| `limits.max_per_source_per_day` | optional per-source-channel daily cap (0 = off; Trichy360Students 2, so 5/day across 3 sources is 2 + 2 + 1) |
| `limits.max_duration_sec` / `min_duration_sec` | clip length limits (60 / 30) — also repeated per channel (`savukku`, `pdoggspeaks` both 30–60) |
| `limits.max_clips_per_run` | clips made per channel per run (2) — keeps each run under ~10 min |
| `limits.max_moments_candidates` | candidate moments requested from the LLM (8–12) |
| `limits.daily_quota_units`, `upload_quota_units`, `comment_quota_units`, `stats_quota_units` | quota accounting (10,000 / 1,600 / 50 / 1) |
| `llm.base_url`, `llm.api_key_env`, `llm.model`, `llm.fallback_model` | OpenCode Console endpoint (`https://opencode.ai/inference/openai/v1`), `OPENCODE_API_KEY`, `deepseek-v4.1-flash-free`, `big-pickle` |
| `llm.fallback.*` | optional secondary OpenAI-compatible provider (`GEMINI_API_KEY`, `gemini-3.5-flash-lite`) used only if the primary path fails; account-level limits (free-tier 429, empty balance) skip to the next provider immediately |
| `tts.voices` | `en-IN-PrabhatNeural`, `ta-IN-ValluvarNeural`, `hi-IN-MadhurNeural`; `rate`, `pitch` |
| `render.*` | 1080×1920, 30 fps, x264 CRF 20 `veryfast`, AAC 160k, loudness target −14 LUFS / −1.5 dBFS true peak, fonts, accent colours, panel geometry |
| `reframe.default_layout` | `blur_frame` or `cover` |
| `formats.rotation`, `formats.mix_window_days` | format order and weekly mix window |
| `alerts.*` | env-var names for Telegram/SMTP |
| `channel_defaults.*` | defaults merged into every `channels/<name>.yaml` (including captions, formats, metadata, prompts, policy, crosspost) |
| `channel_defaults.crosspost.*` | Facebook/Instagram cross-posting: `enabled`, `platforms`, `retry_limit`, `caption_suffix`, `facebook.{page_id_secret,token_secret,graph_version}`, `instagram.{user_id_secret,token_secret,share_to_feed,graph_version}` — see [`docs/crossposting.md`](docs/crossposting.md) |
| per-channel `styles.*` | Edit-style template selection: `enabled` (live `true` for both channels; false = default only), `default` (`news_clean`; `arasiyal_poster` for Savukku), `slot_rotation` (local `HH:MM` → style: Savukku `arasiyal_poster` at both 12:00/19:00; Pdoggspeaks unchanged 12:00 `news_clean`, 19:00 `behindwoods_quote`), `weights` (Savukku `arasiyal_poster: 1.0`; Pdoggspeaks 0.5/0.5) — see [`docs/styles.md`](docs/styles.md) |
| per-channel `terms` / `channels/terms/<channel>.yaml` | Name/spelling glossary: `names[]` with `tamil`, `english`, `aliases`, `misheard`; loaded automatically per channel and injected into every LLM prompt. `language: ta` allows Tamil + Latin, `en` allows Latin only; caption-size limits live on each style (`caption.max_chars` / `max_words`) |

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
  UTC = 05:30, 09:30, 13:30, 17:30, 21:30, 01:30 IST), on **`35 6,13 * * *`** (12:05 and
  19:05 IST, right after the publish slots so due cross-posts go out promptly), and on
  manual dispatch. The 09:30/13:30 IST runs land before the 12:00/19:00 IST slots;
  YouTube's `publishAt` holds each upload until its slot.
- Each Actions job only runs `scripts/instabox_dispatch.py` (`timeout-minutes: 60`,
  budget 55 min): it resolves the machine name to its immutable id, wakes/starts the
  machine if needed, starts the detached `/data/shorts/run_pipeline.sh --start ...` worker
  (InstaBox caps a single `exec` call at 10 minutes), then polls `--status` every 15 s and
  streams the run log into the Actions log. The worker uses `flock` so two runs never
  overlap, and pushes state with its own SSH deploy key.
- Runs with no new video and nothing to do exit in about a minute. Runs that make Shorts
  take roughly 4–8 minutes. On the InstaBox Free plan a machine run is capped at 120 min
  and auto-suspends after 30 idle minutes; the dispatcher wakes it on the next schedule.
  GitHub Actions usage is only the short dispatcher/poll job (public repo = unlimited
  minutes).
- GitHub disables scheduled workflows after 60 days without repository activity.
  `keepalive.yml` commits `.github/keepalive.txt` on the 1st of every month (shares the
  `shorts-state` concurrency group with the pipeline, so it never races a state commit).
  If a schedule is ever disabled, re-enable it from the Actions tab.
- `tests.yml` runs the unit tests on pushes and pull requests.
- **Concurrency:** Actions jobs are serialized by the `shorts-state` concurrency group and
  the machine worker holds `/data/shorts/run.lock`; before pushing state the worker
  rebases on `origin/main` and retries. If branch protection blocks the deploy key,
  allow it or use a PAT.

---

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| Uploads say "Scheduled"/"Published" on the dashboard but stay **private** on YouTube | YouTube API audit (section 4.5) not approved yet. Until it is, API uploads are locked private. |
| `OAuth refresh failed for channel ...` alert | Refresh token revoked/expired or client ID/secret wrong. Re-run `scripts/oauth_setup.py --channel <name>` locally, update `YT_REFRESH_TOKEN_<NAME>` (and `YT_CLIENT_ID` / `YT_CLIENT_SECRET` if changed) in `/data/shorts/secrets.env` on the machine, then remove the old temporary token files. Publish the OAuth app to stop 7-day token expiry. |
| `Not enough YouTube quota left on project ...` | The daily 10,000-unit budget is spent (e.g. many manual uploads). Wait for midnight Pacific, or check the `quota` table on the dashboard (channels sharing a project share its budget). |
| Video has no captions | Pipeline downloads the audio and transcribes with `faster-whisper` `small` (~460 MB, cached under `/data/shorts/repo/cache/whisper` on the machine). Works with no extra secrets. |
| Voice hook missing / text-only card | `edge-tts` needs internet access to Microsoft's TTS service; if synthesis fails the pipeline logs a warning and renders a text-only format instead. Re-run `python scripts/make_demo.py --tts edge` locally to test connectivity. |
| `No eligible moments found` | The LLM returned nothing usable for that video (or all moments failed scoring/quote checks). It is marked done with a note; a later `--video <id>` run retries analysis, while already-made quotes stay blocked as duplicates. |
| Dry-run MP4 / sidecar to review | They stay on the machine under `/data/shorts/repo/output/<channel>/<date>/` (MP4 + JSON sidecar, kept 45 days) and are streamed in the run log summary; use InstaBox exec to copy them if needed. |
| Dashboard blank or "Could not load data.json" | Pages must serve it over HTTP — enable Pages with folder `/docs`, wait a minute, hard-refresh. Opening `docs/index.html` from disk blocks `fetch`. |
| Facebook / Instagram cross-post shows pending or failed | See the troubleshooting table in [`docs/crossposting.md`](docs/crossposting.md); `python -m shorts_auto crosspost --check` verifies each channel's own Meta secret names, Page token and linked Instagram account, `--retry-failed` re-queues failed rows. |
| `check-config` says MISSING | For `INSTABOX_API_KEY`, check the GitHub Actions secret. For everything else, the variable is missing from `/data/shorts/secrets.env` on the machine (the machine does not read GitHub secrets). |
| Import error `googleapiclient` / `edge_tts` | `pip install -r requirements.txt` in the active environment (on the machine: `/data/shorts/venv`). |

---

## 12. Upgrade path (later, optional)

The pipeline is host-agnostic: the scheduler only runs `python -m shorts_auto run` on a
Linux host that has the repo, deps and secrets, and commits `state/` + `docs/`. To move
off InstaBox's auto-suspending Free machine to an always-on server (e.g. Oracle Cloud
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

- **264 automated tests** (`tests/`): config + validation, captions parsing (json3, srv3,
  VTT, SRT, overlapping events), transcript, hook scoring (21 formulas), moment
  selection + dedupe + grounding, format rotation, metadata lints and byte limits, slot
  picking / daily cap / quota (including Pacific reset), YouTube upload + comment + stats
  with fakes, FFmpeg render integration tests (all formats, layouts, ASS escaping), full
  pipeline with injected fakes (dry run, slot previews, caps, TTS fallback, source
  mismatch refusal, failures + alerts, multi-channel), cross-posting (Facebook Reel
  start/upload/finish, Instagram container/poll/publish + errors/timeouts, Graph rate
  limit retry, Range-supporting media server, credential check, queue/retry/failed
  transitions), dashboard and CLI, edit styles (registry incl. `arasiyal_poster`,
  Savukku `arasiyal_poster` both slots, Pdoggspeaks unchanged 12:00 `news_clean` /
  19:00 `behindwoods_quote` 0.5/0.5 weights, CLI `--style`,
  bundled Tamil font + fallback, style ASS overlays, filter-graph transitions/framing/
  fontsdir, poster-panel graph + poster ASS/headline/tag fallbacks, style persistence
  in DB/meta/sidecar/dashboard, real FFmpeg renders for the styled templates incl.
  `arasiyal_poster` and unchanged `news_clean` output), plus **25 accuracy tests**
  (`tests/test_accuracy.py`): glossary name correction (Tamil + English, misheard +
  fuzzy misspellings), NFC / mixed-script / unexpected-script rejection, per-style
  caption-size budgets, proofread pass + change list, exact-quote / word-timecode /
  sentence-boundary matching, 30–60 s candidate + delivered-duration gates, dead-air
  filler guard, hook panel gate + regenerate-once-then-block, title lint gate, dry-run
  corrected-text output, and pipeline blocking for short/over-long/unresolved-name/weak-hook
  clips with warnings and zero uploads.
- **Real sample video:** a **32.39 s** sentence-bounded section (`43.66–76.05 s`,
  sentences 12–17 of the caption fixture) of @Pdoggspeaks' "INDIA SQUARE THE SERIES |
  2nd ODI Review" (`iiYEKPnGQpU`) with real manual captions; both live-style demos
  (`news_clean`, `behindwoods_quote`) rendered with real FFmpeg at 1080×1920, 32.40 s,
  −14.50 LUFS, true peak −1.40 dBFS, all 10 QC checks passing. `output/demo/` (git-ignored)
  holds the demo Shorts and sidecars.
- **End-to-end demo:** `scripts/make_demo.py` exercises detect-bypass (`--video`), state,
  analyse (deterministic LLM fixture with exact quote + glossary prompt), hook/title skill
  gates, proofread gate, format selection, render, QC gate, metadata composition, slot
  booking, dashboard JSON and weekly report; `report.txt` shows style, clip start–end,
  length (30–60 s) and the corrected text.
- **Accuracy upgrade (2026-12-19):** 30–60 s hard limits on both channels; full-transcript
  exact-quote moment finding with ±60 s context and sentence-boundary cuts; channel
  glossaries (`channels/terms/savukku.yaml`, `channels/terms/pdoggspeaks.yaml`); proofread
  LLM pass + deterministic NFC/glossary checks; regenerate-once-then-block gates for wrong
  names, Unicode/script problems and low-scoring hooks; `shorts_auto/skills/` open-source
  gates (`deadair.py`, `hookscore.py`, `title.py`) with MIT licence files; every dry run
  logs corrected text and clip span; `docs/thumbnail-guide.md` long-form reference added
  (Shorts pipeline still uploads no custom thumbnails).
- **Live cloud run (2026-12-18):** the InstaBox machine fetched & clipped Savukku Media
  Network uploads, passed the QC gate and scheduled two Tamil Shorts on the **Savukku
  Vagayara** channel (`UCDPrvNpzQQduk80bJdcI0cQ`; category 25, 12:00 & 19:00 IST slots)
  with the state commit and Pages dashboard updated by the worker. First Short
  `KyIVn7GhShw` is public (and set as channel featured video); `RHQGuPcevB0` publishes
  13:30Z.
- **Channel optimisation + brand rename (2026-12-18):** Savukku Vagayara channel audited;
  renamed from Dinesh in Studio; handle changed from `@DineshBabu-l8k` to
  `@DineshTamilNews`, and target `@SavukkuVagayara` verified available but still inside
  YouTube's 14-day handle-change hold (owner to re-apply after 2027-01-01); owner logo
  avatar + existing owner banner live, description/keywords/`IN`/`ta`, 150×150 owner-logo
  watermark, two public topical playlists, four channel sections, `Savukku Media Network`
  link, Home tab ON, default upload settings and featured video verified; contact email
  left empty pending owner confirmation. See `docs/channel-optimization.md` and
  `docs/optimization-audit.json`.
- **Per-channel cross-posting (2026-12-18):** both channels enabled with per-channel
  Meta secret names (`META_*_SAVUKKU`, `META_*_PDOGGSPEAKS`); missing/failed secrets for
  one channel never block the other (covered by tests). Creating each channel's Facebook
  Page + Instagram Professional account and adding the six machine secrets remain owner
  actions because the machine has no Facebook/Instagram login — see
  [`docs/crossposting.md`](docs/crossposting.md).
- Not exercised without owner credentials: live cross-post publishing to Facebook /
  Instagram (needs the six per-channel `META_*` values; the API shapes, per-channel
  secret resolution and independent queue are covered by tests with fakes), Pdoggspeaks
  ownership transfer/OAuth (see [`docs/pdoggspeaks-ownership.md`](docs/pdoggspeaks-ownership.md);
  the current owner must invite `ashmusicasti@gmail.com` as Owner), and the YouTube API audit (section 4.5) that lifts the private-only lock on API
  uploads.

---

## 14. Attribution & licence

Prompt logic, scoring rubrics and editing guidelines are adapted, with credit, from
MIT-licensed open-source YouTube creator skills (Jakeschincariol/youtube-agent-skill,
AgriciDaniel/claude-youtube, op7418/Youtube-clipper-skill, kajisho5/ffmpeg-skill,
nateherkai/herk-edit-kit, RajkumarDake/clipwise, social-media-skills/youtube-skill,
ravsau/youtuber-skills, ahmedsakri/youtube-agent-pro, and others). Claude Code is
**not** called in GitHub Actions. Copied/adapted skill helpers live in
`shorts_auto/skills/` (`deadair.py`, `hookscore.py`, `title.py` from
Jakeschincariol/youtube-agent-skill, MIT; licence text in
`LICENSE-youtube-agent-skill.txt`). The sentence-boundary cut idea from
op7418/Youtube-clipper-skill is used in `shorts_auto/analyse.py`
(`LICENSE-youtube-clipper-skill.txt`); prompt rules and the long-form thumbnail
reference come from AgriciDaniel/claude-youtube (`LICENSE-claude-youtube.txt`).
The bundled `NotoSansTamil-Bold.ttf` is under the SIL Open Font License 1.1 with
its full text at `shorts_auto/styles/fonts/OFL.txt`. Full details and the list of
runtime dependencies are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

This project's own code is provided as-is for the owner's personal use. You are responsible
for the content you publish and for complying with the YouTube API Services Terms and
YouTube's reuse/spam and disclosure policies.
