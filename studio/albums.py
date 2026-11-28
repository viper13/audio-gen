"""Album & track discovery, prompt metadata parser, and audio duration cache for YuE2 Studio."""
from __future__ import annotations

from datetime import datetime, timezone
import mimetypes
from pathlib import Path
import re
from typing import Any

from .config import ALBUMS_DIR

AUDIO_MIME_TYPES: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
}

VARIANT_LABELS: dict[str, str] = {
    "vocal": "Vocal",
    "instrumental": "Instrumental",
    "inst": "Instrumental",
    "gen": "Generated",
    "remix": "Remix",
}

# Cache (path_str) -> (mtime_ns, size_bytes, duration_sec, sample_rate)
_AUDIO_INFO_CACHE: dict[str, tuple[int, int, float, int]] = {}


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

    bpm = meta_kv.get("tempo (bpm)") or meta_kv.get("tempo") or ""
    key = meta_kv.get("key") or ""
    if key and "(" in key:
        key = key.split("(", 1)[0].strip()
    genre = meta_kv.get("genre / style") or meta_kv.get("genre") or ""
    mood = meta_kv.get("mood / vibe") or meta_kv.get("mood") or ""
    vocals = meta_kv.get("vocals") or meta_kv.get("language") or ""

    inst_setting = settings_kv.get("instrumental", "").lower()
    if inst_setting.startswith(("yes", "on", "true")):
        instrumental = True
    elif inst_setting.startswith(("no", "off", "false")):
        instrumental = False
    else:
        instrumental = "no vocals" in vocals.lower() or style.lower().startswith("instrumental")

    ode_steps = 16
    m_steps = re.search(r"(\d+)", settings_kv.get("ode steps", ""))
    if m_steps:
        ode_steps = int(m_steps.group(1))

    max_tokens = 2500
    m_tok = re.search(r"(\d+)", settings_kv.get("max tokens", ""))
    if m_tok:
        max_tokens = int(m_tok.group(1))

    return {
        "album": album_name,
        "artist": artist_name,
        "track_num": track_num,
        "title": track_title,
        "style": style,
        "concept": concept,
        "lyrics": lyrics,
        "genre": genre,
        "bpm": bpm,
        "key": key,
        "mood": mood,
        "vocals": vocals,
        "instrumental": instrumental,
        "ode_steps": ode_steps,
        "max_tokens": max_tokens,
    }


def _match_txt_for_audio(audio_stem: str, parsed_txts: dict[str, dict[str, Any]]) -> tuple[str | None, dict[str, Any], str]:
    """Match an audio stem (e.g. '01_aden_violin_sub_vocal') to its prompt .txt stem and variant suffix."""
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


def _scan_album_dir(album_dir: Path, include_full_detail: bool = False) -> dict[str, Any] | None:
    audio_files = [
        p for p in album_dir.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in AUDIO_MIME_TYPES
    ]
    if not audio_files:
        return None

    readme_info = _parse_readme(album_dir / "README.md")
    txt_files = {
        p.stem: _parse_track_txt(p)
        for p in album_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".txt" and not p.name.startswith(".")
    }

    abc_files = sorted(
        p for p in album_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".abc" and not p.name.startswith(".")
    )
    shared_abc_path = abc_files[0] if abc_files else None

    # Count how many audio files map to each .txt stem so single-file v2 stems stay clean
    matched_info: list[tuple[Path, str | None, dict[str, Any], str]] = []
    txt_usage_counts: dict[str, int] = {}
    for audio_path in audio_files:
        txt_stem, meta, variant_raw = _match_txt_for_audio(audio_path.stem, txt_files)
        matched_info.append((audio_path, txt_stem, meta, variant_raw))
        if txt_stem:
            txt_usage_counts[txt_stem] = txt_usage_counts.get(txt_stem, 0) + 1

    album_title = readme_info.get("title") or ""
    album_artist = readme_info.get("artist") or ""
    album_concept = readme_info.get("concept") or ""

    sibling_slugs = {
        p.name.lower()
        for p in album_dir.parent.iterdir()
        if p.is_dir() and p != album_dir and not p.name.startswith(".")
    }

    for _, _, meta, _ in matched_info:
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

    for audio_path, txt_stem, meta, variant_raw in matched_info:
        st = audio_path.stat()
        mtime = float(st.st_mtime)
        latest_mtime = max(latest_mtime, mtime)
        earliest_mtime = mtime if earliest_mtime is None else min(earliest_mtime, mtime)
        duration, sample_rate = _probe_audio(audio_path)
        total_seconds += duration

        m_num = re.match(r"^(\d+)[_-]", audio_path.stem)
        track_num = meta.get("track_num") or (int(m_num.group(1)) if m_num else None)

        base_title = meta.get("title") or _humanize_slug(audio_path.stem)
        show_variant = bool(variant_raw) and (
            variant_raw.lower() in VARIANT_LABELS
            or (txt_stem is not None and txt_usage_counts.get(txt_stem, 0) > 1)
        )
        variant_label = _format_variant(variant_raw) if show_variant else ""
        display_title = f"{base_title} ({variant_label})" if variant_label else base_title

        instrumental = bool(meta.get("instrumental", False))
        if variant_raw.lower() == "vocal":
            instrumental = False
        elif variant_raw.lower() in {"instrumental", "inst"}:
            instrumental = True

        track_abc_path = album_dir / f"{audio_path.stem}.abc"
        if not track_abc_path.is_file() and txt_stem:
            alt_abc = album_dir / f"{txt_stem}.abc"
            if alt_abc.is_file():
                track_abc_path = alt_abc
        effective_abc_path = track_abc_path if track_abc_path.is_file() else shared_abc_path

        ext = audio_path.suffix.lower()
        track_id = audio_path.name
        generated_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
        entry: dict[str, Any] = {
            "id": f"{album_id}/{track_id}",
            "track_id": track_id,
            "album_id": album_id,
            "album_title": album_title,
            "artist": meta.get("artist") or album_artist or "YuE2 Studio",
            "track_num": track_num,
            "title": display_title,
            "base_title": base_title,
            "variant": variant_label,
            "style": meta.get("style") or meta.get("genre") or "",
            "genre": meta.get("genre") or "",
            "bpm": meta.get("bpm") or "",
            "key": meta.get("key") or "",
            "mood": meta.get("mood") or "",
            "instrumental": instrumental,
            "ode_steps": meta.get("ode_steps", 16),
            "max_tokens": meta.get("max_tokens", 2500),
            "format": ext.lstrip(".").upper(),
            "sample_rate": sample_rate,
            "audio_seconds": duration,
            "file_size_mb": round(st.st_size / (1024 * 1024), 2),
            "has_abc": effective_abc_path is not None,
            "has_lyrics": bool(meta.get("lyrics")),
            "generated_at": generated_iso,
            "generated_ts": round(mtime, 3),
            "created_at": generated_iso,
            "audio_url": f"/api/albums/{album_id}/tracks/{track_id}/audio",
            "detail_url": f"/api/albums/{album_id}/tracks/{track_id}",
            "_sort_key": (
                -mtime,
                -(track_num if track_num is not None else 0),
                audio_path.name.lower(),
            ),
        }
        if include_full_detail:
            entry["lyrics"] = meta.get("lyrics") or ""
            entry["concept"] = meta.get("concept") or ""
            entry["vocals"] = meta.get("vocals") or ""
            entry["abc"] = (
                effective_abc_path.read_text(encoding="utf-8")
                if effective_abc_path is not None and effective_abc_path.is_file()
                else None
            )
        tracks.append(entry)

    # Order tracks newest-first by generation timestamp
    tracks.sort(key=lambda t: t["_sort_key"])
    for t in tracks:
        t.pop("_sort_key", None)

    latest_iso = datetime.fromtimestamp(latest_mtime, tz=timezone.utc).isoformat()
    earliest_iso = datetime.fromtimestamp(earliest_mtime or latest_mtime, tz=timezone.utc).isoformat()

    return {
        "id": album_id,
        "title": album_title,
        "artist": album_artist or "YuE2 Studio",
        "concept": album_concept,
        "track_count": len(tracks),
        "total_seconds": round(total_seconds, 2),
        "generated_at": latest_iso,
        "first_generated_at": earliest_iso,
        "generated_ts": round(latest_mtime, 3),
        "updated_at": latest_iso,
        "tracks": tracks,
    }


def list_albums(albums_dir: Path = ALBUMS_DIR) -> list[dict[str, Any]]:
    if not albums_dir.is_dir():
        return []
    albums: list[dict[str, Any]] = []
    for child in albums_dir.iterdir():
        if child.is_dir() and not child.name.startswith("."):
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
    if album_dir.parent != base or not album_dir.is_dir():
        return None
    audio_path = (album_dir / track_id).resolve()
    if audio_path.parent != album_dir or not audio_path.is_file():
        return None
    ext = audio_path.suffix.lower()
    mime = AUDIO_MIME_TYPES.get(ext)
    if not mime:
        mime = mimetypes.guess_type(audio_path.name)[0] or "application/octet-stream"
    return audio_path, mime


def get_album_track_detail(album_id: str, track_id: str, albums_dir: Path = ALBUMS_DIR) -> dict[str, Any] | None:
    resolved = resolve_album_track_path(album_id, track_id, albums_dir=albums_dir)
    if resolved is None:
        return None
    audio_path, _ = resolved
    album_data = _scan_album_dir(audio_path.parent, include_full_detail=True)
    if album_data is None:
        return None
    for track in album_data["tracks"]:
        if track["track_id"] == track_id:
            return track
    return None
