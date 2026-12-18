"""Album & track discovery, Mac/Win version pairing, prompt metadata parser, and audio duration cache."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import mimetypes
from pathlib import Path
import re
import shutil
from typing import Any

from .config import ALBUMS_DIR, ALBUMS_FLAC_DIR, EXAMPLES_DIR, OUTPUTS_DIR, PLATFORM_TAG

AUDIO_MIME_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
}

IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

VARIANT_LABELS: dict[str, str] = {
    "vocal": "Vocal",
    "instrumental": "Instrumental",
    "inst": "Instrumental",
    "gen": "Generated",
    "remix": "Remix",
}

VERSION_LABELS: dict[str, str] = {
    "mac": "Mac",
    "win": "Win",
    "linux": "Linux",
    "default": "Original",
}

REVIEW_FILENAME = "album_review.json"

REVIEW_STATES: dict[str, str] = {
    "": "",
    "bad": "Bad",
    "good": "Good",
    "perfect": "Perfect",
    "ready_for_release": "Ready for Release",
    "release_in_progress": "Release in Progress",
    "released": "Released",
}

_REVIEW_STATE_ALIASES: dict[str, str] = {
    "": "",
    "none": "",
    "unmarked": "",
    "clear": "",
    "bad": "bad",
    "good": "good",
    "perfect": "perfect",
    "ready_for_release": "ready_for_release",
    "ready for release": "ready_for_release",
    "ready-for-release": "ready_for_release",
    "release_in_progress": "release_in_progress",
    "release in progress": "release_in_progress",
    "release-in-progress": "release_in_progress",
    "in_progress": "release_in_progress",
    "in progress": "release_in_progress",
    "released": "released",
}

_PLATFORM_STEM_RE = re.compile(r"^(.+?)[_-](mac|macos|mlx|win|windows|cuda|linux)$", re.IGNORECASE)

# Cache (path_str) -> (mtime_ns, size_bytes, duration_sec, sample_rate)
_AUDIO_INFO_CACHE: dict[str, tuple[int, int, float, int]] = {}


def _split_platform_suffix(stem: str) -> tuple[str, str | None]:
    """Split trailing platform suffix (e.g. '01_song_mac' -> ('01_song', 'mac'))."""
    m = _PLATFORM_STEM_RE.match(stem)
    if not m:
        return stem, None
    base_stem = m.group(1).strip("_- ") or stem
    raw_plat = m.group(2).lower()
    if raw_plat in {"mac", "macos", "mlx"}:
        return base_stem, "mac"
    if raw_plat in {"win", "windows", "cuda"}:
        return base_stem, "win"
    return base_stem, "linux"


def _probe_audio(path: Path) -> tuple[float, int]:
    """Fast header-only duration & sample-rate lookup via libsndfile, cached by mtime/size."""
    try:
        st = path.stat()
    except OSError:
        return 0.0, 48000

    key = str(path)
    cached = _AUDIO_INFO_CACHE.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2], cached[3]

    duration = 0.0
    sample_rate = 48000
    try:
        import soundfile as sf

        info = sf.info(str(path))
        duration = round(float(info.duration or 0.0), 2)
        sample_rate = int(info.samplerate or 48000)
    except Exception:
        pass

    _AUDIO_INFO_CACHE[key] = (st.st_mtime_ns, st.st_size, duration, sample_rate)
    return duration, sample_rate


def _humanize_slug(slug: str) -> str:
    cleaned = re.sub(r"^\d+[_-]+", "", slug).replace("_", " ").replace("-", " ").strip()
    return cleaned.title() if cleaned else slug


def _format_distrokid_lyrics(raw_lyrics: str | None) -> str:
    """Strip [Verse]/[Chorus] structural tags and normalize stanza spacing for DistroKid plain-lyrics validation."""
    if not raw_lyrics or not raw_lyrics.strip():
        return ""
    lines_out: list[str] = []
    for raw_line in raw_lyrics.splitlines():
        s = raw_line.strip()
        if re.match(r"^\[[^\]]+\]$", s):
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            continue
        lines_out.append(s)
    joined = "\n".join(lines_out)
    joined = re.sub(r"\n{3,}", "\n\n", joined).strip()
    return joined


def _split_distrokid_titles(display_title: str, *, prefer_ukrainian: bool = False) -> tuple[str, str]:
    """Return (full_title, store_clean_title) stripped of leading track number and '/' translation slashes."""
    cleaned = re.sub(r"^\d+\s*[—–\-:]+\s*", "", (display_title or "").strip()).strip()
    m_parens = re.match(r"^(.+?)\s*\(([^)]+)\)\s*$", cleaned)
    if not m_parens:
        return cleaned, cleaned
    main_part = m_parens.group(1).strip()
    sub_raw = m_parens.group(2).strip()

    if prefer_ukrainian:
        parts = [p.strip() for p in sub_raw.split("/")]
        for part in parts:
            if re.search(r"[\u0400-\u04ff]", part):
                # Strip mixed non-Cyrillic prefix like 'Luna & Луна' -> 'Луна' if needed, or keep clean Cyrillic phrase
                if "&" in part and not re.match(r"^[\u0400-\u04ff]", part):
                    cyr_pieces = [x.strip() for x in re.split(r"[&/]", part) if re.search(r"[\u0400-\u04ff]", x)]
                    if cyr_pieces:
                        return cleaned, cyr_pieces[0]
                return cleaned, part

    if "/" in sub_raw:
        left, right = [p.strip() for p in sub_raw.split("/", 1)]
        if re.search(r"[\u3040-\u9fff]", right):
            chosen_sub = left
        elif re.search(r"[\u0400-\u04ff]", left):
            chosen_sub = right
        else:
            chosen_sub = left
    else:
        chosen_sub = sub_raw
    store_clean = f"{main_part} ({chosen_sub})" if chosen_sub else main_part
    return cleaned, store_clean


def _parse_readme(readme_path: Path) -> dict[str, str]:
    if not readme_path.is_file():
        return {}
    try:
        text = readme_path.read_text(encoding="utf-8")
    except Exception:
        return {}

    out: dict[str, str] = {}
    m_title = re.search(r"^#\s+(.+)$", text, flags=re.MULTILINE)
    if m_title:
        out["title"] = m_title.group(1).strip()

    m_artist = re.search(r"\*\*Artist:\*\*\s*(.+)", text)
    if m_artist:
        out["artist"] = m_artist.group(1).strip()

    m_concept = re.search(r"\*\*Album Concept:\*\*\s*(.+)", text)
    if m_concept:
        out["concept"] = m_concept.group(1).strip()

    m_lang = re.search(r"\*\*Languages:\*\*\s*(.+)", text)
    if m_lang:
        out["languages"] = m_lang.group(1).strip()
    return out


def _parse_track_txt(txt_path: Path) -> dict[str, Any]:
    try:
        raw = txt_path.read_text(encoding="utf-8")
    except Exception:
        return {}

    # Split [LYRICS] first so bracketed song tags ([Intro], [Verse], [Chorus]) stay intact.
    lyrics_split = re.split(r"(?m)^\[LYRICS\]\s*\r?\n?", raw, maxsplit=1)
    head_part = lyrics_split[0]
    lyrics = lyrics_split[1].strip() if len(lyrics_split) > 1 else ""

    album_name = ""
    artist_name = ""
    track_header = ""
    for line in head_part.splitlines()[:12]:
        s = line.strip()
        if s.upper().startswith("ALBUM:"):
            album_name = s.split(":", 1)[1].strip()
        elif s.upper().startswith("ARTIST:"):
            artist_name = s.split(":", 1)[1].strip()
        elif s.upper().startswith("TRACK:"):
            track_header = s.split(":", 1)[1].strip()

    track_num: int | None = None
    track_title = track_header
    if track_header:
        m_tr = re.match(r"^(\d+)\s*[—–\-:]+\s*(.+)$", track_header)
        if m_tr:
            track_num = int(m_tr.group(1))
            track_title = m_tr.group(2).strip()

    sections: dict[str, str] = {}
    current_sec: str | None = None
    buf: list[str] = []
    for line in head_part.splitlines():
        m_sec = re.match(r"^\[([A-Z0-9 &/_-]+)\]\s*$", line.strip())
        if m_sec:
            if current_sec is not None:
                sections[current_sec] = "\n".join(buf).strip()
            current_sec = m_sec.group(1).strip().upper()
            buf = []
        elif current_sec is not None:
            buf.append(line)
    if current_sec is not None:
        sections[current_sec] = "\n".join(buf).strip()

    meta_kv: dict[str, str] = {}
    for line in sections.get("METADATA", "").splitlines():
        m_kv = re.match(r"^-\s*([^:]+?)\s*:\s*(.+)$", line.strip())
        if m_kv:
            meta_kv[m_kv.group(1).strip().lower()] = m_kv.group(2).strip()

    settings_kv: dict[str, str] = {}
    for line in sections.get("YUE2 STUDIO SETTINGS", "").splitlines():
        m_kv = re.match(r"^-\s*([^:]+?)\s*:\s*(.+)$", line.strip())
        if m_kv:
            settings_kv[m_kv.group(1).strip().lower()] = m_kv.group(2).strip()

    style = sections.get("STYLE PROMPT", "").strip()
    concept = sections.get("CONCEPT", "").strip()
    wordplay = (
        sections.get("SCIENCE & WORDPLAY", "").strip()
        or sections.get("KEY PHRASES", "").strip()
        or sections.get("KEY UKRAINIAN / SURZHYK PHRASES", "").strip()
    )
    structure = (
        sections.get("STRUCTURE", "").strip()
        or sections.get("STRUCTURE & ARRANGEMENT FLOW", "").strip()
    )

    bpm = meta_kv.get("tempo (bpm)") or meta_kv.get("tempo") or ""
    key = meta_kv.get("key") or ""
    if key and "(" in key:
        key = key.split("(", 1)[0].strip()
    genre = meta_kv.get("genre / style") or meta_kv.get("genre") or ""
    mood = meta_kv.get("mood / vibe") or meta_kv.get("mood") or ""
    vocals = meta_kv.get("vocals") or meta_kv.get("language") or ""
    language = meta_kv.get("language") or ""

    inst_setting = settings_kv.get("instrumental", "").lower()
    if inst_setting.startswith(("yes", "on", "true")):
        instrumental = True
    elif inst_setting.startswith(("no", "off", "false")):
        instrumental = False
    else:
        instrumental = "no vocals" in vocals.lower() or style.lower().startswith("instrumental")

    score_mode_raw = settings_kv.get("score mode", "").lower()
    if "full" in score_mode_raw:
        cot = "full"
    elif "direct" in score_mode_raw or "off" in score_mode_raw:
        cot = "off"
    else:
        cot = "melody"

    ode_steps = 16
    m_steps = re.search(r"(\d+)", settings_kv.get("ode steps", ""))
    if m_steps:
        ode_steps = int(m_steps.group(1))

    max_tokens = 12000
    m_tok = re.search(r"(\d+)", settings_kv.get("max tokens", ""))
    if m_tok:
        max_tokens = int(m_tok.group(1))

    seed: int | None = None
    m_seed = re.search(r"(\d+)", settings_kv.get("seed", ""))
    if m_seed:
        seed = int(m_seed.group(1))

    return {
        "album": album_name,
        "artist": artist_name,
        "track_num": track_num,
        "title": track_title,
        "style": style,
        "concept": concept,
        "wordplay": wordplay,
        "structure": structure,
        "lyrics": lyrics,
        "genre": genre,
        "bpm": bpm,
        "key": key,
        "mood": mood,
        "vocals": vocals,
        "language": language,
        "instrumental": instrumental,
        "cot": cot,
        "ode_steps": ode_steps,
        "max_tokens": max_tokens,
        "seed": seed,
    }


def _match_txt_for_audio(audio_stem: str, parsed_txts: dict[str, dict[str, Any]]) -> tuple[str | None, dict[str, Any], str]:
    """Match a platform-stripped audio stem (e.g. '01_aden_violin_sub_vocal') to its prompt .txt stem and variant suffix."""
    if audio_stem in parsed_txts:
        return audio_stem, parsed_txts[audio_stem], ""

    # Match longest .txt stem prefix followed by '_' or '-'
    candidates = [
        stem for stem in parsed_txts
        if audio_stem.startswith(stem + "_") or audio_stem.startswith(stem + "-")
    ]
    if candidates:
        best = max(candidates, key=len)
        suffix = audio_stem[len(best) + 1:].strip("_- ")
        return best, parsed_txts[best], suffix

    # Also match by leading track number (e.g. 01_*) if unique
    m_num = re.match(r"^(\d+)[_-]", audio_stem)
    if m_num:
        prefix = m_num.group(1) + "_"
        num_matches = [s for s in parsed_txts if s.startswith(prefix)]
        if len(num_matches) == 1:
            best = num_matches[0]
            return best, parsed_txts[best], ""

    return None, {}, ""


def _format_variant(variant_raw: str) -> str:
    if not variant_raw:
        return ""
    low = variant_raw.lower()
    if low in VARIANT_LABELS:
        return VARIANT_LABELS[low]
    if re.fullmatch(r"v\d+", low):
        return low
    return variant_raw.replace("_", " ").title()


def _is_safe_segment(segment: str) -> bool:
    return (
        bool(segment)
        and segment not in {".", ".."}
        and "/" not in segment
        and "\\" not in segment
        and not segment.startswith(".")
    )


def _resolve_abc_for_audio(
    album_dir: Path,
    audio_stem: str,
    stem_no_plat: str,
    txt_stem: str | None,
    shared_abc_path: Path | None,
) -> Path | None:
    for candidate_stem in (audio_stem, stem_no_plat, txt_stem):
        if candidate_stem:
            cand = album_dir / f"{candidate_stem}.abc"
            if cand.is_file():
                return cand
    return shared_abc_path if (shared_abc_path is not None and shared_abc_path.is_file()) else None


def _read_version_sidecar(album_dir: Path, audio_stem: str) -> dict[str, Any]:
    sidecar_path = album_dir / f"{audio_stem}.json"
    if not sidecar_path.is_file():
        return {}
    try:
        data = json.loads(sidecar_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _is_version_truncated(sidecar: dict[str, Any], duration_sec: float, max_tokens: int) -> bool:
    trunc = sidecar.get("truncated")
    if isinstance(trunc, dict) and "semantic" in trunc:
        return bool(trunc["semantic"])
    if max_tokens > 0 and duration_sec > 0.0 and abs(duration_sec - (max_tokens / 25.0)) <= 0.25:
        return True
    return False


def normalize_review_state(raw: str | None) -> str:
    if raw is None:
        return ""
    cleaned = raw.strip().lower()
    if cleaned not in _REVIEW_STATE_ALIASES:
        raise ValueError(
            f"Unsupported state {raw!r}. Allowed: bad, good, perfect, ready_for_release (or empty)."
        )
    return _REVIEW_STATE_ALIASES[cleaned]


def _read_album_review(album_dir: Path) -> dict[str, Any]:
    review_path = album_dir / REVIEW_FILENAME
    if not review_path.is_file():
        return {"state": "", "notes": "", "updated_at": None, "tracks": {}}
    try:
        raw = json.loads(review_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"state": "", "notes": "", "updated_at": None, "tracks": {}}
    except Exception:
        return {"state": "", "notes": "", "updated_at": None, "tracks": {}}

    try:
        alb_state = normalize_review_state(str(raw.get("state") or ""))
    except ValueError:
        alb_state = ""
    alb_notes = str(raw.get("notes") or "").strip()
    tracks_raw = raw.get("tracks")
    tracks_clean: dict[str, dict[str, Any]] = {}
    if isinstance(tracks_raw, dict):
        for k, v in tracks_raw.items():
            if not isinstance(k, str) or not isinstance(v, dict):
                continue
            try:
                t_state = normalize_review_state(str(v.get("state") or ""))
            except ValueError:
                t_state = ""
            t_notes = str(v.get("notes") or "").strip()
            if t_state or t_notes:
                tracks_clean[k] = {
                    "state": t_state,
                    "notes": t_notes,
                    "updated_at": v.get("updated_at"),
                }
    return {
        "state": alb_state,
        "notes": alb_notes,
        "updated_at": raw.get("updated_at"),
        "tracks": tracks_clean,
    }


def _write_album_review(album_dir: Path, review_data: dict[str, Any]) -> dict[str, Any]:
    review_path = album_dir / REVIEW_FILENAME
    alb_state = normalize_review_state(str(review_data.get("state") or ""))
    alb_notes = str(review_data.get("notes") or "").strip()
    tracks_in = review_data.get("tracks") or {}
    tracks_out: dict[str, dict[str, Any]] = {}
    for k in sorted(tracks_in.keys()):
        v = tracks_in[k]
        if not isinstance(v, dict):
            continue
        t_state = normalize_review_state(str(v.get("state") or ""))
        t_notes = str(v.get("notes") or "").strip()
        if t_state or t_notes:
            tracks_out[k] = {
                "state": t_state,
                "notes": t_notes,
                "updated_at": v.get("updated_at"),
            }

    if not alb_state and not alb_notes and not tracks_out:
        review_path.unlink(missing_ok=True)
        return {"state": "", "notes": "", "updated_at": None, "tracks": {}}

    now_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "state": alb_state,
        "notes": alb_notes,
        "updated_at": review_data.get("updated_at") or now_iso,
        "tracks": tracks_out,
    }
    tmp_path = album_dir / f".{REVIEW_FILENAME}.tmp"
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_path.replace(review_path)
    return payload


def update_album_review(
    album_id: str,
    *,
    state: str | None = None,
    notes: str | None = None,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    if not _is_safe_segment(album_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    current = _read_album_review(album_dir)
    if state is not None:
        current["state"] = normalize_review_state(state)
    if notes is not None:
        current["notes"] = notes.strip()[:4000]
    current["updated_at"] = datetime.now(timezone.utc).isoformat()
    saved = _write_album_review(album_dir, current)
    return {
        "album_id": album_id,
        "review_state": saved["state"],
        "review_state_label": REVIEW_STATES.get(saved["state"], ""),
        "review_notes": saved["notes"],
        "review_updated_at": saved["updated_at"],
    }


def update_track_review(
    album_id: str,
    review_key: str,
    *,
    state: str | None = None,
    notes: str | None = None,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    if not _is_safe_segment(album_id):
        return None
    clean_key = (review_key or "").strip()
    if not clean_key or len(clean_key) > 180 or "/" in clean_key or "\\" in clean_key or clean_key in {".", ".."}:
        return None
    if clean_key.lower().endswith((".txt", ".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus")):
        clean_key = _split_platform_suffix(Path(clean_key).stem)[0]

    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    current = _read_album_review(album_dir)
    tracks_map = dict(current.get("tracks") or {})
    entry = dict(tracks_map.get(clean_key) or {"state": "", "notes": "", "updated_at": None})
    if state is not None:
        entry["state"] = normalize_review_state(state)
    if notes is not None:
        entry["notes"] = notes.strip()[:4000]
    now_iso = datetime.now(timezone.utc).isoformat()
    entry["updated_at"] = now_iso
    if entry["state"] or entry["notes"]:
        tracks_map[clean_key] = entry
    else:
        tracks_map.pop(clean_key, None)
    current["tracks"] = tracks_map
    current["updated_at"] = now_iso
    saved = _write_album_review(album_dir, current)
    saved_entry = (saved.get("tracks") or {}).get(clean_key) or {"state": "", "notes": "", "updated_at": None}
    return {
        "album_id": album_id,
        "review_key": clean_key,
        "review_state": saved_entry["state"],
        "review_state_label": REVIEW_STATES.get(saved_entry["state"], ""),
        "review_notes": saved_entry["notes"],
        "review_updated_at": saved_entry["updated_at"],
    }


def _infer_cot_for_abc(abc_text: str | None, preferred_cot: str = "melody") -> str:
    if not abc_text or not abc_text.strip():
        return preferred_cot if preferred_cot in {"full", "melody", "off"} else "melody"
    for raw_line in abc_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("%") or re.match(r"^[A-Za-z]:", line):
            continue
        if '"' in line:
            return "full"
    return "full" if preferred_cot == "full" else "melody"


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _safe_file_size_mb(path: Path | None, digits: int = 1) -> float | None:
    if path is None:
        return None
    try:
        return round(path.stat().st_size / (1024 * 1024), digits)
    except OSError:
        return None


def _resolve_mirrored_flac_path(
    album_id: str,
    audio_stem: str,
    *,
    api_collection: str = "albums",
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> Path | None:
    """Resolve unified Google Drive-synced lossless FLAC duplicate in `albums/flac/...`."""
    if not _is_safe_segment(album_id) or not _is_safe_segment(audio_stem):
        return None
    try:
        root = flac_root.resolve()
        sub_root = (root / "release").resolve() if api_collection == "releases" else root
        album_flac_dir = (sub_root / album_id).resolve()
        if album_flac_dir.parent != sub_root or not album_flac_dir.is_dir():
            return None
        cand = (album_flac_dir / f"{audio_stem}.flac").resolve()
        if cand.parent != album_flac_dir or not cand.is_file():
            return None
        return cand
    except OSError:
        return None


def _list_mirrored_album_flacs(
    album_id: str,
    *,
    api_collection: str = "albums",
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> list[Path]:
    """List Google Drive-synced `.flac` files in `albums/flac/<album_id>` (safe on CloudStorage errors)."""
    if not _is_safe_segment(album_id):
        return []
    try:
        root = flac_root.resolve()
        sub_root = (root / "release").resolve() if api_collection == "releases" else root
        album_flac_dir = (sub_root / album_id).resolve()
        if album_flac_dir.parent != sub_root or not album_flac_dir.is_dir():
            return []
        results: list[Path] = []
        for p in album_flac_dir.iterdir():
            if not p.name.startswith(".") and p.suffix.lower() == ".flac" and _safe_is_file(p):
                results.append(p)
        return results
    except OSError:
        return []


def _scan_album_dir(
    album_dir: Path,
    include_full_detail: bool = False,
    *,
    api_collection: str = "albums",
    order_by_track_num: bool = True,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> dict[str, Any] | None:
    if api_collection == "albums" and album_dir.name.lower() in {"artists", "release", "flac", "examples"}:
        return None
    audio_files = [
        p for p in album_dir.iterdir()
        if _safe_is_file(p) and not p.name.startswith(".") and p.suffix.lower() in AUDIO_MIME_TYPES
    ]
    local_audio_stems = {p.stem.lower() for p in audio_files}
    for mirrored_fp in _list_mirrored_album_flacs(
        album_dir.name,
        api_collection=api_collection,
        flac_root=flac_root,
    ):
        if mirrored_fp.stem.lower() not in local_audio_stems:
            audio_files.append(mirrored_fp)
            local_audio_stems.add(mirrored_fp.stem.lower())
    txt_paths = [
        p for p in album_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".txt" and not p.name.startswith(".")
    ]
    if not audio_files and not txt_paths:
        return None

    readme_info = _parse_readme(album_dir / "README.md")
    review_data = _read_album_review(album_dir)
    track_reviews_map: dict[str, dict[str, Any]] = review_data.get("tracks") or {}

    release_meta: dict[str, Any] = {}
    manifest_by_stem: dict[str, dict[str, Any]] = {}
    release_json_path = album_dir / "release.json"
    if release_json_path.is_file():
        try:
            raw_rel = json.loads(release_json_path.read_text(encoding="utf-8"))
            if isinstance(raw_rel, dict):
                release_meta = raw_rel
                for mtr in raw_rel.get("tracks") or []:
                    if isinstance(mtr, dict) and mtr.get("stem"):
                        manifest_by_stem[str(mtr["stem"])] = mtr
        except Exception:
            release_meta = {}
    txt_files: dict[str, dict[str, Any]] = {}
    txt_path_by_stem: dict[str, Path] = {}
    for p in txt_paths:
        parsed_txt = _parse_track_txt(p)
        if parsed_txt.get("style") or parsed_txt.get("lyrics") or parsed_txt.get("title"):
            txt_files[p.stem] = parsed_txt
            txt_path_by_stem[p.stem] = p

    if not audio_files and not txt_files:
        return None

    abc_files = sorted(
        p for p in album_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".abc" and not p.name.startswith(".")
    )
    shared_abc_path = abc_files[0] if len(abc_files) == 1 and len(audio_files) <= 1 and len(txt_files) <= 1 else None

    # Group audio files by (song base stem, non-platform variant) so _mac and _win pair into one track entry
    grouped_audio: dict[tuple[str, str], dict[str, Any]] = {}
    txt_variant_sets: dict[str, set[str]] = {}

    for audio_path in audio_files:
        stem_no_plat, plat = _split_platform_suffix(audio_path.stem)
        txt_stem, meta, variant_raw = _match_txt_for_audio(stem_no_plat, txt_files)
        group_stem = txt_stem or stem_no_plat
        variant_key = variant_raw.lower()
        gkey = (group_stem.lower(), variant_key)

        if txt_stem:
            txt_variant_sets.setdefault(txt_stem, set()).add(variant_key)

        group = grouped_audio.get(gkey)
        if group is None:
            group = {
                "group_stem": group_stem,
                "stem_no_plat": stem_no_plat,
                "txt_stem": txt_stem,
                "meta": meta,
                "variant_raw": variant_raw,
                "files_by_ver": {},  # vkey -> Path
            }
            grouped_audio[gkey] = group

        vkey = plat or "default"
        prev = group["files_by_ver"].get(vkey)
        try:
            cur_mtime = audio_path.stat().st_mtime
            prev_mtime = prev.stat().st_mtime if prev is not None else -1.0
        except OSError:
            continue
        if prev is None or cur_mtime >= prev_mtime:
            group["files_by_ver"][vkey] = audio_path

    unmatched_txt_stems = sorted(s for s in txt_files if s not in txt_variant_sets)

    album_title = str(release_meta.get("title") or readme_info.get("title") or "").strip()
    album_artist = str(release_meta.get("artist") or readme_info.get("artist") or "").strip()
    album_concept = str(release_meta.get("concept") or readme_info.get("concept") or "").strip()
    raw_rel_langs = release_meta.get("languages")
    if isinstance(raw_rel_langs, list):
        album_languages = " · ".join(str(x) for x in raw_rel_langs if str(x).strip())
    else:
        album_languages = str(raw_rel_langs or readme_info.get("languages") or "").strip()

    sibling_slugs = {
        p.name.lower()
        for p in album_dir.parent.iterdir()
        if p != album_dir and not p.name.startswith(".") and p.name.lower() != "flac" and _safe_is_dir(p)
    }

    all_metas = [g["meta"] for g in grouped_audio.values()] + [txt_files[s] for s in unmatched_txt_stems]
    for meta in all_metas:
        cand_album = (meta.get("album") or "").strip()
        if not album_title and cand_album:
            cand_slug = re.sub(r"[^a-z0-9]+", "-", cand_album.lower()).strip("-")
            if cand_album.lower() not in sibling_slugs and cand_slug not in sibling_slugs:
                album_title = cand_album
        if not album_artist and meta.get("artist"):
            album_artist = meta["artist"]
        if album_title and album_artist:
            break

    if not album_title:
        album_title = _humanize_slug(album_dir.name)

    tracks: list[dict[str, Any]] = []
    latest_mtime = 0.0
    earliest_mtime: float | None = None
    total_seconds = 0.0
    album_id = album_dir.name
    mac_track_count = 0
    win_track_count = 0

    version_order = ("mac", "win", "linux", "default")
    api_prefix = f"/api/{api_collection}/{album_id}"
    target_album_id = f"release/{album_id}" if api_collection == "releases" else album_id

    for group in grouped_audio.values():
        txt_stem = group["txt_stem"]
        stem_no_plat = group["stem_no_plat"]
        meta = group["meta"]
        variant_raw = group["variant_raw"]
        files_by_ver: dict[str, Path] = group["files_by_ver"]

        versions: dict[str, dict[str, Any]] = {}
        group_latest_mtime = 0.0

        for vkey in version_order:
            audio_path = files_by_ver.get(vkey)
            if audio_path is None:
                continue
            try:
                st = audio_path.stat()
            except OSError:
                continue
            mtime = float(st.st_mtime)
            group_latest_mtime = max(group_latest_mtime, mtime)
            latest_mtime = max(latest_mtime, mtime)
            earliest_mtime = mtime if earliest_mtime is None else min(earliest_mtime, mtime)

            duration, sample_rate = _probe_audio(audio_path)
            abc_path = _resolve_abc_for_audio(album_dir, audio_path.stem, stem_no_plat, txt_stem, shared_abc_path)
            sidecar = _read_version_sidecar(album_dir, audio_path.stem)
            ext = audio_path.suffix.lower()
            ver_track_id = audio_path.name
            gen_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            plat_val = vkey if vkey in {"mac", "win", "linux"} else None

            ver_max_tokens = int(sidecar.get("max_tokens") or meta.get("max_tokens", 9000))
            ver_truncated = _is_version_truncated(sidecar, duration, ver_max_tokens)
            mirrored_flac = (
                audio_path
                if ext == ".flac"
                else _resolve_mirrored_flac_path(
                    album_id,
                    audio_path.stem,
                    api_collection=api_collection,
                    flac_root=flac_root,
                )
            )
            flac_size_mb = _safe_file_size_mb(mirrored_flac, digits=1)
            flac_url = f"{api_prefix}/tracks/{ver_track_id}/flac" if mirrored_flac is not None else None

            ver_obj: dict[str, Any] = {
                "key": vkey,
                "platform": plat_val,
                "label": VERSION_LABELS.get(vkey, vkey.title()),
                "track_id": ver_track_id,
                "audio_url": f"{api_prefix}/tracks/{ver_track_id}/audio",
                "flac_url": flac_url,
                "has_flac_master": mirrored_flac is not None,
                "flac_size_mb": flac_size_mb,
                "detail_url": f"{api_prefix}/tracks/{ver_track_id}",
                "format": ext.lstrip(".").upper(),
                "sample_rate": sample_rate,
                "audio_seconds": duration,
                "file_size_mb": round(st.st_size / (1024 * 1024), 2),
                "has_abc": abc_path is not None,
                "has_sidecar": bool(sidecar),
                "truncated": ver_truncated,
                "seed": sidecar.get("seed") if sidecar.get("seed") is not None else meta.get("seed"),
                "cot": sidecar.get("cot") or meta.get("cot", "melody"),
                "ode_steps": int(sidecar.get("ode_steps") or meta.get("ode_steps", 16)),
                "max_tokens": ver_max_tokens,
                "generated_at": gen_iso,
                "generated_ts": round(mtime, 3),
            }
            if include_full_detail:
                ver_obj["abc"] = abc_path.read_text(encoding="utf-8") if abc_path is not None else None
            versions[vkey] = ver_obj

        if "mac" in versions:
            mac_track_count += 1
        if "win" in versions:
            win_track_count += 1

        # Prefer current host platform version when available, otherwise newest generated version
        if PLATFORM_TAG in versions:
            primary_ver = versions[PLATFORM_TAG]
        else:
            primary_ver = max(versions.values(), key=lambda v: v["generated_ts"])

        total_seconds += float(primary_ver["audio_seconds"] or 0.0)

        m_num = re.match(r"^(\d+)[_-]", stem_no_plat)
        track_num = meta.get("track_num") or (int(m_num.group(1)) if m_num else None)

        base_title = meta.get("title") or _humanize_slug(stem_no_plat)
        show_variant = bool(variant_raw) and (
            variant_raw.lower() in VARIANT_LABELS
            or (txt_stem is not None and len(txt_variant_sets.get(txt_stem, set())) > 1)
        )
        variant_label = _format_variant(variant_raw) if show_variant else ""
        display_title = f"{base_title} ({variant_label})" if variant_label else base_title

        instrumental = bool(meta.get("instrumental", False))
        if variant_raw.lower() == "vocal":
            instrumental = False
        elif variant_raw.lower() in {"instrumental", "inst"}:
            instrumental = True

        track_id = primary_ver["track_id"]
        available_platforms = [k for k in ("mac", "win", "linux") if k in versions]
        is_platform_tracked = bool(available_platforms)
        missing_for_host = bool(is_platform_tracked and (PLATFORM_TAG not in versions))
        review_key = stem_no_plat if variant_raw else (txt_stem or stem_no_plat)
        tr_rev = (
            track_reviews_map.get(review_key)
            or (track_reviews_map.get(stem_no_plat) if stem_no_plat != review_key else None)
            or {}
        )
        tr_state = tr_rev.get("state") or ""
        tr_notes = tr_rev.get("notes") or ""
        mtr_info = manifest_by_stem.get(txt_stem or stem_no_plat) or {}

        audio_sort_key = (
            (
                track_num if track_num is not None else 9999,
                0,
                stem_no_plat.lower(),
            )
            if order_by_track_num
            else (
                0,
                -group_latest_mtime,
                -(track_num if track_num is not None else 0),
                stem_no_plat.lower(),
            )
        )

        prefer_ua_titles = (
            str(release_meta.get("title_language") or "").strip().lower() == "ukrainian"
            or bool(re.search(r"[\u0400-\u04ff]", album_title))
        )
        dk_full_title, dk_main_title = _split_distrokid_titles(display_title, prefer_ukrainian=prefer_ua_titles)
        dk_plain_lyrics = _format_distrokid_lyrics(meta.get("lyrics"))

        entry: dict[str, Any] = {
            "id": f"{album_id}/{track_id}",
            "track_id": track_id,
            "txt_stem": txt_stem or stem_no_plat,
            "review_key": review_key,
            "review_state": tr_state,
            "review_state_label": REVIEW_STATES.get(tr_state, ""),
            "review_notes": tr_notes,
            "review_updated_at": tr_rev.get("updated_at"),
            "album_id": album_id,
            "target_album_id": target_album_id,
            "collection": api_collection,
            "album_title": album_title,
            "artist": meta.get("artist") or album_artist or "YuE2 Studio",
            "track_num": track_num,
            "title": display_title,
            "base_title": base_title,
            "distrokid_title": dk_full_title,
            "distrokid_main_title": dk_main_title,
            "variant": variant_label,
            "active_version": primary_ver["key"],
            "available_platforms": available_platforms,
            "versions": versions,
            "has_mac": "mac" in versions,
            "has_win": "win" in versions,
            "missing_for_host": missing_for_host,
            "has_audio": True,
            "is_draft": False,
            "style": meta.get("style") or meta.get("genre") or "",
            "genre": meta.get("genre") or "",
            "bpm": meta.get("bpm") or "",
            "key": meta.get("key") or "",
            "mood": meta.get("mood") or "",
            "language": meta.get("language") or album_languages,
            "instrumental": instrumental,
            "cot": meta.get("cot", "melody"),
            "ode_steps": meta.get("ode_steps", 16),
            "max_tokens": meta.get("max_tokens", 9000),
            "seed": meta.get("seed"),
            "truncated": bool(primary_ver.get("truncated")),
            "format": primary_ver["format"],
            "has_flac_master": bool(primary_ver.get("has_flac_master")),
            "flac_size_mb": primary_ver.get("flac_size_mb"),
            "flac_url": primary_ver.get("flac_url"),
            "sample_rate": primary_ver["sample_rate"],
            "audio_seconds": primary_ver["audio_seconds"],
            "file_size_mb": primary_ver["file_size_mb"],
            "has_abc": any(v["has_abc"] for v in versions.values()),
            "has_lyrics": bool(meta.get("lyrics")),
            "source_set": mtr_info.get("source_set"),
            "source_track_num": mtr_info.get("source_track_num"),
            "generated_at": datetime.fromtimestamp(group_latest_mtime, tz=timezone.utc).isoformat(),
            "generated_ts": round(group_latest_mtime, 3),
            "created_at": primary_ver["generated_at"],
            "audio_url": primary_ver["audio_url"],
            "detail_url": primary_ver["detail_url"],
            "_sort_key": audio_sort_key,
        }
        if api_collection == "releases":
            entry["distrokid_lyrics"] = dk_plain_lyrics
            entry["explicit"] = False
            entry["is_cover"] = False
        if include_full_detail:
            entry["lyrics"] = meta.get("lyrics") or ""
            entry["distrokid_lyrics"] = dk_plain_lyrics
            entry["concept"] = meta.get("concept") or ""
            entry["wordplay"] = meta.get("wordplay") or ""
            entry["structure"] = meta.get("structure") or ""
            entry["vocals"] = meta.get("vocals") or ""
            entry["abc"] = primary_ver.get("abc")
        tracks.append(entry)

    # Include ungenerated .txt song prompts so draft albums can be browsed & loaded in Studio UI
    for txt_stem in unmatched_txt_stems:
        txt_path = txt_path_by_stem[txt_stem]
        meta = txt_files[txt_stem]
        st = txt_path.stat()
        mtime = float(st.st_mtime)
        latest_mtime = max(latest_mtime, mtime)
        earliest_mtime = mtime if earliest_mtime is None else min(earliest_mtime, mtime)

        m_num = re.match(r"^(\d+)[_-]", txt_stem)
        track_num = meta.get("track_num") or (int(m_num.group(1)) if m_num else None)
        base_title = meta.get("title") or _humanize_slug(txt_stem)

        track_abc_path = album_dir / f"{txt_stem}.abc"
        effective_abc_path = track_abc_path if track_abc_path.is_file() else shared_abc_path

        track_id = txt_path.name
        created_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
        tr_rev = track_reviews_map.get(txt_stem) or {}
        tr_state = tr_rev.get("state") or ""
        tr_notes = tr_rev.get("notes") or ""
        draft_entry: dict[str, Any] = {
            "id": f"{album_id}/{track_id}",
            "track_id": track_id,
            "txt_stem": txt_stem,
            "review_key": txt_stem,
            "review_state": tr_state,
            "review_state_label": REVIEW_STATES.get(tr_state, ""),
            "review_notes": tr_notes,
            "review_updated_at": tr_rev.get("updated_at"),
            "album_id": album_id,
            "target_album_id": target_album_id,
            "collection": api_collection,
            "album_title": album_title,
            "artist": meta.get("artist") or album_artist or "YuE2 Studio",
            "track_num": track_num,
            "title": base_title,
            "base_title": base_title,
            "variant": "Prompt Draft",
            "active_version": None,
            "available_platforms": [],
            "versions": {},
            "has_mac": False,
            "has_win": False,
            "missing_for_host": True,
            "has_audio": False,
            "is_draft": True,
            "style": meta.get("style") or meta.get("genre") or "",
            "bpm": meta.get("bpm") or "",
            "genre": meta.get("genre") or "",
            "key": meta.get("key") or "",
            "mood": meta.get("mood") or "",
            "language": meta.get("language") or album_languages,
            "instrumental": bool(meta.get("instrumental", False)),
            "cot": meta.get("cot", "melody"),
            "ode_steps": meta.get("ode_steps", 32),
            "max_tokens": meta.get("max_tokens", 9000),
            "seed": meta.get("seed"),
            "truncated": False,
            "format": "TXT",
            "sample_rate": 0,
            "audio_seconds": 0.0,
            "file_size_mb": round(st.st_size / (1024 * 1024), 3),
            "has_abc": effective_abc_path is not None,
            "has_lyrics": bool(meta.get("lyrics")),
            "generated_at": created_iso,
            "generated_ts": round(mtime, 3),
            "created_at": created_iso,
            "audio_url": None,
            "detail_url": f"{api_prefix}/tracks/{track_id}",
            "_sort_key": (
                (
                    track_num if track_num is not None else 9999,
                    1,
                    txt_path.name.lower(),
                )
                if order_by_track_num
                else (
                    1,
                    track_num if track_num is not None else 9999,
                    0,
                    txt_path.name.lower(),
                )
            ),
        }
        if include_full_detail:
            draft_entry["lyrics"] = meta.get("lyrics") or ""
            draft_entry["concept"] = meta.get("concept") or ""
            draft_entry["wordplay"] = meta.get("wordplay") or ""
            draft_entry["structure"] = meta.get("structure") or ""
            draft_entry["vocals"] = meta.get("vocals") or ""
            draft_entry["abc"] = (
                effective_abc_path.read_text(encoding="utf-8")
                if effective_abc_path is not None and effective_abc_path.is_file()
                else None
            )
        tracks.append(draft_entry)

    # Order tracks strictly by track number (#01..#NN) without grouping by review mark
    tracks.sort(key=lambda t: t["_sort_key"])
    for t in tracks:
        t.pop("_sort_key", None)

    latest_iso = datetime.fromtimestamp(latest_mtime, tz=timezone.utc).isoformat()
    earliest_iso = datetime.fromtimestamp(earliest_mtime or latest_mtime, tz=timezone.utc).isoformat()
    missing_for_host_count = sum(1 for t in tracks if t.get("missing_for_host"))
    alb_state = review_data.get("state") or ""
    alb_notes = review_data.get("notes") or ""
    review_counts = {
        "bad": sum(1 for t in tracks if t.get("review_state") == "bad"),
        "good": sum(1 for t in tracks if t.get("review_state") == "good"),
        "perfect": sum(1 for t in tracks if t.get("review_state") == "perfect"),
        "ready_for_release": sum(1 for t in tracks if t.get("review_state") == "ready_for_release"),
        "with_notes": sum(1 for t in tracks if t.get("review_notes")),
    }

    return {
        "id": album_id,
        "sort_order": release_meta.get("sort_order"),
        "collection": api_collection,
        "target_album_id": target_album_id,
        "title": album_title,
        "title_language": str(release_meta.get("title_language") or "").strip() or None,
        "artist": album_artist or "YuE2 Studio",
        "artist_slug": str(release_meta.get("artist_slug") or "").strip() or None,
        "primary_genre": str(release_meta.get("primary_genre") or "").strip() or None,
        "electronic_subgenre": str(release_meta.get("electronic_subgenre") or "").strip() or None,
        "secondary_genre": str(release_meta.get("secondary_genre") or "").strip() or None,
        "styles": list(release_meta.get("styles") or []),
        "languages": album_languages,
        "languages_list": list(release_meta.get("languages") or []) if isinstance(release_meta.get("languages"), list) else [],
        "concept": album_concept,
        "review_state": alb_state,
        "review_state_label": REVIEW_STATES.get(alb_state, ""),
        "review_notes": alb_notes,
        "review_updated_at": review_data.get("updated_at"),
        "review_counts": review_counts,
        "track_count": len(tracks),
        "audio_track_count": len(grouped_audio),
        "draft_track_count": len(unmatched_txt_stems),
        "mac_track_count": mac_track_count,
        "win_track_count": win_track_count,
        "flac_master_count": sum(1 for t in tracks if t.get("has_flac_master")),
        "missing_for_host_count": missing_for_host_count,
        "total_seconds": round(total_seconds, 2),
        "generated_at": latest_iso,
        "first_generated_at": earliest_iso,
        "generated_ts": round(latest_mtime, 3),
        "updated_at": latest_iso,
        "tracks": tracks,
    }


def _parse_artist_readme(readme_path: Path) -> dict[str, str]:
    if not readme_path.is_file():
        return {}
    try:
        text = readme_path.read_text(encoding="utf-8")
    except Exception:
        return {}
    out: dict[str, str] = {}
    m_en = re.search(r"##\s+Artist Bio \(EN\)\s*\r?\n(.+?)(?=\r?\n##\s+|\Z)", text, flags=re.DOTALL)
    if m_en:
        out["bio_en"] = re.sub(r"\*\*(.+?)\*\*", r"\1", m_en.group(1).strip())
    m_ua = re.search(r"##\s+Опис проєкту \(UA\)\s*\r?\n(.+?)(?=\r?\n##\s+|\Z)", text, flags=re.DOTALL)
    if m_ua:
        out["bio_ua"] = re.sub(r"\*\*(.+?)\*\*", r"\1", m_ua.group(1).strip())
    m_vocal = re.search(r"\*\*Vocal Arrangement:\*\*\s*(.+)", text)
    if m_vocal:
        out["vocal_arrangement"] = m_vocal.group(1).strip()
    return out


def list_artists(albums_dir: Path = ALBUMS_DIR) -> dict[str, dict[str, Any]]:
    artists_root = albums_dir / "artists"
    if not artists_root.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for child in sorted(artists_root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        slug = child.name
        meta_path = child / "artist.json"
        raw: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except Exception:
                raw = {}
        readme_extra = _parse_artist_readme(child / "README.md")
        name = str(raw.get("name") or _humanize_slug(slug)).strip()

        def _build_image_map(raw_map: Any) -> dict[str, dict[str, Any]]:
            res_map: dict[str, dict[str, Any]] = {}
            if not isinstance(raw_map, dict):
                return res_map
            for res_key, fname in raw_map.items():
                if not isinstance(fname, str) or not _is_safe_segment(fname):
                    continue
                fpath = child / fname
                if fpath.is_file() and fpath.suffix.lower() in IMAGE_MIME_TYPES:
                    res_map[str(res_key)] = {
                        "filename": fname,
                        "url": f"/api/artists/{slug}/image/{fname}",
                        "size_mb": round(fpath.stat().st_size / (1024 * 1024), 2),
                    }
            return res_map

        icon_map = _build_image_map(raw.get("icon_images"))
        profile_map = _build_image_map(raw.get("profile_images"))
        icon_preview = (
            (icon_map.get("1024x1024") or icon_map.get("2400x2400") or icon_map.get("3000x3000") or {}).get("url")
        )
        profile_preview = (
            (profile_map.get("1024x1024") or profile_map.get("2400x2400") or profile_map.get("3000x3000") or {}).get("url")
        )

        out[slug] = {
            "slug": slug,
            "name": name,
            "primary_genre": raw.get("primary_genre") or "Electronic",
            "secondary_genre": raw.get("secondary_genre") or "Pop",
            "styles": list(raw.get("styles") or []),
            "languages": list(raw.get("languages") or []),
            "albums": list(raw.get("albums") or []),
            "bio_en": readme_extra.get("bio_en") or "",
            "bio_ua": readme_extra.get("bio_ua") or "",
            "vocal_arrangement": readme_extra.get("vocal_arrangement") or "",
            "icon_preview_url": icon_preview,
            "profile_preview_url": profile_preview,
            "icon_images": icon_map,
            "profile_images": profile_map,
        }
    return out


def resolve_artist_image_path(
    artist_slug: str,
    filename: str,
    albums_dir: Path = ALBUMS_DIR,
) -> tuple[Path, str] | None:
    if not _is_safe_segment(artist_slug) or not _is_safe_segment(filename):
        return None
    artists_root = (albums_dir / "artists").resolve()
    artist_dir = (artists_root / artist_slug).resolve()
    if artist_dir.parent != artists_root or not artist_dir.is_dir():
        return None
    img_path = (artist_dir / filename).resolve()
    if img_path.parent != artist_dir or not img_path.is_file():
        return None
    ext = img_path.suffix.lower()
    if ext not in IMAGE_MIME_TYPES:
        return None
    return img_path, IMAGE_MIME_TYPES[ext]


def resolve_release_image_path(
    release_id: str,
    filename: str,
    albums_dir: Path = ALBUMS_DIR,
) -> tuple[Path, str] | None:
    if not _is_safe_segment(release_id) or not _is_safe_segment(filename):
        return None
    release_root = (albums_dir / "release").resolve()
    release_dir = (release_root / release_id).resolve()
    if release_dir.parent != release_root or not release_dir.is_dir():
        return None
    img_path = (release_dir / filename).resolve()
    if img_path.parent != release_dir or not img_path.is_file():
        return None
    ext = img_path.suffix.lower()
    if ext not in IMAGE_MIME_TYPES:
        return None
    return img_path, IMAGE_MIME_TYPES[ext]


def _scan_release_icon_images(release_dir: Path, release_id: str) -> dict[str, dict[str, Any]]:
    icon_map: dict[str, dict[str, Any]] = {}
    meta_path = release_dir / "release.json"
    raw_map: dict[str, Any] = {}
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("icon_images"), dict):
                raw_map = loaded["icon_images"]
        except Exception:
            raw_map = {}

    for res_key, fname in raw_map.items():
        if not isinstance(fname, str) or not _is_safe_segment(fname):
            continue
        fpath = release_dir / fname
        if fpath.is_file() and fpath.suffix.lower() in IMAGE_MIME_TYPES:
            icon_map[str(res_key)] = {
                "filename": fname,
                "url": f"/api/releases/{release_id}/image/{fname}",
                "size_mb": round(fpath.stat().st_size / (1024 * 1024), 2),
            }

    for fpath in sorted(release_dir.iterdir(), key=lambda p: p.name.lower()):
        if not fpath.is_file() or fpath.suffix.lower() not in IMAGE_MIME_TYPES:
            continue
        m_res = re.search(r"_icon_(\d+x\d+)$", fpath.stem, flags=re.IGNORECASE)
        if not m_res:
            continue
        res_key = m_res.group(1).lower()
        if res_key not in icon_map:
            icon_map[res_key] = {
                "filename": fpath.name,
                "url": f"/api/releases/{release_id}/image/{fpath.name}",
                "size_mb": round(fpath.stat().st_size / (1024 * 1024), 2),
            }
    return icon_map


def list_releases(albums_dir: Path = ALBUMS_DIR, outputs_dir: Path = OUTPUTS_DIR) -> list[dict[str, Any]]:
    release_root = albums_dir / "release"
    if not release_root.is_dir():
        return []
    artists_by_slug = list_artists(albums_dir)
    artists_by_name = {a["name"].lower(): a for a in artists_by_slug.values()}
    flac_by_seed = _index_outputs_flac_masters(outputs_dir)

    releases: list[dict[str, Any]] = []
    for child in sorted(release_root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        parsed = _scan_album_dir(
            child,
            include_full_detail=False,
            api_collection="releases",
            order_by_track_num=True,
        )
        if parsed is None:
            continue
        aslug = parsed.get("artist_slug") or re.sub(r"[^a-z0-9]+", "-", (parsed.get("artist") or "").lower()).strip("-")
        artist_prof = artists_by_slug.get(aslug) or artists_by_name.get((parsed.get("artist") or "").lower())
        parsed["artist_profile"] = artist_prof
        if artist_prof:
            if not parsed.get("primary_genre"):
                parsed["primary_genre"] = artist_prof.get("primary_genre")
            if not parsed.get("secondary_genre"):
                parsed["secondary_genre"] = artist_prof.get("secondary_genre")
            if not parsed.get("styles"):
                parsed["styles"] = artist_prof.get("styles") or []

        release_icon_map = _scan_release_icon_images(child, parsed["id"])
        parsed["icon_images"] = release_icon_map
        parsed["icon_preview_url"] = (
            release_icon_map.get("1024x1024")
            or release_icon_map.get("2400x2400")
            or release_icon_map.get("3000x3000")
            or {}
        ).get("url")

        flac_count = 0
        inner_flac_dir = child / "flac"
        inner_flacs_by_num: dict[int, Path] = {}
        if inner_flac_dir.is_dir():
            for fp in inner_flac_dir.glob("*.flac"):
                m_fn = re.match(r"^(\d+)\b", fp.name)
                if m_fn:
                    inner_flacs_by_num[int(m_fn.group(1))] = fp

        for tr in parsed.get("tracks") or []:
            tnum = tr.get("track_num")
            mirrored_flac = _resolve_mirrored_flac_path(
                parsed["id"],
                Path(tr["track_id"]).stem,
                api_collection="releases",
            )
            flac_path = (
                mirrored_flac
                or (inner_flacs_by_num.get(int(tnum)) if tnum is not None else None)
                or _match_flac_master_for_track(tr, flac_by_seed)
            )
            if flac_path is not None and _safe_is_file(flac_path):
                flac_count += 1
                tr["has_flac_master"] = True
                tr["flac_size_mb"] = _safe_file_size_mb(flac_path, digits=1)
                tr["flac_url"] = f"/api/releases/{parsed['id']}/tracks/{tr['track_id']}/flac"
            else:
                tr["has_flac_master"] = False
                tr["flac_size_mb"] = None
                tr["flac_url"] = None
        parsed["flac_master_count"] = flac_count
        releases.append(parsed)

    releases.sort(
        key=lambda r: (
            1 if r.get("review_state") == "released" else 0,
            r.get("sort_order") if r.get("sort_order") is not None else 999,
            -(r.get("generated_ts") or 0.0),
        )
    )
    return releases


def _index_outputs_flac_masters(outputs_dir: Path = OUTPUTS_DIR) -> dict[int, list[tuple[float | None, Path]]]:
    by_seed: dict[int, list[tuple[float | None, Path]]] = {}
    if not outputs_dir.is_dir():
        return by_seed
    for d in outputs_dir.iterdir():
        if not d.is_dir():
            continue
        flac = d / "audio.flac"
        req_p = d / "request.json"
        if not flac.is_file() or not req_p.is_file():
            continue
        try:
            req = json.loads(req_p.read_text(encoding="utf-8"))
            seed = req.get("seed")
            if seed is None:
                continue
            dur: float | None = None
            res_p = d / "result.json"
            if res_p.is_file():
                dur_raw = json.loads(res_p.read_text(encoding="utf-8")).get("audio_seconds")
                if dur_raw is not None:
                    dur = float(dur_raw)
            by_seed.setdefault(int(seed), []).append((dur, flac))
        except Exception:
            continue
    return by_seed


def _match_flac_master_for_track(
    track: dict[str, Any],
    flac_by_seed: dict[int, list[tuple[float | None, Path]]],
) -> Path | None:
    vers = track.get("versions") or {}
    primary = vers.get(track.get("active_version") or "") or next(iter(vers.values()), {})
    seed = primary.get("seed") if primary.get("seed") is not None else track.get("seed")
    if seed is None:
        return None
    cands = flac_by_seed.get(int(seed)) or []
    if not cands:
        return None
    target_dur = float(primary.get("audio_seconds") or track.get("audio_seconds") or 0.0)
    matching = [flac for dur, flac in cands if dur is None or abs(dur - target_dur) < 0.6]
    if not matching:
        return None
    return max(matching, key=lambda p: p.stat().st_mtime)


def resolve_release_track_flac_path(
    release_id: str,
    track_id: str,
    albums_dir: Path = ALBUMS_DIR,
    outputs_dir: Path = OUTPUTS_DIR,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> Path | None:
    detail = get_release_track_detail(release_id, track_id, albums_dir)
    if detail is None:
        return None
    mirrored = _resolve_mirrored_flac_path(
        release_id,
        Path(track_id).stem,
        api_collection="releases",
        flac_root=flac_root,
    )
    if mirrored is not None:
        return mirrored
    tnum = detail.get("track_num")
    inner_flac_dir = (albums_dir / "release" / release_id / "flac").resolve()
    if tnum is not None and inner_flac_dir.is_dir():
        for fp in inner_flac_dir.glob("*.flac"):
            m_fn = re.match(r"^(\d+)\b", fp.name)
            if m_fn and int(m_fn.group(1)) == int(tnum) and fp.is_file():
                return fp
    flac_by_seed = _index_outputs_flac_masters(outputs_dir)
    return _match_flac_master_for_track(detail, flac_by_seed)


def resolve_album_track_flac_path(
    album_id: str,
    track_id: str,
    albums_dir: Path = ALBUMS_DIR,
    outputs_dir: Path = OUTPUTS_DIR,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> Path | None:
    detail = get_album_track_detail(album_id, track_id, albums_dir)
    if detail is None:
        return None
    mirrored = _resolve_mirrored_flac_path(
        album_id,
        Path(track_id).stem,
        api_collection="albums",
        flac_root=flac_root,
    )
    if mirrored is not None:
        return mirrored
    direct_path = (albums_dir / album_id / track_id).resolve()
    if direct_path.is_file() and direct_path.suffix.lower() == ".flac":
        return direct_path
    flac_by_seed = _index_outputs_flac_masters(outputs_dir)
    return _match_flac_master_for_track(detail, flac_by_seed)


def resolve_release_track_path(
    release_id: str,
    track_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> tuple[Path, str] | None:
    return resolve_album_track_path(release_id, track_id, albums_dir / "release")


def get_release_track_detail(
    release_id: str,
    track_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    if not _is_safe_segment(release_id) or not _is_safe_segment(track_id):
        return None
    release_root = (albums_dir / "release").resolve()
    release_dir = (release_root / release_id).resolve()
    if release_dir.parent != release_root or not release_dir.is_dir():
        return None
    target_path = (release_dir / track_id).resolve()
    if target_path.parent != release_dir or not target_path.is_file():
        return None
    ext = target_path.suffix.lower()
    if ext not in AUDIO_MIME_TYPES and ext != ".txt":
        return None
    release_data = _scan_album_dir(
        release_dir,
        include_full_detail=True,
        api_collection="releases",
        order_by_track_num=True,
    )
    if release_data is None:
        return None
    for track in release_data["tracks"]:
        if track["track_id"] == track_id or f"{track.get('txt_stem')}.txt" == track_id:
            return track
        for vkey, ver in (track.get("versions") or {}).items():
            if ver.get("track_id") == track_id:
                selected = dict(track)
                selected.update(
                    id=f"{release_id}/{track_id}",
                    track_id=track_id,
                    active_version=vkey,
                    format=ver["format"],
                    sample_rate=ver["sample_rate"],
                    audio_seconds=ver["audio_seconds"],
                    file_size_mb=ver["file_size_mb"],
                    truncated=bool(ver.get("truncated")),
                    created_at=ver["generated_at"],
                    audio_url=ver["audio_url"],
                    detail_url=ver["detail_url"],
                    abc=ver.get("abc"),
                )
                return selected
    return None


def update_release_review(
    release_id: str,
    *,
    state: str | None = None,
    notes: str | None = None,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    if state is not None:
        norm = normalize_review_state(state)
        if norm not in {"ready_for_release", "release_in_progress", "released"}:
            raise ValueError(
                f"Unsupported release state {state!r}. Allowed: ready_for_release, release_in_progress, released."
            )
        state = norm
    return update_album_review(release_id, state=state, notes=notes, albums_dir=albums_dir / "release")


def update_release_track_review(
    release_id: str,
    review_key: str,
    *,
    state: str | None = None,
    notes: str | None = None,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    return update_track_review(
        release_id,
        review_key,
        state=state,
        notes=notes,
        albums_dir=albums_dir / "release",
    )


def build_release_counterpart_generation_payload(
    release_id: str,
    source_track_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    cp = build_counterpart_generation_payload(release_id, source_track_id, albums_dir=albums_dir / "release")
    if cp is not None:
        cp["album_id"] = f"release/{release_id}"
        cp["release_id"] = release_id
    return cp


def collect_missing_release_jobs(
    albums_dir: Path = ALBUMS_DIR,
    release_id: str | None = None,
    target_platform: str = PLATFORM_TAG,
) -> list[dict[str, Any]]:
    jobs = collect_missing_album_jobs(
        albums_dir=albums_dir / "release",
        album_id=release_id,
        target_platform=target_platform,
    )
    for j in jobs:
        j["release_id"] = j["album_id"]
        j["album_id"] = f"release/{j['album_id']}"
    return jobs


def list_albums(albums_dir: Path = ALBUMS_DIR) -> list[dict[str, Any]]:
    if not _safe_is_dir(albums_dir):
        return []
    albums: list[dict[str, Any]] = []
    for child in albums_dir.iterdir():
        if child.name.startswith(".") or child.name.lower() in {"artists", "release", "flac", "examples"}:
            continue
        if _safe_is_dir(child):
            parsed = _scan_album_dir(child, include_full_detail=False)
            if parsed is not None:
                albums.append(parsed)
    albums.sort(key=lambda a: a.get("generated_ts", 0.0), reverse=True)
    return albums


def resolve_album_track_path(album_id: str, track_id: str, albums_dir: Path = ALBUMS_DIR) -> tuple[Path, str] | None:
    if not _is_safe_segment(album_id) or not _is_safe_segment(track_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not _safe_is_dir(album_dir):
        return None
    audio_path = (album_dir / track_id).resolve()
    if audio_path.parent != album_dir or not _safe_is_file(audio_path):
        if Path(track_id).suffix.lower() == ".flac":
            api_col = "releases" if base.name.lower() == "release" else "albums"
            mirrored = _resolve_mirrored_flac_path(album_id, Path(track_id).stem, api_collection=api_col)
            if mirrored is not None:
                return mirrored, "audio/flac"
        return None
    ext = audio_path.suffix.lower()
    if ext not in AUDIO_MIME_TYPES:
        return None
    mime = AUDIO_MIME_TYPES.get(ext) or mimetypes.guess_type(audio_path.name)[0] or "application/octet-stream"
    return audio_path, mime


def get_album_track_detail(album_id: str, track_id: str, albums_dir: Path = ALBUMS_DIR) -> dict[str, Any] | None:
    if not _is_safe_segment(album_id) or not _is_safe_segment(track_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not _safe_is_dir(album_dir):
        return None
    target_path = (album_dir / track_id).resolve()
    has_target = target_path.parent == album_dir and _safe_is_file(target_path)
    if not has_target and Path(track_id).suffix.lower() == ".flac":
        api_col = "releases" if base.name.lower() == "release" else "albums"
        mirrored = _resolve_mirrored_flac_path(album_id, Path(track_id).stem, api_collection=api_col)
        if mirrored is not None:
            target_path = mirrored
            has_target = True
    if not has_target:
        return None
    ext = target_path.suffix.lower()
    if ext not in AUDIO_MIME_TYPES and ext != ".txt":
        return None
    album_data = _scan_album_dir(album_dir, include_full_detail=True)
    if album_data is None:
        return None
    for track in album_data["tracks"]:
        if track["track_id"] == track_id or f"{track.get('txt_stem')}.txt" == track_id:
            return track
        for vkey, ver in (track.get("versions") or {}).items():
            if ver.get("track_id") == track_id:
                selected = dict(track)
                selected.update(
                    id=f"{album_id}/{track_id}",
                    track_id=track_id,
                    active_version=vkey,
                    format=ver["format"],
                    sample_rate=ver["sample_rate"],
                    audio_seconds=ver["audio_seconds"],
                    file_size_mb=ver["file_size_mb"],
                    truncated=bool(ver.get("truncated")),
                    created_at=ver["generated_at"],
                    audio_url=ver["audio_url"],
                    detail_url=ver["detail_url"],
                    abc=ver.get("abc"),
                )
                return selected
    return None


def build_counterpart_generation_payload(
    album_id: str,
    source_track_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    """Extract exact style, lyrics, ABC melody, seed, and sampling settings from another platform's render."""
    if not _is_safe_segment(album_id) or not _is_safe_segment(source_track_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None
    source_path = (album_dir / source_track_id).resolve()
    if source_path.parent != album_dir or not source_path.is_file():
        return None
    if source_path.suffix.lower() not in AUDIO_MIME_TYPES:
        return None

    album_data = _scan_album_dir(album_dir, include_full_detail=True)
    if album_data is None:
        return None

    matched_track: dict[str, Any] | None = None
    matched_ver: dict[str, Any] | None = None
    for track in album_data["tracks"]:
        for ver in (track.get("versions") or {}).values():
            if ver.get("track_id") == source_track_id:
                matched_track = track
                matched_ver = ver
                break
        if matched_track is not None:
            break

    if matched_track is None or matched_ver is None:
        return None

    sidecar = _read_version_sidecar(album_dir, source_path.stem)
    base_title = matched_track.get("base_title") or matched_track.get("title") or source_path.stem
    track_num = matched_track.get("track_num")
    default_title = (
        f"{track_num:02d} — {base_title}"
        if track_num is not None and not re.match(r"^\d+\s*[—–\-:]", base_title)
        else base_title
    )
    title = (sidecar.get("title") or default_title).strip()[:120]
    style = (sidecar.get("style") or matched_track.get("style") or matched_track.get("genre") or "").strip()
    lyrics = (
        sidecar.get("lyrics")
        if sidecar.get("lyrics") is not None
        else (matched_track.get("lyrics") or "")
    )
    instrumental = (
        bool(sidecar["instrumental"])
        if "instrumental" in sidecar
        else bool(matched_track.get("instrumental", False))
    )

    abc_text = matched_ver.get("abc")
    raw_cot = str(sidecar.get("cot") or matched_track.get("cot") or "melody").lower()
    if abc_text and abc_text.strip() and raw_cot != "off":
        cot = _infer_cot_for_abc(abc_text, raw_cot)
    else:
        abc_text = None
        cot = raw_cot if raw_cot in {"full", "melody", "off"} else "melody"

    seed = sidecar.get("seed") if sidecar.get("seed") is not None else matched_track.get("seed")
    ode_steps = max(1, min(64, int(sidecar.get("ode_steps") or matched_track.get("ode_steps") or 32)))
    raw_max_tokens = int(sidecar.get("max_tokens") or matched_track.get("max_tokens") or 12000)
    if matched_ver.get("truncated"):
        raw_max_tokens = max(raw_max_tokens, 12000)
    max_tokens = max(200, min(15000, raw_max_tokens))
    min_tokens = max(0, min(max_tokens, int(sidecar.get("min_tokens") or 200)))
    temperature = float(sidecar.get("temperature", 1.0))
    top_p = float(sidecar.get("top_p", 0.95))
    top_k = int(sidecar.get("top_k", 100))
    repetition_penalty = float(sidecar.get("repetition_penalty", 1.2))
    cfg_scale = float(sidecar["cfg_scale"]) if sidecar.get("cfg_scale") is not None else None

    return {
        "album_id": album_id,
        "track_stem": matched_track.get("txt_stem") or _split_platform_suffix(source_path.stem)[0],
        "source_track_id": source_track_id,
        "source_platform": matched_ver.get("platform") or matched_ver.get("key"),
        "available_versions": list((matched_track.get("versions") or {}).keys()),
        "used_sidecar": bool(sidecar),
        "used_abc": bool(abc_text),
        "title": title,
        "style": style,
        "lyrics": lyrics,
        "cot": cot,
        "abc": abc_text,
        "seed": int(seed) if seed is not None else None,
        "ode_steps": ode_steps,
        "max_tokens": max_tokens,
        "min_tokens": min_tokens,
        "instrumental": instrumental,
        "temperature": temperature,
        "top_p": top_p,
        "top_k": top_k,
        "repetition_penalty": repetition_penalty,
        "cfg_scale": cfg_scale,
    }


def collect_missing_album_jobs(
    albums_dir: Path = ALBUMS_DIR,
    album_id: str | None = None,
    target_platform: str = PLATFORM_TAG,
) -> list[dict[str, Any]]:
    """Collect all tracks not yet generated on `target_platform`, ordered by album & track number."""
    if not albums_dir.is_dir():
        return []
    base = albums_dir.resolve()

    if album_id:
        if not _is_safe_segment(album_id):
            return []
        cand = (base / album_id).resolve()
        if cand.parent != base or not cand.is_dir():
            return []
        album_dirs = [cand]
    else:
        album_dirs = sorted(
            (p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower(),
        )

    jobs: list[dict[str, Any]] = []
    for adir in album_dirs:
        album_data = _scan_album_dir(adir, include_full_detail=True)
        if album_data is None:
            continue

        alb_id = album_data["id"]
        alb_title = album_data["title"]

        ordered_tracks = sorted(
            album_data["tracks"],
            key=lambda t: (
                t.get("track_num") if t.get("track_num") is not None else 9999,
                str(t.get("txt_stem") or t.get("track_id") or "").lower(),
            ),
        )

        for track in ordered_tracks:
            has_audio = track.get("has_audio", True)
            versions = track.get("versions") or {}

            if not has_audio:
                style = (track.get("style") or track.get("genre") or "").strip()
                lyrics = track.get("lyrics") or ""
                instrumental = bool(track.get("instrumental", False))
                if not style or (not instrumental and not lyrics.strip()):
                    continue

                base_title = track.get("base_title") or track.get("title") or track.get("txt_stem") or "Untitled"
                tnum = track.get("track_num")
                full_title = (
                    f"{tnum:02d} — {base_title}"
                    if tnum is not None and not re.match(r"^\d+\s*[—–\-:]", base_title)
                    else base_title
                )[:120]

                abc_text = track.get("abc")
                raw_cot = str(track.get("cot") or "melody").lower()
                if abc_text and abc_text.strip() and raw_cot != "off":
                    cot = _infer_cot_for_abc(abc_text, raw_cot)
                else:
                    abc_text = None
                    cot = raw_cot if raw_cot in {"full", "melody", "off"} else "melody"

                ode_steps = max(1, min(64, int(track.get("ode_steps") or 32)))
                max_tokens = max(200, min(15000, int(track.get("max_tokens") or 12000)))
                seed = track.get("seed")

                jobs.append(
                    {
                        "mode": "draft",
                        "album_id": alb_id,
                        "album_title": alb_title,
                        "track_stem": track.get("txt_stem") or Path(track["track_id"]).stem,
                        "source_platform": None,
                        "title": full_title,
                        "style": style,
                        "lyrics": lyrics,
                        "cot": cot,
                        "abc": abc_text,
                        "seed": int(seed) if seed is not None else None,
                        "ode_steps": ode_steps,
                        "max_tokens": max_tokens,
                        "min_tokens": min(200, max_tokens),
                        "instrumental": instrumental,
                        "temperature": 1.0,
                        "top_p": 0.95,
                        "top_k": 100,
                        "repetition_penalty": 1.2,
                        "cfg_scale": None,
                    }
                )
            else:
                has_plat_versions = any(k in versions for k in ("mac", "win", "linux"))
                if not has_plat_versions or target_platform in versions:
                    continue

                source_ver = None
                for k in ("win", "mac", "linux"):
                    if k != target_platform and k in versions:
                        source_ver = versions[k]
                        break
                if source_ver is None:
                    continue

                cp = build_counterpart_generation_payload(alb_id, source_ver["track_id"], albums_dir=base)
                if cp is None or not cp.get("style"):
                    continue
                if not cp.get("instrumental") and not (cp.get("lyrics") or "").strip():
                    continue

                jobs.append(
                    {
                        "mode": f"from_{cp['source_platform']}",
                        "album_id": alb_id,
                        "album_title": alb_title,
                        "track_stem": cp["track_stem"],
                        "source_platform": cp["source_platform"],
                        "title": cp["title"],
                        "style": cp["style"],
                        "lyrics": cp["lyrics"],
                        "cot": cp["cot"],
                        "abc": cp["abc"],
                        "seed": cp["seed"],
                        "ode_steps": cp["ode_steps"],
                        "max_tokens": cp["max_tokens"],
                        "min_tokens": cp["min_tokens"],
                        "instrumental": cp["instrumental"],
                        "temperature": cp["temperature"],
                        "top_p": cp["top_p"],
                        "top_k": cp["top_k"],
                        "repetition_penalty": cp["repetition_penalty"],
                        "cfg_scale": cp["cfg_scale"],
                    }
                )

    return jobs


def collect_truncated_album_jobs(
    albums_dir: Path = ALBUMS_DIR,
    album_id: str | None = None,
    exclude_albums: set[str] | list[str] | tuple[str, ...] | None = ("examples",),
    target_platform: str = PLATFORM_TAG,
    fresh_from_txt: bool = True,
    max_tokens: int = 12000,
) -> list[dict[str, Any]]:
    """Collect tracks on `target_platform` whose audio was truncated at their previous max_tokens cap."""
    if not albums_dir.is_dir():
        return []
    base = albums_dir.resolve()
    excluded = {str(x).strip().lower() for x in (exclude_albums or ()) if str(x).strip()}

    if album_id:
        if not _is_safe_segment(album_id) or album_id.strip().lower() in excluded:
            return []
        cand = (base / album_id).resolve()
        if cand.parent != base or not cand.is_dir():
            return []
        album_dirs = [cand]
    else:
        album_dirs = sorted(
            (
                p
                for p in base.iterdir()
                if p.is_dir() and not p.name.startswith(".") and p.name.lower() not in excluded
            ),
            key=lambda p: p.name.lower(),
        )

    eff_max_tokens = max(200, min(15000, int(max_tokens)))
    jobs: list[dict[str, Any]] = []

    for adir in album_dirs:
        album_data = _scan_album_dir(adir, include_full_detail=True)
        if album_data is None:
            continue

        alb_id = album_data["id"]
        alb_title = album_data["title"]
        ordered_tracks = sorted(
            album_data["tracks"],
            key=lambda t: (
                t.get("track_num") if t.get("track_num") is not None else 9999,
                str(t.get("txt_stem") or t.get("track_id") or "").lower(),
            ),
        )

        for track in ordered_tracks:
            if not track.get("has_audio", True):
                continue
            versions = track.get("versions") or {}
            ver = versions.get(target_platform)
            if ver is None or not ver.get("truncated"):
                continue

            ver_track_id = ver["track_id"]
            sidecar = _read_version_sidecar(adir, Path(ver_track_id).stem)
            track_stem = track.get("txt_stem") or _split_platform_suffix(Path(ver_track_id).stem)[0]
            base_title = track.get("base_title") or track.get("title") or track_stem
            tnum = track.get("track_num")
            full_title = (
                f"{tnum:02d} — {base_title}"
                if tnum is not None and not re.match(r"^\d+\s*[—–\-:]", base_title)
                else base_title
            )[:120]

            if fresh_from_txt:
                style = (track.get("style") or track.get("genre") or sidecar.get("style") or "").strip()
                lyrics = track.get("lyrics") if track.get("lyrics") else (sidecar.get("lyrics") or "")
                instrumental = bool(track.get("instrumental", sidecar.get("instrumental", False)))
                if not style or (not instrumental and not lyrics.strip()):
                    continue
                raw_cot = str(track.get("cot") or ver.get("cot") or "melody").lower()
                cot = raw_cot if raw_cot in {"full", "melody", "off"} else "melody"
                ode_steps = max(1, min(64, int(track.get("ode_steps") or ver.get("ode_steps") or 32)))
                jobs.append(
                    {
                        "mode": "regen_fresh",
                        "album_id": alb_id,
                        "album_title": alb_title,
                        "track_stem": track_stem,
                        "source_platform": target_platform,
                        "title": full_title,
                        "style": style,
                        "lyrics": lyrics,
                        "cot": cot,
                        "abc": None,
                        "seed": None,
                        "ode_steps": ode_steps,
                        "max_tokens": eff_max_tokens,
                        "min_tokens": min(200, eff_max_tokens),
                        "instrumental": instrumental,
                        "temperature": 1.0,
                        "top_p": 0.95,
                        "top_k": 100,
                        "repetition_penalty": 1.2,
                        "cfg_scale": None,
                    }
                )
            else:
                cp = build_counterpart_generation_payload(alb_id, ver_track_id, albums_dir=base)
                if cp is None or not cp.get("style"):
                    continue
                if not cp.get("instrumental") and not (cp.get("lyrics") or "").strip():
                    continue
                jobs.append(
                    {
                        "mode": "regen_abc",
                        "album_id": alb_id,
                        "album_title": alb_title,
                        "track_stem": cp["track_stem"],
                        "source_platform": target_platform,
                        "title": cp["title"],
                        "style": cp["style"],
                        "lyrics": cp["lyrics"],
                        "cot": cp["cot"],
                        "abc": cp["abc"],
                        "seed": cp["seed"],
                        "ode_steps": cp["ode_steps"],
                        "max_tokens": max(cp["max_tokens"], eff_max_tokens),
                        "min_tokens": cp["min_tokens"],
                        "instrumental": cp["instrumental"],
                        "temperature": cp["temperature"],
                        "top_p": cp["top_p"],
                        "top_k": cp["top_k"],
                        "repetition_penalty": cp["repetition_penalty"],
                        "cfg_scale": cp["cfg_scale"],
                    }
                )

    return jobs


CURATED_ALBUM_DEFAULTS: dict[str, tuple[str, str]] = {
    "examples": ("Examples", "Фінальні відібрані приклади, вдалі треки та цікаві експерименти для збереження й подальшої модифікації."),
}


def _ensure_curated_album_dir(target_album: str, albums_dir: Path = ALBUMS_DIR) -> Path:
    if target_album not in CURATED_ALBUM_DEFAULTS:
        raise ValueError(f"Target album must be 'examples', got {target_album!r}")
    base = albums_dir.resolve()
    if target_album == "examples":
        target_dir = EXAMPLES_DIR.resolve() if base == ALBUMS_DIR.resolve() else (base.parent / "examples").resolve()
    else:
        target_dir = (base / target_album).resolve()
        if target_dir.parent != base:
            raise ValueError("Invalid target album path")
    target_dir.mkdir(parents=True, exist_ok=True)
    readme = target_dir / "README.md"
    if not readme.is_file():
        title, concept = CURATED_ALBUM_DEFAULTS[target_album]
        readme.write_text(
            f"# {title}\n\n**Artist:** SVITLO  \n**Folder:** `{target_album}`  \n**Album Concept:** {concept}\n",
            encoding="utf-8",
        )
    return target_dir


def _stem_occupied_in_dir(target_dir: Path, candidate_stem: str) -> bool:
    low = candidate_stem.lower()
    for child in target_dir.iterdir():
        if not child.is_file() or child.name.startswith(".") or child.name == REVIEW_FILENAME:
            continue
        c_stem = child.stem.lower()
        c_base, _ = _split_platform_suffix(c_stem)
        if c_stem == low or c_base == low:
            return True
    return False


def _pick_available_dest_stem(target_dir: Path, desired_stem: str, source_album_id: str) -> str:
    if not _stem_occupied_in_dir(target_dir, desired_stem):
        return desired_stem
    alb_slug = re.sub(r"[^A-Za-z0-9]+", "_", source_album_id).strip("_").lower()[:24]
    if alb_slug:
        with_alb = f"{desired_stem}_{alb_slug}"
        if not _stem_occupied_in_dir(target_dir, with_alb):
            return with_alb
    idx = 2
    while True:
        cand = f"{desired_stem}_{idx}"
        if not _stem_occupied_in_dir(target_dir, cand):
            return cand
        idx += 1


def _find_track_in_scanned(album_data: dict[str, Any], track_key: str) -> dict[str, Any] | None:
    clean = (track_key or "").strip()
    if not clean:
        return None
    for t in album_data.get("tracks") or []:
        if t.get("review_key") == clean or t.get("track_id") == clean or t.get("txt_stem") == clean:
            return t
        for ver in (t.get("versions") or {}).values():
            if ver.get("track_id") == clean:
                return t
    return None


def _plan_track_file_ops(
    source_dir: Path,
    track: dict[str, Any],
    all_tracks: list[dict[str, Any]],
    dest_stem: str,
) -> list[tuple[Path, str, bool]]:
    """Return list of (src_path, dest_filename, should_move_not_copy) for all files belonging to `track`."""
    src_review_key = track.get("review_key") or track.get("txt_stem") or Path(track["track_id"]).stem
    txt_stem = track.get("txt_stem")
    shared_txt = bool(
        txt_stem
        and any(t.get("id") != track.get("id") and t.get("txt_stem") == txt_stem for t in all_tracks)
    )

    ops: list[tuple[Path, str, bool]] = []
    seen_src: set[Path] = set()
    used_dest_names: set[str] = set()

    def _add(src_path: Path, dest_name: str, move_flag: bool) -> None:
        if not src_path.is_file() or src_path in seen_src or dest_name in used_dest_names:
            return
        seen_src.add(src_path)
        used_dest_names.add(dest_name)
        ops.append((src_path, dest_name, move_flag))

    versions = track.get("versions") or {}
    for vkey, ver in versions.items():
        audio_name = ver.get("track_id")
        if not audio_name:
            continue
        audio_path = source_dir / audio_name
        ext = audio_path.suffix.lower()
        dest_ver_stem = f"{dest_stem}_{vkey}" if vkey in {"mac", "win", "linux"} else dest_stem
        _add(audio_path, f"{dest_ver_stem}{ext}", True)
        _add(source_dir / f"{audio_path.stem}.abc", f"{dest_ver_stem}.abc", True)
        _add(source_dir / f"{audio_path.stem}.json", f"{dest_ver_stem}.json", True)

    _add(source_dir / f"{src_review_key}.abc", f"{dest_stem}.abc", not shared_txt)
    _add(source_dir / f"{src_review_key}.json", f"{dest_stem}.json", not shared_txt)

    if txt_stem:
        _add(source_dir / f"{txt_stem}.txt", f"{dest_stem}.txt", not shared_txt)
        if txt_stem != src_review_key:
            _add(source_dir / f"{txt_stem}.abc", f"{dest_stem}.abc", False)

    return ops


def move_track_to_album(
    source_album_id: str,
    track_key: str,
    target_album_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    """Move a single song (all platform renders, .abc, .json, .txt, and review notes/state) into 'examples'."""
    target_clean = (target_album_id or "").strip().lower()
    if target_clean not in CURATED_ALBUM_DEFAULTS:
        raise ValueError("Target album must be 'examples'.")
    if not _is_safe_segment(source_album_id):
        return None
    if source_album_id == target_clean:
        raise ValueError(f"Track is already in {target_clean}/.")

    base = albums_dir.resolve()
    source_dir = (base / source_album_id).resolve()
    if source_dir.parent != base or not source_dir.is_dir():
        return None

    album_data = _scan_album_dir(source_dir, include_full_detail=False)
    if album_data is None:
        return None
    matched = _find_track_in_scanned(album_data, track_key)
    if matched is None:
        return None

    target_dir = _ensure_curated_album_dir(target_clean, base)
    src_stem = matched.get("review_key") or matched.get("txt_stem") or _split_platform_suffix(Path(matched["track_id"]).stem)[0]
    dest_stem = _pick_available_dest_stem(target_dir, src_stem, source_album_id)

    ops = _plan_track_file_ops(source_dir, matched, album_data["tracks"], dest_stem)
    if not ops:
        return None

    moved_files: list[str] = []
    for src_path, dest_name, should_move in ops:
        dest_path = target_dir / dest_name
        _AUDIO_INFO_CACHE.pop(str(src_path), None)
        if should_move:
            shutil.move(str(src_path), str(dest_path))
        else:
            shutil.copy2(str(src_path), str(dest_path))
        moved_files.append(dest_name)

        # Keep unified Google Drive FLAC mirror (albums/flac/<album_id>/) synchronized on move
        if src_path.suffix.lower() in AUDIO_MIME_TYPES:
            src_flac = _resolve_mirrored_flac_path(source_album_id, src_path.stem, api_collection="albums")
            if src_flac is not None and src_flac.is_file():
                dst_flac_dir = (ALBUMS_FLAC_DIR.resolve() / target_clean).resolve()
                dst_flac_dir.mkdir(parents=True, exist_ok=True)
                dst_flac = dst_flac_dir / f"{Path(dest_name).stem}.flac"
                _AUDIO_INFO_CACHE.pop(str(src_flac), None)
                if should_move:
                    shutil.move(str(src_flac), str(dst_flac))
                else:
                    shutil.copy2(str(src_flac), str(dst_flac))

    # Carry over song review state & notes from source album_review.json -> target album_review.json
    src_rev = _read_album_review(source_dir)
    src_tracks_map = dict(src_rev.get("tracks") or {})
    carried = src_tracks_map.pop(src_stem, None)
    if carried is not None:
        src_rev["tracks"] = src_tracks_map
        src_rev["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_album_review(source_dir, src_rev)

        dst_rev = _read_album_review(target_dir)
        dst_tracks_map = dict(dst_rev.get("tracks") or {})
        dst_tracks_map[dest_stem] = carried
        dst_rev["tracks"] = dst_tracks_map
        dst_rev["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_album_review(target_dir, dst_rev)

    source_removed = False
    if source_album_id not in CURATED_ALBUM_DEFAULTS and _scan_album_dir(source_dir, include_full_detail=False) is None:
        shutil.rmtree(source_dir, ignore_errors=True)
        src_flac_album_dir = (ALBUMS_FLAC_DIR.resolve() / source_album_id).resolve()
        if src_flac_album_dir.is_dir() and not any(src_flac_album_dir.iterdir()):
            shutil.rmtree(src_flac_album_dir, ignore_errors=True)
        source_removed = True

    return {
        "action": "moved_track",
        "source_album_id": source_album_id,
        "target_album_id": target_clean,
        "source_stem": src_stem,
        "dest_stem": dest_stem,
        "title": matched.get("title") or src_stem,
        "moved_files": moved_files,
        "source_album_removed": source_removed,
    }


def move_entire_album(
    source_album_id: str,
    target_album_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    """Move all tracks from `source_album_id` into 'examples' and remove the emptied source album."""
    target_clean = (target_album_id or "").strip().lower()
    if target_clean not in CURATED_ALBUM_DEFAULTS:
        raise ValueError("Target album must be 'examples'.")
    if not _is_safe_segment(source_album_id):
        return None
    if source_album_id == target_clean:
        raise ValueError(f"Album is already albums/{target_clean}.")

    base = albums_dir.resolve()
    source_dir = (base / source_album_id).resolve()
    if source_dir.parent != base or not source_dir.is_dir():
        return None

    album_data = _scan_album_dir(source_dir, include_full_detail=False)
    if album_data is None:
        return None

    track_keys = [
        t.get("review_key") or t.get("track_id")
        for t in (album_data.get("tracks") or [])
        if t.get("review_key") or t.get("track_id")
    ]
    moved_tracks: list[dict[str, Any]] = []
    for tkey in track_keys:
        if not source_dir.is_dir():
            break
        res = move_track_to_album(source_album_id, str(tkey), target_clean, albums_dir=base)
        if res is not None:
            moved_tracks.append(res)

    source_removed = False
    if source_album_id not in CURATED_ALBUM_DEFAULTS and source_dir.is_dir():
        if _scan_album_dir(source_dir, include_full_detail=False) is None:
            shutil.rmtree(source_dir, ignore_errors=True)
            source_removed = True

    return {
        "action": "moved_album",
        "source_album_id": source_album_id,
        "source_album_title": album_data.get("title") or source_album_id,
        "target_album_id": target_clean,
        "moved_track_count": len(moved_tracks),
        "source_album_removed": source_removed,
    }


def wipe_album_track(
    album_id: str,
    track_key: str,
    *,
    clear_notes: bool = True,
    albums_dir: Path = ALBUMS_DIR,
    outputs_dir: Path = OUTPUTS_DIR,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> dict[str, Any] | None:
    """Wipe all generated audio, ABC scores, sidecars, FLAC mirrors, and outputs/ runs for a track while keeping its .txt prompt."""
    if not _is_safe_segment(album_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    album_data = _scan_album_dir(album_dir, include_full_detail=True, flac_root=flac_root)
    if album_data is None:
        return None
    matched = _find_track_in_scanned(album_data, track_key)
    if matched is None:
        return None
    if not matched.get("has_audio", True):
        raise ValueError("Track has no generated melody to wipe (already a prompt draft).")

    src_stem = (
        matched.get("review_key")
        or matched.get("txt_stem")
        or _split_platform_suffix(Path(matched["track_id"]).stem)[0]
    )
    txt_stem = matched.get("txt_stem") or src_stem
    shared_txt = bool(
        txt_stem
        and any(t.get("id") != matched.get("id") and t.get("txt_stem") == txt_stem for t in album_data["tracks"])
    )

    # Ensure a .txt prompt file exists so the track remains in the album as a draft ready to generate from zero
    dest_txt_stem = src_stem if shared_txt else txt_stem
    txt_path = album_dir / f"{dest_txt_stem}.txt"
    primary_sidecar = _read_version_sidecar(album_dir, Path(matched["track_id"]).stem)
    if not txt_path.is_file():
        style = (matched.get("style") or primary_sidecar.get("style") or matched.get("genre") or "Studio recording").strip()
        lyrics = (matched.get("lyrics") or primary_sidecar.get("lyrics") or "").strip()
        instrumental = bool(matched.get("instrumental", primary_sidecar.get("instrumental", False)))
        cot_val = str(matched.get("cot") or primary_sidecar.get("cot") or "melody").lower()
        score_label = {"full": "Full Score", "melody": "Melody Lead", "off": "Direct"}.get(cot_val, "Melody Lead")
        ode_steps = int(matched.get("ode_steps") or primary_sidecar.get("ode_steps") or 32)
        max_tokens = int(matched.get("max_tokens") or primary_sidecar.get("max_tokens") or 12000)
        base_title = matched.get("base_title") or matched.get("title") or primary_sidecar.get("title") or dest_txt_stem
        tnum = matched.get("track_num")
        track_header = (
            f"{int(tnum):02d} — {base_title}"
            if tnum is not None and not re.match(r"^\d+\s*[—–\-:]", str(base_title))
            else str(base_title)
        )
        alb_header = album_data.get("title") or album_id.replace("-", " ").title()
        art_header = matched.get("artist") or album_data.get("artist") or "SVITLO"
        inst_flag = "Yes" if instrumental else "No"
        txt_body = (
            "============================================================\n"
            f"ALBUM:  {alb_header}\n"
            f"ARTIST: {art_header}\n"
            f"TRACK:  {track_header}\n"
            "============================================================\n\n"
            "[STYLE PROMPT]\n"
            f"{style}\n\n"
            "[YUE2 STUDIO SETTINGS]\n"
            f"- Instrumental : {inst_flag}\n"
            f"- Score Mode   : {score_label}\n"
            f"- ODE Steps    : {ode_steps}\n"
            f"- Max Tokens   : {max_tokens}\n\n"
            "[LYRICS]\n"
            f"{lyrics}\n"
        )
        txt_path.write_text(txt_body, encoding="utf-8")
    elif not shared_txt:
        # Strip any auto-saved `- Seed : <n>` line so regeneration from zero picks a fresh random seed
        try:
            raw_txt = txt_path.read_text(encoding="utf-8")
            cleaned_txt = re.sub(r"(?im)^[ \t]*-\s*seed\s*:\s*\d+[ \t]*\r?\n", "", raw_txt)
            if cleaned_txt != raw_txt:
                txt_path.write_text(cleaned_txt, encoding="utf-8")
        except Exception:
            pass

    audio_candidates: list[Path] = []
    seen_audio: set[Path] = set()
    for ver in (matched.get("versions") or {}).values():
        tid = ver.get("track_id")
        if tid:
            ap = album_dir / tid
            if ap.is_file() and ap not in seen_audio:
                seen_audio.add(ap)
                audio_candidates.append(ap)

    # Also catch any older/shadowed audio files in `album_dir` sharing the same base stem
    target_lower_stems = {src_stem.lower()}
    if not shared_txt:
        target_lower_stems.add(txt_stem.lower())
    for child in album_dir.iterdir():
        if not child.is_file() or child.name.startswith(".") or child.suffix.lower() not in AUDIO_MIME_TYPES:
            continue
        c_base, _ = _split_platform_suffix(child.stem)
        if c_base.lower() in target_lower_stems and child not in seen_audio:
            seen_audio.add(child)
            audio_candidates.append(child)

    wiped_files: list[str] = []
    wiped_flac_files: list[str] = []
    wiped_audio_names: set[str] = set()

    def _unlink_album_artifact(path: Path) -> None:
        if not path.is_file() or path.suffix.lower() == ".txt":
            return
        _AUDIO_INFO_CACHE.pop(str(path), None)
        path.unlink(missing_ok=True)
        if path.name not in wiped_files:
            wiped_files.append(path.name)

    for ap in audio_candidates:
        wiped_audio_names.add(ap.name)
        _unlink_album_artifact(ap)
        _unlink_album_artifact(album_dir / f"{ap.stem}.abc")
        _unlink_album_artifact(album_dir / f"{ap.stem}.json")
        mir_flac = _resolve_mirrored_flac_path(
            album_id,
            ap.stem,
            api_collection="albums",
            flac_root=flac_root,
        )
        if mir_flac is not None and mir_flac.is_file():
            _AUDIO_INFO_CACHE.pop(str(mir_flac), None)
            mir_flac.unlink(missing_ok=True)
            wiped_flac_files.append(mir_flac.name)

    _unlink_album_artifact(album_dir / f"{src_stem}.abc")
    _unlink_album_artifact(album_dir / f"{src_stem}.json")
    if not shared_txt and txt_stem != src_stem:
        _unlink_album_artifact(album_dir / f"{txt_stem}.abc")
        _unlink_album_artifact(album_dir / f"{txt_stem}.json")
    if len(album_data.get("tracks") or []) == 1:
        _unlink_album_artifact(album_dir / "score.abc")

    mir_album_dir = (flac_root.resolve() / album_id).resolve()
    if mir_album_dir.parent == flac_root.resolve() and mir_album_dir.is_dir() and not any(mir_album_dir.iterdir()):
        shutil.rmtree(mir_album_dir, ignore_errors=True)

    # Remove matching raw generation runs in outputs/ so first-generation artifacts are fully wiped
    wiped_outputs: list[str] = []
    if outputs_dir.is_dir():
        out_root = outputs_dir.resolve()
        for run_dir in list(out_root.iterdir()):
            if not run_dir.is_dir() or run_dir.name.startswith("."):
                continue
            smeta_path = run_dir / "studio_meta.json"
            if not smeta_path.is_file():
                continue
            try:
                smeta = json.loads(smeta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(smeta, dict):
                continue
            m_alb = str(smeta.get("album_id") or "").strip()
            m_stem = str(smeta.get("track_stem") or "").strip().lower()
            m_tid = str(smeta.get("album_track_id") or "").strip()
            if m_alb == album_id and (m_stem in target_lower_stems or (m_tid and m_tid in wiped_audio_names)):
                shutil.rmtree(run_dir, ignore_errors=True)
                wiped_outputs.append(run_dir.name)

    # Reset review mark (and optionally notes) on the wiped track
    rev = _read_album_review(album_dir)
    tracks_map = dict(rev.get("tracks") or {})
    review_keys_to_reset = {src_stem} if shared_txt else {src_stem, txt_stem}
    review_changed = False
    now_iso = datetime.now(timezone.utc).isoformat()
    for rk in review_keys_to_reset:
        if rk not in tracks_map:
            continue
        review_changed = True
        if clear_notes:
            tracks_map.pop(rk, None)
        else:
            kept_notes = str((tracks_map.get(rk) or {}).get("notes") or "").strip()
            if kept_notes:
                tracks_map[rk] = {"state": "", "notes": kept_notes, "updated_at": now_iso}
            else:
                tracks_map.pop(rk, None)
    if review_changed:
        rev["tracks"] = tracks_map
        rev["updated_at"] = now_iso
        _write_album_review(album_dir, rev)

    return {
        "action": "wiped_track",
        "album_id": album_id,
        "track_stem": dest_txt_stem,
        "review_key": dest_txt_stem,
        "draft_track_id": txt_path.name,
        "title": matched.get("title") or dest_txt_stem,
        "wiped_files": wiped_files,
        "wiped_flac_files": wiped_flac_files,
        "wiped_outputs": wiped_outputs,
        "notes_cleared": bool(clear_notes),
    }


def build_draft_track_generation_payload(
    album_id: str,
    track_key: str,
    *,
    albums_dir: Path = ALBUMS_DIR,
    target_platform: str = PLATFORM_TAG,
) -> dict[str, Any] | None:
    """Build single-track generation parameters from an ungenerated (or wiped) album .txt prompt."""
    if not _is_safe_segment(album_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    album_data = _scan_album_dir(album_dir, include_full_detail=True)
    if album_data is None:
        return None
    matched = _find_track_in_scanned(album_data, track_key)
    if matched is None:
        return None

    versions = matched.get("versions") or {}
    if matched.get("has_audio", True) and target_platform in versions:
        raise ValueError(
            f"Track already has a _{target_platform} render. Wipe the melody first to regenerate from zero."
        )

    target_stem = (matched.get("txt_stem") or matched.get("review_key") or "").strip().lower()
    jobs = collect_missing_album_jobs(
        albums_dir=base,
        album_id=album_id,
        target_platform=target_platform,
    )
    for job in jobs:
        if str(job.get("track_stem") or "").strip().lower() == target_stem:
            return job
    return None


def delete_album_track(
    album_id: str,
    track_key: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    """Delete a single song (all its renders, .abc, .json, unshared .txt, and review entry) from `album_id`."""
    if not _is_safe_segment(album_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    album_data = _scan_album_dir(album_dir, include_full_detail=False)
    if album_data is None:
        return None
    matched = _find_track_in_scanned(album_data, track_key)
    if matched is None:
        return None

    src_stem = matched.get("review_key") or matched.get("txt_stem") or _split_platform_suffix(Path(matched["track_id"]).stem)[0]
    ops = _plan_track_file_ops(album_dir, matched, album_data["tracks"], src_stem)
    deleted_files: list[str] = []
    for src_path, _dest_name, should_delete in ops:
        if should_delete and src_path.is_file():
            _AUDIO_INFO_CACHE.pop(str(src_path), None)
            src_path.unlink(missing_ok=True)
            deleted_files.append(src_path.name)
            if src_path.suffix.lower() in AUDIO_MIME_TYPES:
                mir_flac = _resolve_mirrored_flac_path(album_id, src_path.stem, api_collection="albums")
                if mir_flac is not None and mir_flac.is_file():
                    _AUDIO_INFO_CACHE.pop(str(mir_flac), None)
                    mir_flac.unlink(missing_ok=True)

    rev = _read_album_review(album_dir)
    tracks_map = dict(rev.get("tracks") or {})
    if src_stem in tracks_map:
        tracks_map.pop(src_stem, None)
        rev["tracks"] = tracks_map
        rev["updated_at"] = datetime.now(timezone.utc).isoformat()
        _write_album_review(album_dir, rev)

    album_removed = False
    if album_id not in CURATED_ALBUM_DEFAULTS and _scan_album_dir(album_dir, include_full_detail=False) is None:
        shutil.rmtree(album_dir, ignore_errors=True)
        album_removed = True

    return {
        "action": "deleted_track",
        "album_id": album_id,
        "track_stem": src_stem,
        "title": matched.get("title") or src_stem,
        "deleted_files": deleted_files,
        "album_removed": album_removed,
    }


def delete_entire_album(
    album_id: str,
    albums_dir: Path = ALBUMS_DIR,
) -> dict[str, Any] | None:
    """Delete an entire album directory inside `albums/`."""
    if not _is_safe_segment(album_id):
        return None
    base = albums_dir.resolve()
    album_dir = (base / album_id).resolve()
    if album_dir.parent != base or not album_dir.is_dir():
        return None

    album_data = _scan_album_dir(album_dir, include_full_detail=False)
    album_title = (album_data or {}).get("title") or album_id
    track_count = (album_data or {}).get("track_count") or 0

    for child in album_dir.iterdir():
        _AUDIO_INFO_CACHE.pop(str(child), None)
    shutil.rmtree(album_dir)
    mir_album_dir = (ALBUMS_FLAC_DIR.resolve() / album_id).resolve()
    if mir_album_dir.parent == ALBUMS_FLAC_DIR.resolve() and mir_album_dir.is_dir():
        shutil.rmtree(mir_album_dir, ignore_errors=True)

    return {
        "action": "deleted_album",
        "album_id": album_id,
        "album_title": album_title,
        "deleted_track_count": track_count,
    }
