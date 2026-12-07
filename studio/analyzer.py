"""SheetSage2 + MERT-v2-FullSong audio analyzer & self-contained record manager."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable
import unicodedata
import uuid
import zipfile

os.environ.setdefault("MLX_ENABLE_TF32", "0")

from .config import (
    ANALYSES_DIR,
    BACKEND,
    HF_CACHE_DIR,
    PLATFORM_TAG,
    TMP_DIR,
    compute_safe_memory_budget_gib,
)

ALLOWED_AUDIO_EXTS = {
    ".mp3",
    ".wav",
    ".flac",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".aiff",
    ".webm",
    ".weba",
}
AUTO_CONVERT_TO_MP3_EXTS = {".weba", ".webm"}
_COMPRESSED_AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".webm", ".weba"}

_CYRILLIC_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e",
    "є": "ye", "ё": "yo", "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "yi",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ь": "", "ъ": "", "ы": "y", "э": "e",
    "ю": "yu", "я": "ya", "ł": "l",
}

MIDI_FILENAMES = (
    "transcription.mid",
    "melody.mid",
    "melody_vocal.mid",
    "melody_instrumental.mid",
    "chords.mid",
)

LAB_FILENAMES = (
    "chord.lab",
    "key.lab",
    "structure.lab",
    "beat.lab",
    "downbeat.lab",
    "rhythm_events.lab",
    "melody_full.lab",
    "melody_vocal.lab",
    "melody_instrumental.lab",
)

DATA_FILENAMES = (
    "README.md",
    "studio_meta.json",
    "result.json",
    "events.json",
    "events.tsv",
    "playback.json",
    "windows.json",
)


def _slugify(text: str, fallback: str = "audio") -> str:
    lowered = text.strip().lower()
    translit_chars = [_CYRILLIC_MAP.get(ch, ch) for ch in lowered]
    normalized = unicodedata.normalize("NFKD", "".join(translit_chars))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", ascii_text).strip("-").lower()
    return (cleaned[:48] or fallback).strip("-") or fallback


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    return f"{mins}:{secs:02d}"


def _parse_lab_intervals(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 3:
            try:
                start = round(float(parts[0]), 2)
                end = round(float(parts[1]), 2)
                label = parts[2].strip()
                if label and end > start:
                    rows.append({"start": start, "end": end, "label": label})
            except ValueError:
                continue
    return rows


def _parse_beats_summary(path: Path) -> dict:
    if not path.is_file():
        return {"bpm": None, "meter": None, "beat_count": 0}
    times: list[float] = []
    meter_counts: dict[str, int] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 4:
            try:
                times.append(float(parts[0]))
                m = f"{int(parts[2])}/{int(parts[3])}"
                meter_counts[m] = meter_counts.get(m, 0) + 1
            except ValueError:
                continue
    bpm = None
    if len(times) >= 3:
        diffs = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
        if diffs:
            med = diffs[len(diffs) // 2]
            if med > 0:
                bpm = round(60.0 / med, 1)
    meter = max(meter_counts.items(), key=lambda kv: kv[1])[0] if meter_counts else None
    return {"bpm": bpm, "meter": meter, "beat_count": len(times)}


def _extract_abc_header_info(abc_text: str | None) -> dict:
    info = {"bpm": None, "meter": None, "key": None}
    if not abc_text:
        return info
    for line in abc_text.splitlines()[:15]:
        if line.startswith("Q:1/4="):
            try:
                info["bpm"] = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("M:"):
            info["meter"] = line[2:].strip()
        elif line.startswith("K:"):
            info["key"] = line[2:].strip()
    return info


def check_analysis_dependencies() -> dict:
    ffmpeg_path = shutil.which("ffmpeg")
    missing_py = []
    for mod in ("mido", "pretty_midi", "scipy", "mir_eval"):
        try:
            __import__(mod)
        except ImportError:
            missing_py.append(mod)
    reason = None
    if not ffmpeg_path:
        reason = "FFmpeg was not found in PATH."
    elif missing_py:
        reason = f"Missing Python packages for audio analysis: {', '.join(missing_py)}."
    return {
        "ready": bool(ffmpeg_path) and len(missing_py) == 0,
        "ffmpeg_ready": bool(ffmpeg_path),
        "supported": True,
        "backend": BACKEND,
        "reason": reason,
        "ffmpeg": ffmpeg_path,
        "missing_python": missing_py,
    }


def convert_audio_to_mp3(
    source_path: Path,
    dest_path: Path,
    *,
    bitrate: str = "320k",
    sample_rate: int = 48000,
    cancelled: Callable[[], bool] | None = None,
    timeout: int = 300,
) -> Path:
    """Transcode an audio container (e.g. .weba / .webm / .opus) to 320 kbps 48 kHz MP3 via FFmpeg."""
    if cancelled is not None and cancelled():
        raise InterruptedError("Audio conversion cancelled")
    if not source_path.is_file():
        raise FileNotFoundError(f"Input audio file not found: {source_path}")
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg was not found in PATH and is required to convert audio to MP3.")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source_path.resolve()),
        "-vn",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        "-ar",
        str(sample_rate),
        str(dest_path.resolve()),
    ]
    deadline = time.monotonic() + timeout
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            while True:
                if cancelled is not None and cancelled():
                    raise InterruptedError("Audio conversion cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    _out, err = proc.communicate(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if cancelled is not None and cancelled():
                raise InterruptedError("Audio conversion cancelled")
            if proc.returncode != 0:
                err_msg = (err or b"").decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"FFmpeg MP3 conversion failed: {err_msg or f'exit code {proc.returncode}'}")
        except BaseException:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
            dest_path.unlink(missing_ok=True)
            raise

    if not dest_path.is_file() or dest_path.stat().st_size == 0:
        dest_path.unlink(missing_ok=True)
        raise RuntimeError("FFmpeg MP3 conversion produced an empty output file.")
    return dest_path


def _discover_source_audio_file(analysis_dir: Path, meta: dict[str, Any]) -> str | None:
    configured = meta.get("source_audio_file")
    if isinstance(configured, str) and configured and "/" not in configured and "\\" not in configured:
        candidate = analysis_dir / configured
        if candidate.is_file():
            return configured

    for child in sorted(analysis_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_file() or child.name.startswith("."):
            continue
        if child.stem.lower() == "source" and child.suffix.lower() in (ALLOWED_AUDIO_EXTS | {".audio"}):
            return child.name

    for child in sorted(analysis_dir.iterdir(), key=lambda p: p.name.lower()):
        if child.is_file() and not child.name.startswith(".") and child.suffix.lower() in ALLOWED_AUDIO_EXTS:
            return child.name
    return None


def _classify_record_file(rel_posix: str, source_audio_file: str | None) -> tuple[str, str]:
    if source_audio_file and rel_posix == source_audio_file:
        return "source", "source"
    suffix = Path(rel_posix).suffix.lower()
    if suffix == ".abc" or (rel_posix.startswith("notation/") and suffix == ".txt"):
        return "output", "notation"
    if suffix == ".mid":
        return "output", "midi"
    if suffix in {".lab", ".tsv"}:
        return "output", "annotation"
    if rel_posix in {"README.md", "studio_meta.json", "result.json"}:
        return "output", "metadata"
    return "output", "data"


def _file_sort_key(item: dict[str, Any]) -> tuple[int, str]:
    path = item["path"]
    if item["role"] == "source":
        return (0, path)
    priority = {
        "README.md": 1,
        "studio_meta.json": 2,
        "result.json": 3,
        "score.abc": 4,
    }
    if path in priority:
        return (priority[path], path)
    cat_order = {
        "midi": 10,
        "annotation": 20,
        "data": 30,
        "notation": 40,
        "metadata": 50,
    }
    return (cat_order.get(item["category"], 60), path)


def _collect_record_files(analysis_dir: Path, source_audio_file: str | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in analysis_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(analysis_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        rel_posix = "/".join(rel_parts)
        role, category = _classify_record_file(rel_posix, source_audio_file)
        items.append(
            {
                "path": rel_posix,
                "role": role,
                "category": category,
                "size_bytes": path.stat().st_size,
            }
        )
    items.sort(key=_file_sort_key)
    return items


def _dedupe_chord_sequence(chords: list[dict]) -> list[str]:
    chord_seq: list[str] = []
    for c in chords:
        lbl = c["label"]
        if lbl in {"N", "X"}:
            continue
        if not chord_seq or chord_seq[-1] != lbl:
            chord_seq.append(lbl)
    return chord_seq


def _render_record_readme(
    *,
    analysis_id: str,
    title: str,
    original_filename: str,
    source_audio_file: str,
    source_size_bytes: int,
    source_sha256: str,
    created_at: str,
    platform_tag: str,
    backend: str,
    task: str,
    max_seconds: float | None,
    res: dict[str, Any],
    bpm: float | int | None,
    meter: str | None,
    primary_key: str | None,
    structures: list[dict],
    chords: list[dict],
    chord_seq: list[str],
    abc_text: str | None,
    files_preview: list[dict[str, Any]],
) -> str:
    duration_sec = float(res.get("duration_seconds", 0.0) or 0.0)
    elapsed_sec = float(res.get("elapsed_seconds", 0.0) or 0.0)
    melody_notes = int(res.get("melody_notes", 0) or 0)
    vocal_notes = int(res.get("vocal_notes", 0) or 0)
    inst_notes = int(res.get("instrumental_notes", 0) or 0)
    abc_measures = int(res.get("abc_measures", 0) or 0)
    status = str(res.get("status", "complete"))
    scope_str = f"First {max_seconds:g}s" if max_seconds else "Complete Song"

    orig_ext = Path(original_filename).suffix.lower()
    src_ext = Path(source_audio_file).suffix.lower()
    conv_note = (
        f" *(auto-converted from `{orig_ext}` to 320 kbps MP3)*"
        if (orig_ext and src_ext and orig_ext != src_ext)
        else ""
    )

    lines: list[str] = [
        f"# {title}",
        "",
        f"Self-contained SheetSage2 + MERT-v2-FullSong analysis record (`{analysis_id}`).",
        "",
        "## Summary",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Record ID** | `{analysis_id}` |",
        f"| **Original Source Filename** | `{original_filename}` |",
        f"| **Stored Source Audio** | `{source_audio_file}` ({_format_bytes(source_size_bytes)}){conv_note} |",
        f"| **Source SHA-256** | `{source_sha256}` |",
        f"| **Analyzed At (UTC)** | `{created_at}` |",
        f"| **Platform / Backend** | `{platform_tag}` (`{backend}`) |",
        f"| **Extraction Task** | `{task}` ({scope_str}) |",
        f"| **Status** | `{status}` (processed in `{elapsed_sec:.1f}s`) |",
        f"| **Analyzed Duration** | `{_format_mmss(duration_sec)}` (`{duration_sec:.2f}s`) |",
        f"| **Detected Tempo** | `{f'{bpm} BPM' if bpm else '—'}` |",
        f"| **Primary Key** | `{primary_key or '—'}` |",
        f"| **Time Signature** | `{meter or '—'}` |",
        f"| **Chord Intervals** | `{len(chords)}` |",
        f"| **Melody Notes** | `{melody_notes}` (`{vocal_notes}` vocal, `{inst_notes}` instrumental) |",
        f"| **ABC Measures** | `{abc_measures}` |",
        "",
    ]

    if structures:
        lines.extend(
            [
                "## Song Structure",
                "",
                "| Start | End | Section |",
                "| :--- | :--- | :--- |",
            ]
        )
        for seg in structures:
            lines.append(
                f"| `{_format_mmss(seg['start'])}` (`{seg['start']:.2f}s`) "
                f"| `{_format_mmss(seg['end'])}` (`{seg['end']:.2f}s`) "
                f"| **{seg['label']}** |"
            )
        lines.append("")

    if chord_seq:
        preview = " → ".join(f"`{c}`" for c in chord_seq[:32])
        suffix = f" *(+{len(chord_seq) - 32} more)*" if len(chord_seq) > 32 else ""
        lines.extend(
            [
                "## Chord Progression Preview",
                "",
                f"{preview}{suffix}",
                "",
            ]
        )

    lines.extend(
        [
            "## Record Contents (Source + All Outputs)",
            "",
            "| File | Role | Category | Size |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for item in files_preview:
        size_label = _format_bytes(item["size_bytes"]) if item["size_bytes"] >= 0 else "generated"
        lines.append(f"| `{item['path']}` | `{item['role']}` | `{item['category']}` | {size_label} |")
    lines.append("")

    if abc_text and abc_text.strip():
        lines.extend(
            [
                "## Extracted ABC Notation Score (`score.abc`)",
                "",
                "```abc",
                abc_text.rstrip(),
                "```",
                "",
            ]
        )

    return "\n".join(lines)


def finalize_analysis_record(
    dest: Path,
    *,
    source_path: Path,
    original_filename: str,
    title: str,
    task: str,
    max_seconds: float | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Ensure ``dest`` holds the source audio plus all outputs, README.md, and studio_meta.json."""
    res_path = dest / "result.json"
    if not res_path.is_file():
        raise FileNotFoundError(f"Missing transcription result.json in {dest}")

    res = json.loads(res_path.read_text(encoding="utf-8"))

    src_ext = source_path.suffix.lower()
    orig_ext = Path(original_filename).suffix.lower()
    raw_ext = src_ext if src_ext in ALLOWED_AUDIO_EXTS else (orig_ext or src_ext)
    ext = raw_ext if raw_ext in ALLOWED_AUDIO_EXTS else (raw_ext or ".audio")
    converted_from = orig_ext if (orig_ext and orig_ext != ext) else None
    download_filename = (
        f"{Path(original_filename).stem}{ext}"
        if (original_filename and converted_from)
        else (original_filename or f"source{ext}")
    )
    saved_audio_name = f"source{ext}"
    saved_audio_path = dest / saved_audio_name
    if source_path.resolve() != saved_audio_path.resolve():
        shutil.copy2(source_path, saved_audio_path)

    source_size_bytes = saved_audio_path.stat().st_size
    source_sha256 = res.get("source_audio_sha256") or _sha256_path(saved_audio_path)
    created_iso = created_at or datetime.now(timezone.utc).isoformat()

    abc_path = dest / "score.abc"
    abc_text = abc_path.read_text(encoding="utf-8") if abc_path.is_file() else None
    abc_hdr = _extract_abc_header_info(abc_text)
    beats = _parse_beats_summary(dest / "beat.lab")
    chords = _parse_lab_intervals(dest / "chord.lab")
    keys = _parse_lab_intervals(dest / "key.lab")
    structures = _parse_lab_intervals(dest / "structure.lab")
    chord_seq = _dedupe_chord_sequence(chords)

    primary_key = abc_hdr["key"] or (keys[0]["label"] if keys else None)
    bpm = abc_hdr["bpm"] or beats["bpm"]
    meter = abc_hdr["meter"] or beats["meter"]

    # Collect existing outputs first so README lists every artifact in this record.
    existing_files = _collect_record_files(dest, saved_audio_name)
    existing_paths = {f["path"] for f in existing_files}
    preview_files = list(existing_files)
    for extra_meta in ("README.md", "studio_meta.json"):
        if extra_meta not in existing_paths:
            preview_files.append(
                {
                    "path": extra_meta,
                    "role": "output",
                    "category": "metadata",
                    "size_bytes": -1,
                }
            )
    preview_files.sort(key=_file_sort_key)

    readme_md = _render_record_readme(
        analysis_id=dest.name,
        title=title,
        original_filename=original_filename,
        source_audio_file=saved_audio_name,
        source_size_bytes=source_size_bytes,
        source_sha256=source_sha256,
        created_at=created_iso,
        platform_tag=PLATFORM_TAG,
        backend=BACKEND,
        task=task,
        max_seconds=max_seconds,
        res=res,
        bpm=bpm,
        meter=meter,
        primary_key=primary_key,
        structures=structures,
        chords=chords,
        chord_seq=chord_seq,
        abc_text=abc_text,
        files_preview=preview_files,
    )
    (dest / "README.md").write_text(readme_md, encoding="utf-8")

    # Collect final sizes including README.md before writing studio_meta.json.
    pre_meta_files = _collect_record_files(dest, saved_audio_name)
    output_files = [item["path"] for item in pre_meta_files if item["role"] == "output"]
    if "studio_meta.json" not in output_files:
        output_files.insert(1 if "README.md" in output_files else 0, "studio_meta.json")

    meta = {
        "record_version": 1,
        "analysis_id": dest.name,
        "title": title,
        "original_filename": original_filename,
        "download_filename": download_filename,
        "converted_from": converted_from,
        "source_audio_file": saved_audio_name,
        "source_size_bytes": source_size_bytes,
        "source_sha256": source_sha256,
        "task": task,
        "max_seconds": max_seconds,
        "platform_tag": PLATFORM_TAG,
        "backend": BACKEND,
        "created_at": created_iso,
        "summary": {
            "status": res.get("status", "complete"),
            "duration_seconds": round(float(res.get("duration_seconds", 0.0) or 0.0), 2),
            "bpm": bpm,
            "meter": meter,
            "key": primary_key,
            "chord_count": len(chords),
            "melody_notes": res.get("melody_notes", 0),
            "vocal_notes": res.get("vocal_notes", 0),
            "instrumental_notes": res.get("instrumental_notes", 0),
            "abc_measures": res.get("abc_measures", 0),
        },
        "output_files": output_files,
    }
    (dest / "studio_meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return meta


def _validate_analysis_dir(analysis_id: str, analyses_dir: Path = ANALYSES_DIR) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}", analysis_id) or analysis_id in {".", ".."}:
        return None
    base = analyses_dir.resolve()
    target = (base / analysis_id).resolve()
    if target.parent != base or not target.is_dir():
        return None
    return target


def _read_analysis_entry(analysis_dir: Path, include_full: bool = False) -> dict | None:
    res_path = analysis_dir / "result.json"
    if not res_path.is_file():
        return None
    try:
        res = json.loads(res_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    meta: dict[str, Any] = {}
    meta_path = analysis_dir / "studio_meta.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    abc_path = analysis_dir / "score.abc"
    abc_text = abc_path.read_text(encoding="utf-8") if abc_path.is_file() else None
    abc_hdr = _extract_abc_header_info(abc_text)
    beats = _parse_beats_summary(analysis_dir / "beat.lab")
    chords = _parse_lab_intervals(analysis_dir / "chord.lab")
    keys = _parse_lab_intervals(analysis_dir / "key.lab")
    structures = _parse_lab_intervals(analysis_dir / "structure.lab")

    primary_key = abc_hdr["key"] or (keys[0]["label"] if keys else None)
    bpm = abc_hdr["bpm"] or beats["bpm"]
    meter = abc_hdr["meter"] or beats["meter"]
    chord_seq = _dedupe_chord_sequence(chords)

    created_at = meta.get("created_at") or datetime.fromtimestamp(
        res_path.stat().st_mtime, tz=timezone.utc
    ).isoformat()

    midi_files = [name for name in MIDI_FILENAMES if (analysis_dir / name).is_file()]
    lab_files = [name for name in LAB_FILENAMES if (analysis_dir / name).is_file()]
    data_files = [name for name in DATA_FILENAMES if (analysis_dir / name).is_file()]

    source_audio = _discover_source_audio_file(analysis_dir, meta)
    has_source_audio = bool(source_audio and (analysis_dir / source_audio).is_file())
    source_size_bytes = (analysis_dir / source_audio).stat().st_size if has_source_audio and source_audio else 0
    orig_fname = meta.get("original_filename") or source_audio or ""
    dl_fname = meta.get("download_filename")
    if not dl_fname:
        if orig_fname and source_audio and Path(orig_fname).suffix.lower() != Path(source_audio).suffix.lower():
            dl_fname = f"{Path(orig_fname).stem}{Path(source_audio).suffix.lower()}"
        else:
            dl_fname = orig_fname or source_audio or f"{analysis_dir.name}.audio"

    entry = {
        "id": analysis_dir.name,
        "record_path": f"analyses/{analysis_dir.name}",
        "title": meta.get("title") or analysis_dir.name,
        "source_filename": orig_fname,
        "download_filename": dl_fname,
        "converted_from": meta.get("converted_from"),
        "source_audio_file": source_audio,
        "source_size_bytes": source_size_bytes,
        "task": res.get("task", "full"),
        "backend": res.get("backend") or meta.get("backend") or BACKEND,
        "platform_tag": meta.get("platform_tag") or PLATFORM_TAG,
        "status": res.get("status", "complete"),
        "duration_seconds": round(float(res.get("duration_seconds", 0.0)), 2),
        "elapsed_seconds": round(float(res.get("elapsed_seconds", 0.0)), 1),
        "bpm": bpm,
        "meter": meter,
        "key": primary_key,
        "keys": keys,
        "structures": structures,
        "chord_count": len(chords),
        "chord_preview": chord_seq[:16],
        "melody_notes": res.get("melody_notes", 0),
        "vocal_notes": res.get("vocal_notes", 0),
        "instrumental_notes": res.get("instrumental_notes", 0),
        "abc_measures": res.get("abc_measures", 0),
        "has_abc": bool(abc_text),
        "midi_files": midi_files,
        "lab_files": lab_files,
        "data_files": data_files,
        "has_source_audio": has_source_audio,
        "audio_url": f"/api/analyses/{analysis_dir.name}/audio" if has_source_audio else None,
        "archive_url": f"/api/analyses/{analysis_dir.name}/archive",
        "created_at": created_at,
    }
    if include_full:
        all_files = _collect_record_files(analysis_dir, source_audio)
        entry["abc"] = abc_text
        entry["chords"] = chords
        entry["warnings"] = res.get("warnings") or []
        entry["diagnostics"] = res.get("diagnostics") or []
        entry["abc_error"] = res.get("abc_error")
        entry["files"] = all_files
        entry["file_count"] = len(all_files)
    return entry


def list_analyses(analyses_dir: Path = ANALYSES_DIR) -> list[dict]:
    if not analyses_dir.exists():
        return []
    items = []
    for child in analyses_dir.iterdir():
        if child.is_dir() and not child.name.startswith("."):
            entry = _read_analysis_entry(child, include_full=False)
            if entry is not None:
                items.append(entry)
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


def get_analysis_detail(analysis_id: str, analyses_dir: Path = ANALYSES_DIR) -> dict | None:
    target = _validate_analysis_dir(analysis_id, analyses_dir)
    if target is None:
        return None
    return _read_analysis_entry(target, include_full=True)


def resolve_analysis_artifact_path(
    analysis_id: str,
    rel_path: str,
    analyses_dir: Path = ANALYSES_DIR,
) -> Path | None:
    """Safely resolve any non-hidden file inside ``analyses/<analysis_id>/``."""
    record_dir = _validate_analysis_dir(analysis_id, analyses_dir)
    if record_dir is None or not rel_path or "\\" in rel_path:
        return None
    clean_parts = [p for p in rel_path.split("/") if p]
    if not clean_parts or any(p in {".", ".."} or p.startswith(".") for p in clean_parts):
        return None
    candidate = (record_dir / Path(*clean_parts)).resolve()
    try:
        candidate.relative_to(record_dir)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def create_analysis_archive(
    analysis_id: str,
    analyses_dir: Path = ANALYSES_DIR,
    tmp_dir: Path = TMP_DIR,
) -> tuple[Path, str] | None:
    """Package an entire analysis record (source audio + all outputs) into a temporary .zip."""
    record_dir = _validate_analysis_dir(analysis_id, analyses_dir)
    if record_dir is None or not (record_dir / "result.json").is_file():
        return None

    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{analysis_id}-", suffix=".zip", dir=str(tmp_dir))
    os.close(fd)
    zip_path = Path(tmp_name)
    try:
        files = _collect_record_files(record_dir, None)
        with zipfile.ZipFile(zip_path, mode="w") as zf:
            for item in files:
                src = record_dir / Path(*item["path"].split("/"))
                arcname = f"{analysis_id}/{item['path']}"
                compression = (
                    zipfile.ZIP_STORED
                    if src.suffix.lower() in _COMPRESSED_AUDIO_EXTS
                    else zipfile.ZIP_DEFLATED
                )
                zf.write(src, arcname=arcname, compress_type=compression)
        return zip_path, f"{analysis_id}.zip"
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise


def delete_analysis(analysis_id: str, analyses_dir: Path = ANALYSES_DIR) -> bool:
    target = _validate_analysis_dir(analysis_id, analyses_dir)
    if target is None:
        return False
    shutil.rmtree(target)
    return True


@dataclass
class AnalysisJobState:
    job_id: str = ""
    analysis_id: str = ""
    title: str = ""
    status: str = "idle"  # idle | running | completed | cancelled | failed
    stage: str = "idle"
    stage_label: str = ""
    window: int = 0
    windows: int = 0
    tokens: int = 0
    percent: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    result: dict | None = None

    def to_dict(self) -> dict:
        elapsed = 0.0
        if self.started_at is not None:
            elapsed = round(max(0.0, (self.finished_at or time.time()) - self.started_at), 1)
        return {
            "job_id": self.job_id,
            "analysis_id": self.analysis_id,
            "title": self.title,
            "status": self.status,
            "stage": self.stage,
            "stage_label": self.stage_label,
            "window": self.window,
            "windows": self.windows,
            "tokens": self.tokens,
            "percent": round(min(100.0, max(0.0, self.percent)), 1),
            "elapsed_seconds": elapsed,
            "error": self.error,
            "result": self.result,
        }


class AnalysisManager:
    """Runs SheetSage2 + MERT2 audio analysis serially, saving source + all outputs per record."""

    def __init__(
        self,
        analyses_dir: Path = ANALYSES_DIR,
        on_event: Callable[[str, dict], None] | None = None,
    ):
        self.analyses_dir = analyses_dir
        self._on_event = on_event
        self._lock = threading.Lock()
        self._state = AnalysisJobState()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None

    def snapshot(self) -> dict:
        with self._lock:
            return self._state.to_dict()

    def is_running(self) -> bool:
        with self._lock:
            return self._state.status == "running"

    def _emit(self, event_type: str, payload: dict) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def cancel(self) -> dict:
        with self._lock:
            if self._state.status == "running":
                self._cancel_event.set()
                self._state.stage_label = "Cancelling analysis..."
            snap = self._state.to_dict()
        self._emit("analysis_job", snap)
        return snap

    def start(
        self,
        *,
        source_path: Path,
        original_filename: str,
        title: str | None = None,
        task: str = "full",
        max_seconds: float | None = None,
    ) -> dict:
        deps = check_analysis_dependencies()
        if not deps["ready"]:
            raise RuntimeError(
                f"Audio analysis dependencies missing (ffmpeg={bool(deps['ffmpeg'])}, "
                f"missing python={deps['missing_python']})."
            )

        with self._lock:
            if self._state.status == "running":
                raise RuntimeError("An audio analysis job is already running.")

            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            short = uuid.uuid4().hex[:6]
            clean_title = (title or Path(original_filename).stem or "Audio Track").strip()
            analysis_id = f"{ts}-{_slugify(clean_title)}-{short}"

            needs_mp3 = source_path.suffix.lower() in AUTO_CONVERT_TO_MP3_EXTS
            backend_label = "PyTorch CUDA" if BACKEND == "torch" else "MLX"
            init_stage = "converting" if needs_mp3 else "loading"
            init_label = (
                f"Converting {source_path.suffix.lower()} audio to 320 kbps MP3 via FFmpeg..."
                if needs_mp3
                else f"Loading SheetSage2 + MERT-v2-FullSong ({backend_label}, downloads on first run)..."
            )
            self._cancel_event = threading.Event()
            self._state = AnalysisJobState(
                job_id=uuid.uuid4().hex[:12],
                analysis_id=analysis_id,
                title=clean_title,
                status="running",
                stage=init_stage,
                stage_label=init_label,
                percent=2.0 if needs_mp3 else 5.0,
                started_at=time.time(),
            )
            self._thread = threading.Thread(
                target=self._worker,
                args=(analysis_id, source_path, original_filename, clean_title, task, max_seconds),
                name=f"yue2-analyze-{analysis_id}",
                daemon=True,
            )
            self._thread.start()
            snap = self._state.to_dict()

        self._emit("analysis_job", snap)
        return snap

    def _worker(
        self,
        analysis_id: str,
        temp_source: Path,
        original_filename: str,
        title: str,
        task: str,
        max_seconds: float | None,
    ) -> None:
        dest = self.analyses_dir / analysis_id
        converted_mp3: Path | None = None
        working_source = temp_source
        try:
            self.analyses_dir.mkdir(parents=True, exist_ok=True)
            HF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            (HF_CACHE_DIR / "hub").mkdir(parents=True, exist_ok=True)
            budget = compute_safe_memory_budget_gib()

            if temp_source.suffix.lower() in AUTO_CONVERT_TO_MP3_EXTS:
                TMP_DIR.mkdir(parents=True, exist_ok=True)
                mp3_fd, mp3_tmp_name = tempfile.mkstemp(prefix="yue2-weba2mp3-", suffix=".mp3", dir=str(TMP_DIR))
                os.close(mp3_fd)
                converted_mp3 = Path(mp3_tmp_name)
                convert_audio_to_mp3(
                    temp_source,
                    converted_mp3,
                    bitrate="320k",
                    sample_rate=48000,
                    cancelled=self._cancel_event.is_set,
                )
                working_source = converted_mp3
                backend_label = "PyTorch CUDA" if BACKEND == "torch" else "MLX"
                with self._lock:
                    if self._state.status == "running":
                        self._state.stage = "loading"
                        self._state.stage_label = (
                            f"Converted to MP3 · Loading SheetSage2 + MERT-v2-FullSong ({backend_label})..."
                        )
                        self._state.percent = 8.0
                        snap = self._state.to_dict()
                    else:
                        snap = None
                if snap is not None:
                    self._emit("analysis_job", snap)

            def on_progress(evt: dict) -> None:
                with self._lock:
                    if self._state.status != "running":
                        return
                    stage = evt.get("stage", "")
                    if stage == "encoding":
                        win = int(evt.get("window", 1))
                        total_w = max(1, int(evt.get("windows", 1)))
                        self._state.stage = "encoding"
                        self._state.window = win
                        self._state.windows = total_w
                        self._state.stage_label = f"Analyzing audio window {win}/{total_w} with MERT-v2..."
                        self._state.percent = 15.0 + 75.0 * ((win - 1) / total_w)
                    elif stage == "decoding":
                        toks = int(evt.get("tokens", 0))
                        win = max(1, self._state.window)
                        total_w = max(1, self._state.windows)
                        self._state.stage = "decoding"
                        self._state.tokens = toks
                        self._state.stage_label = (
                            f"Transcribing chords, key, structure & melody "
                            f"(window {win}/{total_w} · {toks} events)..."
                        )
                        win_base = 15.0 + 75.0 * ((win - 1) / total_w)
                        win_span = 75.0 / total_w
                        self._state.percent = min(94.0, win_base + win_span * min(0.92, toks / 1200.0))
                    snap = self._state.to_dict()
                self._emit("analysis_job", snap)

            if BACKEND == "torch":
                from .torch_transcription import transcribe as torch_transcribe

                torch_transcribe(
                    working_source,
                    dest,
                    offline=False,
                    cache_dir=str(HF_CACHE_DIR / "hub"),
                    device="auto",
                    task=task,
                    max_seconds=max_seconds,
                    cancelled=self._cancel_event.is_set,
                    progress=on_progress,
                )
            else:
                from lyra.measure import GPUExecution
                from lyra.transcription.pipeline import transcribe
                from .memory_guard import install_16gb_friendly_guard

                install_16gb_friendly_guard()
                with GPUExecution(backend="mlx", memory_budget_gib=budget) as guard:
                    def cancelled() -> bool:
                        guard.check()
                        return self._cancel_event.is_set()

                    transcribe(
                        working_source,
                        dest,
                        offline=False,
                        cache_dir=str(HF_CACHE_DIR / "hub"),
                        task=task,
                        max_seconds=max_seconds,
                        cancelled=cancelled,
                        progress=on_progress,
                    )
                    guard.check()

            finalize_analysis_record(
                dest,
                source_path=working_source,
                original_filename=original_filename,
                title=title,
                task=task,
                max_seconds=max_seconds,
            )

            detail = get_analysis_detail(analysis_id, self.analyses_dir)
            with self._lock:
                self._state.status = "completed"
                self._state.stage = "completed"
                self._state.stage_label = "Analysis complete!"
                self._state.percent = 100.0
                self._state.finished_at = time.time()
                self._state.result = detail
                snap = self._state.to_dict()
            self._emit("analysis_job", snap)
            self._emit("analyses_updated", {"analysis_id": analysis_id})

        except InterruptedError:
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            with self._lock:
                self._state.status = "cancelled"
                self._state.stage = "idle"
                self._state.stage_label = "Analysis cancelled"
                self._state.finished_at = time.time()
                snap = self._state.to_dict()
            self._emit("analysis_job", snap)

        except Exception as exc:
            if dest.exists():
                shutil.rmtree(dest, ignore_errors=True)
            with self._lock:
                self._state.status = "failed"
                self._state.stage = "idle"
                self._state.stage_label = "Analysis failed"
                self._state.error = str(exc)
                self._state.finished_at = time.time()
                snap = self._state.to_dict()
            self._emit("analysis_job", snap)

        finally:
            for tmp_p in (temp_source, converted_mp3):
                if tmp_p is not None:
                    try:
                        tmp_p.unlink(missing_ok=True)
                    except Exception:
                        pass
            gc.collect()
            if BACKEND == "torch":
                try:
                    import torch

                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:
                    pass
            else:
                try:
                    import mlx.core as mx

                    mx.clear_cache()
                except Exception:
                    pass
