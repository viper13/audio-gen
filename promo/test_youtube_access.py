#!/usr/bin/env python3
r"""
Test YouTube Data API v3 access for an artist channel.

Authenticates via OAuth 2.0 (opens a local browser tab on first run),
saves the refresh token to the configured token_file (gitignored),
and prints the authenticated channel info + existing playlists.

Usage:
    .\.venv\Scripts\python.exe promo\test_youtube_access.py --artist duoaura
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

REPO_ROOT = Path(__file__).resolve().parent.parent
SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def load_artist_secret_config(artist: str) -> dict:
    for cand in [
        REPO_ROOT / "promo" / f"config_{artist}.json",
        REPO_ROOT / "promo" / "config.json",
    ]:
        if cand.exists():
            data = json.loads(cand.read_text(encoding="utf-8"))
            if "artists" in data and artist in data["artists"]:
                return data["artists"][artist]
            return data
    sys.exit(f"ERROR: No promo/config_{artist}.json or promo/config.json found.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify YouTube Data API v3 OAuth access.")
    parser.add_argument("--artist", default="duoaura", help="Artist slug (default: duoaura)")
    args = parser.parse_args()

    yt_cfg = load_artist_secret_config(args.artist).get("youtube", {})
    client_secrets = REPO_ROOT / yt_cfg.get("client_secrets_file", "promo/client_secrets.json")
    token_file = REPO_ROOT / yt_cfg.get("token_file", f"promo/youtube_token_{args.artist}.json")

    if not client_secrets.exists():
        sys.exit(f"ERROR: Client secrets JSON not found at: {client_secrets}")

    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            print("Opening browser for Google OAuth login (select your Duoaura YouTube channel)...")
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True)
        token_file.write_text(creds.to_json(), encoding="utf-8")
        print(f"Saved OAuth token to: {token_file}")

    youtube = build("youtube", "v3", credentials=creds)

    ch_resp = youtube.channels().list(part="snippet,statistics", mine=True).execute()
    items = ch_resp.get("items", [])
    if not items:
        print("Authenticated successfully, but no YouTube channel was returned for this account.")
        return

    ch = items[0]
    snip = ch.get("snippet", {})
    stats = ch.get("statistics", {})
    print("\n=== YouTube Channel Access OK ===")
    print(f"Title       : {snip.get('title')}")
    print(f"Handle      : {snip.get('customUrl', '(none)')}")
    print(f"Channel ID  : {ch.get('id')}")
    print(f"Subscribers : {stats.get('subscriberCount', '0')}")
    print(f"Videos      : {stats.get('videoCount', '0')}")

    pl_resp = youtube.playlists().list(part="snippet,contentDetails", mine=True, maxResults=25).execute()
    playlists = pl_resp.get("items", [])
    print(f"\nPlaylists ({len(playlists)}):")
    for pl in playlists:
        print(f"  - {pl['snippet']['title']}  ->  {pl['id']} ({pl['contentDetails']['itemCount']} items)")


if __name__ == "__main__":
    main()
