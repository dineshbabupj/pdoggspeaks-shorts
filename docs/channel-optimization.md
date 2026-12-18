# Dinesh channel optimisation (VELAI 1)

Channel: **Dinesh** (`UCDPrvNpzQQduk80bJdcI0cQ`) — Tamil news / Savukku Shankar Shorts.
Date of pass: 2026-12-18 (UTC). Scope: only this channel; no other channel, password, 2FA,
or existing video was touched, and nothing was deleted or unpublished.

## 1. Before vs after

| Item | Before (audit) | After (verified) |
|---|---|---|
| Handle | `@DineshBabu-l8k` (auto-generated) | **`@DineshTamilNews`** (available; applied in Studio + Publish, reload shows it; API `customUrl` = `@dineshtamilnews`) |
| Channel name | `Dinesh` | `Dinesh` (unchanged — Studio limits name changes to 2 per 14 days) |
| Description | 3-line English text only | 3 short Tamil + English search paragraphs (Savukku Shankar, Savukku Media Network, Tamil news, Tamil Nadu politics, DMK/AIADMK/TVK, credit + full-video link, AI voice disclosure) |
| Keywords | 9 space-separated words (114 chars) | 20 keyword phrases (274 / 500 bytes, incl. `"Savukku Shankar"`, `"Savukku Media Network"`, `"Tamil Nadu politics"`, `DMK`, `AIADMK`, `TVK`, `Vijay`, `Stalin`, `Shorts`) |
| Country / language | `IN` / `en` | `IN` / **`ta`** (Tamil) |
| Banner | existing 2048×1152 design with old handle | new **2560×1440** banner from `make_branding_news.py`, all text/emblem inside the 1546×423 TV/desktop safe area (x 507..2053, y 508..931), new handle |
| Avatar | old monogram (has `NEWS CLIPS` text) | **PENDING owner re-verification** — new 800×800 avatar is ready at `assets/branding/dinesh/avatar.png` |
| Video watermark | none | 150×150 transparent-corner monogram uploaded via `watermarks.set` (sha256 recorded in `state/optimization/savukku.json`; API has no `watermarks.list`) |
| Playlists | only stray private `video maker\` (left untouched) | 2 public topical playlists: **Savukku Shankar** (`PLfdR6xrDHbno`) and **Tamil Nadu Politics** (`PLG_VCtd9OtdQ`), 2 existing uploads each |
| Channel sections | none | 4 via `channelSections.insert`: `recentuploads` (pos 0), `popularuploads` (pos 1), `singleplaylist` Savukku Shankar (pos 2), `singleplaylist` Tamil Nadu Politics (pos 3) |
| Home tab | toggle OFF (Studio) | **PENDING owner re-verification** — toggle must be switched ON in Studio for sections to show |
| Links | none | **PENDING owner re-verification** — add `Savukku Media Network` → `https://www.youtube.com/@savukkumedianetwork` in Studio |
| Contact email | empty | **PENDING owner choice** — no email was published without confirmation |
| Default upload settings | all unset | **PENDING owner re-verification** — set in Studio (suggested values below) |
| Featured video / channel trailer | none | **PENDING** — API only accepts a public video; first Short publishes 2026-12-18 06:30Z (`KyIVn7GhShw`), then run command in §4 |

Verified audit JSON: [`docs/optimization-audit.json`](optimization-audit.json) — `verified.pending` is `[]`
(all API-managed items applied and re-read back).

Screenshots (no account email or secrets):

- Before: [`screenshots/optimization-before-profile.png`](screenshots/optimization-before-profile.png) (old handle/avatar/banner),
  [`screenshots/optimization-before-links-watermark.png`](screenshots/optimization-before-links-watermark.png) (no links/watermark/email),
  [`screenshots/optimization-before-home-tab.png`](screenshots/optimization-before-home-tab.png) (Home tab OFF).
- After: [`screenshots/optimization-after-handle.png`](screenshots/optimization-after-handle.png) (`@DineshTamilNews` saved),
  [`screenshots/optimization-after-public-page.png`](screenshots/optimization-after-public-page.png) (public channel page at 03:59Z showing new banner, handle and Tamil+English description).
  After screenshots of the avatar/links/Home tab will be added once the Studio verification below is done.
  Note: YouTube's public Playlists tab can show "no playlists" until the first public Short exists; both
  playlists already contain the two scheduled uploads and appear once they publish (06:30Z / 13:30Z).

## 2. Brand assets

Generated deterministically (PIL only, no AI images) by `scripts/make_branding_news.py`:

```bash
python scripts/make_branding_news.py --out assets/branding/dinesh --title DINESH --handle DineshTamilNews
```

| File | Size | Notes |
|---|---|---|
| `assets/branding/dinesh/avatar.png` | 800×800 | circular-crop-safe monogram, amber play + red `NEWS CLIPS` pill |
| `assets/branding/dinesh/banner.png` | 2560×1440 | ink-navy news design, safe-area text: `SAVUKKU MEDIA NETWORK` / `SHORTS`, `DINESH`, English + Tamil taglines, `youtube.com/@DineshTamilNews` |
| `assets/branding/dinesh/watermark.png` | 150×150 RGBA | transparent corners, high-contrast circular monogram (survives the ~40–50 px player size) |

The old `@dineshbabu-l8k` handle was replaced everywhere in the repo (`channels/savukku.yaml`,
`scripts/make_branding_news.py` default, dashboard config output).

## 3. Repeatable API optimisation

Desired values live in the `optimization:` block of `channels/savukku.yaml` (description,
keywords list, country, `default_language`, banner/watermark paths, playlists, sections,
optional `featured_video`). `scripts/optimize_channel.py` is idempotent and verifies by
re-reading the channel.

```bash
# read-only audit (no writes)
python scripts/optimize_channel.py --channel savukku --check

# show pending changes without writing
python scripts/optimize_channel.py --channel savukku --dry-run

# normal idempotent run (metadata, watermark if new/changed, playlists, sections)
python scripts/optimize_channel.py --channel savukku

# one-off: upload/replace the banner (needs ~100 quota units)
python scripts/optimize_channel.py --channel savukku --with-banner --no-watermark --no-playlists --no-sections

# one-off: force watermark re-upload
python scripts/optimize_channel.py --channel savukku --with-watermark --no-metadata --no-playlists --no-sections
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
`channelSections.insert` cost **50 units each**. The initial apply (banner + metadata +
watermark + 2 playlists + 4 playlist items + 4 sections) is ~650 units; steady-state runs
cost only reads (~6 units) because the watermark marker matches and no writes are needed.
The old `scripts/update_channel.py` remains available for one-off description/keywords/banner edits.

What the Data API **cannot** do (Studio-only): channel name, handle, avatar, links, contact
email, Home tab toggle/layout, default upload settings, trailer when the video is not public.

## 4. Studio-only items and owner handoff

During the avatar step at ~03:54Z Google stopped the machine's logged-in Chromium session with
a **"Verify it's you"** check for the channel's Google account. No password/OTP was attempted
or bypassed; the browser was left on that verification page. The remaining Studio items require
the owner to complete that verification in the machine browser first:

1. Complete **Verify it's you** for the Dinesh channel's Google account in the machine Chromium
   (`http://127.0.0.1:9222`, page opened at accounts.google.com sign-in).
2. **Avatar:** `studio.youtube.com/channel/UCDPrvNpzQQduk80bJdcI0cQ/editing/profile` →
   **Picture → Change** → upload `assets/branding/dinesh/avatar.png` → **Done** → **Publish**.
3. **Links:** same page → **Links → Add link** → title `Savukku Media Network`, URL
   `https://www.youtube.com/@savukkumedianetwork` → **Done** → **Publish**. Add the owner's
   site/contact email only after the owner confirms which email/URL to show publicly.
4. **Home tab ON:** same page → **Home tab** tab → switch **Home tab** ON (the 4 API sections
   are already on the channel) → **Publish**; verify the layout shows *Latest/Popular* auto
   sections + the 2 playlist sections.
5. **Default upload settings:** **Settings → Upload defaults** → Basic info:
   Description template (e.g. Tamil credit + `Full video: https://www.youtube.com/@savukkumedianetwork`
   + AI voice disclosure), Tags template (`Savukku Shankar, Savukku Media, Tamil news, Tamil Nadu politics, DMK, AIADMK, TVK, Shorts`),
   Visibility Public (or Private if preferred) → **Advanced settings**: Category `News & Politics`,
   Video language `Tamil`, Title/description language `Tamil`, Comments `On` → **Save** and reopen
   to confirm each tab persisted.
6. **Featured video (after the first Short is public at 06:30Z):**

   ```bash
   python scripts/optimize_channel.py --channel savukku --featured-video KyIVn7GhShw \
       --no-watermark --no-playlists --no-sections
   ```

   (or Studio → Customisation → Profile → Featured video / Channel trailer). If the video is
   rejected because YouTube's API audit still keeps uploads private, set it in Studio once public.
   `RHQGuPcevB0` publishes at 13:30Z as the alternate.

## 5. Verification checklist

- [x] `channels.list` → title `Dinesh`, customUrl `@dineshtamilnews`, description/keywords/country `IN`/defaultLanguage `ta` from YAML.
- [x] Banner URL changed to the 2560×1440 asset; banner visually checked (safe area centred).
- [x] `watermarks.set` accepted; sha256 marker `71ecdb744ba1…` in `state/optimization/savukku.json`.
- [ ] Watermark visually confirmed in Studio (blocked on owner Google verification; API has no read method).
- [x] Two public playlists, 2 video IDs each (`KyIVn7GhShw`, `RHQGuPcevB0`).
- [x] Four channel sections returned by `channelSections.list` at positions 0–3.
- [x] `optimize_channel.py --check` pending `[]`; re-run makes no writes.
- [x] 194 unit tests pass (`python -m unittest discover -s tests -t .`), incl. new `tests/test_channel_optimization.py`.
- [ ] Avatar, links, Home tab ON, default upload settings (blocked on owner Google verification).
- [ ] Contact email (owner to confirm).
- [ ] Featured video (after first public Short).
