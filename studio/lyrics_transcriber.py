"""Music video/audio lyrics transcription with Lead vs. Backing Vocal separation (UA / EN / RU).

Platform notes:
- Windows (NVIDIA CUDA): Verified — uses CUDA for both audio-separator (PyTorch) and
  faster-whisper (CTranslate2 float16).
- macOS (Apple Silicon M1): Not yet tested — audio-separator uses PyTorch MPS while
  faster-whisper falls back to CPU int8 (CTranslate2 has no Metal backend).
"""
from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import gc
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
import unicodedata
import uuid

from .config import (
    AUDIO_SEPARATOR_MODELS_DIR,
    TMP_DIR,
    TRANSCRIPTS_DIR,
    WHISPER_MODELS_DIR,
)

ALLOWED_VIDEO_EXTS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".m4v",
    ".ts",
    ".wmv",
}

ALLOWED_AUDIO_EXTS = {
    ".mp3",
    ".wav",
    ".flac",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".aiff",
    ".weba",
}

ALLOWED_MEDIA_EXTS = ALLOWED_VIDEO_EXTS | ALLOWED_AUDIO_EXTS

VOCALS_SEP_MODEL = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
KARAOKE_SEP_MODEL = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"

ALLOWED_WHISPER_MODELS = {"large-v3-turbo", "large-v3", "medium"}
ALLOWED_LANGUAGES = {"auto", "uk", "en", "ru"}
ALLOWED_SEPARATION_MODES = {"lead_backing", "vocals_only", "none"}

LANGUAGE_LABELS = {
    "auto": "Auto (UA / EN / RU)",
    "uk": "Ukrainian (UA)",
    "en": "English (EN)",
    "ru": "Russian (RU)",
}

# Common Whisper music/video hallucination phrases (EN / RU / UA)
_HALLUCINATION_PATTERNS = (
    r"^thank you for watching[.!]*$",
    r"^thanks for watching[.!]*$",
    r"^please subscribe[.!]*$",
    r"^subtitles by\b.*",
    r"^amara\.org\b.*",
    r"^субтитры\s+(создавал|сделал|подготовил|добавил).*",
    r"^редактор\s+субтитров.*",
    r"^корректор\s+.*",
    r"^продолжение\s+следует[.!]*$",
    r"^подписывайтесь\s+на\s+канал.*",
    r"^спасибо\s+за\s+просмотр[.!]*$",
    r"^дякую\s+за\s+перегляд[.!]*$",
    r"^підписуйтесь\s+на\s+канал.*",
    r"^субтитри\s+(створив|підготував).*",
    r"^[♪♫🎵🎶\s.,!?-]+$",
)
_HALLUCINATION_RES = [re.compile(p, re.IGNORECASE) for p in _HALLUCINATION_PATTERNS]

_CYRILLIC_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e",
    "є": "ye", "ё": "yo", "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "yi",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ь": "", "ъ": "", "ы": "y", "э": "e",
    "ю": "yu", "я": "ya", "ł": "l",
}


class _CancelledError(Exception):
    pass


def _slugify(text: str, fallback: str = "track") -> str:
    lowered = text.strip().lower()
    translit = "".join(_CYRILLIC_MAP.get(ch, ch) for ch in lowered)
    normalized = unicodedata.normalize("NFKD", translit)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", ascii_text).strip("-").lower()
    return (cleaned[:48] or fallback).strip("-") or fallback


def _find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (
        r"C:\ffmpeg\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _find_ffprobe() -> str | None:
    found = shutil.which("ffprobe")
    if found:
        return found
    ffmpeg_path = _find_ffmpeg()
    if ffmpeg_path:
        sibling = Path(ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    return None


def check_lyrics_dependencies() -> dict[str, Any]:
    """Check whether ffmpeg, faster-whisper, audio-separator, and CUDA are ready."""
    ffmpeg_bin = _find_ffmpeg()
    has_whisper = False
    has_separator = False
    cuda_available = False
    ct2_cuda = False

    try:
        import faster_whisper  # noqa: F401

        has_whisper = True
    except Exception:
        pass

    try:
        import ctranslate2

        ct2_cuda = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        pass

    try:
        from audio_separator.separator import Separator  # noqa: F401

        has_separator = True
    except Exception:
        pass

    try:
        import torch

        cuda_available = bool(torch.cuda.is_available())
    except Exception:
        pass

    ready = bool(ffmpeg_bin and has_whisper)
    return {
        "ready": ready,
        "ffmpeg": bool(ffmpeg_bin),
        "faster_whisper": has_whisper,
        "audio_separator": has_separator,
        "cuda": cuda_available,
        "ct2_cuda": ct2_cuda,
    }


def _probe_duration(media_path: Path) -> float:
    ffprobe = _find_ffprobe()
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(media_path),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                val = float(proc.stdout.strip())
                if val > 0:
                    return round(val, 2)
        except Exception:
            pass
    try:
        import soundfile as sf

        info = sf.info(str(media_path))
        if info.duration > 0:
            return round(float(info.duration), 2)
    except Exception:
        pass
    return 0.0


def _extract_audio_tracks(
    media_path: Path,
    wav_out: Path,
    mp3_out: Path,
    max_seconds: float | None = None,
) -> float:
    """Extract 44.1kHz stereo PCM WAV (for stem separation) + playable MP3 from video or audio."""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is not installed or not found in PATH.")

    trim_args = ["-t", f"{max_seconds:.2f}"] if (max_seconds and max_seconds > 0) else []

    # 1) Uncompressed 44.1kHz stereo WAV for separation & transcription
    cmd_wav = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(media_path),
        "-vn",
        *trim_args,
        "-ac", "2",
        "-ar", "44100",
        "-c:a", "pcm_s16le",
        str(wav_out),
    ]
    proc = subprocess.run(cmd_wav, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not wav_out.is_file():
        err = (proc.stderr or proc.stdout or "ffmpeg failed to extract audio").strip()
        raise RuntimeError(f"Audio extraction failed: {err}")

    # 2) Playable MP3 for browser waveform player
    cmd_mp3 = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(wav_out),
        "-b:a", "192k",
        str(mp3_out),
    ]
    subprocess.run(cmd_mp3, capture_output=True, text=True, check=False)

    return _probe_duration(wav_out)


def _encode_wav_to_mp3(wav_path: Path, mp3_path: Path, bitrate: str = "192k") -> bool:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg or not wav_path.is_file():
        return False
    proc = subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(wav_path),
            "-b:a", bitrate,
            str(mp3_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and mp3_path.is_file()


def _release_gpu() -> None:
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()
    except Exception:
        pass


def _resolve_sep_outputs(raw_outputs: list[str], output_dir: Path) -> list[Path]:
    resolved: list[Path] = []
    for item in raw_outputs or []:
        p = Path(item)
        if not p.is_absolute():
            p = output_dir / p
        if p.is_file():
            resolved.append(p)
    return resolved


def _separate_two_stems(
    input_wav: Path,
    output_dir: Path,
    model_filename: str,
) -> tuple[Path | None, Path | None]:
    """Run audio-separator and return (vocals_like_path, instrumental_like_path)."""
    from audio_separator.separator import Separator

    AUDIO_SEPARATOR_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    sep = Separator(
        model_file_dir=str(AUDIO_SEPARATOR_MODELS_DIR),
        output_dir=str(output_dir),
        output_format="WAV",
    )
    try:
        sep.load_model(model_filename=model_filename)
        raw_out = sep.separate(str(input_wav))
        files = _resolve_sep_outputs(raw_out, output_dir)
    finally:
        del sep
        _release_gpu()

    vocals_path: Path | None = None
    other_path: Path | None = None
    for f in files:
        low = f.name.lower()
        v_pos = low.rfind("(vocals)")
        i_pos = max(low.rfind("(instrumental)"), low.rfind("(other)"), low.rfind("(backing)"))
        if v_pos > i_pos:
            vocals_path = f
        elif i_pos > v_pos:
            other_path = f

    # Fallback if naming differs
    if vocals_path is None and len(files) >= 1:
        vocals_path = files[0]
    if other_path is None and len(files) >= 2:
        other_path = next((f for f in files if f != vocals_path), None)

    return vocals_path, other_path


def _audio_rms_db(wav_path: Path) -> float:
    """Return overall RMS energy in dBFS (e.g. -20 dB loud, -70 dB silent)."""
    try:
        import numpy as np
        import soundfile as sf

        data, _sr = sf.read(str(wav_path), dtype="float32")
        if data.size == 0:
            return -100.0
        rms = float(np.sqrt(np.mean(np.square(data))))
        if rms <= 1e-8:
            return -100.0
        return round(20.0 * float(np.log10(rms)), 2)
    except Exception:
        return -20.0


def _is_hallucination(text: str, avg_logprob: float, no_speech_prob: float, strict: bool = False) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return True
    if len(cleaned) <= 1 and not cleaned.isalnum():
        return True
    for rx in _HALLUCINATION_RES:
        if rx.match(cleaned):
            return True
    if strict:
        if no_speech_prob > 0.65 or avg_logprob < -1.15:
            return True
    else:
        if no_speech_prob > 0.78 or avg_logprob < -1.40:
            return True
    return False


def _normalize_for_compare(text: str) -> str:
    lowered = text.lower()
    cleaned = re.sub(r"[^\w\s]", "", lowered, flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _text_similarity(a: str, b: str) -> float:
    na = _normalize_for_compare(a)
    nb = _normalize_for_compare(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = min(len(na), len(nb))
        longer = max(len(na), len(nb))
        if shorter >= 4 and shorter / longer >= 0.55:
            return 0.85
    return SequenceMatcher(None, na, nb).ratio()


def _overlap_ratio(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    inter = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    dur_a = max(0.01, a_end - a_start)
    return inter / dur_a


def _load_audio_16k_mono(audio_path: Path):
    """Decode any audio file to a 16 kHz mono float32 numpy array via ffmpeg (bypasses PyAV version breaks)."""
    import numpy as np

    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel", "error",
                "-i", str(audio_path),
                "-f", "f32le",
                "-acodec", "pcm_f32le",
                "-ac", "1",
                "-ar", "16000",
                "pipe:1",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return np.frombuffer(proc.stdout, dtype=np.float32).copy()

    # Fallback via librosa/soundfile
    import librosa

    y, _sr = librosa.load(str(audio_path), sr=16000, mono=True)
    return y.astype(np.float32, copy=False)


def _transcribe_stem(
    model: Any,
    audio_path: Path,
    language: str,
    role: str,
    strict: bool = False,
    cancel_check: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], str | None, float]:
    audio_16k = _load_audio_16k_mono(audio_path)
    lang_arg = None if language == "auto" else language
    segments_gen, info = model.transcribe(
        audio_16k,
        language=lang_arg,
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 250},
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
        word_timestamps=False,
    )

    results: list[dict[str, Any]] = []
    for seg in segments_gen:
        if cancel_check:
            cancel_check()
        text = (seg.text or "").strip()
        avg_lp = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
        nsp = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
        if _is_hallucination(text, avg_lp, nsp, strict=strict):
            continue
        start = round(float(seg.start), 2)
        end = round(float(seg.end), 2)
        if end <= start:
            continue
        results.append(
            {
                "start": start,
                "end": end,
                "text": text,
                "role": role,
                "has_backing_double": False,
                "avg_logprob": round(avg_lp, 3),
                "no_speech_prob": round(nsp, 3),
            }
        )

    detected_lang = getattr(info, "language", None)
    lang_prob = round(float(getattr(info, "language_probability", 0.0) or 0.0), 3)
    return results, detected_lang, lang_prob


def _merge_lead_and_backing(
    lead_segments: list[dict[str, Any]],
    backing_segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge lead and backing vocal transcripts, tagging doubled lines vs distinct backing vocals."""
    merged_lead = [dict(seg) for seg in lead_segments]
    distinct_backing: list[dict[str, Any]] = []

    for bseg in backing_segments:
        is_double = False
        for lseg in merged_lead:
            ov = _overlap_ratio(bseg["start"], bseg["end"], lseg["start"], lseg["end"])
            if ov >= 0.35:
                sim = _text_similarity(bseg["text"], lseg["text"])
                if sim >= 0.62:
                    lseg["has_backing_double"] = True
                    is_double = True
                    break
        if is_double:
            item = dict(bseg)
            item["role"] = "backing_double"
            distinct_backing.append(item)
        else:
            item = dict(bseg)
            item["role"] = "backing"
            distinct_backing.append(item)

    combined = merged_lead + distinct_backing
    combined.sort(key=lambda s: (s["start"], 0 if s["role"] == "lead" else 1, s["end"]))
    return combined


def _fmt_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


def _fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _build_text_outputs(segments: list[dict[str, Any]]) -> dict[str, str]:
    """Generate marked lyrics (with back vocal tags), plain lyrics, and SRT subtitles."""
    marked_lines: list[str] = []
    plain_lines: list[str] = []
    srt_blocks: list[str] = []

    srt_idx = 1
    for seg in segments:
        role = seg.get("role", "lead")
        text = seg.get("text", "").strip()
        if not text:
            continue

        if role == "lead":
            suffix = "  [+back vocal]" if seg.get("has_backing_double") else ""
            marked_lines.append(f"{text}{suffix}")
            plain_lines.append(text)
            srt_blocks.append(
                f"{srt_idx}\n{_fmt_srt_time(seg['start'])} --> {_fmt_srt_time(seg['end'])}\n{text}\n"
            )
            srt_idx += 1
        elif role == "backing":
            marked_lines.append(f"[Back Vocal] ({text})")
            plain_lines.append(f"({text})")
            srt_blocks.append(
                f"{srt_idx}\n{_fmt_srt_time(seg['start'])} --> {_fmt_srt_time(seg['end'])}\n[Back Vocal] ({text})\n"
            )
            srt_idx += 1
        # role == "backing_double" is already indicated on the lead line via [+back vocal]

    return {
        "lyrics_marked": "\n".join(marked_lines).strip(),
        "lyrics_plain": "\n".join(plain_lines).strip(),
        "subtitles_srt": "\n".join(srt_blocks).strip(),
    }


def _summarize_record(record_dir: Path) -> dict[str, Any] | None:
    meta_path = record_dir / "meta.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    tid = meta.get("id") or record_dir.name
    stems = {}
    for key, fname in (
        ("source", "source_audio.mp3"),
        ("vocals", "vocals.mp3"),
        ("lead", "lead_vocals.mp3"),
        ("backing", "backing_vocals.mp3"),
    ):
        if (record_dir / fname).is_file():
            stems[key] = f"/api/lyrics/{tid}/stem/{key}"

    return {
        "id": tid,
        "title": meta.get("title") or tid,
        "source_filename": meta.get("source_filename") or "",
        "created_at": meta.get("created_at") or "",
        "duration_seconds": meta.get("duration_seconds") or 0.0,
        "elapsed_seconds": meta.get("elapsed_seconds") or 0.0,
        "language_requested": meta.get("language_requested") or "auto",
        "language_detected": meta.get("language_detected") or "",
        "language_probability": meta.get("language_probability") or 0.0,
        "whisper_model": meta.get("whisper_model") or "large-v3-turbo",
        "separation_mode": meta.get("separation_mode") or "lead_backing",
        "lead_lines": meta.get("lead_lines") or 0,
        "backing_lines": meta.get("backing_lines") or 0,
        "doubled_lines": meta.get("doubled_lines") or 0,
        "stems": stems,
        "audio_url": stems.get("source"),
    }


def list_transcripts(transcripts_dir: Path = TRANSCRIPTS_DIR) -> list[dict[str, Any]]:
    if not transcripts_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in transcripts_dir.iterdir():
        if entry.is_dir():
            summary = _summarize_record(entry)
            if summary:
                items.append(summary)
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


def get_transcript_detail(transcript_id: str, transcripts_dir: Path = TRANSCRIPTS_DIR) -> dict[str, Any] | None:
    if not transcript_id or "/" in transcript_id or "\\" in transcript_id or ".." in transcript_id:
        return None
    record_dir = transcripts_dir / transcript_id
    summary = _summarize_record(record_dir)
    if summary is None:
        return None

    data_path = record_dir / "transcript.json"
    segments: list[dict[str, Any]] = []
    if data_path.is_file():
        try:
            payload = json.loads(data_path.read_text(encoding="utf-8"))
            segments = payload.get("segments") or []
        except Exception:
            segments = []

    marked_txt = (record_dir / "lyrics_marked.txt").read_text(encoding="utf-8", errors="replace") if (record_dir / "lyrics_marked.txt").is_file() else ""
    plain_txt = (record_dir / "lyrics_plain.txt").read_text(encoding="utf-8", errors="replace") if (record_dir / "lyrics_plain.txt").is_file() else ""
    srt_txt = (record_dir / "subtitles.srt").read_text(encoding="utf-8", errors="replace") if (record_dir / "subtitles.srt").is_file() else ""

    files = []
    for fname, label in (
        ("lyrics_marked.txt", "Lyrics + Back Vocals (.txt)"),
        ("lyrics_plain.txt", "Plain Lyrics (.txt)"),
        ("subtitles.srt", "Subtitles (.srt)"),
        ("transcript.json", "Full JSON (.json)"),
    ):
        if (record_dir / fname).is_file():
            files.append({"name": fname, "label": label, "url": f"/api/lyrics/{transcript_id}/file/{fname}"})

    return {
        **summary,
        "segments": segments,
        "lyrics_marked": marked_txt,
        "lyrics_plain": plain_txt,
        "subtitles_srt": srt_txt,
        "files": files,
        "record_path": f"transcripts/{transcript_id}",
    }


def resolve_transcript_stem_path(
    transcript_id: str,
    stem: str,
    transcripts_dir: Path = TRANSCRIPTS_DIR,
) -> Path | None:
    if not transcript_id or "/" in transcript_id or "\\" in transcript_id or ".." in transcript_id:
        return None
    mapping = {
        "source": "source_audio.mp3",
        "vocals": "vocals.mp3",
        "lead": "lead_vocals.mp3",
        "backing": "backing_vocals.mp3",
    }
    fname = mapping.get(stem)
    if not fname:
        return None
    path = (transcripts_dir / transcript_id / fname).resolve()
    if path.is_file() and transcripts_dir.resolve() in path.parents:
        return path
    return None


def resolve_transcript_file_path(
    transcript_id: str,
    filename: str,
    transcripts_dir: Path = TRANSCRIPTS_DIR,
) -> Path | None:
    if not transcript_id or "/" in transcript_id or "\\" in transcript_id or ".." in transcript_id:
        return None
    allowed = {"lyrics_marked.txt", "lyrics_plain.txt", "subtitles.srt", "transcript.json", "meta.json"}
    if filename not in allowed:
        return None
    path = (transcripts_dir / transcript_id / filename).resolve()
    if path.is_file() and transcripts_dir.resolve() in path.parents:
        return path
    return None


def delete_transcript(transcript_id: str, transcripts_dir: Path = TRANSCRIPTS_DIR) -> bool:
    if not transcript_id or "/" in transcript_id or "\\" in transcript_id or ".." in transcript_id:
        return False
    target = (transcripts_dir / transcript_id).resolve()
    if target.is_dir() and transcripts_dir.resolve() in target.parents:
        shutil.rmtree(target, ignore_errors=True)
        return True
    return False


class LyricsTranscriptionManager:
    """Single-worker background manager for video/audio -> lyrics + backing vocals."""

    def __init__(
        self,
        transcripts_dir: Path = TRANSCRIPTS_DIR,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._transcripts_dir = transcripts_dir
        self._on_event = on_event
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "status": "idle",
            "job_id": None,
            "transcript_id": None,
            "title": "",
            "stage": "idle",
            "stage_label": "Idle",
            "progress": 0.0,
            "detail": "",
            "elapsed_seconds": 0.0,
            "error": None,
        }
        self._started_at: float = 0.0

    def is_running(self) -> bool:
        with self._lock:
            return self._state["status"] == "running"

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            if snap["status"] == "running" and self._started_at > 0:
                snap["elapsed_seconds"] = round(time.time() - self._started_at, 1)
            return snap

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._on_event:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def _update(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)
            if self._state["status"] == "running" and self._started_at > 0:
                self._state["elapsed_seconds"] = round(time.time() - self._started_at, 1)
            snap = dict(self._state)
        self._emit("lyrics_job", snap)

    def _check_cancel(self) -> None:
        if self._cancel_event.is_set():
            raise _CancelledError("Transcription cancelled by user.")

    def cancel(self) -> dict[str, Any]:
        if self.is_running():
            self._cancel_event.set()
            self._update(detail="Cancelling after current step...")
        return self.snapshot()

    def start(
        self,
        source_path: Path,
        original_filename: str,
        title: str,
        language: str = "auto",
        whisper_model: str = "large-v3-turbo",
        separation_mode: str = "lead_backing",
        max_seconds: float | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] == "running":
                raise RuntimeError("A lyrics transcription job is already running.")
            self._cancel_event.clear()
            self._started_at = time.time()
            job_id = uuid.uuid4().hex[:10]
            self._state = {
                "status": "running",
                "job_id": job_id,
                "transcript_id": None,
                "title": title,
                "stage": "extracting",
                "stage_label": "Extracting audio track...",
                "progress": 3.0,
                "detail": f"Preparing {original_filename}",
                "elapsed_seconds": 0.0,
                "error": None,
            }
            snap = dict(self._state)

        self._emit("lyrics_job", snap)
        t = threading.Thread(
            target=self._run_worker,
            kwargs={
                "source_path": source_path,
                "original_filename": original_filename,
                "title": title,
                "language": language,
                "whisper_model": whisper_model,
                "separation_mode": separation_mode,
                "max_seconds": max_seconds,
            },
            daemon=True,
        )
        self._thread = t
        t.start()
        return snap

    def _run_worker(
        self,
        source_path: Path,
        original_filename: str,
        title: str,
        language: str,
        whisper_model: str,
        separation_mode: str,
        max_seconds: float | None,
    ) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        tid = f"{stamp}_{_slugify(title, 'lyrics')}_{uuid.uuid4().hex[:4]}"
        record_dir = self._transcripts_dir / tid
        work_dir = TMP_DIR / f"lyrics-work-{tid}"
        record_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        try:
            self._check_cancel()
            # Stage 1: Extract audio from video/audio via ffmpeg
            self._update(
                stage="extracting",
                stage_label="Extracting audio with ffmpeg...",
                progress=8.0,
                detail=f"Extracting 44.1kHz stereo audio from {original_filename}",
            )
            extracted_wav = work_dir / "extracted.wav"
            source_mp3 = record_dir / "source_audio.mp3"
            duration_s = _extract_audio_tracks(source_path, extracted_wav, source_mp3, max_seconds=max_seconds)
            self._check_cancel()

            lead_wav: Path = extracted_wav
            backing_wav: Path | None = None
            vocals_wav: Path | None = None

            # Stage 2: Vocal isolation (BS-RoFormer)
            if separation_mode in {"lead_backing", "vocals_only"}:
                self._update(
                    stage="separating_vocals",
                    stage_label="Isolating vocals from music (BS-RoFormer)...",
                    progress=20.0,
                    detail="Downloading/loading BS-RoFormer vocal separator on GPU (first run caches ~600 MB)",
                )
                vocals_out_dir = work_dir / "sep_vocals"
                v_path, _inst_path = _separate_two_stems(extracted_wav, vocals_out_dir, VOCALS_SEP_MODEL)
                self._check_cancel()
                if v_path and v_path.is_file():
                    vocals_wav = v_path
                    lead_wav = v_path
                    _encode_wav_to_mp3(v_path, record_dir / "vocals.mp3")
                else:
                    raise RuntimeError("BS-RoFormer did not produce a vocals stem.")

            # Stage 3: Lead vs Backing Vocal split (Mel-Band-RoFormer Karaoke)
            if separation_mode == "lead_backing" and vocals_wav is not None:
                self._update(
                    stage="separating_backing",
                    stage_label="Splitting Lead vs. Backing vocals (Mel-Band-RoFormer)...",
                    progress=46.0,
                    detail="Separating main lead vocal from backing vocals & harmonies on GPU",
                )
                kara_out_dir = work_dir / "sep_karaoke"
                k_lead, k_backing = _separate_two_stems(vocals_wav, kara_out_dir, KARAOKE_SEP_MODEL)
                self._check_cancel()
                if k_lead and k_lead.is_file():
                    lead_wav = k_lead
                    _encode_wav_to_mp3(k_lead, record_dir / "lead_vocals.mp3")
                if k_backing and k_backing.is_file():
                    backing_wav = k_backing
                    _encode_wav_to_mp3(k_backing, record_dir / "backing_vocals.mp3")

            # Stage 4: Load faster-whisper & transcribe lead vocals
            self._update(
                stage="transcribing_lead",
                stage_label=f"Transcribing lead vocals ({whisper_model})...",
                progress=68.0,
                detail=f"Loading faster-whisper ({whisper_model}) on CUDA · Language: {LANGUAGE_LABELS.get(language, language)}",
            )
            import ctranslate2
            from faster_whisper import WhisperModel

            use_cuda = ctranslate2.get_cuda_device_count() > 0
            device = "cuda" if use_cuda else "cpu"
            compute_type = "float16" if use_cuda else "int8"
            WHISPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)

            whisper = WhisperModel(
                whisper_model,
                device=device,
                compute_type=compute_type,
                download_root=str(WHISPER_MODELS_DIR),
            )
            try:
                lead_segments, detected_lang, lang_prob = _transcribe_stem(
                    whisper,
                    lead_wav,
                    language=language,
                    role="lead",
                    strict=False,
                    cancel_check=self._check_cancel,
                )

                # Stage 5: Transcribe backing vocals stem (if separated & non-silent)
                backing_segments: list[dict[str, Any]] = []
                if backing_wav is not None and backing_wav.is_file():
                    rms_db = _audio_rms_db(backing_wav)
                    if rms_db > -52.0:
                        self._update(
                            stage="transcribing_backing",
                            stage_label="Transcribing backing vocals stem...",
                            progress=84.0,
                            detail=f"Detected {len(lead_segments)} lead lines · scanning backing stem ({rms_db:.1f} dBFS)",
                        )
                        back_lang = language if language != "auto" else (detected_lang or "auto")
                        backing_segments, _, _ = _transcribe_stem(
                            whisper,
                            backing_wav,
                            language=back_lang,
                            role="backing",
                            strict=True,
                            cancel_check=self._check_cancel,
                        )
            finally:
                del whisper
                _release_gpu()

            self._check_cancel()

            # Stage 6: Merge & save results
            self._update(
                stage="merging",
                stage_label="Merging lead & backing lyrics...",
                progress=95.0,
                detail="Aligning timestamps, deduplicating chorus doubles, writing exports",
            )
            merged_segments = _merge_lead_and_backing(lead_segments, backing_segments)
            texts = _build_text_outputs(merged_segments)

            lead_count = sum(1 for s in merged_segments if s["role"] == "lead")
            backing_count = sum(1 for s in merged_segments if s["role"] == "backing")
            doubled_count = sum(1 for s in merged_segments if s["role"] == "lead" and s.get("has_backing_double"))

            elapsed = round(time.time() - self._started_at, 1)
            meta = {
                "id": tid,
                "title": title,
                "source_filename": original_filename,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "duration_seconds": duration_s,
                "elapsed_seconds": elapsed,
                "language_requested": language,
                "language_detected": detected_lang or (language if language != "auto" else ""),
                "language_probability": lang_prob,
                "whisper_model": whisper_model,
                "separation_mode": separation_mode,
                "lead_lines": lead_count,
                "backing_lines": backing_count,
                "doubled_lines": doubled_count,
            }

            (record_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            (record_dir / "transcript.json").write_text(
                json.dumps({"meta": meta, "segments": merged_segments}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (record_dir / "lyrics_marked.txt").write_text(texts["lyrics_marked"], encoding="utf-8")
            (record_dir / "lyrics_plain.txt").write_text(texts["lyrics_plain"], encoding="utf-8")
            (record_dir / "subtitles.srt").write_text(texts["subtitles_srt"], encoding="utf-8")

            self._update(
                status="completed",
                transcript_id=tid,
                stage="completed",
                stage_label="Lyrics transcription complete",
                progress=100.0,
                detail=f"{lead_count} lead · {backing_count} backing lines · {doubled_count} doubled · {elapsed}s",
                elapsed_seconds=elapsed,
                error=None,
            )
            self._emit("lyrics_updated", {"transcript_id": tid})
        except _CancelledError as exc:
            shutil.rmtree(record_dir, ignore_errors=True)
            self._update(
                status="cancelled",
                stage="cancelled",
                stage_label="Cancelled",
                detail=str(exc),
                error=None,
            )
        except Exception as exc:
            shutil.rmtree(record_dir, ignore_errors=True)
            self._update(
                status="error",
                stage="error",
                stage_label="Transcription failed",
                detail=str(exc),
                error=str(exc),
            )
        finally:
            source_path.unlink(missing_ok=True)
            shutil.rmtree(work_dir, ignore_errors=True)
            _release_gpu()
