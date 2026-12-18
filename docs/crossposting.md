# Cross-posting Shorts to Facebook + Instagram

This guide sets up automatic cross-posting of every Short to a **Facebook Page Reel**
and an **Instagram Reel**, using the same rendered MP4, caption and publish slot as
YouTube. Setup is one-time; after the three Meta values are in the machine secrets file
the pipeline runs it unattended.

It is already wired in code:

| Piece | Where |
|---|---|
| Meta Graph API client, media server, queue processor | `shorts_auto/crosspost.py` |
| Queue row at upload; due rows posted before each channel run | `shorts_auto/pipeline.py`, `shorts_auto/db.py` (`crossposts` table) |
| Config defaults (`crosspost.enabled: false`, secret names, versions) | `config.yaml` → `channel_defaults.crosspost` |
| Enabled for the Dinesh channel | `channels/savukku.yaml` (`crosspost.enabled: true`) |
| Posts due cross-posts 5 minutes after each slot (12:05 / 19:05 IST) | `.github/workflows/pipeline.yml` extra cron at `06:35` / `13:35` UTC |
| Status shown in the dashboard ("FB ✓" / "IG ✓" pills, cross-post summary) | `shorts_auto/dashboard.py`, `docs/index.html` |

Without the credentials below, uploads still succeed: the run log says
`Cross-post ... is waiting for Meta credentials` and nothing is queued (so old clips
are never posted by surprise when credentials are added later).

---

## 1. One-time prerequisites

1. **Facebook Page** — the Reels are published to this Page (not to a personal
   profile). Note its numeric Page ID (Page → About → Page transparency, or from the
   Graph call in step 3).
2. **Instagram Professional account** (Business or Creator) linked to that Page:
   Instagram app → Settings → Account type → *Switch to professional account*, then
   link it in Meta Business Suite → Settings → Linked accounts → Instagram, or from
   the Page's settings → Linked accounts → Instagram. A personal IG account cannot use
   the Content Publishing API.
3. **Meta developer account** and a **Meta app**:
   - Go to <https://developers.facebook.com/apps/> → **Create App**.
   - Use type **Business** (or "Other" → Business). Name it e.g. `shorts-crosspost`.
   - In **App Dashboard → Add products**, add:
     - **Facebook Login for Business**
     - **Instagram** → *Instagram API setup with Facebook login*
   - Add your Facebook account and the Page as app **Admin/Developer** (you are the
     creator so this is automatic). The app can stay in **Development mode**: Standard
     Access is enough when the app only posts to your own Page and Instagram account.
     App Review / Business Verification is only needed to serve other people's
     accounts.
   - Copy the **App ID** and **App Secret** (App Settings → Basic → App secret →
     Show). The App Secret is used once, to exchange tokens.

## 2. Get a long-lived Page token + Instagram user ID

The quickest way is the **Graph API Explorer** (<https://developers.facebook.com/tools/explorer/>):

1. Select your app, then **Add permissions**:
   `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`,
   `instagram_basic`, `instagram_content_publish`, `business_management`.
2. Click **Generate Access Token**, sign in, select the Facebook Page, and grant the
   permissions. Copy the short-lived **User token**.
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

   You now have the three values:

   | Value | Use |
   |---|---|
   | Page `id` | `META_PAGE_ID` |
   | Page `access_token` | `META_PAGE_ACCESS_TOKEN` (used for both Facebook and Instagram calls) |
   | `instagram_business_account.id` | `META_IG_USER_ID` |

   Sanity check the Instagram side (should print `username` and
   `"account_type": "BUSINESS"` or `"CREATOR"`):

   ```bash
   curl -s "https://graph.facebook.com/v23.0/<IG_USER_ID>?fields=username,account_type&access_token=<PAGE_TOKEN>"
   ```

## 3. Add the secrets to the cloud machine

The pipeline runs on the persistent InstaBox machine, so its secrets live in
`/data/shorts/secrets.env` — **not** in this public repository and not in GitHub
Actions. Append the three lines (replace the placeholders):

```bash
# on the machine, via InstaBox exec
cat >> /data/shorts/secrets.env <<'EOF'
META_PAGE_ID=<page id>
META_PAGE_ACCESS_TOKEN=<page access token>
META_IG_USER_ID=<instagram business account id>
EOF
chmod 600 /data/shorts/secrets.env
```

Never commit these values or paste the token into logs/issues. If you run the pipeline
locally on your PC instead, set the same three environment variables in that shell.

## 4. Verify (read-only, no post is created)

```bash
# on the machine: load the secrets into this shell, then run the read-only check
set -a; . /data/shorts/secrets.env; set +a
/data/shorts/venv/bin/python -m shorts_auto crosspost --check --channel savukku
```

(From your PC: set the three `META_*` variables in the shell and run
`python -m shorts_auto crosspost --check --channel savukku` in the repo.)

Expected output:

```
savukku: Page 'Your Page' (1234567890) page_id_matches=True | IG @your_ig (1789...) type=BUSINESS linked=True professional=True
```

`crosspost --check` only calls `GET /me` and `GET /{ig-user-id}`; it does not upload or
publish anything. `python -m shorts_auto check-config` also shows
`crosspost=ready (facebook,instagram)` when everything is in place (and
`crosspost=waiting for META_PAGE_ID,...` until then).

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
3. A failure is **never fatal** to the YouTube run. The row is retried on the next
   scheduler run, up to `crosspost.retry_limit` (default 3) attempts, then marked
   `failed`. Dashboard pills show pending / posted / failed; fix the cause and run:

   ```bash
   python -m shorts_auto crosspost --channel savukku --retry-failed
   ```

   `python -m shorts_auto crosspost --channel savukku` posts due rows manually without
   running the YouTube pipeline (useful for testing or after a temporary outage).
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

Per channel (`channels/<name>.yaml`) or in `config.yaml` → `channel_defaults.crosspost`:

```yaml
crosspost:
  enabled: true                  # default false
  platforms: [facebook, instagram]
  retry_limit: 3
  caption_suffix: ""             # optional text appended to the caption
  facebook:
    page_id_secret: META_PAGE_ID
    token_secret: META_PAGE_ACCESS_TOKEN
    graph_version: v23.0
  instagram:
    user_id_secret: META_IG_USER_ID
    token_secret: META_PAGE_ACCESS_TOKEN
    share_to_feed: true          # also show the Reel in the main Instagram feed
    graph_version: v23.0
```

- Platforms can be limited to `[facebook]` or `[instagram]` per channel.
- Multiple channels can share the same `META_PAGE_ACCESS_TOKEN` value, but each
  channel's `facebook.page_id_secret` / `instagram.user_id_secret` should point to
  different Pages/IG accounts if you want separate destinations.
- `graph_version` pins the Graph API version (`v23.0` at the time of writing). Bump it
  if Meta retires the version; if unset, `v23.0` is used.

## 7. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `check-config` says `crosspost=waiting for META_PAGE_ID,...` | Secrets missing in the machine's shell/`/data/shorts/secrets.env`; add them and re-run (the runner sources the file at the start of every run). |
| `Invalid OAuth access token` / code `190` | Page token revoked, password changed, app secret reset or token was a user token instead of a Page token. Repeat step 2 and update `META_PAGE_ACCESS_TOKEN`. |
| Code `10` / `200` (`(#10) Application does not have permission`) | App is missing a product (add *Facebook Login for Business* and *Instagram → API setup with Facebook login*) or the login did not grant all six permissions; regenerate the token in Graph API Explorer with all permissions. |
| Code `100` invalid Page/IG ID | `META_PAGE_ID` / `META_IG_USER_ID` mismatch. Run `crosspost --check`. |
| IG container status `ERROR` / `EXPIRED` | Instagram could not download/process the video. Check that the machine has `instabox-port` (`instabox port setup <machine>` installs it), the file plays, and the public URL was reachable; then `--retry-failed`. |
| IG status `PERSONAL` in `crosspost --check` | The Instagram account is not Professional; switch it and link the Page, then regenerate the token. |
| Row stays `pending` | The slot has not arrived yet, or the scheduler has not run (check the Actions tab). Rows post at the first run after `due_at`. |
| Row `failed` | Error text is stored on the row and shown on the dashboard. Fix, then `python -m shorts_auto crosspost --channel <name> --retry-failed`. |

## 8. Security notes

- `META_PAGE_ACCESS_TOKEN` grants posting rights to the Page and Instagram account.
  Store it only in the machine secrets file (`chmod 600`), never in this repo, the
  dashboard, screenshots or chat. Rotate it by regenerating in Graph API Explorer
  (step 2) and replacing the line in `secrets.env`.
- The public port used for Instagram exists only during the Instagram download; `stop()`
  unpublishes it even on failure. If a run crashes mid-download, the next Instagram
  cross-post unpublishes and republishes the port automatically; you can also run
  `instabox-port unpublish 8791` on the machine.
