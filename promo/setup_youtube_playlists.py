#!/usr/bin/env python3
r"""
Create (or match existing) YouTube playlists for an artist and save their
PL... IDs into `albums/artists/<artist>/promo_config.json`.

Idempotent: if a playlist with the same title already exists on the channel,
it reuses its ID instead of creating a duplicate.

Usage:
    .\.venv\Scripts\python.exe promo\setup_youtube_playlists.py --artist duoaura
"""

from __future__ import annotations

import argparse
import json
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

PLAYLIST_SPECS = {
    "full_albums": (
        "Full Albums",
        "Complete full-album listening sessions by Duoaura — multilingual electro-pop, synthwave, art-pop & cinematic choir.",
    ),
    "multilingual_electro_pop": (
        "Multilingual Electro-Pop",
        "Dual-female-vocal electro-pop, synth-pop & dreamy synthwave across 9 languages.",
    ),
    "cinematic_choir_piano": (
        "Cinematic Choir & Piano",
        "Epic studio choir, grand piano & atmospheric neoclassical music for focus, study & deep listening.",
    ),
    "ukrainian_originals": (
        "Ukrainian Originals",
        "Original Ukrainian electro-pop, synthwave & choral music by Duoaura (Українська музика).",
    ),
}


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
    parser = argparse.ArgumentParser(description="Create YouTube playlists and save IDs to promo_config.json.")
    parser.add_argument("--artist", default="duoaura")
    parser.add_argument("--privacy", choices=["public", "unlisted", "private"], default="public")
    args = parser.parse_args()

    token_file = load_token_path(args.artist)
    if not token_file.exists():
        sys.exit(f"ERROR: Token file not found at {token_file}. Run test_youtube_access.py first.")

    creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_file.write_text(creds.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=creds)

    promo_cfg_path = REPO_ROOT / "albums" / "artists" / args.artist / "promo_config.json"
    promo_cfg = json.loads(promo_cfg_path.read_text(encoding="utf-8"))
    pl_map = promo_cfg.setdefault("platform_targets", {}).setdefault("youtube_playlists", {})

    # Fetch existing playlists to avoid duplicates
    existing: dict[str, str] = {}
    resp = youtube.playlists().list(part="snippet", mine=True, maxResults=50).execute()
    for item in resp.get("items", []):
        existing[item["snippet"]["title"].strip().lower()] = item["id"]

    for key, (title, desc) in PLAYLIST_SPECS.items():
        if key not in pl_map:
            continue
        if title.lower() in existing:
            pl_id = existing[title.lower()]
            print(f"[EXISTS]  {title} -> {pl_id}")
        else:
            created = (
                youtube.playlists()
                .insert(
                    part="snippet,status",
                    body={
                        "snippet": {"title": title, "description": desc},
                        "status": {"privacyStatus": args.privacy},
                    },
                )
                .execute()
            )
            pl_id = created["id"]
            print(f"[CREATED] {title} -> {pl_id} ({args.privacy})")
        pl_map[key] = pl_id

    promo_cfg_path.write_text(json.dumps(promo_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nUpdated {promo_cfg_path}")


if __name__ == "__main__":
    main()
