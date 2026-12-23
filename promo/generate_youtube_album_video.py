#!/usr/bin/env python3
r"""
YouTube Full-Album Video Generator (Local PC — Python + Pillow + FFmpeg)

Generates a YouTube-ready 1920x1080 Full-Album MP4, 1280x720 Thumbnail PNG,
exact 00:00 chapter timestamps, YouTube description, and structured metadata JSON
directly from an album in `albums/release/<album-id>/` and lossless FLAC masters
in `albums/flac/release/<album-id>/`.

Each Duoaura album automatically gets a unique visual theme:
  - Distinct accent color palette (rim, active track highlight, progress, wave)
  - Distinct animated per-track song progress bar (resets 0% -> 100% each track):
      * opposites          -> dual_pulse       (opposing gold & cyan energy core)
      * protylezhnosti     -> particle_stream  (glowing comet emitting drifting particles)
      * hundred-voices     -> jumping_steps    (jumping luminous point leaving lit steps)
      * sto-holosiv        -> choir_ripples    (moving orb sending concentric ripples)
      * el-alma-del-arte   -> brush_ribbon     (sinusoidal painted silk ribbon + sparks)
      * mythical-of-sound  -> constellation    (plucked vibrating string & lit star nodes)
      * the-whisper-of-art -> kintsugi_gold    (molten gold seam filling jagged fracture)
  - Distinct FFmpeg audio-reactive visualizer mode

All generated files are written to `promo_output/<album-id>/` (excluded by .gitignore).

Examples:
    # Preview a specific album's unique progress bar & visualizer in ~5 seconds:
    .\.venv\Scripts\python.exe promo\generate_youtube_album_video.py --album hundred-voices --preview 6 --max-tracks 2

    # Full album render:
    .\.venv\Scripts\python.exe promo\generate_youtube_album_video.py --album protylezhnosti --smart-link "https://ffm.bio/3z40lmd"
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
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
STRIP_H = 92
FPS = 30

# SEO title templates from PROMOTION_STRATEGY.md
SEO_TITLE_OVERRIDES = {
    "opposites": "Duoaura – Opposites (Full Album) | Multilingual Electro-Pop, Synth-Pop & Dreamy Synthwave",
    "protylezhnosti": "Duoaura – Протилежності (Full Album / Повний Альбом) | Український Електро-Поп & Синтвейв",
    "hundred-voices": "Duoaura – Hundred Voices (Full Album) | Epic Studio Choir & Grand Piano Cinematic Music",
    "sto-holosiv": "Duoaura – Сто Голосів (Повний Альбом) | Хор, Рояль та Кінематографічна Музика",
    "el-alma-del-arte": "Duoaura – El Alma del Arte (Full Album) | Spanish Art-Pop & Mediterranean Synth-Pop",
    "mythical-of-sound": "Duoaura – Mythical of Sound (Full Album) | Acoustic Chamber & Multilingual Vocal Music",
    "the-whisper-of-art": "Duoaura – The Whisper of Art (Full Album) | Neoclassical Art-Pop & Chamber Electronic",
}

# Unique visual identity per album
ALBUM_THEMES: dict[str, dict[str, Any]] = {
    "opposites": {
        "style": "dual_pulse",
        "accent": (245, 208, 138),
        "secondary": (102, 224, 255),
        "wave_hex": "0xf5d08a@0.72",
        "wave_mode": "cline",
    },
    "protylezhnosti": {
        "style": "particle_stream",
        "accent": (90, 232, 255),
        "secondary": (255, 210, 110),
        "wave_hex": "0x5ae8ff@0.72",
        "wave_mode": "p2p",
    },
    "hundred-voices": {
        "style": "jumping_steps",
        "accent": (248, 214, 132),
        "secondary": (255, 245, 215),
        "wave_hex": "0xf8d684@0.75",
        "wave_mode": "freqs",
    },
    "sto-holosiv": {
        "style": "choir_ripples",
        "accent": (110, 196, 255),
        "secondary": (255, 218, 102),
        "wave_hex": "0x6ec4ff@0.75",
        "wave_mode": "line",
    },
    "el-alma-del-arte": {
        "style": "brush_ribbon",
        "accent": (255, 162, 112),
        "secondary": (255, 224, 150),
        "wave_hex": "0xffa270@0.76",
        "wave_mode": "point",
    },
    "mythical-of-sound": {
        "style": "constellation",
        "accent": (228, 188, 128),
        "secondary": (200, 226, 255),
        "wave_hex": "0xe4bc80@0.72",
        "wave_mode": "cline",
    },
    "the-whisper-of-art": {
        "style": "kintsugi_gold",
        "accent": (255, 204, 84),
        "secondary": (255, 240, 192),
        "wave_hex": "0xffcc54@0.76",
        "wave_mode": "freqs",
    },
}

DEFAULT_THEME = ALBUM_THEMES["opposites"]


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
    concept = (
        re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", concept_m.group(1)).replace("**", "").replace("*", "").strip()
        if concept_m
        else ""
    )

    stem_titles: dict[str, str] = {}
    for m in re.finditer(r"\*\*\[(\d+_[^.\]]+)\.txt\]\([^)]+\)\*\*\s*[—-]\s*\*([^*]+)\*", readme_text):
        stem_titles[m.group(1)] = m.group(2).strip()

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


def load_smart_link_default(artist_slug: str) -> str:
    p = REPO_ROOT / "albums" / "artists" / artist_slug / "promo_config.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8")).get("branding", {}).get("smart_link", "")
        except Exception:
            return ""
    return ""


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

    for suf in suffixes:
        cand = flac_dir / f"{stem}{suf}.flac"
        if cand.exists():
            return cand
    flac_glob = sorted(flac_dir.glob(f"{stem}*.flac"))
    if flac_glob:
        return flac_glob[0]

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
    cw, ch = cover_img.size
    scale = max(w / cw, h / ch)
    resized = cover_img.resize((int(cw * scale), int(ch * scale)), Image.Resampling.LANCZOS)
    left = (resized.width - w) // 2
    top = (resized.height - h) // 2
    bg = resized.crop((left, top, left + w, top + h))
    bg = bg.filter(ImageFilter.GaussianBlur(radius=42))
    bg = ImageEnhance.Brightness(bg).enhance(0.32)
    bg = ImageEnhance.Color(bg).enhance(1.15)
    overlay = Image.new("RGBA", (w, h), (10, 12, 18, 120))
    return Image.alpha_composite(bg.convert("RGBA"), overlay)


def add_rounded_cover(
    canvas: Image.Image,
    cover_img: Image.Image,
    box: tuple[int, int, int, int],
    accent: tuple[int, int, int],
    radius: int = 28,
) -> None:
    x, y, w, h = box
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle([x + 12, y + 18, x + w + 12, y + h + 18], radius=radius, fill=(0, 0, 0, 170))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=24))
    canvas.alpha_composite(shadow)

    thumb = cover_img.convert("RGBA").resize((w, h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w, h], radius=radius, fill=255)
    canvas.paste(thumb, (x, y), mask)

    border = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle(
        [x, y, x + w, y + h], radius=radius, outline=(*accent, 130), width=2
    )
    canvas.alpha_composite(border)


def render_track_slide(
    base_bg: Image.Image,
    cover_img: Image.Image,
    album_meta: dict[str, Any],
    tracks_info: list[dict[str, Any]],
    active_idx: int,
    theme: dict[str, Any],
    out_path: Path,
) -> None:
    accent = theme["accent"]
    canvas = base_bg.copy()
    add_rounded_cover(canvas, cover_img, (110, 96, 635, 635), accent=accent, radius=28)

    draw = ImageDraw.Draw(canvas)
    artist = album_meta["artist"].upper()
    album_title = album_meta["title"]
    active = tracks_info[active_idx]

    f_artist = load_font(25, bold=True)
    f_album = load_font(42, bold=True, prefer_cjk=has_cjk(album_title))
    f_badge = load_font(19, bold=True)
    f_now = load_font(26, bold=True, prefer_cjk=has_cjk(active["title"]))

    draw.text((110, 756), artist, font=f_artist, fill=(*accent, 255))
    draw.text((110, 788), truncate_text(draw, album_title, f_album, 640), font=f_album, fill=(255, 255, 255, 255))

    draw.rounded_rectangle(
        [110, 852, 272, 886], radius=14, fill=(*accent, 45), outline=(*accent, 185), width=1
    )
    draw.text((125, 857), "NOW PLAYING", font=f_badge, fill=(*accent, 255))

    now_str = f"{active['track_num']:02d}. {active['title']}"
    draw.text((288, 852), truncate_text(draw, now_str, f_now, 470), font=f_now, fill=(245, 245, 250, 255))

    # Right column: Tracklist panel (leaves bottom 160px clear for progress bar + waveform)
    panel_x, panel_y, panel_w, panel_h = 830, 82, 985, 818
    panel = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(panel)
    pdraw.rounded_rectangle(
        [panel_x, panel_y, panel_x + panel_w, panel_y + panel_h],
        radius=24,
        fill=(14, 16, 24, 172),
        outline=(255, 255, 255, 34),
        width=1,
    )
    canvas.alpha_composite(panel)
    draw = ImageDraw.Draw(canvas)

    f_hdr = load_font(23, bold=True)
    f_sub = load_font(19, bold=False)
    draw.text((panel_x + 36, panel_y + 24), "TRACKLIST  •  FULL ALBUM", font=f_hdr, fill=(*accent, 238))
    langs = " · ".join(album_meta.get("languages", []))
    if langs:
        draw.text(
            (panel_x + 36, panel_y + 54),
            truncate_text(draw, langs, f_sub, panel_w - 72),
            font=f_sub,
            fill=(185, 192, 210, 210),
        )

    draw.line([(panel_x + 36, panel_y + 90), (panel_x + panel_w - 36, panel_y + 90)], fill=(255, 255, 255, 35), width=1)

    n_tracks = len(tracks_info)
    list_top = panel_y + 106
    avail_h = panel_h - 126
    row_h = min(66, max(40, avail_h // max(1, n_tracks)))
    font_size = 25 if row_h >= 56 else (22 if row_h >= 46 else 19)

    for idx, tr in enumerate(tracks_info):
        y = list_top + idx * row_h
        is_active = idx == active_idx
        cjk = has_cjk(tr["title"])
        f_row = load_font(font_size, bold=is_active, prefer_cjk=cjk)
        f_time = load_font(max(17, font_size - 3), bold=is_active)

        if is_active:
            hl = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            hdraw = ImageDraw.Draw(hl)
            hdraw.rounded_rectangle(
                [panel_x + 22, y - 3, panel_x + panel_w - 22, y + row_h - 7],
                radius=12,
                fill=(*accent, 42),
                outline=(*accent, 180),
                width=2,
            )
            canvas.alpha_composite(hl)
            draw = ImageDraw.Draw(canvas)
            text_color = (255, 255, 255, 255)
            num_color = (*accent, 255)
        else:
            text_color = (195, 200, 214, 185 if idx > active_idx else 140)
            num_color = (145, 152, 170, 170)

        num_label = f"{tr['track_num']:02d}"
        dur_label = format_timestamp(tr["duration"])
        text_y = y + max(2, (row_h - font_size) // 2 - 4)

        draw.text((panel_x + 42, text_y), num_label, font=f_time, fill=num_color)
        title_str = truncate_text(draw, tr["title"], f_row, panel_w - 210)
        draw.text((panel_x + 92, text_y), title_str, font=f_row, fill=text_color)

        dur_w = draw.textlength(dur_label, font=f_time)
        draw.text((panel_x + panel_w - 42 - dur_w, text_y + 2), dur_label, font=f_time, fill=num_color)

    canvas.convert("RGB").save(out_path, "PNG", optimize=True)


def render_thumbnail(
    cover_img: Image.Image,
    album_meta: dict[str, Any],
    theme: dict[str, Any],
    out_path: Path,
) -> None:
    accent = theme["accent"]
    w, h = 1280, 720
    canvas = build_background(cover_img, (w, h))
    add_rounded_cover(canvas, cover_img, (75, 90, 540, 540), accent=accent, radius=24)

    draw = ImageDraw.Draw(canvas)
    f_badge = load_font(28, bold=True)
    f_artist = load_font(42, bold=True)
    title = album_meta["title"]
    f_title = load_font(74, bold=True, prefer_cjk=has_cjk(title))
    f_sub = load_font(30, bold=False)

    draw.rounded_rectangle([670, 145, 915, 200], radius=14, fill=(*accent, 235))
    draw.text((696, 155), "FULL ALBUM", font=f_badge, fill=(18, 20, 28, 255))

    draw.text((670, 235), album_meta["artist"].upper(), font=f_artist, fill=(*accent, 255))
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


# ---------------------------------------------------------------------------
# Animated Per-Track Song Progress Strip Renderer (1920x92 RGBA piped to FFmpeg)
# ---------------------------------------------------------------------------
class ProgressStripRenderer:
    """Fast RGBA strip generator with 7 distinct animated song-progress styles."""

    def __init__(self, style: str, accent: tuple[int, int, int], secondary: tuple[int, int, int]) -> None:
        self.style = style
        self.accent = accent
        self.secondary = secondary
        self.bar_x0 = 195
        self.bar_x1 = VIDEO_W - 195
        self.bar_w = self.bar_x1 - self.bar_x0
        self.bar_y = STRIP_H // 2 + 4
        self.font_time = load_font(22, bold=True)

        # Persistent particle pool for particle_stream / brush_ribbon / kintsugi_gold
        self.rng = random.Random(42)
        self.particles: list[list[float]] = []  # [x, y, vx, vy, life, max_life, size, use_sec]

        # Precomputed jagged Kintsugi seam offsets along bar_w
        self.kintsugi_pts: list[tuple[float, float]] = []
        segs = 64
        for i in range(segs + 1):
            frac = i / segs
            x = self.bar_x0 + frac * self.bar_w
            dy = 0.0 if i in (0, segs) else self.rng.uniform(-11.0, 11.0)
            self.kintsugi_pts.append((x, self.bar_y + dy))

        # Precomputed Constellation star node positions (28 nodes)
        self.star_nodes: list[tuple[float, float]] = []
        n_stars = 28
        for i in range(n_stars):
            frac = i / (n_stars - 1)
            x = self.bar_x0 + frac * self.bar_w
            y = self.bar_y + math.sin(i * 1.15) * 14.0 + (4.0 if i % 2 == 0 else -4.0)
            self.star_nodes.append((x, y))

    def _draw_times(self, draw: ImageDraw.ImageDraw, elapsed: float, duration: float) -> None:
        left_txt = format_timestamp(elapsed)
        right_txt = format_timestamp(duration)
        draw.text((110, self.bar_y - 13), left_txt, font=self.font_time, fill=(*self.accent, 240))
        rw = draw.textlength(right_txt, font=self.font_time)
        draw.text((VIDEO_W - 110 - rw, self.bar_y - 13), right_txt, font=self.font_time, fill=(210, 215, 228, 200))

    def _glow_dot(self, draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int]) -> None:
        draw.ellipse([cx - r * 2.4, cy - r * 2.4, cx + r * 2.4, cy + r * 2.4], fill=(*color, 45))
        draw.ellipse([cx - r * 1.5, cy - r * 1.5, cx + r * 1.5, cy + r * 1.5], fill=(*color, 110))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 245))

    def render_frame(self, progress: float, elapsed: float, duration: float, t_global: float) -> bytes:
        progress = max(0.0, min(1.0, progress))
        img = Image.new("RGBA", (VIDEO_W, STRIP_H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        x0, x1, y = self.bar_x0, self.bar_x1, self.bar_y
        head_x = x0 + progress * self.bar_w
        acc = self.accent
        sec = self.secondary

        if self.style == "particle_stream":
            # Sleek rail + filled gradient-feel bar + comet head emitting drifting particles
            draw.rounded_rectangle([x0, y - 3, x1, y + 3], radius=3, fill=(255, 255, 255, 42))
            if head_x > x0 + 2:
                draw.rounded_rectangle([x0, y - 4, head_x, y + 4], radius=4, fill=(*acc, 225))
            # Emit 3 new particles at the progress head
            for _ in range(3):
                self.particles.append([
                    head_x + self.rng.uniform(-3, 3),
                    y + self.rng.uniform(-4, 4),
                    self.rng.uniform(-2.6, -0.4),
                    self.rng.uniform(-1.9, 1.9),
                    0.0,
                    self.rng.uniform(14.0, 32.0),
                    self.rng.uniform(2.0, 5.0),
                    1.0 if self.rng.random() < 0.45 else 0.0,
                ])
            alive: list[list[float]] = []
            for p in self.particles:
                p[0] += p[2]
                p[1] += p[3]
                p[3] *= 0.96
                p[4] += 1.0
                if p[4] < p[5]:
                    alpha = int(235 * (1.0 - p[4] / p[5]))
                    r = p[6] * (1.0 - 0.55 * (p[4] / p[5]))
                    col = sec if p[7] > 0.5 else acc
                    draw.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(*col, alpha))
                    alive.append(p)
            self.particles = alive[-160:]
            self._glow_dot(draw, head_x, y, 7.0, acc)

        elif self.style == "jumping_steps":
            # Stepping stones across the bar; a glowing point hops in smooth arcs leaving lit steps behind!
            n_steps = 44
            step_dx = self.bar_w / (n_steps - 1)
            f_step = progress * (n_steps - 1)
            cur_idx = int(f_step)
            sub_frac = f_step - cur_idx

            # Subtle baseline connecting steps
            draw.line([(x0, y + 8), (x1, y + 8)], fill=(255, 255, 255, 28), width=2)

            for i in range(n_steps):
                sx = x0 + i * step_dx
                if i <= cur_idx:
                    # Lit step left behind as progress
                    age = cur_idx - i
                    glow_a = 235 if age < 4 else 165
                    h_box = 10 if age < 3 else 7
                    draw.rounded_rectangle(
                        [sx - 6, y + 8 - h_box, sx + 6, y + 10],
                        radius=3,
                        fill=(*acc, glow_a),
                    )
                    if age == 0:
                        draw.ellipse([sx - 10, y + 2, sx + 10, y + 14], fill=(*sec, 95))
                else:
                    # Unvisited future step
                    draw.rounded_rectangle([sx - 4, y + 5, sx + 4, y + 10], radius=2, fill=(255, 255, 255, 52))

            # Parabolic hop arc from step cur_idx -> cur_idx + 1
            jump_h = 28.0 * math.sin(math.pi * sub_frac)
            dot_x = x0 + f_step * step_dx
            dot_y = (y + 3) - jump_h
            # Faint trail arc behind the jumper
            for k in (1, 2, 3):
                bf = max(0.0, sub_frac - k * 0.11)
                tx = x0 + (cur_idx + bf) * step_dx
                ty = (y + 3) - 28.0 * math.sin(math.pi * bf)
                tr = max(2.0, 5.5 - k * 1.2)
                draw.ellipse([tx - tr, ty - tr, tx + tr, ty + tr], fill=(*sec, 130 - k * 30))
            self._glow_dot(draw, dot_x, dot_y, 6.5, acc)

        elif self.style == "choir_ripples":
            # Smooth choral rail + concentric ripples expanding from the moving orb
            draw.rounded_rectangle([x0, y - 3, x1, y + 3], radius=3, fill=(255, 255, 255, 38))
            if head_x > x0 + 2:
                draw.rounded_rectangle([x0, y - 4, head_x, y + 4], radius=4, fill=(*acc, 210))
            # Illuminated harmonic dots along completed portion
            n_dots = 36
            for i in range(n_dots):
                dx = x0 + (i / (n_dots - 1)) * self.bar_w
                if dx <= head_x:
                    pulse = 2.5 + 2.0 * math.sin(t_global * 4.5 - i * 0.55)
                    draw.ellipse([dx - pulse, y - pulse, dx + pulse, y + pulse], fill=(*sec, 175))
            # 3 expanding concentric ripples around head_x
            for ring in range(3):
                phase = (t_global * 1.3 + ring / 3.0) % 1.0
                rr = 8.0 + phase * 32.0
                alpha = int(170 * (1.0 - phase))
                col = sec if ring % 2 == 1 else acc
                draw.ellipse([head_x - rr, y - rr * 0.72, head_x + rr, y + rr * 0.72], outline=(*col, alpha), width=2)
            self._glow_dot(draw, head_x, y, 6.5, acc)

        elif self.style == "brush_ribbon":
            # Painterly sinusoidal silk ribbon progressively drawn across canvas + warm sparks
            pts_bg = [
                (x0 + (i / 120) * self.bar_w, y + math.sin(i * 0.25 + t_global * 2.2) * 8.0)
                for i in range(121)
            ]
            draw.line(pts_bg, fill=(255, 255, 255, 38), width=3)
            max_i = max(1, int(progress * 120))
            pts_fg = pts_bg[: max_i + 1]
            if len(pts_fg) >= 2:
                draw.line(pts_fg, fill=(*acc, 225), width=6)
                pts_inner = [(px, py - 2) for px, py in pts_fg]
                draw.line(pts_inner, fill=(*sec, 165), width=2)
            hx, hy = pts_fg[-1]
            self._glow_dot(draw, hx, hy, 7.0, sec)

        elif self.style == "constellation":
            # Plucked acoustic string connecting glowing star nodes
            for i in range(len(self.star_nodes) - 1):
                p1, p2 = self.star_nodes[i], self.star_nodes[i + 1]
                frac_end = (i + 1) / (len(self.star_nodes) - 1)
                frac_start = i / (len(self.star_nodes) - 1)
                if progress >= frac_end:
                    draw.line([p1, p2], fill=(*acc, 215), width=3)
                elif progress > frac_start:
                    t = (progress - frac_start) / (frac_end - frac_start)
                    mx = p1[0] + (p2[0] - p1[0]) * t
                    my = p1[1] + (p2[1] - p1[1]) * t
                    draw.line([p1, (mx, my)], fill=(*acc, 235), width=3)
                    draw.line([(mx, my), p2], fill=(255, 255, 255, 36), width=2)
                    self._glow_dot(draw, mx, my, 6.0, sec)
                else:
                    draw.line([p1, p2], fill=(255, 255, 255, 34), width=2)

            for i, (sx, sy) in enumerate(self.star_nodes):
                frac = i / (len(self.star_nodes) - 1)
                if frac <= progress:
                    twinkle = 4.0 + 1.8 * math.sin(t_global * 4.0 + i)
                    draw.ellipse([sx - twinkle, sy - twinkle, sx + twinkle, sy + twinkle], fill=(*sec, 220))
                else:
                    draw.ellipse([sx - 3, sy - 3, sx + 3, sy + 3], fill=(255, 255, 255, 65))

        elif self.style == "kintsugi_gold":
            # Jagged artistic crack filling progressively with molten gold leaf glow
            draw.line(self.kintsugi_pts, fill=(255, 255, 255, 42), width=3)
            max_i = max(1, int(progress * (len(self.kintsugi_pts) - 1)))
            lit_pts = self.kintsugi_pts[: max_i + 1]
            if len(lit_pts) >= 2:
                draw.line(lit_pts, fill=(*acc, 95), width=11)
                draw.line(lit_pts, fill=(*acc, 235), width=5)
                draw.line(lit_pts, fill=(*sec, 220), width=2)
            hx, hy = lit_pts[-1]
            self._glow_dot(draw, hx, hy, 7.5, acc)

        else:  # dual_pulse (opposites default)
            draw.rounded_rectangle([x0, y - 3, x1, y + 3], radius=3, fill=(255, 255, 255, 42))
            if head_x > x0 + 2:
                draw.rounded_rectangle([x0, y - 5, head_x, y], radius=3, fill=(*acc, 225))
                draw.rounded_rectangle([x0, y, head_x, y + 5], radius=3, fill=(*sec, 210))
            pulse = 6.5 + 2.0 * math.sin(t_global * 6.0)
            self._glow_dot(draw, head_x, y, pulse, acc)

        self._draw_times(draw, elapsed, duration)
        return img.tobytes()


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
        "category_id": "10",
        "privacy_status": "private",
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
    parser = argparse.ArgumentParser(description="Generate YouTube Full-Album Video (1080p) + Unique Progress Bar + Chapters.")
    parser.add_argument("--album", required=True, help="Release album ID in albums/release/<album-id>")
    parser.add_argument("--cover", default=None, help="Optional explicit path to album cover PNG/JPG")
    parser.add_argument("--gap", type=float, default=1.8, help="Silence gap between tracks in seconds (default: 1.8)")
    parser.add_argument("--mode", choices=["visualizer", "static"], default="visualizer", help="Visual mode (default: visualizer)")
    parser.add_argument(
        "--progress-style",
        choices=[
            "auto",
            "dual_pulse",
            "particle_stream",
            "jumping_steps",
            "choir_ripples",
            "brush_ribbon",
            "constellation",
            "kintsugi_gold",
        ],
        default="auto",
        help="Animated song progress bar style (default: auto per album)",
    )
    parser.add_argument("--encoder", choices=["auto", "nvenc", "libx264"], default="auto", help="H.264 encoder (default: auto)")
    parser.add_argument("--smart-link", default="", help="Smart Link URL (defaults to promo_config.json)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_ROOT), help="Output directory (default: promo_output/)")
    parser.add_argument("--preview", type=float, default=0.0, help="Preview mode: truncate each track to N seconds (e.g. 6)")
    parser.add_argument("--max-tracks", type=int, default=0, help="Optional limit on number of tracks (useful with --preview)")
    args = parser.parse_args()

    check_ffmpeg()

    album_dir = REPO_ROOT / "albums" / "release" / args.album
    album_meta = load_album_metadata(args.album)
    artist_slug = album_meta.get("artist_slug", album_meta["artist"].lower().replace(" ", "-"))
    smart_link = args.smart_link or load_smart_link_default(artist_slug)
    cover_path = find_cover_image(album_dir, artist_slug, args.cover)
    encoder = detect_encoder(args.encoder)

    theme = dict(ALBUM_THEMES.get(args.album, DEFAULT_THEME))
    if args.progress_style != "auto":
        theme["style"] = args.progress_style

    out_dir = Path(args.output_dir) / args.album
    out_dir.mkdir(parents=True, exist_ok=True)

    tracks = album_meta["tracks"]
    if args.max_tracks > 0:
        tracks = tracks[: args.max_tracks]

    print(f"=== YouTube Full-Album Video Generator ===")
    print(f"Album   : {album_meta['artist']} - {album_meta['title']} ({len(tracks)} tracks)")
    print(f"Cover   : {cover_path.name}")
    print(f"Theme   : progress={theme['style']} | wave={theme['wave_mode']} | encoder={encoder}")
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
    render_thumbnail(cover_img, album_meta, theme, thumb_path)

    # 3. Render slides, concatenate master audio, and encode final MP4 with piped animated progress strip
    with tempfile.TemporaryDirectory(prefix="yt_album_") as tmp:
        tmp_dir = Path(tmp)
        slides_txt = tmp_dir / "slides.txt"
        master_wav = tmp_dir / "master_audio.wav"

        print(f"Rendering {len(tracks_info)} track slides (1920x1080)...")
        slide_lines: list[str] = []
        last_slide: Path | None = None
        for idx, tr in enumerate(tracks_info):
            slide_png = tmp_dir / f"slide_{idx:02d}.png"
            render_track_slide(base_bg, cover_img, album_meta, tracks_info, idx, theme, slide_png)
            escaped = str(slide_png).replace("\\", "/").replace("'", "'\\''")
            slide_lines.append(f"file '{escaped}'")
            slide_lines.append(f"duration {tr['slide_duration']:.4f}")
            last_slide = slide_png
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

        # Build FFmpeg encode command
        print(f"Encoding 1080p MP4 ({args.mode}, progress={theme['style']}, {encoder})...")
        if args.mode == "static":
            vid_cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning", "-stats",
                "-f", "concat", "-safe", "0", "-i", str(slides_txt),
                "-i", str(master_wav),
                "-map", "0:v", "-map", "1:a",
                "-vf", f"fps={FPS},format=yuv420p",
            ]
            if encoder == "h264_nvenc":
                vid_cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-b:v", "0"]
            else:
                vid_cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-tune", "stillimage"]
            vid_cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", "-shortest", str(video_path)]
            run_cmd(vid_cmd)
        else:
            # Input 0: slides, Input 1: master_wav, Input 2: piped 1920x92 RGBA animated progress strip
            wave_mode = theme["wave_mode"]
            wave_hex = theme["wave_hex"]
            if wave_mode == "freqs":
                wave_filter = (
                    f"[1:a]showfreqs=s={VIDEO_W}x62:mode=bar:fscale=log:ascale=sqrt:colors={wave_hex}[wave];"
                )
            else:
                wave_filter = (
                    f"[1:a]showwaves=s={VIDEO_W}x62:mode={wave_mode}:rate={FPS}:colors={wave_hex}:scale=sqrt[wave];"
                )

            vfilter = (
                wave_filter
                + f"[0:v]fps={FPS},format=rgba[bg];"
                + f"[bg][wave]overlay=0:{VIDEO_H - 68}:shortest=1[bgw];"
                + f"[bgw][2:v]overlay=0:{VIDEO_H - STRIP_H - 66}:shortest=1,format=yuv420p[outv]"
            )

            vid_cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning", "-stats",
                "-f", "concat", "-safe", "0", "-i", str(slides_txt),
                "-i", str(master_wav),
                "-thread_queue_size", "64", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{VIDEO_W}x{STRIP_H}", "-r", str(FPS), "-i", "pipe:0",
                "-filter_complex", vfilter,
                "-map", "[outv]", "-map", "1:a",
            ]
            if encoder == "h264_nvenc":
                vid_cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-b:v", "0"]
            else:
                vid_cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
            vid_cmd += ["-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", "-shortest", str(video_path)]

            strip_renderer = ProgressStripRenderer(theme["style"], theme["accent"], theme["secondary"])
            proc = subprocess.Popen(vid_cmd, stdin=subprocess.PIPE)
            assert proc.stdin is not None

            total_frames = int(math.ceil(total_dur * FPS)) + 2
            tr_idx = 0
            try:
                for f_idx in range(total_frames):
                    t_now = f_idx / FPS
                    while tr_idx < len(tracks_info) - 1 and t_now >= tracks_info[tr_idx + 1]["start_sec"]:
                        tr_idx += 1
                    tr = tracks_info[tr_idx]
                    local_t = max(0.0, t_now - tr["start_sec"])
                    seg_d = max(0.001, tr["render_duration"])
                    prog = min(1.0, local_t / seg_d)
                    frame_bytes = strip_renderer.render_frame(prog, min(local_t, seg_d), seg_d, t_now)
                    proc.stdin.write(frame_bytes)
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            ret = proc.wait()
            if ret != 0:
                sys.exit(f"ERROR: FFmpeg exited with code {ret}")

    # 4. Write YouTube description & metadata JSON (skip overwriting metadata on preview if full_album exists)
    if args.preview == 0 or not (out_dir / f"{artist_slug}_{args.album}_full_album.mp4").exists():
        desc_text, meta_json = build_youtube_metadata(album_meta, tracks_info, smart_link, video_path, thumb_path)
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
