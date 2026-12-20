#!/usr/bin/env python3
"""
YouTube Full-Album Video Generator (Local PC — Python + Pillow + FFmpeg)

Generates a YouTube-ready 1920x1080 Full-Album MP4, 1280x720 Thumbnail PNG,
exact 00:00 chapter timestamps, YouTube description, and structured metadata JSON
directly from an album in `albums/release/<album-id>/` and lossless FLAC masters
in `albums/flac/release/<album-id>/`.

All generated files are written to `promo_output/<album-id>/` (excluded by .gitignore).

Examples:
    # Fast 5-second-per-track preview (first 3 tracks) to verify look & audio:
    .\\.venv\\Scripts\\python.exe promo\\generate_youtube_album_video.py --album hundred-voices --preview 5 --max-tracks 3

    # Full album render with live audio waveform visualizer (uses NVENC GPU if available):
    .\\.venv\\Scripts\\python.exe promo\\generate_youtube_album_video.py --album hundred-voices --smart-link "https://ffm.to/duoaura"

    # Ultra-fast static slide render (no visualizer):
    .\\.venv\\Scripts\\python.exe promo\\generate_youtube_album_video.py --album opposites --mode static
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "promo_output"
VIDEO_W, VIDEO_H = 1920, 1080
FPS = 30

# SEO title templates from PROMOTION_STRATEGY.md (fallback generated automatically for other albums)
SEO_TITLE_OVERRIDES = {
    "opposites": "Duoaura – Opposites (Full Album) | Multilingual Electro-Pop, Synth-Pop & Dreamy Synthwave",
    "protylezhnosti": "Duoaura – Протилежності (Full Album / Повний Альбом) | Український Електро-Поп & Синтвейв",
    "hundred-voices": "Duoaura – Hundred Voices (Full Album) | Epic Studio Choir & Grand Piano Cinematic Music",
    "sto-holosiv": "Duoaura – Сто Голосів (Повний Альбом) | Хор, Рояль та Кінематографічна Музика",
    "el-alma-del-arte": "Duoaura – El Alma del Arte (Full Album) | Spanish Art-Pop & Mediterranean Synth-Pop",
    "mythical-of-sound": "Duoaura – Mythical of Sound (Full Album) | Acoustic Chamber & Multilingual Vocal Music",
    "the-whisper-of-art": "Duoaura – The Whisper of Art (Full Album) | Neoclassical Art-Pop & Chamber Electronic",
}


def run_cmd(cmd: list[str], check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    kwargs: dict[str, Any] = {"check": check}
    if capture:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
        kwargs["text"] = True
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return subprocess.run(cmd, **kwargs)


def check_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ERROR: ffmpeg and ffprobe must be installed and available on PATH.")


def detect_encoder(requested: str) -> str:
    if requested == "libx264":
        return "libx264"
    if requested in ("auto", "nvenc"):
        probe = run_cmd(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
                "-c:v", "h264_nvenc", "-f", "null", "-",
            ],
            check=False,
            capture=True,
        )
        if probe.returncode == 0:
            return "h264_nvenc"
        if requested == "nvenc":
            print("[WARN] h264_nvenc requested but unavailable; falling back to libx264.")
    return "libx264"


def get_audio_duration(path: Path) -> float:
    res = run_cmd(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture=True,
    )
    return float(res.stdout.strip())


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def load_font(size: int, bold: bool = False, prefer_cjk: bool = False) -> ImageFont.FreeTypeFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if prefer_cjk:
        candidates = (
            ["YuGothB.ttc", "malgunbd.ttf", "segoeuib.ttf", "arialbd.ttf"]
            if bold
            else ["YuGothM.ttc", "YuGothR.ttc", "malgun.ttf", "segoeui.ttf", "arial.ttf"]
        )
    else:
        candidates = (
            ["segoeuib.ttf", "arialbd.ttf", "YuGothB.ttc"]
            if bold
            else ["segoeui.ttf", "arial.ttf", "YuGothM.ttc"]
        )
    for name in candidates:
        fp = win_fonts / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def has_cjk(text: str) -> bool:
    return any(
        ("\u3040" <= ch <= "\u30ff") or ("\u4e00" <= ch <= "\u9fff")
        for ch in text
    )


def truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    trimmed = text
    while len(trimmed) > 1 and draw.textlength(trimmed + ellipsis, font=font) > max_width:
        trimmed = trimmed[:-1]
    return trimmed.rstrip() + ellipsis


def load_album_metadata(album_id: str) -> dict[str, Any]:
    """Load album metadata from release.json, or parse README.md + numbered audio files as fallback."""
    album_dir = REPO_ROOT / "albums" / "release" / album_id
    if not album_dir.exists():
        sys.exit(f"ERROR: Album folder not found: {album_dir}")

    release_json = album_dir / "release.json"
    if release_json.exists():
        return json.loads(release_json.read_text(encoding="utf-8"))

    # Fallback: parse README.md + numbered audio files
    readme_path = album_dir / "README.md"
    readme_text = readme_path.read_text(encoding="utf-8") if readme_path.exists() else ""

    title_m = re.search(r"^#\s+(.+)$", readme_text, re.MULTILINE)
    artist_m = re.search(r"\*\*Artist:\*\*\s*(.+)", readme_text)
    langs_m = re.search(r"\*\*Languages?:\*\*\s*(.+)", readme_text)
    concept_m = re.search(r"\*\*Album Concept:\*\*\s*(.+)", readme_text)

    title = title_m.group(1).strip() if title_m else album_id.replace("-", " ").title()
    artist = artist_m.group(1).strip() if artist_m else "Duoaura"
    artist_slug = re.sub(r"[^a-z0-9]+", "-", artist.lower()).strip("-")
    languages = (
        [x.strip() for x in re.split(r"[,/·]+", langs_m.group(1)) if x.strip()]
        if langs_m
        else []
    )
    concept = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", concept_m.group(1)).replace("**", "").replace("*", "").strip() if concept_m else ""

    # Map stem -> title from README Tracklist lines: **[01_stem.txt](...)** — *Title*
    stem_titles: dict[str, str] = {}
    for m in re.finditer(r"\*\*\[(\d+_[^.\]]+)\.txt\]\([^)]+\)\*\*\s*[—-]\s*\*([^*]+)\*", readme_text):
        stem_titles[m.group(1)] = m.group(2).strip()

    # Discover numbered tracks from FLAC or MP3
    flac_dir = REPO_ROOT / "albums" / "flac" / "release" / album_id
    audio_files = sorted(flac_dir.glob("[0-9][0-9]_*.flac")) if flac_dir.exists() else []
    if not audio_files:
        audio_files = sorted(album_dir.glob("[0-9][0-9]_*.mp3"))

    tracks = []
    for af in audio_files:
        raw_stem = re.sub(r"_(win|mac|linux)$", "", af.stem)
        num_m = re.match(r"^(\d+)_(.+)$", raw_stem)
        if not num_m:
            continue
        t_num = int(num_m.group(1))
        pretty = stem_titles.get(raw_stem) or num_m.group(2).replace("_", " ").title()
        tracks.append(
            {
                "track_num": t_num,
                "stem": raw_stem,
                "title": pretty,
                "platforms": ["win"],
            }
        )

    if not tracks:
        sys.exit(f"ERROR: No numbered tracks found for album '{album_id}'.")

    return {
        "id": album_id,
        "title": title,
        "artist": artist,
        "artist_slug": artist_slug,
        "languages": languages,
        "styles": [],
        "concept": concept,
        "track_count": len(tracks),
        "tracks": tracks,
    }


def find_cover_image(album_dir: Path, artist_slug: str, explicit_cover: str | None) -> Path:
    if explicit_cover:
        p = Path(explicit_cover)
        if not p.exists():
            sys.exit(f"ERROR: Cover image not found: {p}")
        return p

    patterns = ["*_3000x3000.png", "*_2400x2400.png", "*_1024x1024.png", "cover.*", "*.png", "*.jpg"]
    for pat in patterns:
        matches = sorted(album_dir.glob(pat))
        if matches:
            return matches[0]

    # Fallback to artist icon
    artist_dir = REPO_ROOT / "albums" / "artists" / artist_slug
    for pat in [f"{artist_slug}_icon_3000x3000.png", f"{artist_slug}_icon_1024x1024.png", "*_icon_*.png"]:
        matches = sorted(artist_dir.glob(pat))
        if matches:
            print(f"[WARN] No album cover in {album_dir.name}/; using artist icon fallback: {matches[0].name}")
            return matches[0]

    sys.exit(f"ERROR: No cover image found in {album_dir} or {artist_dir}. Pass --cover <path>.")


def find_track_audio(album_id: str, stem: str, platforms: list[str]) -> Path:
    flac_dir = REPO_ROOT / "albums" / "flac" / "release" / album_id
    rel_dir = REPO_ROOT / "albums" / "release" / album_id
    suffixes = [f"_{p}" for p in platforms] + ["_win", ""]

    # Prefer lossless FLAC first
    for suf in suffixes:
        cand = flac_dir / f"{stem}{suf}.flac"
        if cand.exists():
            return cand
    flac_glob = sorted(flac_dir.glob(f"{stem}*.flac"))
    if flac_glob:
        return flac_glob[0]

    # Fallback to MP3 in release dir
    for suf in suffixes:
        cand = rel_dir / f"{stem}{suf}.mp3"
        if cand.exists():
            return cand
    mp3_glob = sorted(rel_dir.glob(f"{stem}*.mp3"))
    if mp3_glob:
        return mp3_glob[0]

    sys.exit(f"ERROR: Could not locate FLAC or MP3 for track stem '{stem}' in album '{album_id}'.")


def build_background(cover_img: Image.Image, size: tuple[int, int]) -> Image.Image:
    w, h = size
    # Scale cover to fill canvas (cover-fit)
    cw, ch = cover_img.size
    scale = max(w / cw, h / ch)
    resized = cover_img.resize((int(cw * scale), int(ch * scale)), Image.Resampling.LANCZOS)
    left = (resized.width - w) // 2
    top = (resized.height - h) // 2
    bg = resized.crop((left, top, left + w, top + h))
    bg = bg.filter(ImageFilter.GaussianBlur(radius=42))
    bg = ImageEnhance.Brightness(bg).enhance(0.32)
    bg = ImageEnhance.Color(bg).enhance(1.15)

    # Dark vignette overlay for readability
    overlay = Image.new("RGBA", (w, h), (10, 12, 18, 120))
    return Image.alpha_composite(bg.convert("RGBA"), overlay)


def add_rounded_cover(canvas: Image.Image, cover_img: Image.Image, box: tuple[int, int, int, int], radius: int = 28) -> None:
    x, y, w, h = box
    # Soft drop shadow
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle([x + 12, y + 18, x + w + 12, y + h + 18], radius=radius, fill=(0, 0, 0, 170))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=24))
    canvas.alpha_composite(shadow)

    # Rounded cover
    thumb = cover_img.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w, h], radius=radius, fill=255)
    canvas.paste(thumb, (x, y), mask)

    # Subtle gold rim border
    border = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle([x, y, x + w, y + h], radius=radius, outline=(245, 208, 138, 110), width=2)
    canvas.alpha_composite(border)


def render_track_slide(
    base_bg: Image.Image,
    cover_img: Image.Image,
    album_meta: dict[str, Any],
    tracks_info: list[dict[str, Any]],
    active_idx: int,
    out_path: Path,
) -> None:
    canvas = base_bg.copy()
    add_rounded_cover(canvas, cover_img, (110, 120, 660, 660), radius=28)

    draw = ImageDraw.Draw(canvas)
    artist = album_meta["artist"].upper()
    album_title = album_meta["title"]
    active = tracks_info[active_idx]

    # Left column under cover: Artist, Album Title, Now Playing badge
    f_artist = load_font(26, bold=True)
    f_album = load_font(44, bold=True, prefer_cjk=has_cjk(album_title))
    f_badge = load_font(20, bold=True)
    f_now = load_font(28, bold=True, prefer_cjk=has_cjk(active["title"]))

    draw.text((110, 808), artist, font=f_artist, fill=(245, 208, 138, 255))
    draw.text((110, 842), truncate_text(draw, album_title, f_album, 660), font=f_album, fill=(255, 255, 255, 255))

    # NOW PLAYING pill
    draw.rounded_rectangle([110, 910, 278, 944], radius=14, fill=(245, 208, 138, 45), outline=(245, 208, 138, 180), width=1)
    draw.text((126, 915), "NOW PLAYING", font=f_badge, fill=(245, 208, 138, 255))

    now_str = f"{active['track_num']:02d}. {active['title']}"
    draw.text((294, 910), truncate_text(draw, now_str, f_now, 490), font=f_now, fill=(245, 245, 250, 255))

    # Right column: Tracklist panel
    panel_x, panel_y, panel_w, panel_h = 840, 95, 975, 865
    panel = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(panel)
    pdraw.rounded_rectangle(
        [panel_x, panel_y, panel_x + panel_w, panel_y + panel_h],
        radius=24,
        fill=(14, 16, 24, 170),
        outline=(255, 255, 255, 32),
        width=1,
    )
    canvas.alpha_composite(panel)
    draw = ImageDraw.Draw(canvas)

    f_hdr = load_font(24, bold=True)
    f_sub = load_font(20, bold=False)
    draw.text((panel_x + 36, panel_y + 26), "TRACKLIST  •  FULL ALBUM", font=f_hdr, fill=(245, 208, 138, 235))
    langs = " · ".join(album_meta.get("languages", []))
    if langs:
        draw.text((panel_x + 36, panel_y + 58), truncate_text(draw, langs, f_sub, panel_w - 72), font=f_sub, fill=(185, 192, 210, 210))

    draw.line([(panel_x + 36, panel_y + 96), (panel_x + panel_w - 36, panel_y + 96)], fill=(255, 255, 255, 35), width=1)

    n_tracks = len(tracks_info)
    list_top = panel_y + 114
    avail_h = panel_h - 138
    row_h = min(68, max(42, avail_h // max(1, n_tracks)))
    font_size = 26 if row_h >= 58 else (23 if row_h >= 48 else 20)

    for idx, tr in enumerate(tracks_info):
        y = list_top + idx * row_h
        is_active = idx == active_idx
        cjk = has_cjk(tr["title"])
        f_row = load_font(font_size, bold=is_active, prefer_cjk=cjk)
        f_time = load_font(max(18, font_size - 3), bold=is_active)

        if is_active:
            hl = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            hdraw = ImageDraw.Draw(hl)
            hdraw.rounded_rectangle(
                [panel_x + 22, y - 4, panel_x + panel_w - 22, y + row_h - 8],
                radius=12,
                fill=(245, 208, 138, 42),
                outline=(245, 208, 138, 175),
                width=2,
            )
            canvas.alpha_composite(hl)
            draw = ImageDraw.Draw(canvas)
            text_color = (255, 255, 255, 255)
            num_color = (245, 208, 138, 255)
        else:
            text_color = (195, 200, 214, 185 if idx > active_idx else 140)
            num_color = (145, 152, 170, 170)

        num_label = f"{tr['track_num']:02d}"
        dur_label = format_timestamp(tr["duration"])
        text_y = y + max(2, (row_h - font_size) // 2 - 5)

        draw.text((panel_x + 42, text_y), num_label, font=f_time, fill=num_color)
        title_str = truncate_text(draw, tr["title"], f_row, panel_w - 210)
        draw.text((panel_x + 92, text_y), title_str, font=f_row, fill=text_color)

        dur_w = draw.textlength(dur_label, font=f_time)
        draw.text((panel_x + panel_w - 42 - dur_w, text_y + 2), dur_label, font=f_time, fill=num_color)

    canvas.convert("RGB").save(out_path, "PNG", optimize=True)


def render_thumbnail(cover_img: Image.Image, album_meta: dict[str, Any], out_path: Path) -> None:
    w, h = 1280, 720
    canvas = build_background(cover_img, (w, h))
    add_rounded_cover(canvas, cover_img, (75, 90, 540, 540), radius=24)

    draw = ImageDraw.Draw(canvas)
    f_badge = load_font(28, bold=True)
    f_artist = load_font(42, bold=True)
    title = album_meta["title"]
    f_title = load_font(74, bold=True, prefer_cjk=has_cjk(title))
    f_sub = load_font(30, bold=False)

    # FULL ALBUM badge
    draw.rounded_rectangle([670, 145, 915, 200], radius=14, fill=(245, 208, 138, 235))
    draw.text((696, 155), "FULL ALBUM", font=f_badge, fill=(18, 20, 28, 255))

    draw.text((670, 235), album_meta["artist"].upper(), font=f_artist, fill=(245, 208, 138, 255))
    draw.text((670, 295), truncate_text(draw, title, f_title, 560), font=f_title, fill=(255, 255, 255, 255))

    styles = " • ".join(album_meta.get("styles", [])[:3])
    if styles:
        draw.text((670, 405), truncate_text(draw, styles, f_sub, 560), font=f_sub, fill=(220, 224, 235, 235))

    track_info = f"{album_meta.get('track_count', '')} Tracks"
    langs = album_meta.get("languages", [])
    if langs:
        track_info += f"  •  {' / '.join(langs[:5])}"
    draw.text((670, 460), truncate_text(draw, track_info, f_sub, 560), font=f_sub, fill=(180, 188, 205, 220))

    canvas.convert("RGB").save(out_path, "PNG", optimize=True)


def build_youtube_metadata(
    album_meta: dict[str, Any],
    tracks_info: list[dict[str, Any]],
    smart_link: str,
    video_path: Path,
    thumb_path: Path,
) -> tuple[str, dict[str, Any]]:
    album_id = album_meta["id"]
    artist = album_meta["artist"]
    title = album_meta["title"]
    styles = album_meta.get("styles", [])
    languages = album_meta.get("languages", [])

    yt_title = SEO_TITLE_OVERRIDES.get(
        album_id,
        f"{artist} – {title} (Full Album) | {' & '.join(styles[:2]) or album_meta.get('primary_genre', 'Music')}",
    )

    chapter_lines = [
        f"{format_timestamp(tr['start_sec'])} {tr['track_num']:02d}. {tr['title']}"
        for tr in tracks_info
    ]

    hashtags = [
        f"#{artist.replace(' ', '')}",
        "#FullAlbum",
        *[f"#{s.replace(' ', '').replace('-', '')}" for s in styles[:3]],
    ]

    link_block = (
        f"🎧 Stream & Download on Spotify, Apple Music & more: {smart_link}\n"
        if smart_link
        else "🎧 Stream & Download on Spotify, Apple Music & more: [ADD SMART LINK]\n"
    )

    description = (
        f"{link_block}\n"
        f"{album_meta.get('concept', '')}\n\n"
        f"Tracklist:\n"
        + "\n".join(chapter_lines)
        + "\n\n"
        f"Artist: {artist}\n"
        f"Album: {title}\n"
        f"Languages: {', '.join(languages)}\n"
        f"Genres: {', '.join(styles)}\n\n"
        + " ".join(hashtags)
        + "\n"
    )

    tags = [
        artist,
        f"{artist} {title}",
        f"{title} full album",
        "full album",
        "study music",
        "focus music",
        *[s.lower() for s in styles],
        *[f"{lang.lower()} music" for lang in languages],
    ]

    pinned_comment = (
        f"Which language pair / track is your favorite? Comment the timestamp 👇 "
        f"Stream on Spotify & Apple Music: {smart_link or '[ADD SMART LINK]'}"
    )

    meta_json = {
        "album_id": album_id,
        "artist": artist,
        "album_title": title,
        "youtube_title": yt_title,
        "description": description,
        "tags": tags[:30],
        "category_id": "10",  # YouTube category 10 = Music
        "privacy_status": "private",  # Safe default; flip to public or schedule via publish_at
        "video_file": str(video_path),
        "thumbnail_file": str(thumb_path),
        "pinned_comment": pinned_comment,
        "chapters": [
            {
                "track_num": tr["track_num"],
                "title": tr["title"],
                "start_sec": round(tr["start_sec"], 3),
                "timestamp": format_timestamp(tr["start_sec"]),
            }
            for tr in tracks_info
        ],
    }
    return description, meta_json


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate YouTube Full-Album Video (1080p) + Chapters + Thumbnail.")
    parser.add_argument("--album", required=True, help="Release album ID in albums/release/<album-id> (e.g. hundred-voices)")
    parser.add_argument("--cover", default=None, help="Optional explicit path to album cover PNG/JPG")
    parser.add_argument("--gap", type=float, default=1.8, help="Silence gap between tracks in seconds (default: 1.8)")
    parser.add_argument("--mode", choices=["visualizer", "static"], default="visualizer", help="Visual mode (default: visualizer)")
    parser.add_argument("--encoder", choices=["auto", "nvenc", "libx264"], default="auto", help="H.264 encoder (default: auto)")
    parser.add_argument("--smart-link", default="", help="Smart Link URL for YouTube description lines 1-2")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_ROOT), help="Output directory (default: promo_output/)")
    parser.add_argument("--preview", type=float, default=0.0, help="Preview mode: truncate each track to N seconds (e.g. 5)")
    parser.add_argument("--max-tracks", type=int, default=0, help="Optional limit on number of tracks (useful with --preview)")
    args = parser.parse_args()

    check_ffmpeg()

    album_dir = REPO_ROOT / "albums" / "release" / args.album
    album_meta = load_album_metadata(args.album)
    artist_slug = album_meta.get("artist_slug", album_meta["artist"].lower().replace(" ", "-"))
    cover_path = find_cover_image(album_dir, artist_slug, args.cover)
    encoder = detect_encoder(args.encoder)

    out_dir = Path(args.output_dir) / args.album
    out_dir.mkdir(parents=True, exist_ok=True)

    tracks = album_meta["tracks"]
    if args.max_tracks > 0:
        tracks = tracks[: args.max_tracks]

    print(f"=== YouTube Full-Album Video Generator ===")
    print(f"Album   : {album_meta['artist']} - {album_meta['title']} ({len(tracks)} tracks)")
    print(f"Cover   : {cover_path}")
    print(f"Mode    : {args.mode} | Encoder: {encoder} | Gap: {args.gap}s")
    if args.preview > 0:
        print(f"PREVIEW : {args.preview}s per track")

    # 1. Inspect tracks & compute exact chapter timestamps
    tracks_info: list[dict[str, Any]] = []
    cursor_sec = 0.0
    for idx, tr in enumerate(tracks):
        audio_path = find_track_audio(args.album, tr["stem"], tr.get("platforms", ["win"]))
        full_dur = get_audio_duration(audio_path)
        seg_dur = min(full_dur, args.preview) if args.preview > 0 else full_dur
        gap_after = args.gap if idx < len(tracks) - 1 else 0.0

        tracks_info.append(
            {
                "track_num": tr["track_num"],
                "title": tr["title"],
                "audio_path": audio_path,
                "duration": full_dur,
                "render_duration": seg_dur,
                "slide_duration": seg_dur + gap_after,
                "start_sec": cursor_sec,
            }
        )
        cursor_sec += seg_dur + gap_after

    total_dur = cursor_sec
    print(f"Total duration: {format_timestamp(total_dur)} ({total_dur:.1f}s)")

    cover_img = Image.open(cover_path).convert("RGB")
    base_bg = build_background(cover_img, (VIDEO_W, VIDEO_H))

    suffix = "_preview" if args.preview > 0 else "_full_album"
    video_path = out_dir / f"{artist_slug}_{args.album}{suffix}.mp4"
    thumb_path = out_dir / "thumbnail_1280x720.png"
    desc_path = out_dir / "youtube_description.txt"
    meta_path = out_dir / "youtube_metadata.json"

    # 2. Render YouTube 16:9 thumbnail
    print("Rendering 1280x720 YouTube thumbnail...")
    render_thumbnail(cover_img, album_meta, thumb_path)

    # 3. Render slides, concatenate master audio, and encode final MP4 in a temp dir
    with tempfile.TemporaryDirectory(prefix="yt_album_") as tmp:
        tmp_dir = Path(tmp)
        slides_txt = tmp_dir / "slides.txt"
        master_wav = tmp_dir / "master_audio.wav"

        print(f"Rendering {len(tracks_info)} track slides (1920x1080)...")
        slide_lines: list[str] = []
        last_slide: Path | None = None
        for idx, tr in enumerate(tracks_info):
            slide_png = tmp_dir / f"slide_{idx:02d}.png"
            render_track_slide(base_bg, cover_img, album_meta, tracks_info, idx, slide_png)
            escaped = str(slide_png).replace("\\", "/").replace("'", "'\\''")
            slide_lines.append(f"file '{escaped}'")
            slide_lines.append(f"duration {tr['slide_duration']:.4f}")
            last_slide = slide_png
        # FFmpeg concat demuxer requires repeating the last file without duration
        if last_slide is not None:
            escaped = str(last_slide).replace("\\", "/").replace("'", "'\\''")
            slide_lines.append(f"file '{escaped}'")
        slides_txt.write_text("\n".join(slide_lines) + "\n", encoding="utf-8")

        # Build single continuous lossless WAV with exact silence gaps
        print("Concatenating master audio with smooth silence gaps...")
        audio_cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "warning"]
        filter_parts: list[str] = []
        concat_inputs: list[str] = []

        for idx, tr in enumerate(tracks_info):
            if args.preview > 0:
                audio_cmd += ["-t", f"{tr['render_duration']:.4f}"]
            audio_cmd += ["-i", str(tr["audio_path"])]
            filter_parts.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]"
            )
            concat_inputs.append(f"[a{idx}]")
            if idx < len(tracks_info) - 1 and args.gap > 0:
                filter_parts.append(
                    f"aevalsrc=0:channel_layout=stereo:sample_rate=48000:duration={args.gap:.4f}[g{idx}]"
                )
                concat_inputs.append(f"[g{idx}]")

        n_segs = len(concat_inputs)
        filter_complex = ";".join(filter_parts) + f";{''.join(concat_inputs)}concat=n={n_segs}:v=0:a=1[outa]"
        audio_cmd += ["-filter_complex", filter_complex, "-map", "[outa]", "-c:a", "pcm_s16le", str(master_wav)]
        run_cmd(audio_cmd)

        # Encode final 1080p MP4
        print(f"Encoding 1080p MP4 ({args.mode}, {encoder})...")
        vid_cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning", "-stats",
            "-f", "concat", "-safe", "0", "-i", str(slides_txt),
            "-i", str(master_wav),
        ]

        if args.mode == "visualizer":
            # Subtle gold waveform bar along the bottom edge
            vfilter = (
                f"[1:a]showwaves=s={VIDEO_W}x72:mode=cline:rate={FPS}:colors=0xf5d08a@0.78:scale=sqrt[wave];"
                f"[0:v]fps={FPS},format=rgba[bg];"
                f"[bg][wave]overlay=0:{VIDEO_H - 86}:shortest=1,format=yuv420p[outv]"
            )
            vid_cmd += ["-filter_complex", vfilter, "-map", "[outv]", "-map", "1:a"]
        else:
            vid_cmd += ["-map", "0:v", "-map", "1:a", "-vf", f"fps={FPS},format=yuv420p"]

        if encoder == "h264_nvenc":
            vid_cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-b:v", "0"]
        else:
            vid_cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-tune", "stillimage"]

        vid_cmd += [
            "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
            "-movflags", "+faststart",
            "-shortest",
            str(video_path),
        ]
        run_cmd(vid_cmd)

    # 4. Write YouTube description & metadata JSON
    desc_text, meta_json = build_youtube_metadata(album_meta, tracks_info, args.smart_link, video_path, thumb_path)
    desc_path.write_text(desc_text, encoding="utf-8")
    meta_path.write_text(json.dumps(meta_json, indent=2, ensure_ascii=False), encoding="utf-8")

    size_mb = video_path.stat().st_size / (1024 * 1024)
    print("\n=== Done! ===")
    print(f"Video       : {video_path} ({size_mb:.2f} MB)")
    print(f"Thumbnail   : {thumb_path}")
    print(f"Description : {desc_path}")
    print(f"Metadata    : {meta_path}")


if __name__ == "__main__":
    main()
