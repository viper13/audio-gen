#!/usr/bin/env python3
"""Cross-platform CLI wrapper for YuE2-3B music generation (Apple Silicon MLX -> _mac, Windows CUDA -> _win)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

os.environ.setdefault("MLX_ENABLE_TF32", "0")

from studio.albums import _parse_track_txt, collect_missing_album_jobs, collect_truncated_album_jobs
from studio.config import (
    ALBUMS_DIR,
    BACKEND,
    DEFAULT_MODEL_DIR,
    DEFAULT_VAE_DIR,
    OUTPUTS_DIR,
    PLATFORM_TAG,
    compute_safe_memory_budget_gib,
)
from studio.generator import GenerateParams, GenerationManager
from studio.model_manager import inspect_models


def main() -> int:
    default_prec = "bf16" if BACKEND == "torch" else "8bit"
    parser = argparse.ArgumentParser(
        description="Generate a song locally with YuE2-3B and tag output with _mac or _win suffix"
    )
    parser.add_argument("--prompt-file", type=Path, help="Album .txt prompt file (auto-fills style, lyrics, settings, album & stem)")
    parser.add_argument("--title", default=None, help="Song title")
    parser.add_argument("--style", default=None, help="Genre/style prompt (e.g. 'indie pop, female vocal, 100 BPM')")
    parser.add_argument("--lyrics", default="", help="Song lyrics text")
    parser.add_argument("--lyrics-file", type=Path, help="Read lyrics from UTF-8 file")
    parser.add_argument("--instrumental", action="store_true", help="Generate instrumental track without vocals")
    parser.add_argument("--mode", choices=("full", "melody", "off"), default=None, help="Score planning mode")
    parser.add_argument("--precision", choices=("8bit", "bf16", "fp8"), default=default_prec, help="AR quantization precision")
    parser.add_argument("--steps", type=int, default=None, help="Acoustic ODE steps (8=fast, 32=studio)")
    parser.add_argument("--max-tokens", type=int, default=None, help="Max semantic tokens (25 tokens ≈ 1s)")
    parser.add_argument("--min-tokens", type=int, default=200, help="Min semantic tokens")
    parser.add_argument("--seed", type=int, default=None, help="Random seed for reproducibility")
    parser.add_argument("--album", default=None, help="Optional album folder inside albums/ to export <stem>_<mac|win>.mp3")
    parser.add_argument("--stem", default=None, help="Optional base filename stem inside the album folder")
    parser.add_argument("--all-missing", action="store_true", help="Sequentially generate all tracks not yet generated for this platform")
    parser.add_argument("--regenerate-truncated", action="store_true", help="Sequentially regenerate all truncated tracks for this platform (excluding final & good by default)")
    parser.add_argument("--exclude-albums", default="final,good", help="Comma-separated album folders to skip with --regenerate-truncated")
    parser.add_argument("--platform", choices=("mac", "win", "linux"), default=PLATFORM_TAG, help="Platform output suffix (default: auto-detected)")
    args = parser.parse_args()

    info = inspect_models(DEFAULT_MODEL_DIR, DEFAULT_VAE_DIR)
    if not info["ready"]:
        print(
            f"Error: Model weights not found at {DEFAULT_MODEL_DIR}.\n"
            "Download them via the Web UI first.",
            file=sys.stderr,
        )
        return 1

    if args.all_missing or args.regenerate_truncated:
        if args.regenerate_truncated:
            excl = [s.strip() for s in (args.exclude_albums or "").split(",") if s.strip()]
            jobs = collect_truncated_album_jobs(
                ALBUMS_DIR,
                album_id=args.album,
                exclude_albums=excl,
                target_platform=args.platform,
                fresh_from_txt=True,
                max_tokens=args.max_tokens or 9000,
            )
            if not jobs:
                print(f"No truncated _{args.platform} tracks found to regenerate.")
                return 0
            print(f"Queued {len(jobs)} truncated track(s) for fresh _{args.platform} regeneration (max_tokens={args.max_tokens or 9000})...")
        else:
            jobs = collect_missing_album_jobs(ALBUMS_DIR, album_id=args.album, target_platform=args.platform)
            if not jobs:
                print(f"All tracks are already generated for _{args.platform}.")
                return 0
            print(f"Queued {len(jobs)} ungenerated track(s) for _{args.platform}...")
        queue_items = [
            {
                "params": GenerateParams(
                    title=j["title"],
                    style=j["style"],
                    lyrics=j["lyrics"],
                    cot=args.mode or j["cot"],
                    precision=args.precision,
                    ode_steps=args.steps if args.steps is not None else j["ode_steps"],
                    max_tokens=args.max_tokens if args.max_tokens is not None else j["max_tokens"],
                    min_tokens=min(args.min_tokens, args.max_tokens or j["max_tokens"]),
                    seed=args.seed if args.seed is not None else j["seed"],
                    instrumental=j["instrumental"],
                    abc=j["abc"],
                    temperature=j["temperature"],
                    top_p=j["top_p"],
                    top_k=j["top_k"],
                    repetition_penalty=j["repetition_penalty"],
                    cfg_scale=j["cfg_scale"],
                    memory_budget_gib=compute_safe_memory_budget_gib(),
                    album_id=j["album_id"],
                    track_stem=j["track_stem"],
                    platform_tag=args.platform,
                ),
                "album_title": j["album_title"],
                "mode": j["mode"],
            }
            for j in jobs
        ]

        def on_batch_event(etype: str, data: dict) -> None:
            if etype == "job" and data["status"] == "running":
                b = data.get("batch") or {}
                prefix = f"[{b.get('current_index', 1)}/{b.get('total', len(jobs))}] " if b else ""
                print(
                    f"\r{prefix}[{data['overall_percent']:5.1f}%] {data.get('title', '')[:32]} — {data['stage_label']}   ",
                    end="",
                    flush=True,
                )

        mgr = GenerationManager(DEFAULT_MODEL_DIR, DEFAULT_VAE_DIR, OUTPUTS_DIR, on_event=on_batch_event)
        mgr.start_batch(queue_items, album_filter=args.album)
        if mgr._worker_thread is not None:
            mgr._worker_thread.join()
        print()
        final = mgr.snapshot()
        print(final.get("stage_label") or final["status"])
        return 0 if final["status"] == "completed" else 1

    parsed_meta = {}
    inferred_album = args.album
    inferred_stem = args.stem
    if args.prompt_file is not None:
        pf = args.prompt_file.resolve()
        if not pf.is_file():
            print(f"Error: prompt file not found: {pf}", file=sys.stderr)
            return 1
        parsed_meta = _parse_track_txt(pf)
        if not inferred_stem:
            inferred_stem = pf.stem
        if not inferred_album and pf.parent.parent == ALBUMS_DIR.resolve():
            inferred_album = pf.parent.name

    title = args.title or parsed_meta.get("title") or "CLI Track"
    style = args.style or parsed_meta.get("style") or ""
    lyrics = (
        args.lyrics_file.read_text(encoding="utf-8")
        if args.lyrics_file
        else (args.lyrics or parsed_meta.get("lyrics") or "")
    )
    instrumental = bool(args.instrumental or parsed_meta.get("instrumental", False))
    cot = args.mode or parsed_meta.get("cot") or "melody"
    steps = args.steps if args.steps is not None else int(parsed_meta.get("ode_steps") or (32 if BACKEND == "torch" else 8))
    max_tokens = args.max_tokens if args.max_tokens is not None else int(parsed_meta.get("max_tokens") or 9000)
    seed = args.seed if args.seed is not None else parsed_meta.get("seed")

    if not style.strip():
        print("Error: provide --style or --prompt-file", file=sys.stderr)
        return 1
    if not instrumental and not lyrics.strip():
        print("Error: provide --lyrics, --lyrics-file, --prompt-file, or --instrumental", file=sys.stderr)
        return 1

    params = GenerateParams(
        title=title,
        style=style,
        lyrics=lyrics,
        cot=cot,
        precision=args.precision,
        ode_steps=steps,
        max_tokens=max_tokens,
        min_tokens=min(args.min_tokens, max_tokens),
        seed=seed,
        instrumental=instrumental,
        memory_budget_gib=compute_safe_memory_budget_gib(),
        album_id=inferred_album,
        track_stem=inferred_stem,
        platform_tag=args.platform,
    )

    def on_event(etype: str, data: dict) -> None:
        if etype == "job" and data["status"] == "running":
            extra = (
                f" ({data['completed']}/{data['total']} {data['unit']})"
                if data.get("total")
                else (f" ({data['completed']} {data['unit']})" if data.get("completed") else "")
            )
            print(f"\r[{data['overall_percent']:5.1f}%] {data['stage_label']}{extra}   ", end="", flush=True)

    mgr = GenerationManager(DEFAULT_MODEL_DIR, DEFAULT_VAE_DIR, OUTPUTS_DIR, on_event=on_event)
    mgr.start(params)
    if mgr._worker_thread is not None:
        mgr._worker_thread.join()

    print()
    final = mgr.snapshot()
    if final["status"] == "completed" and final.get("song"):
        song = final["song"]
        out_path = OUTPUTS_DIR / song["id"] / "audio.flac"
        print(f"Done [{song.get('platform', args.platform).upper()}]! Saved {song['audio_seconds']}s FLAC to: {out_path}")
        if song.get("album_id") and song.get("album_track_id"):
            album_out = ALBUMS_DIR / song["album_id"] / song["album_track_id"]
            print(f"Exported album track ({args.platform}): {album_out}")
        return 0
    print(f"Failed ({final['status']}): {final.get('error')}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
