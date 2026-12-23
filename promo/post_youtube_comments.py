#!/usr/bin/env python3
r"""
Post tailored top-level engagement comments on every uploaded Duoaura YouTube video.

Idempotent: checks existing top-level comments on each video and skips if the
channel has already commented. (Note: YouTube Data API v3 does not expose a
"pin comment" endpoint, so click "Pin" on each posted comment in YouTube Studio.)

Usage:
    .\.venv\Scripts\python.exe promo\post_youtube_comments.py --artist duoaura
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
from googleapiclient.errors import HttpError

REPO_ROOT = Path(__file__).resolve().parent.parent
SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

ALBUM_COMMENTS = {
    "opposites": (
        "Which language pair or opposite hit you the hardest — EN+FR, EN+ES, EN+JP, or EN+DE? "
        "Drop your favorite timestamp below 👇🎧\n"
        "Stream Opposites on Spotify, Apple Music & more: {smart_link}"
    ),
    "protylezhnosti": (
        "Яка пісня або мовна пара (UA + IT / ES / PL / EN) сподобалась найбільше? "
        "Напишіть таймкод у коментарях 👇🎧\n"
        "Слухати «Протилежності» на Spotify, Apple Music та ін.: {smart_link}"
    ),
    "hundred-voices": (
        "Which choir & grand piano moment gave you the biggest chills? "
        "Comment your favorite timestamp below 👇🎹✨\n"
        "Stream Hundred Voices on Spotify, Apple Music & more: {smart_link}"
    ),
    "sto-holosiv": (
        "Який момент хору та роялю пробрав до мурах найбільше? "
        "Залишайте улюблений таймкод у коментарях 👇🎹✨\n"
        "Слухати «Сто Голосів» на Spotify, Apple Music та ін.: {smart_link}"
    ),
    "el-alma-del-arte": (
        "¿Qué canción de «El Alma del Arte» te atrapó primero? "
        "Deja tu minuto favorito en los comentarios 👇🎨🎧\n"
        "Escucha el álbum en Spotify, Apple Music y más: {smart_link}"
    ),
    "mythical-of-sound": (
        "Which acoustic chamber piece resonated with you the most — harp, strings, flute, or cello? "
        "Share your favorite timestamp below 👇🎻✨\n"
        "Stream Mythical of Sound on Spotify, Apple Music & more: {smart_link}"
    ),
    "the-whisper-of-art": (
        "From Chiaroscuro to Kintsugi — which musical painting spoke to you the most? "
        "Comment your favorite timestamp below 👇🖼️🎧\n"
        "Stream The Whisper of Art on Spotify, Apple Music & more: {smart_link}"
    ),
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
    parser = argparse.ArgumentParser(description="Post engagement comments on all uploaded artist YouTube videos.")
    parser.add_argument("--artist", default="duoaura")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    promo_cfg_path = REPO_ROOT / "albums" / "artists" / args.artist / "promo_config.json"
    promo_cfg = json.loads(promo_cfg_path.read_text(encoding="utf-8"))
    smart_link = promo_cfg.get("branding", {}).get("smart_link", "https://ffm.bio/3z40lmd")
    channel_id = promo_cfg.get("streaming_links", {}).get("youtube_channel_id", "")
    fallback_tpl = promo_cfg.get("defaults", {}).get(
        "pinned_comment_template",
        "Which track is your favorite? Comment the timestamp 👇 Stream everywhere: {smart_link}",
    )

    youtube = None
    if not args.dry_run:
        token_file = load_token_path(args.artist)
        if not token_file.exists():
            sys.exit(f"ERROR: Token file not found at {token_file}")
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_file.write_text(creds.to_json(), encoding="utf-8")
        youtube = build("youtube", "v3", credentials=creds)

    for w in promo_cfg.get("waves", []):
        album_id = w["album_id"]
        url = w.get("youtube_video_url", "").strip()
        vid = extract_video_id(url)
        if not vid:
            print(f"[SKIP] {album_id}: no youtube_video_url")
            continue

        comment_text = ALBUM_COMMENTS.get(album_id, fallback_tpl).format(smart_link=smart_link)
        if args.dry_run:
            print(f"\n[DRY RUN] {album_id} ({vid}):\n{comment_text}")
            continue

        assert youtube is not None
        # Check if our channel already posted a top-level comment
        try:
            existing = youtube.commentThreads().list(part="snippet", videoId=vid, maxResults=20).execute()
            already = any(
                item["snippet"]["topLevelComment"]["snippet"].get("authorChannelId", {}).get("value") == channel_id
                for item in existing.get("items", [])
            )
            if already:
                print(f"[EXISTS] {album_id} ({vid}): channel comment already posted")
                continue
        except HttpError as err:
            print(f"[WARN]   {album_id} ({vid}): could not read comments ({err.resp.status} — video may still be Private)")
            continue

        try:
            youtube.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": vid,
                        "topLevelComment": {"snippet": {"textOriginal": comment_text}},
                    }
                },
            ).execute()
            print(f"[POSTED] {album_id} ({vid}) -> https://youtu.be/{vid}")
        except HttpError as err:
            print(f"[ERROR]  {album_id} ({vid}): {err.resp.status} {err.error_details}")

    print("\nNote: YouTube Data API v3 cannot pin comments — click the 3 dots -> 'Pin' on each comment in YouTube Studio.")


if __name__ == "__main__":
    main()
