#!/usr/bin/env python3
r"""
Resumable batch YouTube uploader for all Duoaura release albums.

Reads `albums/artists/<artist>/promo_config.json`, skips any album that already
has `youtube_video_url` set (unless `--force`), and runs `upload_youtube_draft.py`
for each remaining album. Stops cleanly if YouTube's daily API quota is reached.

Usage:
    .\.venv\Scripts\python.exe -u promo\upload_all_duoaura_youtube.py
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    parser = argparse.ArgumentParser(description="Batch-upload remaining full-album videos to YouTube.")
    parser.add_argument("--artist", default="duoaura")
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="private")
    parser.add_argument("--force", action="store_true", help="Upload even if youtube_video_url is already set")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    promo_cfg_path = REPO_ROOT / "albums" / "artists" / args.artist / "promo_config.json"
    promo_cfg = json.loads(promo_cfg_path.read_text(encoding="utf-8"))
    waves = promo_cfg.get("waves", [])
    upload_script = REPO_ROOT / "promo" / "upload_youtube_draft.py"

    uploaded: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []

    for idx, w in enumerate(waves, 1):
        album_id = w["album_id"]
        existing_url = w.get("youtube_video_url", "").strip()
        if existing_url and not args.force:
            print(f"[{idx}/{len(waves)}] SKIP {album_id} (already uploaded: {existing_url})", flush=True)
            skipped.append(album_id)
            continue

        meta_path = REPO_ROOT / "promo_output" / album_id / "youtube_metadata.json"
        if not meta_path.exists():
            print(f"[{idx}/{len(waves)}] SKIP {album_id} (no youtube_metadata.json found)", flush=True)
            skipped.append(album_id)
            continue

        print(f"\n==================== [{idx}/{len(waves)}] Uploading {album_id} ====================", flush=True)
        cmd = [
            sys.executable,
            "-u",
            str(upload_script),
            "--album",
            album_id,
            "--artist",
            args.artist,
            "--privacy",
            args.privacy,
            "--post-comment",
        ]
        if args.dry_run:
            cmd.append("--dry-run")

        proc = subprocess.run(cmd, capture_output=False)
        if proc.returncode != 0:
            print(f"[ERROR] Upload failed for {album_id} (exit code {proc.returncode}). Stopping batch.", flush=True)
            failed.append(album_id)
            break
        uploaded.append(album_id)

    print("\n=== Batch Upload Summary ===", flush=True)
    print(f"Uploaded : {uploaded}", flush=True)
    print(f"Skipped  : {skipped}", flush=True)
    if failed:
        print(f"Stopped  : {failed} (likely YouTube daily API quota — re-run tomorrow to resume)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
