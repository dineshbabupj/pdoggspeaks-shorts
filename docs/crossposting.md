# Cross-posting Shorts to Facebook + Instagram

This guide sets up automatic cross-posting of every Short from **each channel** to that
channel's **own** Facebook Page Reel and Instagram Reel, using the same rendered MP4,
caption and publish slot as YouTube. Setup is one-time; after the Meta values are in the
machine secrets file the pipeline runs it unattended.

Each channel has **separate Meta credentials and separate Page/IG destinations**:

| Channel | Display name | Facebook Page | Instagram Professional account | Secret prefix |
|---|---|---|---|---|
| `savukku` | Savukku Vagayara | **Savukku Vagayara** | `@savukkuvagayara` (if free) | `META_*_SAVUKKU` |
| `pdoggspeaks` | Pdoggspeaks Shorts | **Pdoggspeaks Shorts** | `@pdoggspeaksshorts` (if free) | `META_*_PDOGGSPEAKS` |

The six machine variables (Section 3) are:

| Channel | Page ID | Page access token | Instagram user ID |
|---|---|---|---|
| `savukku` | `META_PAGE_ID_SAVUKKU` | `META_PAGE_ACCESS_TOKEN_SAVUKKU` | `META_IG_USER_ID_SAVUKKU` |
| `pdoggspeaks` | `META_PAGE_ID_PDOGGSPEAKS` | `META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS` | `META_IG_USER_ID_PDOGGSPEAKS` |

One channel's missing or failed credentials never block the other: missing secrets cause
only that channel's new cross-posts to be skipped (with a log message) while its YouTube
upload still succeeds; a Meta failure is recorded/retried on that channel's own queue rows
and is never fatal to the run or to the other channel.

It is already wired in code:

| Piece | Where |
|---|---|
| Meta Graph API client, media server, queue processor | `shorts_auto/crosspost.py` |
| Per-channel secret-name resolution (`crosspost.<platform>.*_secret`) | `shorts_auto/crosspost.py` → `required_secrets`, `missing_secrets`, `verify_credentials`, `_process_one` |
| Queue row at upload; due rows posted before each channel run | `shorts_auto/pipeline.py`, `shorts_auto/db.py` (`crossposts` table) |
| Config defaults (`crosspost.enabled: false`, fallback global secret names, versions) | `config.yaml` → `channel_defaults.crosspost` |
| Enabled for both channels with channel-specific secret names | `channels/savukku.yaml`, `channels/pdoggspeaks.yaml` |
| Per-channel `crosspost --check` report and `check-config` status | `shorts_auto/cli.py` |
| Dashboard per-channel missing-secret list (`required_secrets`, `missing_secrets`) | `shorts_auto/dashboard.py`, `docs/index.html` |
| Posts due cross-posts 5 minutes after each slot (12:05 / 19:05 IST) | `.github/workflows/pipeline.yml` extra cron at `06:35` / `13:35` UTC |
| Status shown in the dashboard ("FB ✓" / "IG ✓" pills, cross-post summary) | `shorts_auto/dashboard.py`, `docs/index.html` |

Without the credentials below, uploads still succeed: the run log says
`Cross-post ... is waiting for Meta credentials` and nothing is queued (so old clips are
never posted by surprise when credentials are added later).

---

## 1. Owner setup — Facebook Page + Instagram (one channel at a time, Savukku first)

The pipeline machine has **no Facebook, Instagram or Meta login** (its Chromium only has
`dineshbabupj.work@gmail.com` for Google/YouTube). These account-creation steps must be done
by the **owner** in Chrome on their own PC, signed in with each channel's own account,
one channel at a time — **Savukku Vagayara first**, then **Pdoggspeaks Shorts**.

Rules for both channels:

- **Never send passwords, OTPs or verification codes in chat.** If a page asks for a phone,
  OTP, captcha, 2FA or identity check, stop and complete it yourself on your device; never
  bypass a verification challenge.
- Use **only the exact names and handles below**. If a name/username is already taken (and
  not already yours) or Meta blocks the step, **stop and tell the agent** — do not pick an
  alternative name, handle, logo or account.
- Use the channel's own identity and assets (never Dinesh / `@DineshTamilNews` branding on
  these Pages/Instagram accounts).
- After each channel, verify the Page ↔ Instagram link before moving on.

| | `savukku` | `pdoggspeaks` |
|---|---|---|
| Channel | Savukku Vagayara | Pdoggspeaks Shorts |
| Account used on Facebook/Instagram | `dineshbabupj.work@gmail.com` | `ashmusicasti@gmail.com` |
| Facebook Page exact name | **Savukku Vagayara** | **Pdoggspeaks Shorts** |
| Page profile picture | `assets/branding/savukku/avatar.png` | `assets/branding/pdoggspeaks/avatar.png` |
| Page cover photo | `assets/branding/savukku/cover-facebook-820x312.png` | `assets/branding/pdoggspeaks/cover-facebook-820x312.png` |
| Instagram username (claim only if free) | `@savukkuvagayara` | `@pdoggspeaksshorts` |
| Instagram account type | **Professional → Business** | **Professional → Business** |
| Secret suffix | `_SAVUKKU` | `_PDOGGSPEAKS` |

> Pdoggspeaks: creating its Facebook Page/Instagram with `ashmusicasti@gmail.com` is only
> for these social accounts. It does **not** change the YouTube channel's owner, OAuth
> token or the owner's decision to skip the YouTube ownership transfer; do not touch those.

### 1.1 Savukku Vagayara — Facebook Page (desktop Chrome, your own PC)

1. Open <https://www.facebook.com/> in Chrome and log in (or create a Facebook login) with
   **`dineshbabupj.work@gmail.com`**. Complete any phone/OTP/2FA prompt yourself. If Meta
   asks to switch to a personal profile, use a profile tied to this email — the Page must be
   created by this account so it stays with the channel.
2. Go to <https://www.facebook.com/pages/create> (or menu → **Pages → Create new Page**).
3. Page name: enter exactly **`Savukku Vagayara`** — no extra words, no "Dinesh", no
   "Official". If the exact name is rejected/taken, stop and tell the agent.
4. Category: choose **News & Media Website** (or *Media/News Company*). Description/bio:
   use the Savukku Vagayara YouTube channel description.
5. Click **Create Page**. When the Page opens, under **Profile picture** upload
   `assets/branding/savukku/avatar.png` from your repo checkout; under **Cover photo**
   upload `assets/branding/savukku/cover-facebook-820x312.png` (820×312; the same banner as
   YouTube).
6. Open **Page → Settings → Page setup / About**: confirm the Page name is exactly
   **Savukku Vagayara** and the category is right. Note the Page's numeric **Page ID**:
   **Page → About → Page transparency → Page ID** (or read it from the Graph API call in
   Section 2).
7. If any Meta identity/phone/OTP/captcha check appears, finish it yourself on your device;
   never paste codes or passwords in chat. Do not create a second Page.

### 1.2 Savukku Vagayara — Instagram Professional account + link

1. In the Instagram app (or <https://www.instagram.com/> on your PC), sign up/log in using
   the same account email **`dineshbabupj.work@gmail.com`**.
2. Choose username **`@savukkuvagayara`**. If it is already taken by someone else, **stop**
   — do not pick `@savukkuvagayara_…` or any other handle; tell the agent.
3. Profile photo: upload `assets/branding/savukku/avatar.png` (same as the Page/YouTube).
   Display name: **Savukku Vagayara**; bio: copy the Savukku Vagayara channel description.
4. Switch to Professional: Instagram **Settings and activity → Account type and tools →
   Switch to professional account → Business** (not Personal/Creator) → choose the
   News/Media or Publisher category. Complete any verification code yourself.
5. Link Instagram to the Facebook Page: on facebook.com open the **Savukku Vagayara** Page →
   **Settings → Linked accounts → Instagram → Connect account** → sign in as
   `@savukkuvagayara` and approve (or Meta Business Suite → **Settings → Linked
   accounts → Instagram → Add**). Complete any 2FA/confirmation yourself.
6. **Verify the link:** Page → Settings → Linked accounts lists `@savukkuvagayara`;
   Instagram → Settings → Account type shows **Professional / Business**. Later,
   `crosspost --check` must print `page_id_matches=True`, `linked=True` and
   `professional=True` for this channel (Section 4).

### 1.3 Pdoggspeaks Shorts — Facebook Page + Instagram (do after Savukku)

Do this only after Savukku's Page/Instagram are created and linked (or after reporting
Savukku blocked). Use a **separate** Facebook login and Instagram account owned by
**`ashmusicasti@gmail.com`** — never reuse Savukku's login for this Page.

1. In Chrome, log in to Facebook as **`ashmusicasti@gmail.com`** (create the login if
   needed; complete phone/OTP yourself).
2. **Pages → Create new Page** → enter the exact name **`Pdoggspeaks Shorts`**. Category:
   **Sports & Recreation / Sports** or **Media/News Company** as appropriate. If the exact
   name is taken/rejected or Meta blocks creation: **stop and tell the agent**; do not
   choose another name.
3. Profile picture: `assets/branding/pdoggspeaks/avatar.png`; cover photo:
   `assets/branding/pdoggspeaks/cover-facebook-820x312.png` (both freshly generated by
   `scripts/make_branding.py` to match the Pdoggspeaks Shorts channel). Do not use any
   Savukku or Dinesh asset.
4. Instagram: sign up/log in with the same **`ashmusicasti@gmail.com`** account; claim
   **`@pdoggspeaksshorts`** only if it is free. If taken, **stop and tell the agent** — do
   not pick another handle. Upload the same Pdoggspeaks avatar; display name
   **Pdoggspeaks Shorts**; bio copy from the channel.
5. Instagram **Settings → Account type and tools → Switch to professional account →
   Business**. Then link via the **Pdoggspeaks Shorts** Page → **Settings → Linked accounts
   → Instagram → Connect account** (or Meta Business Suite → Settings → Linked accounts).
6. **Verify the link** exactly as in 1.2 step 6. If Meta blocks any step (Page creation,
   handle claim, link), do not work around it; stop and report it.

One channel being blocked does not block the other: the pipeline keeps each channel's
Meta credentials, queue and errors separate.

---

## 2. Owner setup — Meta developer app + six long-lived Page tokens

Still **owner-only** on your own PC: the machine has no Meta login. Use the same Facebook
account(s) that manage the Pages; one Meta app can serve both channels if the app admin can
act for both Pages, otherwise create one app per channel with the same clicks. Never send
the App Secret or any token in chat, GitHub, commits or screenshots.

### 2.1 Create the Meta app (exact clicks)

1. Open <https://developers.facebook.com/apps/> in Chrome and log in with the Facebook
   account that manages the Page(s). Complete 2FA / developer registration yourself if
   prompted.
2. **Create App** → choose use case **Other** → app type **Business** → **Next**.
3. App name: e.g. `shorts-crosspost`; contact email: yours; select/create the Business
   portfolio if asked → **Create app**. Complete any captcha/password prompt yourself.
4. On the App Dashboard → **Add products**:
   - **Facebook Login for Business** → **Set up**.
   - **Instagram** → **API setup with Facebook login** → **Set up**.
5. **App Settings → Basic**: copy the **App ID** and **App Secret** (**Show**, confirm your
   password). These are used only in the one-time token exchange below.
6. **App roles → Roles** (or Business Settings → Users): make sure the Facebook account(s)
   that manage **Savukku Vagayara** and **Pdoggspeaks Shorts** have a role (Admin/Developer)
   on the app/Pages. Development mode with Standard Access is enough for posting to your
   own Pages/Instagram accounts; App Review and Business Verification are only needed to
   serve other people's accounts.

### 2.2 Obtain the three values for one channel (repeat separately for the other)

Do the following for **Savukku** first (Facebook login = `dineshbabupj.work@gmail.com`),
then repeat with **Pdoggspeaks** (`ashmusicasti@gmail.com`). Do not reuse one channel's
token for the other.

1. Open **Graph API Explorer**: <https://developers.facebook.com/tools/explorer/>.
2. Top-right: select your app (`shorts-crosspost`) → **User or Page** token → **Add a
   permission** and add all six:
   `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`,
   `instagram_content_publish`, `business_management`.
3. Click **Generate Access Token** → sign in with the channel's Facebook account → select
   the exact target Page (**Savukku Vagayara** or **Pdoggspeaks Shorts**) → **Allow**.
   Complete any 2FA/captcha yourself. Copy the short-lived **User token**.
4. Exchange it for a long-lived User token from a terminal on your own PC (the response
   contains a token — keep it private):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/oauth/access_token?grant_type=fb_exchange_token&client_id=<APP_ID>&client_secret=<APP_SECRET>&fb_exchange_token=<SHORT_LIVED_USER_TOKEN>"
   ```

5. List the Pages managed by that token and copy the matching Page's `id` and
   `access_token` (check the exact `name`; do not mix up channels):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/me/accounts?access_token=<LONG_LIVED_USER_TOKEN>"
   ```

   The Page `access_token` obtained this way from a long-lived user token is long-lived
   (it stays valid unless the user token is revoked, the password changes or the app loses
   access).
6. Get the linked Instagram professional account (its numeric ID and username):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/<PAGE_ID>?fields=instagram_business_account{id,username}&access_token=<PAGE_TOKEN>"
   ```

   Copy `instagram_business_account.id` and confirm `username` is `savukkuvagayara` /
   `pdoggspeaksshorts`. If `instagram_business_account` is absent, the Instagram account is
   not linked to this Page — go back to Section 1 and link it.
7. Sanity check the Instagram side. Current Graph API versions no longer expose the
   `account_type` field on the IG User node, so confirm instead that the account is
   linked to the Page, published, and can read its content-publishing quota (only a
   linked Professional account can):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/<IG_USER_ID>?fields=id,username,is_published&access_token=<PAGE_TOKEN>"
   curl -s "https://graph.facebook.com/v23.0/<IG_USER_ID>/content_publishing_limit?fields=quota_usage&access_token=<PAGE_TOKEN>"
   ```

   If an older Graph API version returns `account_type`, it must be `BUSINESS`,
   `CREATOR` or `MEDIA_CREATOR`.

8. Map the three values to the channel's exact machine variable names:

   | Value from Graph API | Savukku variable | Pdoggspeaks variable |
   |---|---|---|
   | Page `id` | `META_PAGE_ID_SAVUKKU` | `META_PAGE_ID_PDOGGSPEAKS` |
   | Page `access_token` | `META_PAGE_ACCESS_TOKEN_SAVUKKU` | `META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS` |
   | `instagram_business_account.id` | `META_IG_USER_ID_SAVUKKU` | `META_IG_USER_ID_PDOGGSPEAKS` |

---

## 3. Owner adds the six secrets to the cloud machine

Secrets live only in **`/data/shorts/secrets.env`** on the InstaBox machine — never in this
public repository, GitHub Actions secrets, chat or logs. Keep the file mode `600`. On the
machine (through your InstaBox access), append/replace the six lines with the real values
(never paste them in chat), either all at once or one channel's three first:

```bash
cat >> /data/shorts/secrets.env <<'EOF'
META_PAGE_ID_SAVUKKU=<savukku page id>
META_PAGE_ACCESS_TOKEN_SAVUKKU=<savukku page access token>
META_IG_USER_ID_SAVUKKU=<savukku instagram business account id>
META_PAGE_ID_PDOGGSPEAKS=<pdoggspeaks page id>
META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS=<pdoggspeaks page access token>
META_IG_USER_ID_PDOGGSPEAKS=<pdoggspeaks instagram business account id>
EOF
chmod 600 /data/shorts/secrets.env
```

If you add only one channel first, that channel becomes ready while the other continues to
show as waiting. If you run the pipeline locally on your PC instead, export the same
variable names in that shell.

---

## 4. Verify with `crosspost --check` (read-only; no post is created)

After adding the values, on the machine:

```bash
set -a; . /data/shorts/secrets.env; set +a
cd /data/shorts/repo
/data/shorts/venv/bin/python -m shorts_auto crosspost --check
# one channel only:
/data/shorts/venv/bin/python -m shorts_auto crosspost --check --channel savukku
```

(From your PC: export the six `META_*` variables in your shell and run
`python -m shorts_auto crosspost --check` in the repo.)

`crosspost --check` loops over each enabled channel **independently**, calls only
`GET /me` and `GET /{ig-user-id}` (plus the read-only `GET /{ig-user-id}/content_publishing_limit`
when the Graph API no longer exposes `account_type`) - no upload or publish - and prints one
line per channel including the variable names that channel uses. **Expected output once both
channels are set up (exit code 0):**

```
savukku: Page 'Savukku Vagayara' (1234567890) page_id_matches=True | IG @savukkuvagayara (1789...) type=PROFESSIONAL linked=True professional=True [secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU]
pdoggspeaks: Page 'Pdoggspeaks Shorts' (0987654321) page_id_matches=True | IG @pdoggspeaksshorts (1789...) type=PROFESSIONAL linked=True professional=True [secrets: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS]
```

The three pass flags mean:

- `page_id_matches=True` - `/me` with the Page token is the Page whose ID is in
  `META_PAGE_ID_<SUFFIX>` (and its name is shown).
- `linked=True` - that Page's `instagram_business_account.id` equals
  `META_IG_USER_ID_<SUFFIX>`.
- `professional=True` - the Instagram account is Professional: either the API returned
  `account_type` of `BUSINESS` / `CREATOR` / `MEDIA_CREATOR`, or (current Graph API, where
  `account_type` was removed) the account is linked to the Page and its read-only
  `content_publishing_limit` quota is returned. The latter prints `type=PROFESSIONAL`.

**Per-channel independence when one channel is missing secrets:** the check continues and
reports the other channel normally, naming only the missing channel's own variables; exit
code is `1` until every enabled channel is configured. Expected with, e.g., Pdoggspeaks
configured and Savukku missing:

```
savukku: missing secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU (channel env names: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU; set them in /data/shorts/secrets.env)
pdoggspeaks: Page 'Pdoggspeaks Shorts' (...) page_id_matches=True | IG @pdoggspeaksshorts (...) type=PROFESSIONAL linked=True professional=True [secrets: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS]
```

The same independence applies at runtime: a channel with missing/failing Meta secrets
skips only its own cross-post; its YouTube upload still succeeds and the other channel's
queue/posts are unaffected. `python -m shorts_auto check-config` shows the same state per
channel (`crosspost=ready (facebook,instagram)` vs
`crosspost=waiting for META_PAGE_ID_SAVUKKU,META_PAGE_ACCESS_TOKEN_SAVUKKU,META_IG_USER_ID_SAVUKKU`).

**Live machine state on 2026-12-19 (both channels configured and verified):**
`/data/shorts/secrets.env` (mode `600`, owner `dinesh_babu:dinesh_babu`) contains the
base keys plus all six `META_*` keys (`META_PAGE_ID_SAVUKKU`,
`META_PAGE_ACCESS_TOKEN_SAVUKKU`, `META_IG_USER_ID_SAVUKKU`,
`META_PAGE_ID_PDOGGSPEAKS`, `META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS`,
`META_IG_USER_ID_PDOGGSPEAKS`). The values live only in that file on the machine, never
in the repository or GitHub Actions secrets. `check-config` now reports both channels ready:

```
  - pdoggspeaks: source=UCDA9RcW2ftEWIh5wS6dkhJA slots=['12:00', '19:00'] cap=2/day refresh_token=set client_id=set client_secret=set crosspost=ready (facebook,instagram)
  - savukku: source=UC3MiyqRMvE5GZm8mqmbOQBg slots=['12:00', '19:00'] cap=2/day refresh_token=set client_id=set client_secret=set crosspost=ready (facebook,instagram)
```

`/data/shorts/venv/bin/python -m shorts_auto crosspost --check` verified both channels
read-only and exited `0`:

```
pdoggspeaks: Page 'Pdoggspeaks Shorts.' (1573829749136944) page_id_matches=True | IG @pdoggspeaksshorts (17841412795026973) type=PROFESSIONAL linked=True professional=True [secrets: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS]
savukku: Page 'Savukku Vagayara' (1549472184911525) page_id_matches=True | IG @savukkuvagayara (17841468600840769) type=PROFESSIONAL linked=True professional=True [secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU]
```

No Facebook or Instagram post was published by `--check`. Cross-posting activates for new
YouTube uploads only; existing uploads are not queued retroactively.

---

## 5. How the automatic posting works

1. When a Short is uploaded to YouTube (scheduled with `publishAt` = its slot), the
   pipeline queues one `crossposts` row per platform in `state/db.sqlite`, due at the
   exact YouTube publish time. Nothing is posted yet.
   Note: uploads made before cross-posting was configured are **not** queued; only new
   uploads made from then on queue cross-posts.
2. The workflow runs every 4 hours **and** at `06:35` / `13:35` UTC (5 minutes after the
   12:00 / 19:00 IST slots). At the start of each run, the pipeline calls
   `process_due_crossposts()` for every enabled channel with cross-posting on, finds
   rows whose `due_at` has passed, and publishes them:
   - **Facebook Page Reel**: `POST /{page_id}/video_reels` (start) → binary upload to
     the returned `upload_url` → `POST /{page_id}/video_reels` (finish,
     `video_state=PUBLISHED`, description). The rendered MP4 is sent directly from the
     machine; no public URL is needed.
   - **Instagram Reel**: `POST /{ig_user_id}/media` with `media_type=REELS` and a
     **public `video_url`** → poll the container until `status_code=FINISHED` →
     `POST /{ig_user_id}/media_publish`. Instagram only accepts a publicly reachable
     URL, so for the few minutes Instagram needs to download the file the machine
     serves the rendered file over a tiny HTTP server (with Range support) and
     publishes that port using the built-in `instabox-port publish <port>` tool
     (default `8791`; if it is busy a free port is chosen automatically); the port
     is unpublished immediately after processing, including when the API call fails
     so the next channel's cross-post can reuse the port.
   - **Stored token rescue:** if the machine has a long-lived **User** token in a
     `META_PAGE_ACCESS_TOKEN_*` variable instead of a Page token, the first publish
     call is rejected by Meta; the code then reads `/me/accounts`, finds the Page
     matching `META_PAGE_ID_*` (or the linked `META_IG_USER_ID_*`) and retries once
     with that Page token. `crosspost --check` performs the same resolution. This
     only works when the User token has `pages_show_list` and all Page permissions;
     otherwise regenerate the Page token with Section 2.
   - Caption = the Short's YouTube description (hook, full-video link, credit,
     AI-voice disclosure, hashtags), truncated to Instagram's 2,200-character limit.
     `crosspost.caption_suffix` can append extra text or mentions.
3. A failure is **never fatal** to the YouTube run or to the other channel. The row is
   retried on the next scheduler run, up to `crosspost.retry_limit` (default 3) attempts,
   then marked `failed`. Dashboard pills show pending / posted / failed; fix the cause and
   run:

   ```bash
   python -m shorts_auto crosspost --channel savukku --retry-failed
   ```

   `python -m shorts_auto crosspost --channel savukku` posts due rows manually without
   running the YouTube pipeline (useful for testing or after a temporary outage).
   Omit `--channel` to process all enabled channels.
4. YouTube's own per-channel daily cap (2/day) already limits cross-posts. Meta's
   limits are far higher (Instagram: 50 API-published posts per 24 h; Facebook Reels:
   30 per 24 h), so 2/day is well inside both.

### Timing note

YouTube and Facebook Reels can be scheduled natively, but Instagram's Content
Publishing API has no native scheduling: the Instagram row is posted when the due
processor runs. With the extra `06:35` / `13:35` UTC scheduler runs, that is typically
within ~5–10 minutes of the YouTube Short going public. If the machine is suspended,
the scheduler wake + a short idle run takes about a minute.

### Files must exist on the machine

Cross-posts use the rendered MP4 from `output/<channel>/<day>/`. The machine keeps
these for 45 days (`run_pipeline.sh` cleanup), which is ample for retries. A fresh
machine without the original `output/` folders cannot cross-post old rows; those rows
fail with `rendered file is missing on the machine`.

---

## 6. Configuration reference

Per channel (`channels/<name>.yaml`) or in `config.yaml` → `channel_defaults.crosspost`.
Both configured channels already contain these blocks with their own secret names:

```yaml
# channels/savukku.yaml
crosspost:
  enabled: true
  facebook:
    page_id_secret: META_PAGE_ID_SAVUKKU
    token_secret: META_PAGE_ACCESS_TOKEN_SAVUKKU
  instagram:
    user_id_secret: META_IG_USER_ID_SAVUKKU
    token_secret: META_PAGE_ACCESS_TOKEN_SAVUKKU

# channels/pdoggspeaks.yaml
crosspost:
  enabled: true
  facebook:
    page_id_secret: META_PAGE_ID_PDOGGSPEAKS
    token_secret: META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS
  instagram:
    user_id_secret: META_IG_USER_ID_PDOGGSPEAKS
    token_secret: META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS
```

Full available keys (defaults come from `config.yaml` → `channel_defaults.crosspost`):

```yaml
crosspost:
  enabled: true                  # default false
  platforms: [facebook, instagram]
  retry_limit: 3
  caption_suffix: ""             # optional text appended to the caption
  facebook:
    page_id_secret: META_PAGE_ID_SAVUKKU          # override per channel
    token_secret: META_PAGE_ACCESS_TOKEN_SAVUKKU  # override per channel
    graph_version: v23.0
  instagram:
    user_id_secret: META_IG_USER_ID_SAVUKKU       # override per channel
    token_secret: META_PAGE_ACCESS_TOKEN_SAVUKKU  # override per channel
    share_to_feed: true          # also show the Reel in the main Instagram feed
    graph_version: v23.0
```

- Platforms can be limited to `[facebook]` or `[instagram]` per channel.
- `crosspost.*_secret` keys are **environment variable names**, not the values. The code
  resolves each channel's names via `_secret_name(channel, platform, key, default)` for
  `required_secrets`, `missing_secrets`, `verify_credentials` and `_process_one`; the
  fallback defaults in `config.yaml` (`META_PAGE_ID`, `META_PAGE_ACCESS_TOKEN`,
  `META_IG_USER_ID`) are used only by a channel that does not set its own names.
- `graph_version` pins the Graph API version (`v23.0` at the time of writing). Bump it
  if Meta retires the version; if unset, `v23.0` is used.

## 7. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `crosspost --check` line says `missing secrets: META_PAGE_ID_<SUFFIX>, ...` | That channel's three values are absent from the shell/`/data/shorts/secrets.env`; names not values are shown. Add them and re-run (the runner sources the file at the start of every run). The other channel is unaffected. |
| `check-config` says `crosspost=waiting for META_PAGE_ID_<SUFFIX>,...` | Same as above, for that channel. Never put Meta values in GitHub Actions secrets; they belong only in `/data/shorts/secrets.env`. |
| `Invalid OAuth access token` / code `190` | Page token revoked, password changed, app secret reset or a user token was used instead of a Page token. Repeat Section 2 for that channel and update its `META_PAGE_ACCESS_TOKEN_<SUFFIX>`. |
| Code `10` / `200` (`Cannot call API for app ... on behalf of user ...` / `Application does not have permission`) | App is missing a product (add *Facebook Login for Business* and *Instagram → API setup with Facebook login*), the Facebook user has no role on the app, or the login did not grant all six permissions. Confirm the user is an App Admin/Developer/Tester, regenerate the **Page** token in Graph API Explorer with all six permissions and update that channel's `META_PAGE_ACCESS_TOKEN_<SUFFIX>`. A stored User token is exchanged automatically only when it has `pages_show_list` + Page permissions. |
| `Any of the pages_read_engagement, pages_manage_metadata, ... must be granted before impersonating a user's page` (`code=190`) | The stored token is a User token without Page permissions, or a revoked/expired Page token. Regenerate the Page token per Section 2 (do not paste a User token) and update `META_PAGE_ACCESS_TOKEN_<SUFFIX>`. |
| `could not listen on port 8791` | A previous failed Instagram attempt could leak the temporary media server. Current code always stops it and falls back to a free port; if it still appears, run `instabox-port unpublish 8791` on the machine and retry. |
| Code `100` invalid Page/IG ID | That channel's `META_PAGE_ID_<SUFFIX>` / `META_IG_USER_ID_<SUFFIX>` mismatch. Run `crosspost --check`; `page_id_matches=False` means the token's `/me` Page does not match the configured Page ID. |
| IG container status `ERROR` / `EXPIRED` | Instagram could not download/process the video. Check that the machine has `instabox-port` (`instabox port setup <machine>` installs it), the file plays, and the public URL was reachable; then `--retry-failed`. |
| IG status `PERSONAL` (or `professional=False` without a quota) in `crosspost --check` | The Instagram account is not Professional; switch it and link the Page (Section 1), then regenerate the token. |
| `linked=False` in `crosspost --check` | The Instagram account is not linked to the matching Facebook Page. Link via Page Settings → Linked accounts → Instagram, then re-run `crosspost --check`. |
| Row stays `pending` | The slot has not arrived yet, or the scheduler has not run (check the Actions tab). Rows post at the first run after `due_at`. |
| Row `failed` | Error text is stored on the row and shown on the dashboard. Fix, then `python -m shorts_auto crosspost --channel <name> --retry-failed`. |

## 8. Security notes

- `META_PAGE_ACCESS_TOKEN_<SUFFIX>` grants posting rights to that Page and its linked
  Instagram account. Store it only in the machine secrets file (`chmod 600`), never in
  this repo, the dashboard, screenshots or chat. Rotate it by regenerating in Graph API
  Explorer (Section 2) and replacing the line in `secrets.env`.
- The public port used for Instagram exists only during the Instagram download; `stop()`
  unpublishes it even on failure. If a run crashes mid-download, the next Instagram
  cross-post unpublishes and republishes the port automatically, or falls back to a free
  port if the default is still busy; you can also run `instabox-port unpublish 8791` on
  the machine.
