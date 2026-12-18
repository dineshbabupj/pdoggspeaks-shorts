# Pdoggspeaks Shorts ownership handoff

Channel: **Pdoggspeaks Shorts** — `UCyW8Dh8yICriRekbwvBGjqg`, handle
`@pdoggspeaksshorts`, joined **2020-03-03**, country `IN`, default language `en`.
As of 2026-12-18 it has 2 public Shorts, 1 subscriber and 4 lifetime views.

## Current owner account and type (verified 2026-12-18)

- The machine's OAuth refresh token `YT_REFRESH_TOKEN_PDOGGSPEAKS` still works and
  `channels.list(mine=true)` returns only this channel, so the token's Google Account is
  an owner/manager of Pdoggspeaks Shorts.
- The Google Account signed into the machine Chromium,
  `dineshbabupj.work@gmail.com`, is **not** the owner or a manager: YouTube Studio shows
  *"Oops, you don't have permission to view this page"* for this channel, and
  `myaccount.google.com/brandaccounts` shows no pending invitations for that account.
- Therefore the channel is held by a **different Google Account**. Whether that login is a
  personal Google Account or a Brand Account can only be confirmed by the current owner in
  YouTube Studio → **Settings → Permissions** (the Data API does not expose owner email or
  account type). The channel itself is a normal YouTube channel created in March 2020; it
  is not a brand account under `dineshbabupj.work@gmail.com`.
- The token has only YouTube scopes, so it cannot read the owner's email address. No
  password, OTP, cookie or token is recorded in this repository or document.

## Owner action: transfer to `ashmusicasti@gmail.com`

Do this from a browser signed in as the **current owner** of Pdoggspeaks Shorts. Never ask
for or share a password or OTP in chat, and never bypass a verification challenge.

1. **Find the current owner login.** It is the Google Account that was used when the
   channel joined on 2020-03-03 (check old browsers/devices and the password manager). It is
   not `dineshbabupj.work@gmail.com`.
2. Sign in at <https://studio.youtube.com> and select **Pdoggspeaks Shorts**
   (`UCyW8Dh8yICriRekbwvBGjqg`).
3. Open **Settings → Permissions → Invite people**.
4. Enter `ashmusicasti@gmail.com`, choose role **Owner**, and send the invitation.
5. Sign in as `ashmusicasti@gmail.com`, open the invitation email (or
   <https://studio.youtube.com>), accept it, and confirm the channel appears with role
   **Owner** in **Settings → Permissions**.
6. **Only after** step 5 is verified, the old owner may be removed if desired. Do **not**
   delete the old Gmail account, do not change its password/2FA, and never remove the last
   owner (YouTube requires at least one owner).
7. Re-run OAuth as `ashmusicasti@gmail.com` on a trusted machine:

   ```bash
   python scripts/oauth_setup.py --client-secrets path\to\client_secret_xxx.json --channel pdoggspeaks
   ```

   Put the new value only in `/data/shorts/secrets.env` as
   `YT_REFRESH_TOKEN_PDOGGSPEAKS`, keep the file `chmod 600`, and never commit or paste the
   token.
8. Verify on the machine:

   ```bash
   set -a; . /data/shorts/secrets.env; set +a
   cd /data/shorts/repo
   /data/shorts/venv/bin/python -m shorts_auto check-config
   /data/shorts/venv/bin/python -m shorts_auto run --channel pdoggspeaks --dry-run
   ```

   Optionally sign the machine Chromium into `ashmusicasti@gmail.com` so Studio shows the
   channel. The machine currently has only the `dineshbabupj.work@gmail.com` Google session.

## Status

- **Pending owner action:** invite/accept `ashmusicasti@gmail.com` as Owner and confirm the
  role. Until then, the existing `YT_REFRESH_TOKEN_PDOGGSPEAKS` keeps the pipeline working,
  but ownership is still with the old Google Account.
- **Do not** create a replacement channel or re-upload the two existing Shorts; the channel
  ID and public URLs must stay unchanged.
