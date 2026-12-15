---
name: move-to-release
description: >-
  Move a curated album from albums/<album-id>/ into albums/release/<release-id>/
  (or re-sequence an existing release) by reordering track numbers with Perfect
  tracks first then Good tracks, moving mirrored FLAC masters relatively into
  albums/flac/release/<release-id>/, and verifying that the album artist exists
  in albums/artists/. Use this skill whenever the user asks to move, promote,
  or prepare an album for release.
---

# Move Album to Release

Use this procedure whenever moving an album from `albums/<album-id>/` into `albums/release/<release-id>/` (or re-sequencing an existing release album).

## Requirements Enforced

1. **Artist existence check**: The album's artist MUST already exist in `albums/artists/<artist-slug>/` with an `artist.json`. If the artist folder does not exist, stop and create the artist profile (or ask the user which existing artist to use) before moving.
2. **Track number reordering**: Songs are renumbered sequentially starting at `01`:
   - `perfect` (and `ready_for_release`) tracks first (preserving their relative original track order),
   - `good` tracks next (preserving their relative original track order),
   - any remaining tracks after `good` (unless excluded with `--exclude-bad`).
   - All associated files (`.txt`, `.mp3`/audio, `.abc`, `.json` sidecars), internal `TRACK:` headers, sidecar `title`/`audio_file`/`abc_file`/`flac_file`, `album_review.json` keys, and `release.json` entries are updated to the new track numbers.
3. **Relative FLAC migration**: Lossless `.flac` masters in `albums/flac/<album-id>/` (respecting `STUDIO_ALBUMS_FLAC_DIR` from `.env`) are moved and renamed to `albums/flac/release/<release-id>/<new_stem>.flac` to match the reordered track numbers and platform suffixes.

## Steps

1. **Verify the artist exists** in `albums/artists/`:
   - Check `albums/artists/` for the album's artist folder and `artist.json`.
   - If missing, create `albums/artists/<slug>/artist.json` and `README.md` (with user confirmation if details are unknown) before running the move.

2. **Preview with a dry run** using [move_to_release.py](./scripts/move_to_release.py):
   ```powershell
   .\.venv\Scripts\python.exe .agents\skills\move-to-release\scripts\move_to_release.py <album-id> --dry-run
   ```
   Optional flags:
   - `--release-id <slug>` — override destination folder name under `albums/release/` (defaults to `<album-id>`).
   - `--artist <name-or-slug>` — explicitly select an artist from `albums/artists/`.
   - `--exclude-bad` — skip tracks marked `bad` instead of placing them at the end.
   - `--in-place` — re-sequence an album that is already inside `albums/release/<album-id>/`.

3. **Review the dry-run output**:
   - Confirm the resolved artist in `albums/artists/<slug>/`.
   - Confirm the new `#01..#NN` ordering (`perfect` first, then `good`).
   - Confirm every expected `.flac` master is matched and mapped to `albums/flac/release/<release-id>/`.
   - Warn the user if any tracks are unmarked, `bad`, or missing a `.flac` master.

4. **Execute the move**:
   ```powershell
   .\.venv\Scripts\python.exe .agents\skills\move-to-release\scripts\move_to_release.py <album-id>
   ```

5. **Post-move checks & catalog updates**:
   - Verify `albums/release/<release-id>/` contains the renumbered tracks, `album_review.json`, and `release.json`.
   - Verify `albums/flac/release/<release-id>/` contains the renumbered `.flac` files.
   - Verify `albums/artists/<artist-slug>/artist.json` includes `"release/<release-id>"` in `"albums"`.
   - If `albums/release/<release-id>/README.md` has a manual tracklist table, update its track numbers/links to match the new order.
   - Add the release to `albums/release/README.md` if not already listed.
