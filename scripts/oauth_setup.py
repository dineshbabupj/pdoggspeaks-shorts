#!/usr/bin/env python3
"""One-time OAuth helper (run on the owner's laptop, never in CI).

Opens a browser, asks the owner to sign in with the Shorts channel's Google
account, and prints the refresh token to paste into GitHub Secrets under the
channel's `refresh_token_secret` name (e.g. YT_REFRESH_TOKEN_PDOGGSPEAKS).

Usage:
  python scripts/oauth_setup.py --client-secrets path/to/client_secret.json
  python scripts/oauth_setup.py --client-secrets ... --channel pdoggspeaks

Requires a Google Cloud project with the YouTube Data API v3 enabled and an
OAuth client of type "Desktop app". The consent screen must list the signing-in
account as a test user (or the app must be published).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_auto.config import load_config  # noqa: E402
from shorts_auto.youtube_api import SCOPES  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Get a YouTube OAuth refresh token for one Shorts channel")
    ap.add_argument("--client-secrets", default=None, help="Path to the OAuth desktop client JSON downloaded from Google Cloud")
    ap.add_argument("--channel", default=None, help="Channel name in channels/*.yaml (uses its secret names)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="Print the URL instead of opening a browser")
    args = ap.parse_args()

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except Exception:
        print("Install google-auth-oauthlib first: pip install google-auth-oauthlib")
        return 1

    app = load_config(ROOT)
    ch = app.channels.get(args.channel) if args.channel else None
    if args.channel and ch is None:
        print(f"Unknown channel '{args.channel}'. Known: {', '.join(app.channels)}")
        return 1
    token_secret_name = ch.get_path("destination.refresh_token_secret") if ch else "YT_REFRESH_TOKEN_<CHANNEL>"
    client_id_name = (ch.get_path("destination.client_id_secret") if ch else "YT_CLIENT_ID") or "YT_CLIENT_ID"

    if args.client_secrets:
        flow = InstalledAppFlow.from_client_secrets_file(args.client_secrets, scopes=SCOPES)
    else:
        client_id = os.environ.get(str(client_id_name), "")
        client_secret = os.environ.get("YT_CLIENT_SECRET", "")
        if not client_id or not client_secret:
            print(f"Pass --client-secrets client_secret.json, or set {client_id_name} and YT_CLIENT_SECRET.")
            return 1
        flow = InstalledAppFlow.from_client_config(
            {"installed": {
                "client_id": client_id, "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }},
            scopes=SCOPES,
        )
    flow.run_local_server(port=args.port, prompt="consent", access_type="offline", open_browser=not args.no_browser)
    creds = flow.credentials
    if not creds.refresh_token:
        print("No refresh token returned. Remove the app's access at https://myaccount.google.com/permissions and retry with prompt=consent.")
        return 1
    print("\n=== OAuth complete ===")
    print(f"Refresh token obtained for scopes: {', '.join(SCOPES)}")
    print("\nAdd these GitHub Actions secrets (Settings -> Secrets and variables -> Actions):")
    print(f"  {token_secret_name} = {creds.refresh_token}")
    print(f"  {client_id_name} = {creds.client_id}")
    print("  YT_CLIENT_SECRET = <the client secret from Google Cloud>")
    print("\nKeep the refresh token private. Re-run this script if Google revokes it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
