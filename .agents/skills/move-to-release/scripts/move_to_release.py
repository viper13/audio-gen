#!/usr/bin/env python3
"""Move an album from albums/<id>/ to albums/release/<id>/ (or re-sequence in place).

Enforces three release rules:
1. Reorder track numbers so `perfect` (and `ready_for_release`) tracks come first, then `good`.
2. Move mirrored FLAC masters relatively from albums/flac/<id>/ to albums/flac/release/<id>/
   with matching renumbered filenames.
3. Require that the album's artist exists in albums/artists/<slug>/ and register the release there.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[4]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from studio.albums import (  # noqa: E402
    AUDIO_MIME_TYPES,
    REVIEW_FILENAME,
    _parse_readme,
    _parse_track_txt,
    _read_album_review,
    _split_platform_suffix,
    _write_album_review,
    list_artists,
)
from studio.config import ALBUMS_DIR, ALBUMS_FLAC_DIR  # noqa: E402

TIER_PRIORITY: dict[str, int] = {
    "perfect": 0,
    "ready_for_release": 0,
    "good": 1,
    "": 2,
    "bad": 3,
}


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")


def strip_track_num_prefix(stem: str) -> str:
    cleaned = re.sub(r"^\d+[_-]+", "", stem).strip("_-")
    return cleaned or stem


def extract_track_num_from_stem(stem: str) -> int | None:
    m = re.match(r"^(\d+)[_-]", stem)
    return int(m.group(1)) if m else None


def resolve_artist(
    artist_hint: str | None,
    artist_slug_hint: str | None,
    albums_dir: Path,
) -> dict[str, Any]:
    artists = list_artists(albums_dir)
    if not artists:
        raise ValueError(
            f"No artist folders found in {albums_dir / 'artists'}. "
            "Create an artist profile folder with artist.json before moving to release."
        )

    candidates: list[str] = []
    if artist_slug_hint:
        candidates.append(slugify(artist_slug_hint))
    if artist_hint:
        candidates.append(slugify(artist_hint))

    for slug in candidates:
        if slug in artists:
            artist_dir = albums_dir / "artists" / slug
            if (artist_dir / "artist.json").is_file():
                return artists[slug]

    if artist_hint:
        low_name = artist_hint.strip().lower()
        for prof in artists.values():
            if (prof.get("name") or "").strip().lower() == low_name:
                artist_dir = albums_dir / "artists" / prof["slug"]
                if (artist_dir / "artist.json").is_file():
                    return prof

    available = ", ".join(f"{p['name']} ({s})" for s, p in sorted(artists.items()))
    requested = artist_hint or artist_slug_hint or "<unspecified>"
    raise ValueError(
        f"Artist {requested!r} does not exist in {albums_dir / 'artists'}. "
        f"Available artists: {available}. "
        "Create albums/artists/<slug>/artist.json first or pass --artist <existing-artist>."
    )


def collect_tracks(album_dir: Path, review_data: dict[str, Any]) -> list[dict[str, Any]]:
    tracks_rev = review_data.get("tracks") or {}

    txt_by_stem: dict[str, Path] = {}
    parsed_txt_by_stem: dict[str, dict[str, Any]] = {}
    for p in sorted(album_dir.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.suffix.lower() == ".txt" and not p.name.startswith("."):
            txt_by_stem[p.stem] = p
            parsed_txt_by_stem[p.stem] = _parse_track_txt(p)

    # Group all track-associated files by base stem (platform suffix stripped)
    groups: dict[str, dict[str, Any]] = {}

    def _ensure_group(base_stem: str) -> dict[str, Any]:
        g = groups.get(base_stem)
        if g is None:
            meta = parsed_txt_by_stem.get(base_stem) or {}
            orig_num = meta.get("track_num") or extract_track_num_from_stem(base_stem)
            rev = tracks_rev.get(base_stem) or {}
            state = rev.get("state") or ""
            g = {
                "old_base_stem": base_stem,
                "slug_no_num": strip_track_num_prefix(base_stem),
                "orig_track_num": orig_num,
                "review_state": state,
                "review_entry": rev,
                "meta": meta,
                "txt_path": txt_by_stem.get(base_stem),
                "files": [],  # list of (Path, platform_suffix_or_none)
                "audio_stems": [],  # list of (old_audio_stem, platform_suffix_or_none)
            }
            groups[base_stem] = g
        return g

    for stem in txt_by_stem:
        _ensure_group(stem)

    for p in sorted(album_dir.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.name.startswith("."):
            continue
        ext = p.suffix.lower()
        if ext in AUDIO_MIME_TYPES or ext in {".abc", ".json"}:
            if p.name in {REVIEW_FILENAME, "release.json"}:
                continue
            base_stem, plat = _split_platform_suffix(p.stem)
            # If a .txt exists whose stem is a prefix, align with it only when exact match
            if base_stem not in groups and ext == ".json" and not (album_dir / f"{p.stem}.mp3").is_file() and not (album_dir / f"{p.stem}.flac").is_file():
                # Skip unrelated metadata JSON files
                if base_stem not in txt_by_stem:
                    continue
            g = _ensure_group(base_stem)
            g["files"].append((p, plat))
            if ext in AUDIO_MIME_TYPES:
                g["audio_stems"].append((p.stem, plat))

    return list(groups.values())


def update_txt_track_header(text: str, new_num: int, artist_name: str) -> str:
    def _repl_track(m: re.Match[str]) -> str:
        prefix = m.group(1)
        rest = m.group(2).strip()
        rest_no_num = re.sub(r"^\d+\s*[—–\-:]+\s*", "", rest).strip()
        return f"{prefix}{new_num:02d} — {rest_no_num}"

    updated = re.sub(r"(?im)^(TRACK:\s*)(.+)$", _repl_track, text, count=1)
    if artist_name:
        updated = re.sub(r"(?im)^(ARTIST:\s*)(.+)$", rf"\g<1>{artist_name}", updated, count=1)
    return updated


def update_sidecar_json(
    data: dict[str, Any],
    new_num: int,
    new_stem_with_plat: str,
    release_id: str,
    artist_name: str,
    audio_ext: str | None = None,
) -> dict[str, Any]:
    out = dict(data)
    if isinstance(out.get("title"), str) and out["title"].strip():
        title_no_num = re.sub(r"^\d+\s*[—–\-:]+\s*", "", out["title"].strip()).strip()
        out["title"] = f"{new_num:02d} — {title_no_num}"
    if out.get("audio_file"):
        ext = audio_ext or Path(str(out["audio_file"])).suffix or ".mp3"
        out["audio_file"] = f"{new_stem_with_plat}{ext}"
    if out.get("abc_file"):
        out["abc_file"] = f"{new_stem_with_plat}.abc"
    if out.get("flac_file") is not None:
        out["flac_file"] = f"flac/release/{release_id}/{new_stem_with_plat}.flac"
    if artist_name:
        out["artist"] = artist_name
    return out


def find_source_flac(
    source_album_id: str,
    source_dir: Path,
    old_audio_stem: str,
    *,
    in_place: bool,
    flac_root: Path,
) -> Path | None:
    search_dirs = [
        (flac_root / "release" / source_album_id) if in_place else (flac_root / source_album_id),
        source_dir / "flac",
    ]
    for d in search_dirs:
        cand = d / f"{old_audio_stem}.flac"
        if cand.is_file():
            return cand
    return None


def register_release_in_artist_json(artist_dir: Path, release_id: str, dry_run: bool) -> bool:
    artist_json_path = artist_dir / "artist.json"
    raw = json.loads(artist_json_path.read_text(encoding="utf-8"))
    albums_list = list(raw.get("albums") or [])
    rel_ref = f"release/{release_id}"
    if rel_ref in albums_list:
        return False
    albums_list.append(rel_ref)
    raw["albums"] = albums_list
    if not dry_run:
        artist_json_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def move_album_to_release(
    album_id: str,
    *,
    release_id: str | None = None,
    artist_override: str | None = None,
    in_place: bool = False,
    exclude_bad: bool = False,
    dry_run: bool = False,
    albums_dir: Path = ALBUMS_DIR,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> dict[str, Any]:
    target_release_id = (release_id or album_id).strip()
    release_root = albums_dir / "release"
    source_dir = (release_root / album_id) if in_place else (albums_dir / album_id)
    dest_dir = release_root / target_release_id

    if not source_dir.is_dir():
        raise FileNotFoundError(f"Source album directory not found: {source_dir}")
    if not in_place and dest_dir.exists():
        raise FileExistsError(
            f"Destination release directory already exists: {dest_dir}. "
            "Use --in-place to re-sequence an existing release or pick a different --release-id."
        )

    readme_info = _parse_readme(source_dir / "README.md")
    review_data = _read_album_review(source_dir)

    existing_release_meta: dict[str, Any] = {}
    release_json_src = source_dir / "release.json"
    if release_json_src.is_file():
        try:
            loaded = json.loads(release_json_src.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_release_meta = loaded
        except Exception:
            existing_release_meta = {}

    tracks = collect_tracks(source_dir, review_data)
    if not tracks:
        raise ValueError(f"No tracks found in {source_dir}")

    # Determine artist from CLI override -> release.json -> README -> first track .txt
    artist_hint = (
        artist_override
        or existing_release_meta.get("artist")
        or readme_info.get("artist")
        or next((t["meta"].get("artist") for t in tracks if t["meta"].get("artist")), None)
    )
    artist_slug_hint = existing_release_meta.get("artist_slug") if not artist_override else None
    artist_profile = resolve_artist(artist_hint, artist_slug_hint, albums_dir)
    canonical_artist = artist_profile["name"]
    canonical_slug = artist_profile["slug"]

    # Filter & sort: perfect / ready_for_release first, then good, then unmarked, then bad
    excluded_tracks: list[dict[str, Any]] = []
    kept_tracks: list[dict[str, Any]] = []
    for t in tracks:
        if exclude_bad and t["review_state"] == "bad":
            excluded_tracks.append(t)
        else:
            kept_tracks.append(t)

    if not kept_tracks:
        raise ValueError("No tracks remain after filtering.")

    kept_tracks.sort(
        key=lambda t: (
            TIER_PRIORITY.get(t["review_state"], 2),
            t["orig_track_num"] if t["orig_track_num"] is not None else 9999,
            t["old_base_stem"].lower(),
        )
    )

    plan_tracks: list[dict[str, Any]] = []
    flac_moves: list[tuple[Path, Path]] = []
    missing_flacs: list[str] = []

    dest_flac_dir = flac_root / "release" / target_release_id

    for idx, t in enumerate(kept_tracks, start=1):
        new_base_stem = f"{idx:02d}_{t['slug_no_num']}"
        track_flac_ops: list[tuple[Path, Path]] = []
        seen_audio_stems: set[str] = set()
        for old_audio_stem, plat in t["audio_stems"]:
            if old_audio_stem in seen_audio_stems:
                continue
            seen_audio_stems.add(old_audio_stem)
            new_audio_stem = f"{new_base_stem}_{plat}" if plat else new_base_stem
            src_flac = find_source_flac(
                album_id,
                source_dir,
                old_audio_stem,
                in_place=in_place,
                flac_root=flac_root,
            )
            if src_flac is not None:
                dst_flac = dest_flac_dir / f"{new_audio_stem}.flac"
                track_flac_ops.append((src_flac, dst_flac))
                flac_moves.append((src_flac, dst_flac))
            else:
                missing_flacs.append(old_audio_stem)

        plan_tracks.append(
            {
                "new_num": idx,
                "old_num": t["orig_track_num"],
                "state": t["review_state"] or "unmarked",
                "old_base_stem": t["old_base_stem"],
                "new_base_stem": new_base_stem,
                "track": t,
                "flac_ops": track_flac_ops,
            }
        )

    if not dry_run:
        work_dir = (release_root / f".{target_release_id}.staging") if in_place else dest_dir
        if work_dir.exists():
            shutil.rmtree(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

        # Copy/move non-track assets (README.md, cover images, etc.)
        track_src_paths: set[Path] = set()
        for item in plan_tracks:
            t = item["track"]
            if t["txt_path"]:
                track_src_paths.add(t["txt_path"].resolve())
            for fpath, _ in t["files"]:
                track_src_paths.add(fpath.resolve())
        for t in excluded_tracks:
            if t["txt_path"]:
                track_src_paths.add(t["txt_path"].resolve())
            for fpath, _ in t["files"]:
                track_src_paths.add(fpath.resolve())

        for child in source_dir.iterdir():
            if child.name in {REVIEW_FILENAME, "release.json", "flac"} or child.name.startswith("."):
                continue
            if child.is_file() and child.resolve() not in track_src_paths:
                shutil.move(str(child), str(work_dir / child.name))

        # Move & renumber track files
        new_review_tracks: dict[str, dict[str, Any]] = {}
        manifest_tracks: list[dict[str, Any]] = []

        for item in plan_tracks:
            new_num = item["new_num"]
            new_base = item["new_base_stem"]
            t = item["track"]
            meta = t["meta"]

            # .txt prompt file
            if t["txt_path"] and t["txt_path"].is_file():
                raw_txt = t["txt_path"].read_text(encoding="utf-8")
                updated_txt = update_txt_track_header(raw_txt, new_num, canonical_artist)
                (work_dir / f"{new_base}.txt").write_text(updated_txt, encoding="utf-8")
                t["txt_path"].unlink()

            # audio / abc / json files
            audio_ext_by_plat: dict[str | None, str] = {}
            for fpath, plat in t["files"]:
                if fpath.suffix.lower() in AUDIO_MIME_TYPES:
                    audio_ext_by_plat[plat] = fpath.suffix.lower()

            platforms_found: list[str] = []
            for fpath, plat in t["files"]:
                if not fpath.is_file():
                    continue
                ext = fpath.suffix.lower()
                new_stem = f"{new_base}_{plat}" if plat else new_base
                dst_path = work_dir / f"{new_stem}{ext}"
                if ext == ".json":
                    try:
                        sidecar = json.loads(fpath.read_text(encoding="utf-8"))
                        if isinstance(sidecar, dict):
                            sidecar = update_sidecar_json(
                                sidecar,
                                new_num,
                                new_stem,
                                target_release_id,
                                canonical_artist,
                                audio_ext=audio_ext_by_plat.get(plat),
                            )
                            dst_path.write_text(json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                            fpath.unlink()
                            continue
                    except Exception:
                        pass
                shutil.move(str(fpath), str(dst_path))
                if ext in AUDIO_MIME_TYPES and plat and plat not in platforms_found:
                    platforms_found.append(plat)

            if t["review_entry"]:
                new_review_tracks[new_base] = t["review_entry"]

            manifest_tracks.append(
                {
                    "track_num": new_num,
                    "stem": new_base,
                    "title": meta.get("title") or new_base,
                    "mark": t["review_state"] or "",
                    "language": meta.get("language") or "",
                    "genre": meta.get("genre") or "",
                    "bpm": meta.get("bpm") or "",
                    "key": meta.get("key") or "",
                    "platforms": platforms_found,
                }
            )

        # Write updated album_review.json
        cur_state = review_data.get("state") or ""
        new_album_state = cur_state if cur_state in {"release_in_progress", "released"} else "ready_for_release"
        _write_album_review(
            work_dir,
            {
                "state": new_album_state,
                "notes": review_data.get("notes") or "",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "tracks": new_review_tracks,
            },
        )

        # Write/update release.json
        rel_payload = dict(existing_release_meta)
        rel_payload["id"] = target_release_id
        rel_payload["title"] = rel_payload.get("title") or readme_info.get("title") or target_release_id.replace("-", " ").title()
        rel_payload["artist"] = canonical_artist
        rel_payload["artist_slug"] = canonical_slug
        rel_payload.setdefault("primary_genre", artist_profile.get("primary_genre") or "Electronic")
        rel_payload.setdefault("secondary_genre", artist_profile.get("secondary_genre") or "Pop")
        if not rel_payload.get("styles"):
            rel_payload["styles"] = list(artist_profile.get("styles") or [])
        if not rel_payload.get("concept") and readme_info.get("concept"):
            rel_payload["concept"] = readme_info["concept"]
        rel_payload["track_count"] = len(manifest_tracks)
        rel_payload["perfect_count"] = sum(1 for m in manifest_tracks if m["mark"] in {"perfect", "ready_for_release"})
        rel_payload["good_count"] = sum(1 for m in manifest_tracks if m["mark"] == "good")
        rel_payload.setdefault("created_at", datetime.now(timezone.utc).isoformat())
        rel_payload["tracks"] = manifest_tracks
        (work_dir / "release.json").write_text(json.dumps(rel_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        # Move FLAC files safely via staging to prevent collisions when renumbering in place
        if flac_moves:
            dest_flac_dir.mkdir(parents=True, exist_ok=True)
            flac_staging = dest_flac_dir / ".renumber_staging"
            flac_staging.mkdir(parents=True, exist_ok=True)
            staged_pairs: list[tuple[Path, Path]] = []
            for src_f, dst_f in flac_moves:
                tmp_f = flac_staging / dst_f.name
                shutil.move(str(src_f), str(tmp_f))
                staged_pairs.append((tmp_f, dst_f))
            for tmp_f, dst_f in staged_pairs:
                shutil.move(str(tmp_f), str(dst_f))
            shutil.rmtree(flac_staging, ignore_errors=True)

        # Clean up empty source FLAC directory
        src_flac_dir = (flac_root / "release" / album_id) if in_place else (flac_root / album_id)
        if src_flac_dir.is_dir() and src_flac_dir != dest_flac_dir and not any(src_flac_dir.iterdir()):
            shutil.rmtree(src_flac_dir, ignore_errors=True)
        inner_flac_dir = source_dir / "flac"
        if inner_flac_dir.is_dir() and not any(inner_flac_dir.iterdir()):
            shutil.rmtree(inner_flac_dir, ignore_errors=True)

        if in_place:
            shutil.rmtree(source_dir)
            work_dir.rename(dest_dir)
        else:
            # Remove emptied source directory if no excluded tracks remain
            remaining = [p for p in source_dir.iterdir() if p.name != REVIEW_FILENAME and not p.name.startswith(".")]
            if not remaining:
                shutil.rmtree(source_dir, ignore_errors=True)

    artist_updated = register_release_in_artist_json(albums_dir / "artists" / canonical_slug, target_release_id, dry_run=dry_run)

    return {
        "dry_run": dry_run,
        "source_dir": str(source_dir),
        "dest_dir": str(dest_dir),
        "artist": canonical_artist,
        "artist_slug": canonical_slug,
        "artist_json_updated": artist_updated,
        "tracks": [
            {
                "new_num": p["new_num"],
                "old_num": p["old_num"],
                "state": p["state"],
                "old_stem": p["old_base_stem"],
                "new_stem": p["new_base_stem"],
            }
            for p in plan_tracks
        ],
        "excluded_count": len(excluded_tracks),
        "flac_moves": [(str(s), str(d)) for s, d in flac_moves],
        "missing_flacs": missing_flacs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Move an album to albums/release/ with track reordering, FLAC migration, and artist verification.")
    parser.add_argument("album_id", help="Folder name of the album in albums/ (or albums/release/ with --in-place).")
    parser.add_argument("--release-id", default=None, help="Destination folder name inside albums/release/ (defaults to album_id).")
    parser.add_argument("--artist", default=None, help="Explicit artist name or slug (must exist in albums/artists/).")
    parser.add_argument("--in-place", action="store_true", help="Re-sequence an album already in albums/release/<album_id>/.")
    parser.add_argument("--exclude-bad", action="store_true", help="Exclude tracks marked 'bad' from the release.")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying any files.")
    args = parser.parse_args()

    try:
        result = move_album_to_release(
            args.album_id,
            release_id=args.release_id,
            artist_override=args.artist,
            in_place=args.in_place,
            exclude_bad=args.exclude_bad,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    mode_label = "DRY RUN" if result["dry_run"] else "COMPLETED"
    print(f"=== Move to Release ({mode_label}) ===")
    print(f"Source : {result['source_dir']}")
    print(f"Dest   : {result['dest_dir']}")
    print(f"Artist : {result['artist']} (albums/artists/{result['artist_slug']}/)")
    print(f"Tracks : {len(result['tracks'])} (excluded: {result['excluded_count']})")
    for tr in result["tracks"]:
        old_n = f"{tr['old_num']:02d}" if tr["old_num"] is not None else "--"
        print(f"  #{tr['new_num']:02d} (was #{old_n}) [{tr['state']}] {tr['old_stem']} -> {tr['new_stem']}")
    print(f"FLACs  : {len(result['flac_moves'])} moved, {len(result['missing_flacs'])} missing")
    for src_f, dst_f in result["flac_moves"]:
        print(f"  FLAC: {src_f} -> {dst_f}")
    if result["missing_flacs"]:
        print(f"  WARNING missing FLAC masters for: {', '.join(result['missing_flacs'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
