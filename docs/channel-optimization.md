# Savukku Vagayara channel optimisation (VELAI 1)

Channel: **Savukku Vagayara (சவுக்கு வகையறா)** — `UCDPrvNpzQQduk80bJdcI0cQ`
(formerly titled "Dinesh"), Tamil news / Savukku Shankar Shorts.
Date of pass: 2026-12-18 (UTC). Scope: only this channel; no other channel, password, 2FA,
or existing video was touched, and nothing was deleted or unpublished.

## 1. Final status (before vs after)

| Item | Before (audit) | After (verified 2026-12-18 UTC) |
|---|---|---|
| Channel name | `Dinesh` | **`Savukku Vagayara (சவுக்கு வகையறா)`** (Studio + API `snippet.title` / `brandingSettings.channel.title`) |
| Handle | `@DineshBabu-l8k` (auto-generated) | **`@DineshTamilNews`** saved in Studio earlier this pass (API `customUrl` = `@dineshtamilnews`). Target **`@SavukkuVagayara`** was checked in Studio and showed the green available check, but pressing Publish returned *"You'll need to wait 14 days before you can change your handle again"*. YouTube limits handle changes to twice per 14 days. **Owner action:** re-apply `@SavukkuVagayara` in Studio after **2027-01-01** (14-day hold from the 2026-12-18 change). |
| Avatar | old generated monogram (`NEWS CLIPS`) | **Owner-provided Savukku Vagayara logo** (800×800 `assets/branding/savukku/avatar.png`) live in Studio + API (`snippet.thumbnails`). |
| Banner | old `make_branding_news.py` design with old handle | **Existing owner-provided Savukku Vagayara banner kept** (API `bannerExternalUrl`, matches `assets/branding/savukku/banner.jpg` / `banner.png`). |
| Description | 3-line English text only | 3 short Tamil + English search paragraphs (Savukku Shankar, Savukku Media Network, Tamil news, Tamil Nadu politics, DMK/AIADMK/TVK, credit + full-video link, AI voice disclosure). |
| Keywords | 9 space-separated words (114 chars) | 20 keyword phrases (274 / 500 bytes), incl. `"Savukku Shankar"`, `"Savukku Media Network"`, `"Tamil Nadu politics"`, `DMK`, `AIADMK`, `TVK`, `Vijay`, `Stalin`, `Shorts`. |
| Country / language | `IN` / `en` | `IN` / **`ta`** (Tamil). |
| Links | none | **`Savukku Media Network` → `https://www.youtube.com/@savukkumedianetwork`** applied in Studio, published and verified after reload. |
| Home tab | toggle OFF | **ON**, with `Videos (0)`, `Popular videos (0)`, `Single playlist: Savukku Shankar (2)`, `Single playlist: Tamil Nadu Politics (2)`; published and verified after reload. |
| Default upload settings | all unset | Basic: description template (Tamil/English credit + full-video link + AI disclosure + hashtags), tags (`Savukku Shankar, Savukku Media, Savukku Media Network, Savukku Vagayara, Tamil news, Tamil Nadu politics, DMK, AIADMK, TVK, Shorts`), Visibility **Private** (deliberately avoids accidental public manual uploads). Advanced: Category **News and politics**, Video language **Tamil**, Title and description language **Tamil**, Comments **On**. Saved and verified by reopening. |
| Video watermark | none | 150×150 circular owner-logo watermark (`assets/branding/savukku/watermark.png`) via `watermarks.set`; sha256 in `state/optimization/savukku.json` (API has no `watermarks.list`). |
| Playlists | only stray private `video maker\` (left untouched) | 2 public topical playlists: **Savukku Shankar** (`PLfdR6xrDHbno`) and **Tamil Nadu Politics** (`PLG_VCtd9OtdQ`), each with both uploads. |
| Channel sections | none | 4 via `channelSections.insert`: `recentuploads` (pos 0), `popularuploads` (pos 1), `singleplaylist` Savukku Shankar (pos 2), `singleplaylist` Tamil Nadu Politics (pos 3). |
| Featured video / channel trailer | none | **`KyIVn7GhShw`** (first Short, public since 2026-12-18 06:30Z) applied via Data API `brandingSettings.channel.unsubscribedTrailer`; alternate public Short `RHQGuPcevB0` publishes 13:30Z. |
| Contact email | empty | **Still empty — owner action:** confirm which public email (if any) to show before publishing one. Studio warns the email appears publicly in About. |

Verified audit JSON: [`docs/optimization-audit.json`](optimization-audit.json) — `verified.pending` is `[]`
for all API-managed items; title/handle/avatar/banner are read back from the API.
`channels/savukku.yaml` keeps the channel ID `UCDPrvNpzQQduk80bJdcI0cQ` and OAuth secret name
`YT_REFRESH_TOKEN_SAVUKKU` unchanged; only `display_name`, `destination.handle` (target),
branding paths, `featured_video` and per-channel `crosspost` secret names were updated.

## 2. Brand assets (owner-provided)

Owner-supplied Savukku Vagayara logo/banner are stored under `assets/branding/savukku/`:

| File | Size | Use |
|---|---|---|
| `logo.jpg` | 1024×1024 | Original owner logo (exact copy of `savuku channel logo.jpg`). |
| `avatar.png` | 800×800 | YouTube avatar + Facebook Page profile + Instagram profile picture. |
| `banner.jpg` | 1344×756 | Original owner banner (exact copy of the existing YouTube banner). |
| `banner.png` | 2560×1440 | 16:9 2560×1440 copy of the same banner for YouTube/Facebook cover use. |
| `cover-facebook-820x312.png` | 820×312 | Centred 2.63:1 crop of the same banner for the Facebook Page cover. |
| `watermark.png` | 150×150 RGBA | Circular transparent-corner watermark from the owner logo. |

No Dinesh / `@DineshTamilNews` branding is to be used on the Facebook Pages or Instagram
profiles created for this channel (use **Savukku Vagayara** and, when free, the target
`@savukkuvagayara` / page-name `Savukku Vagayara`; see [`docs/crossposting.md`](crossposting.md)).
The previous generated `assets/branding/dinesh/` set is legacy from the first pass and is no
longer referenced by `channels/savukku.yaml`.

## 3. Repeatable API optimisation

Desired values live in the `optimization:` block of `channels/savukku.yaml` (description,
keywords list, country, `default_language`, banner/watermark paths, playlists, sections,
`featured_video`). `scripts/optimize_channel.py` is idempotent and verifies by re-reading.

```bash
# read-only audit (no writes)
python scripts/optimize_channel.py --channel savukku --check

# show pending changes without writing
python scripts/optimize_channel.py --channel savukku --dry-run

# normal idempotent run (metadata, watermark only if changed, playlists, sections)
python scripts/optimize_channel.py --channel savukku

# one-off: upload/replace the banner (needs ~100 quota units) — not needed now;
# the existing owner banner is already live and should be kept
python scripts/optimize_channel.py --channel savukku --with-banner --no-watermark --no-playlists --no-sections

# one-off: force watermark re-upload
python scripts/optimize_channel.py --channel savukku --with-watermark --no-metadata --no-playlists --no-sections

# one-off: set the featured video/trailer (must be public)
python scripts/optimize_channel.py --channel savukku --featured-video KyIVn7GhShw --no-watermark --no-playlists --no-sections
```

On the InstaBox machine (repo at `/data/shorts/repo`, secrets at `/data/shorts/secrets.env`):

```bash
cd /data/shorts/repo
git fetch origin main && git reset --hard origin/main
set -a; . /data/shorts/secrets.env; set +a
/data/shorts/venv/bin/python scripts/optimize_channel.py --channel savukku
```

Quota (YouTube Data API, project `youtube`): reads cost ~6 units; `channels.update`,
`channelBanners.insert`, `watermarks.set`, `playlists.insert`, `playlistItems.insert` and
`channelSections.insert` cost **50 units each**. Steady-state runs cost only reads (~6 units)
because the watermark marker matches and no writes are needed. The first Short
`KyIVn7GhShw` became public at 06:30Z on 2026-12-18, which unblocked `featured_video`.

## 4. Studio-only items and verification screenshots

The Studio work was completed in the machine Chromium after the owner passed Google's
verification prompt. Proof screenshots (no account email or secrets):

- Profile after brand rename (avatar, banner, name): [`screenshots/savukku-profile-after.png`](screenshots/savukku-profile-after.png)
- Public channel page with owner logo/banner and new name: [`screenshots/savukku-public-after-owner-branding.jpg`](screenshots/savukku-public-after-owner-branding.jpg)
- Links saved (`Savukku Media Network` → `@savukkumedianetwork`), contact email still empty: [`screenshots/savukku-link-saved.png`](screenshots/savukku-link-saved.png)
- Home tab ON with the 4 sections: [`screenshots/savukku-home-tab-on.png`](screenshots/savukku-home-tab-on.png)
- Default uploads — Basic info (description + tags + Private): [`screenshots/savukku-upload-defaults-basic.png`](screenshots/savukku-upload-defaults-basic.png)
- Default uploads — Advanced (Category, Tamil video/title/description language, Comments On): [`screenshots/savukku-upload-defaults-advanced.png`](screenshots/savukku-upload-defaults-advanced.png)
- Handle target `@SavukkuVagayara` available (green check): [`screenshots/savukku-handle-savukkuvagayara-check.png`](screenshots/savukku-handle-savukkuvagayara-check.png)
- Publish blocked by YouTube's 14-day handle-change limit: [`screenshots/savukku-handle-blocked-14days.png`](screenshots/savukku-handle-blocked-14days.png)

Earlier first-pass screenshots remain in `docs/screenshots/` for history
(`optimization-before-*.png`, `optimization-after-handle.png`,
`optimization-after-public-page.png`).

### Owner actions still open for this channel

1. **Handle (after 2027-01-01):** in YouTube Studio → Customisation → Profile → Handle,
   enter `SavukkuVagayara` only if the green available check appears, click **Publish**,
   reload and confirm `https://www.youtube.com/@SavukkuVagayara` resolves and API
   `customUrl` becomes `@savukkuvagayara`. YouTube allows two changes per 14 days.
2. **Contact email:** confirm which email (if any) may be shown publicly, then add it in
   Studio → Customisation → Profile → Contact info → Publish. It was deliberately left
   empty because the Studio UI warns it is publicly visible.

Nothing else is pending on the API-managed side: playlists, sections, description,
keywords, country/language, watermark, banner, avatar and featured video are verified
live; links, Home tab and default upload settings are saved in Studio.

## 5. Safety notes

- No Google/Facebook/Instagram password was changed, no 2FA was altered, no OTP/captcha
  was bypassed, and no old video was deleted or unpublished.
- The temporary noVNC remote-desktop view used for the owner's Google verification was
  unpublished/stopped after the Studio work.
