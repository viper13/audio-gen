#!/usr/bin/env python3
r"""
Sync all uploaded Duoaura YouTube videos into their matching channel playlists.

Idempotent: checks existing items in each playlist and only inserts missing
videos (never adds duplicates).

Usage:
    .\.venv\Scripts\python.exe promo\sync_youtube_playlists.py --artist duoaura
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

REPO_ROOT = Path(__file__).resolve().parent.parent
SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

# Desired playlist membership per playlist key (ordered)
PLAYLIST_MEMBERSHIP = {
    "full_albums": [
        "opposites",
        "protylezhnosti",
        "hundred-voices",
        "sto-holosiv",
        "el-alma-del-arte",
        "mythical-of-sound",
        "the-whisper-of-art",
    ],
    "multilingual_electro_pop": [
        "opposites",
        "protylezhnosti",
        "el-alma-del-arte",
        "the-whisper-of-art",
    ],
    "cinematic_choir_piano": [
        "hundred-voices",
        "sto-holosiv",
        "mythical-of-sound",
    ],
    "ukrainian_originals": [
        "protylezhnosti",
        "sto-holosiv",
    ],
}


def extract_video_id(url: str) -> str:
    m = re.search(r"(?:youtu\.be/|v=)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else ""


def load_token_path(artist: str) -> Path:
    for cand in [
        REPO_ROOT / "promo" / f"config_{artist}.json",
        REPO_ROOT / "promo" / "config.json",
    ]:
        if cand.exists():
            data = json.loads(cand.read_text(encoding="utf-8"))
            yt = data.get("artists", {}).get(artist, {}).get("youtube", {})
            if yt.get("token_file"):
                return REPO_ROOT / yt["token_file"]
    return REPO_ROOT / "promo" / f"youtube_token_{artist}.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Ensure all Duoaura playlists contain the right videos.")
    parser.add_argument("--artist", default="duoaura")
    args = parser.parse_args()

    promo_cfg_path = REPO_ROOT / "albums" / "artists" / args.artist / "promo_config.json"
    promo_cfg = json.loads(promo_cfg_path.read_text(encoding="utf-8"))

    album_to_vid = {
        w["album_id"]: extract_video_id(w.get("youtube_video_url", ""))
        for w in promo_cfg.get("waves", [])
    }
    pl_ids = promo_cfg.get("platform_targets", {}).get("youtube_playlists", {})

    token_file = load_token_path(args.artist)
    if not token_file.exists():
        sys.exit(f"ERROR: Token file not found at {token_file}")
    creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_file.write_text(creds.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=creds)

    for pl_key, desired_albums in PLAYLIST_MEMBERSHIP.items():
        pl_id = pl_ids.get(pl_key, "")
        if not pl_id:
            print(f"[SKIP] {pl_key}: no playlist ID in promo_config.json")
            continue

        existing_resp = youtube.playlistItems().list(part="snippet", playlistId=pl_id, maxResults=50).execute()
        existing_vids = {
            item["snippet"]["resourceId"]["videoId"]
            for item in existing_resp.get("items", [])
        }
        added = 0
        for album_id in desired_albums:
            vid = album_to_vid.get(album_id, "")
            if not vid:
                continue
            if vid in existing_vids:
                continue
            youtube.playlistItems().insert(
                part="snippet",
                body={
                    "snippet": {
                        "playlistId": pl_id,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
            ).execute()
            existing_vids.add(vid)
            added += 1
            print(f"  + Added {album_id} ({vid}) -> {pl_key} ({pl_id})")

        print(f"[OK] {pl_key} ({pl_id}): {len(existing_vids)} videos total (added {added})")


if __name__ == "__main__":
    main()
