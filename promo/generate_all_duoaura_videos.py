#!/usr/bin/env python3
r"""
Batch YouTube Full-Album Video Generator for all Duoaura release albums.

Skips albums that already have `promo_output/<album>/duoaura_<album>_full_album.mp4`
unless `--force` is passed.

Usage:
    # Render all remaining Duoaura full albums:
    .\.venv\Scripts\python.exe -u promo\generate_all_duoaura_videos.py

    # Render specific albums only:
    .\.venv\Scripts\python.exe -u promo\generate_all_duoaura_videos.py --albums hundred-voices sto-holosiv

    # Quick 5s preview of every album to inspect all 7 visual styles:
    .\.venv\Scripts\python.exe -u promo\generate_all_duoaura_videos.py --preview 5 --max-tracks 2
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ALL_DUOAURA_ALBUMS = [
    "opposites",
    "protylezhnosti",
    "hundred-voices",
    "sto-holosiv",
    "el-alma-del-arte",
    "mythical-of-sound",
    "the-whisper-of-art",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Batch-generate YouTube videos for Duoaura release albums.")
    parser.add_argument("--albums", nargs="+", default=ALL_DUOAURA_ALBUMS, help="Album IDs to render")
    parser.add_argument("--force", action="store_true", help="Re-render even if full_album.mp4 already exists")
    parser.add_argument("--preview", type=float, default=0.0, help="Optional preview seconds per track")
    parser.add_argument("--max-tracks", type=int, default=0, help="Optional track limit (for previews)")
    parser.add_argument("--mode", choices=["visualizer", "static"], default="visualizer")
    args = parser.parse_args()

    gen_script = REPO_ROOT / "promo" / "generate_youtube_album_video.py"
    for idx, album_id in enumerate(args.albums, 1):
        out_mp4 = REPO_ROOT / "promo_output" / album_id / f"duoaura_{album_id}_full_album.mp4"
        if args.preview == 0 and out_mp4.exists() and not args.force:
            print(f"[{idx}/{len(args.albums)}] SKIP {album_id} (already exists: {out_mp4.name})")
            continue

        print(f"\n==================== [{idx}/{len(args.albums)}] {album_id} ====================", flush=True)
        cmd = [
            sys.executable,
            "-u",
            str(gen_script),
            "--album",
            album_id,
            "--mode",
            args.mode,
        ]
        if args.preview > 0:
            cmd += ["--preview", str(args.preview)]
        if args.max_tracks > 0:
            cmd += ["--max-tracks", str(args.max_tracks)]
        subprocess.run(cmd, check=True)

    print("\nAll requested albums completed!")


if __name__ == "__main__":
    main()
