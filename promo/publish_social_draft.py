#!/usr/bin/env python3
"""
DRAFT: Multi-Platform Social Publisher (Pinterest API v5, X API v2, Meta Graph API, Postiz Aggregator)

Generates release-day ("OUT NOW"), cover-reveal, and poll payloads directly from
`albums/release/<album-id>/release.json` and executes them (or previews with --dry-run).

Prerequisites (only when running without --dry-run):
    pip install requests requests-oauthlib
    Copy `promo/config.example.json` -> `promo/config.json` and fill in tokens.

Usage:
    # Preview all generated social payloads (no network calls):
    .\\.venv\\Scripts\\python.exe promo\\publish_social_draft.py --album hundred-voices --stage release-day --targets pinterest x aggregator --dry-run

    # Publish a Pin to Pinterest API v5 (requires public cover URL or base64 image):
    .\\.venv\\Scripts\\python.exe promo\\publish_social_draft.py --album hundred-voices --stage release-day --targets pinterest --youtube-url "https://youtu.be/XXXX"
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_config() -> dict[str, Any]:
    cfg_path = REPO_ROOT / "promo" / "config.json"
    if cfg_path.exists():
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    return json.loads((REPO_ROOT / "promo" / "config.example.json").read_text(encoding="utf-8"))


def load_album(album_id: str) -> dict[str, Any]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from generate_youtube_album_video import load_album_metadata

    return load_album_metadata(album_id)


def find_cover(album_id: str, artist_slug: str) -> Path | None:
    album_dir = REPO_ROOT / "albums" / "release" / album_id
    for pat in ["*_1024x1024.png", "*_2400x2400.png", "*_3000x3000.png", "cover.*"]:
        matches = sorted(album_dir.glob(pat))
        if matches:
            return matches[0]
    artist_dir = REPO_ROOT / "albums" / "artists" / artist_slug
    matches = sorted(artist_dir.glob(f"{artist_slug}_icon_1024x1024.png"))
    return matches[0] if matches else None


def build_copy(album: dict[str, Any], stage: str, smart_link: str, youtube_url: str) -> dict[str, Any]:
    artist = album["artist"]
    title = album["title"]
    langs = " · ".join(album.get("languages", []))
    styles = " ".join(f"#{s.replace(' ', '').replace('-', '')}" for s in album.get("styles", [])[:3])
    tracks = album.get("tracks", [])
    track_preview = "\n".join(f"{t['track_num']:02d}. {t['title']}" for t in tracks[:6])
    if len(tracks) > 6:
        track_preview += f"\n... (+{len(tracks) - 6} more)"

    if stage == "cover-reveal":
        caption = (
            f"Cover reveal: {artist} — {title}\n"
            f"{len(tracks)} tracks ({langs}). Dropping in 7 days.\n\n"
            f"Pre-save: {smart_link}\n{styles} #NewMusic"
        )
        x_thread = [caption]
    elif stage == "poll":
        top4 = [t["title"][:25] for t in tracks[:4]]
        caption = f"Which track from {title} hit you the hardest? 🎧"
        return {
            "caption": caption,
            "x_poll": {"text": caption, "poll": {"options": top4, "duration_minutes": 1440}},
            "pinterest_title": f"{artist} – {title} | Favorite Track",
        }
    else:  # release-day
        caption = (
            f"OUT NOW: {artist} — {title} 🎧\n"
            f"{album.get('concept', '')}\n\n"
            f"Stream everywhere: {smart_link}\n"
            + (f"Full Album on YouTube: {youtube_url}\n" if youtube_url else "")
            + f"\n{styles} #FullAlbum #NewAlbum"
        )
        x_thread = [
            f"OUT NOW: {artist} — {title} 🎧\n"
            f"{len(tracks)} tracks across {langs}.\n\n"
            f"Stream: {smart_link}"
            + (f"\nFull Album Video: {youtube_url}" if youtube_url else ""),
            f"Tracklist for {title}:\n{track_preview}",
        ]

    return {
        "caption": caption,
        "x_thread": x_thread,
        "pinterest_title": f"{artist} – {title} (Full Album) | {langs}",
    }


def publish_pinterest(cfg: dict[str, Any], copy: dict[str, Any], cover_path: Path | None, link: str, dry_run: bool) -> None:
    payload: dict[str, Any] = {
        "board_id": cfg.get("board_id", "<BOARD_ID>"),
        "title": copy["pinterest_title"][:100],
        "description": copy["caption"][:500],
        "link": link,
        "media_source": {
            "source_type": "image_base64",
            "content_type": "image/png",
            "data": "<BASE64_IMAGE>" if dry_run else "",
        },
    }
    if dry_run:
        print("\n--- [DRY RUN] Pinterest API v5 (POST https://api.pinterest.com/v5/pins) ---")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    import requests

    if not cover_path or not cover_path.exists():
        sys.exit("ERROR: Cover image required for Pinterest Pin.")
    payload["media_source"]["data"] = base64.b64encode(cover_path.read_bytes()).decode("ascii")
    resp = requests.post(
        "https://api.pinterest.com/v5/pins",
        headers={"Authorization": f"Bearer {cfg['access_token']}", "Content-Type": "application/json"},
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    print(f"[Pinterest] Published Pin ID: {resp.json().get('id')}")


def publish_x(cfg: dict[str, Any], copy: dict[str, Any], dry_run: bool) -> None:
    if "x_poll" in copy:
        payloads = [copy["x_poll"]]
    else:
        payloads = [{"text": t[:280]} for t in copy["x_thread"]]

    if dry_run:
        print("\n--- [DRY RUN] X API v2 (POST https://api.twitter.com/2/tweets) ---")
        print(json.dumps(payloads, indent=2, ensure_ascii=False))
        return

    from requests_oauthlib import OAuth1Session

    oauth = OAuth1Session(
        cfg["api_key"],
        client_secret=cfg["api_secret"],
        resource_owner_key=cfg["access_token"],
        resource_owner_secret=cfg["access_token_secret"],
    )
    prev_id = None
    for idx, p in enumerate(payloads):
        body = dict(p)
        if prev_id:
            body["reply"] = {"in_reply_to_tweet_id": prev_id}
        resp = oauth.post("https://api.twitter.com/2/tweets", json=body, timeout=30)
        resp.raise_for_status()
        prev_id = resp.json()["data"]["id"]
        print(f"[X] Posted tweet {idx + 1}/{len(payloads)} (id={prev_id})")


def publish_aggregator(cfg: dict[str, Any], copy: dict[str, Any], schedule_iso: str | None, dry_run: bool) -> None:
    """Single-API draft for Postiz (or similar unified social scheduler)."""
    payload = {
        "type": "schedule" if schedule_iso else "now",
        "date": schedule_iso,
        "posts": [
            {
                "integration": {"id": iid},
                "value": [{"content": copy["caption"]}],
            }
            for iid in (cfg.get("integration_ids") or ["<INTEGRATION_ID>"])
        ],
    }
    if dry_run:
        print(f"\n--- [DRY RUN] Aggregator ({cfg.get('provider', 'postiz')}) POST {cfg.get('api_url')} ---")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    import requests

    resp = requests.post(
        cfg["api_url"],
        headers={"Authorization": cfg["api_key"], "Content-Type": "application/json"},
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    print(f"[Aggregator] Scheduled/Published: {resp.json()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Draft social publisher for release waves.")
    parser.add_argument("--album", required=True, help="Album ID in albums/release/<album-id>")
    parser.add_argument("--stage", choices=["cover-reveal", "release-day", "poll"], default="release-day")
    parser.add_argument("--targets", nargs="+", choices=["pinterest", "x", "aggregator"], default=["pinterest", "x"])
    parser.add_argument("--youtube-url", default="", help="Published YouTube Full-Album URL")
    parser.add_argument("--schedule", default=None, help="Optional ISO-8601 UTC time for aggregator scheduling")
    parser.add_argument("--dry-run", action="store_true", help="Print API payloads without making network requests")
    args = parser.parse_args()

    cfg = load_config()
    album = load_album(args.album)
    smart_link = cfg.get("smart_link", "https://ffm.to/duoaura")
    cover = find_cover(args.album, album.get("artist_slug", "duoaura"))
    copy = build_copy(album, args.stage, smart_link, args.youtube_url)

    print(f"=== Social Publisher Draft ({args.album} | stage={args.stage}) ===")
    for target in args.targets:
        if target == "pinterest":
            publish_pinterest(cfg.get("pinterest", {}), copy, cover, args.youtube_url or smart_link, args.dry_run)
        elif target == "x":
            publish_x(cfg.get("x", {}), copy, args.dry_run)
        elif target == "aggregator":
            publish_aggregator(cfg.get("aggregator", {}), copy, args.schedule, args.dry_run)


if __name__ == "__main__":
    main()
