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

## 1. One-time prerequisites (do for EACH channel)

Use the channel's own Google/brand identity, logo and name. Do **not** put `Dinesh` or
`@DineshTamilNews` on the Facebook Page or Instagram profile.

1. **Facebook Page** — one Page per channel, named exactly as in the table above:
   - `Savukku Vagayara` — profile/logo: `assets/branding/savukku/avatar.png` (same as the
     YouTube avatar); cover: `assets/branding/savukku/cover-facebook-820x312.png` (crop of
     the same banner already on YouTube) or `banner.png`.
   - `Pdoggspeaks Shorts` — use the Pdoggspeaks Shorts channel's own logo/banner
     (`assets/branding/pdoggspeaks/` if generated; `scripts/make_branding.py` can create one).
   Note the numeric Page ID (Page → About → Page transparency, or from the Graph call in
   Section 2). Reels are published to this Page, not to a personal profile.
2. **Instagram Professional account** (Business or Creator) — one per channel, owned by
   the channel's own Google/Gmail account:
   - `@savukkuvagayara` (claim only if free) with `assets/branding/savukku/avatar.png`.
   - `@pdoggspeaksshorts` (claim only if free) with the Pdoggspeaks Shorts logo.
   Convert to Professional in the Instagram app → Settings → Account type → *Switch to
   professional account*, then **link it to the matching Facebook Page** via Facebook
   Page Settings → **Linked accounts → Instagram** (or Meta Business Suite → Settings →
   Linked accounts → Instagram). A personal IG account cannot use the Content Publishing
   API, and `crosspost --check` must report `professional=True` and `linked=True`.
3. **Meta developer app** (one app can serve both Pages if the same Meta admin manages both):
   - Go to <https://developers.facebook.com/apps/> → **Create App** → type **Business**
     (or "Other" → Business). Name it e.g. `shorts-crosspost`.
   - In **App Dashboard → Add products**, add:
     - **Facebook Login for Business**
     - **Instagram** → *Instagram API setup with Facebook login*
   - Add your Facebook account and both Pages as app **Admin/Developer**. Development mode
     with Standard Access is enough when the app only posts to your own Pages/IG accounts.
     App Review / Business Verification is only needed to serve other people's accounts.
   - Copy the **App ID** and **App Secret** (App Settings → Basic → App secret → Show). The
     App Secret is used once to exchange tokens.

> Current machine status (2026-12-18): no `META_*` values exist in
> `/data/shorts/secrets.env` yet, and the machine Chromium has no logged-in
> Facebook/Instagram/Meta session (only Google). Creating the Pages/IG accounts,
> accepting any login/OTP/captcha/confirmation prompts, and generating the tokens are owner
> actions; do them yourself on your own device (the temporary noVNC desktop used for the
> Google verification has been unpublished and stopped). Never share passwords or OTPs in
> chat, and never bypass a verification challenge. Then add the six values in Section 3.

## 2. Get a long-lived Page token + Instagram user ID (per channel)

The quickest way is the **Graph API Explorer** (<https://developers.facebook.com/tools/explorer/>):

1. Select your app, then **Add permissions**:
   `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`,
   `instagram_basic`, `instagram_content_publish`, `business_management`.
2. Click **Generate Access Token**, sign in, select the target **Facebook Page** (repeat
   separately for Savukku Vagayara and Pdoggspeaks Shorts), and grant the permissions.
   Copy the short-lived **User token**.
3. Exchange it for a long-lived user token (60 days) and then get the Page token
   (a long-lived Page token obtained this way does not expire unless the user token is
   revoked, the password changes or the app loses access):

   ```bash
   # long-lived user token
   curl -s "https://graph.facebook.com/v23.0/oauth/access_token?grant_type=fb_exchange_token&client_id=<APP_ID>&client_secret=<APP_SECRET>&fb_exchange_token=<SHORT_LIVED_USER_TOKEN>"

   # pages you manage -> the Page's "id" and "access_token"
   curl -s "https://graph.facebook.com/v23.0/me/accounts?access_token=<LONG_LIVED_USER_TOKEN>"

   # linked Instagram professional account
   curl -s "https://graph.facebook.com/v23.0/<PAGE_ID>?fields=instagram_business_account{id,username}&access_token=<PAGE_TOKEN>"
   ```

   You now have the three values for that channel (use the matching suffix from the top
   table: `_SAVUKKU` or `_PDOGGSPEAKS`):

   | Value | Use |
   |---|---|
   | Page `id` | `META_PAGE_ID_<SUFFIX>` |
   | Page `access_token` | `META_PAGE_ACCESS_TOKEN_<SUFFIX>` (used for both Facebook and Instagram calls) |
   | `instagram_business_account.id` | `META_IG_USER_ID_<SUFFIX>` |

   Sanity check the Instagram side (should print `username` and
   `"account_type": "BUSINESS"` or `"CREATOR"`):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/<IG_USER_ID>?fields=username,account_type&access_token=<PAGE_TOKEN>"
   ```

   Repeat for the other channel — do not reuse one channel's Page token for the other.

## 3. Add the six secrets to the cloud machine

The pipeline runs on the persistent InstaBox machine, so its secrets live in
`/data/shorts/secrets.env` — **not** in this public repository and not in GitHub Actions.
Keep the file mode `600`. Append the six lines (replace placeholders; never commit or paste
values into logs/issues/chat):

```bash
# on the machine, via InstaBox exec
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

You can add one channel's three values first; that channel becomes ready while the other
continues to show as waiting. If you run the pipeline locally on your PC instead, set the
same variables in that shell.

## 4. Verify (read-only, no post is created)

```bash
# on the machine: load the secrets into this shell, then run the read-only check
set -a; . /data/shorts/secrets.env; set +a
cd /data/shorts/repo
/data/shorts/venv/bin/python -m shorts_auto crosspost --check
# one channel only:
/data/shorts/venv/bin/python -m shorts_auto crosspost --check --channel savukku
```

(From your PC: set the six `META_*` variables in the shell and run
`python -m shorts_auto crosspost --check` in the repo.)

`crosspost --check` loops each enabled channel independently and prints one line per
channel, including the secret names that channel uses. Expected output once both are set up:

```
savukku: Page 'Savukku Vagayara' (1234567890) page_id_matches=True | IG @savukkuvagayara (1789...) type=BUSINESS linked=True professional=True [secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU]
pdoggspeaks: Page 'Pdoggspeaks Shorts' (0987654321) page_id_matches=True | IG @pdoggspeaksshorts (1789...) type=BUSINESS linked=True professional=True [secrets: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS]
```

When one channel is not configured yet, its line names only its own missing variables and
the other channel is still checked and reported:

```
savukku: missing secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU (channel env names: ...; set them in /data/shorts/secrets.env)
pdoggspeaks: Page 'Pdoggspeaks Shorts' (...) page_id_matches=True | IG @pdoggspeaksshorts (...) type=BUSINESS linked=True professional=True [secrets: ...]
```

**Machine verification on 2026-12-18 (before owner adds any Meta values).**
`/data/shorts/secrets.env` contains only `OPENCODE_API_KEY`, `GEMINI_API_KEY`,
`YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN_PDOGGSPEAKS` and
`YT_REFRESH_TOKEN_SAVUKKU` — no `META_*` keys. `check-config` shows each channel's own
waiting list independently:

```
  - pdoggspeaks: source=UCDA9RcW2ftEWIh5wS6dkhJA slots=['12:00', '19:00'] cap=2/day refresh_token=set client_id=set client_secret=set crosspost=waiting for META_PAGE_ID_PDOGGSPEAKS,META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS,META_IG_USER_ID_PDOGGSPEAKS
  - savukku: source=UC3MiyqRMvE5GZm8mqmbOQBg slots=['12:00', '19:00'] cap=2/day refresh_token=set client_id=set client_secret=set crosspost=waiting for META_PAGE_ID_SAVUKKU,META_PAGE_ACCESS_TOKEN_SAVUKKU,META_IG_USER_ID_SAVUKKU
```

`/data/shorts/venv/bin/python -m shorts_auto crosspost --check` checks both channels
independently even though both are missing values, and reports only each channel's own
three variable names:

```
pdoggspeaks: missing secrets: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS (channel env names: META_PAGE_ID_PDOGGSPEAKS, META_PAGE_ACCESS_TOKEN_PDOGGSPEAKS, META_IG_USER_ID_PDOGGSPEAKS; set them in /data/shorts/secrets.env)
savukku: missing secrets: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU (channel env names: META_PAGE_ID_SAVUKKU, META_PAGE_ACCESS_TOKEN_SAVUKKU, META_IG_USER_ID_SAVUKKU; set them in /data/shorts/secrets.env)
```

Both `--channel savukku` and `--channel pdoggspeaks` also report their own names alone; the
exit code is `1` until each channel's values are added. No `META_*` secret was present and
no Facebook/Instagram post or credential change was made.

The command exits `1` if any enabled channel is missing secrets, fails the Graph check, or
reports `page_id_matches=False`, `professional=False`, or `linked=False`. It only calls
`GET /me` and `GET /{ig-user-id}`; it does not upload or publish anything.
`python -m shorts_auto check-config` also shows each channel's status, e.g.
`crosspost=ready (facebook,instagram)` once all three values for that channel are set, or
`crosspost=waiting for META_PAGE_ID_SAVUKKU,META_PAGE_ACCESS_TOKEN_SAVUKKU,META_IG_USER_ID_SAVUKKU`
until then. A missing token for one channel does not change the other channel's status.
The dashboard (`docs/data.json` + `docs/index.html`) shows the same per-channel
`missing_secrets` list and `ready` flag.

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
     publishes that port using the built-in `instabox-port publish 8791` tool; the port
     is unpublished immediately after processing.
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
| Code `10` / `200` (`(#10) Application does not have permission`) | App is missing a product (add *Facebook Login for Business* and *Instagram → API setup with Facebook login*) or the login did not grant all six permissions; regenerate the token in Graph API Explorer with all permissions. |
| Code `100` invalid Page/IG ID | That channel's `META_PAGE_ID_<SUFFIX>` / `META_IG_USER_ID_<SUFFIX>` mismatch. Run `crosspost --check`; `page_id_matches=False` means the token's `/me` Page does not match the configured Page ID. |
| IG container status `ERROR` / `EXPIRED` | Instagram could not download/process the video. Check that the machine has `instabox-port` (`instabox port setup <machine>` installs it), the file plays, and the public URL was reachable; then `--retry-failed`. |
| IG status `PERSONAL` in `crosspost --check`, `professional=False` | The Instagram account is not Professional; switch it and link the Page (Section 1), then regenerate the token. |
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
  cross-post unpublishes and republishes the port automatically; you can also run
  `instabox-port unpublish 8791` on the machine.
