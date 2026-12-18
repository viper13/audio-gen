"""Thread-safe serial YuE2 MLX generation worker, stage progress tracker, and song library."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import gc
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
import uuid

os.environ.setdefault("MLX_ENABLE_TF32", "0")

from .config import (
    ALBUMS_DIR,
    ALBUMS_FLAC_DIR,
    BACKEND,
    CUDA_SYSMEM_FALLBACK,
    DEFAULT_MODEL_DIR,
    DEFAULT_VAE_DIR,
    OUTPUTS_DIR,
    PLATFORM_LABELS,
    PLATFORM_TAG,
    compute_safe_memory_budget_gib,
)
from .model_manager import inspect_models

_PLATFORM_SUFFIX_RE = re.compile(r"[_-](mac|macos|mlx|win|windows|cuda|linux)$", re.IGNORECASE)


def _slugify(text: str, fallback: str = "song") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", text.strip()).strip("-").lower()
    cleaned = _PLATFORM_SUFFIX_RE.sub("", cleaned).strip("-")
    return (cleaned[:40] or fallback).strip("-") or fallback


def _sanitize_stem(text: str, fallback: str = "track") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip()).strip("_-")
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = _PLATFORM_SUFFIX_RE.sub("", cleaned).strip("_-")
    return (cleaned[:80] or fallback).strip("_-") or fallback


def _resolve_target_album_dir(album_id: str, albums_dir: Path = ALBUMS_DIR) -> tuple[str, Path] | None:
    cleaned = (album_id or "").strip().replace("\\", "/")
    if not cleaned:
        return None
    base_albums = albums_dir.resolve()
    parts = cleaned.split("/")
    if len(parts) == 1:
        seg = parts[0]
        if (
            seg in {".", "..", "artists", "release", "flac"}
            or seg.startswith(".")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", seg)
        ):
            return None
        target = (base_albums / seg).resolve()
        if target.parent != base_albums:
            return None
        return seg, target
    if len(parts) == 2 and parts[0].lower() == "release":
        seg = parts[1]
        if (
            seg in {".", ".."}
            or seg.startswith(".")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", seg)
        ):
            return None
        rel_root = (base_albums / "release").resolve()
        target = (rel_root / seg).resolve()
        if target.parent != rel_root:
            return None
        return f"release/{seg}", target
    return None


def _find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        r"C:\ffmpeg\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _export_song_to_album(
    *,
    flac_path: Path,
    score_path: Path,
    params: "GenerateParams",
    platform_tag: str,
    effective_precision: str = "bf16",
    audio_seconds: float | None = None,
    truncated: dict[str, bool] | None = None,
    albums_dir: Path = ALBUMS_DIR,
    flac_root: Path = ALBUMS_FLAC_DIR,
) -> dict[str, str | None]:
    resolved_alb = _resolve_target_album_dir(params.album_id or "", albums_dir=albums_dir)
    if resolved_alb is None:
        return {"album_id": None, "track_stem": None, "album_track_id": None}
    album_id, album_dir = resolved_alb
    album_dir.mkdir(parents=True, exist_ok=True)

    raw_stem = (params.track_stem or "").strip()
    if raw_stem.lower().endswith((".txt", ".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus")):
        raw_stem = Path(raw_stem).stem
    base_stem = _sanitize_stem(raw_stem or _slugify(params.title or "track").replace("-", "_"))
    suffixed_stem = f"{base_stem}_{platform_tag}"

    ffmpeg_bin = _find_ffmpeg()
    audio_dest: Path
    if ffmpeg_bin:
        audio_dest = album_dir / f"{suffixed_stem}.mp3"
        tmp_mp3 = album_dir / f".{suffixed_stem}.{os.getpid()}.tmp.mp3"
        try:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(flac_path),
                    "-vn",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-b:a",
                    "320k",
                    str(tmp_mp3),
                ],
                check=True,
            )
            os.replace(tmp_mp3, audio_dest)
        finally:
            tmp_mp3.unlink(missing_ok=True)
    else:
        audio_dest = album_dir / f"{suffixed_stem}.flac"
        shutil.copy2(flac_path, audio_dest)

    # Always duplicate lossless 24-bit/48kHz FLAC into the unified albums/flac/<album_id>/ folder
    # (atomic hidden-tmp write so Google Drive Desktop never uploads a partial file)
    flac_mirror_dir = (flac_root.resolve() / Path(album_id)).resolve()
    flac_mirror_dir.mkdir(parents=True, exist_ok=True)
    flac_mirror_dest = flac_mirror_dir / f"{suffixed_stem}.flac"
    tmp_flac = flac_mirror_dir / f".{suffixed_stem}.{os.getpid()}.tmp.flac"
    try:
        shutil.copy2(flac_path, tmp_flac)
        os.replace(tmp_flac, flac_mirror_dest)
    finally:
        tmp_flac.unlink(missing_ok=True)

    abc_dest = album_dir / f"{suffixed_stem}.abc"
    if score_path.is_file() and score_path.stat().st_size > 0:
        shutil.copy2(score_path, abc_dest)
    elif abc_dest.is_file():
        abc_dest.unlink(missing_ok=True)

    sidecar_dest = album_dir / f"{suffixed_stem}.json"
    sidecar_payload = {
        "title": params.title.strip() or base_stem,
        "platform": platform_tag,
        "backend": BACKEND,
        "precision": effective_precision,
        "style": params.style.strip(),
        "lyrics": params.lyrics.strip(),
        "cot": params.cot,
        "seed": params.seed,
        "ode_steps": int(params.ode_steps),
        "max_tokens": int(params.max_tokens),
        "min_tokens": int(min(params.min_tokens, params.max_tokens)),
        "instrumental": bool(params.instrumental),
        "temperature": float(params.temperature),
        "top_p": float(params.top_p),
        "top_k": int(params.top_k),
        "repetition_penalty": float(params.repetition_penalty),
        "cfg_scale": float(params.cfg_scale) if params.cfg_scale is not None else None,
        "audio_file": audio_dest.name,
        "flac_file": f"flac/{album_id}/{flac_mirror_dest.name}",
        "abc_file": abc_dest.name if abc_dest.is_file() else None,
        "audio_seconds": round(float(audio_seconds), 2) if audio_seconds is not None else None,
        "truncated": dict(truncated) if isinstance(truncated, dict) else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    sidecar_dest.write_text(
        json.dumps(sidecar_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    txt_dest = album_dir / f"{base_stem}.txt"
    if not txt_dest.is_file():
        inst_flag = "Yes" if params.instrumental else "No"
        score_label = {"full": "Full Score", "melody": "Melody Lead", "off": "Direct"}.get(params.cot, "Melody Lead")
        seed_line = f"\n- Seed         : {params.seed}" if params.seed is not None else ""
        txt_body = (
            "============================================================\n"
            f"ALBUM:  {album_id.replace('-', ' ').title()}\n"
            "ARTIST: SVITLO\n"
            f"TRACK:  {params.title.strip() or base_stem}\n"
            "============================================================\n\n"
            "[STYLE PROMPT]\n"
            f"{params.style.strip()}\n\n"
            "[YUE2 STUDIO SETTINGS]\n"
            f"- Instrumental : {inst_flag}\n"
            f"- Score Mode   : {score_label}\n"
            f"- ODE Steps    : {params.ode_steps}\n"
            f"- Max Tokens   : {params.max_tokens}{seed_line}\n\n"
            "[LYRICS]\n"
            f"{params.lyrics.strip()}\n"
        )
        txt_dest.write_text(txt_body, encoding="utf-8")

    return {
        "album_id": album_id,
        "track_stem": base_stem,
        "album_track_id": audio_dest.name,
        "album_flac_path": str(flac_mirror_dest),
    }


def _format_style_instrumental(style: str) -> str:
    s = (style or "Instrumental music").strip()
    if "instrumental" not in s.lower():
        s = "Instrumental, " + s.lstrip("., ")
    for cue in ("no vocals", "no singing"):
        if cue not in s.lower():
            s = s.rstrip("., ") + f", {cue}"
    return s.rstrip("., ") + "."


@dataclass
class GenerateParams:
    title: str
    style: str
    lyrics: str
    cot: str = "melody"  # full | melody | off
    precision: str = "8bit"  # 8bit | bf16 | 4bit
    ode_steps: int = 8  # 8 (fast) | 16 | 32 (studio)
    max_tokens: int = 12000  # semantic tokens (25 tok/s => up to 480s / 8m; stops early on MUSIC_END)
    min_tokens: int = 200
    seed: int | None = None
    instrumental: bool = False
    abc: str | None = None
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 100
    repetition_penalty: float = 1.2
    cfg_scale: float | None = None
    memory_budget_gib: float | None = None
    album_id: str | None = None
    track_stem: str | None = None
    platform_tag: str | None = None


class _ProgressStageProxy:
    """Wraps yue2.progress._Stage and forwards structured progress updates to the studio UI."""

    def __init__(self, inner, label: str, unit: str | None, total: int | None, emit: Callable[[dict], None]):
        self._inner = inner
        self._label = label
        self._unit = unit
        self._total = total
        self._completed = 0
        self._started = time.monotonic()
        self._last_emit = 0.0
        self._emit = emit
        self._push(force=True)

    def _push(self, *, force: bool = False, status: str | None = None) -> None:
        now = time.monotonic()
        if not force and (now - self._last_emit) < 0.2:
            return
        self._last_emit = now
        elapsed = max(0.0, now - self._started)
        rate = self._completed / elapsed if elapsed > 0 and self._completed > 0 else 0.0
        self._emit(
            {
                "label": self._label,
                "unit": self._unit,
                "completed": self._completed,
                "total": self._total,
                "rate": round(rate, 1),
                "stage_elapsed": round(elapsed, 1),
                "stage_status": status or "running",
            }
        )

    def update(self, completed: int, total: int | None = None) -> None:
        self._inner.update(completed, total=total)
        self._completed = completed
        if total is not None:
            self._total = total
        self._push(force=(total is not None and completed == total))

    def set_total(self, total: int | None) -> None:
        self._inner.set_total(total)
        self._total = total
        self._push(force=True)

    def advance(self, count: int = 1) -> None:
        self._inner.advance(count)
        self._completed += count
        self._push(force=False)

    def token(self, phase, token) -> None:
        self._inner.token(phase, token)
        self._completed += 1
        self._push(force=False)

    def finish(self, status: str = "completed") -> None:
        self._inner.finish(status=status)
        self._push(force=True, status=status)


def _stage_key_for_label(label: str) -> str:
    low = label.lower()
    if "verif" in low or "resolv" in low or "loading" in low:
        return "loading"
    if "planning" in low or "provided score" in low:
        return "planning"
    if "generating song" in low:
        return "semantic"
    if "synthesizing" in low:
        return "synthesis"
    if "decoding" in low:
        return "decoding"
    return "loading"


def _make_studio_pipeline(on_stage_event: Callable[[dict], None]):
    """Dynamically subclass YuE2Pipeline so MLX is only imported when generating."""
    from lyra.pipeline import YuE2Pipeline

    class StudioYuE2Pipeline(YuE2Pipeline):
        @contextmanager
        def _status(self, label, *, total=None, unit=None):
            with super()._status(label, total=total, unit=unit) as inner:
                proxy = _ProgressStageProxy(inner, label, unit, total, on_stage_event)
                yield proxy
                proxy._push(force=True, status="completed")

    return StudioYuE2Pipeline


_CUDA_GRAPH_PATCHED = False
_YUE2_UTF8_PATCHED = False


def _ensure_yue2_utf8_io() -> None:
    """Ensure upstream yue2/lyra write_json always uses UTF-8 on Windows even if launched without -X utf8."""
    global _YUE2_UTF8_PATCHED
    if _YUE2_UTF8_PATCHED:
        return

    def _utf8_write_json(path, value) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)

    for mod_name in ("yue2.storage", "yue2.pipeline", "lyra.storage", "lyra.pipeline"):
        try:
            mod = __import__(mod_name, fromlist=["write_json"])
            if hasattr(mod, "write_json"):
                setattr(mod, "write_json", _utf8_write_json)
        except Exception:
            pass

    _YUE2_UTF8_PATCHED = True


def _ensure_cuda_graph_attention_backend() -> None:
    """On Windows PyTorch builds without compiled FlashAttention, route GraphAR 'auto' to cuDNN/SDPA."""
    global _CUDA_GRAPH_PATCHED
    if _CUDA_GRAPH_PATCHED:
        return
    import torch
    import torch.nn.functional as F
    from yue2 import cuda_graph

    if not torch.cuda.is_available():
        _CUDA_GRAPH_PATCHED = True
        return

    flash_ok = False
    if hasattr(torch.ops.aten, "_flash_attention_forward"):
        try:
            q = torch.zeros((1, 16, 128), device="cuda", dtype=torch.bfloat16)
            k = torch.zeros((8, 8, 128), device="cuda", dtype=torch.bfloat16)
            v = torch.zeros((8, 8, 128), device="cuda", dtype=torch.bfloat16)
            cu_q = torch.tensor([0, 1], dtype=torch.int32, device="cuda")
            cu_k = torch.tensor([0, 8], dtype=torch.int32, device="cuda")
            used = torch.tensor([4], dtype=torch.int32, device="cuda")
            torch.ops.aten._flash_attention_forward(q, k, v, cu_q, cu_k, 1, 8, 0.0, False, False, seqused_k=used)
            torch.cuda.synchronize()
            flash_ok = True
        except Exception:
            flash_ok = False

    if not flash_ok:
        fallback = "sdpa"
        if torch.backends.cudnn.is_available():
            try:
                from torch.nn.attention import SDPBackend, sdpa_kernel

                q = torch.zeros((1, 16, 1, 128), device="cuda", dtype=torch.bfloat16)
                k = torch.zeros((1, 8, 8, 128), device="cuda", dtype=torch.bfloat16)
                v = torch.zeros((1, 8, 8, 128), device="cuda", dtype=torch.bfloat16)
                mask = torch.ones((1, 1, 1, 8), device="cuda", dtype=torch.bool)
                with sdpa_kernel(SDPBackend.CUDNN_ATTENTION):
                    F.scaled_dot_product_attention(q, k, v, attn_mask=mask, is_causal=False, enable_gqa=True)
                torch.cuda.synchronize()
                fallback = "cudnn"
            except Exception:
                fallback = "sdpa"

        orig_init = cuda_graph.GraphAR.__init__

        def _patched_init(self, model, prefixes, max_tokens, *, capture=True, attention_backend="auto", fuse_projections=False):
            if attention_backend == "auto":
                attention_backend = fallback
            return orig_init(
                self,
                model,
                prefixes,
                max_tokens,
                capture=capture,
                attention_backend=attention_backend,
                fuse_projections=fuse_projections,
            )

        cuda_graph.GraphAR.__init__ = _patched_init

    _CUDA_GRAPH_PATCHED = True


_CUDA_FRACTION_LOCK = threading.Lock()


def _is_cuda_oom(exc: BaseException) -> bool:
    import torch

    if hasattr(torch, "OutOfMemoryError") and isinstance(exc, torch.OutOfMemoryError):
        return True
    cuda_oom_cls = getattr(torch.cuda, "OutOfMemoryError", None)
    if cuda_oom_cls is not None and isinstance(exc, cuda_oom_cls):
        return True
    return isinstance(exc, RuntimeError) and "out of memory" in str(exc).lower()


def _make_torch_studio_pipeline(on_stage_event: Callable[[dict], None]):
    """Dynamically subclass upstream PyTorch/CUDA YuE2Pipeline for progress streaming & Windows RAM spillover."""
    import torch

    _ensure_cuda_graph_attention_backend()
    from yue2.pipeline import YuE2Pipeline

    class TorchStudioYuE2Pipeline(YuE2Pipeline):
        def __init__(
            self,
            *args,
            allow_sysmem_fallback: bool = CUDA_SYSMEM_FALLBACK,
            nar_query_chunk_size: int | None = None,
            **kwargs,
        ):
            self.allow_sysmem_fallback = bool(allow_sysmem_fallback)
            self.nar_query_chunk_size = nar_query_chunk_size
            if self.allow_sysmem_fallback and kwargs.get("memory_budget_gib") is not None:
                kwargs["memory_budget_gib"] = max(4.5, float(kwargs["memory_budget_gib"]))

            # Prevent upstream YuE2Pipeline.__init__ from calling set_per_process_memory_fraction(),
            # which artificially hard-caps PyTorch below total VRAM and blocks Windows WDDM Shared System RAM spillover.
            with _CUDA_FRACTION_LOCK:
                orig_set_frac = torch.cuda.set_per_process_memory_fraction
                try:
                    if self.allow_sysmem_fallback:
                        torch.cuda.set_per_process_memory_fraction = lambda *_a, **_kw: None
                    super().__init__(*args, **kwargs)
                finally:
                    torch.cuda.set_per_process_memory_fraction = orig_set_frac

        @contextmanager
        def _status(self, label, *, total=None, unit=None):
            with super()._status(label, total=total, unit=unit) as inner:
                proxy = _ProgressStageProxy(inner, label, unit, total, on_stage_event)
                yield proxy
                proxy._push(force=True, status="completed")

        def _generate(self, prefix, sampling, seed, phase, **kwargs):
            if self.backend == "vllm" or not self.allow_sysmem_fallback:
                return super()._generate(prefix, sampling, seed, phase, **kwargs)

            from yue2.sampling import generate_tokens

            try:
                model = self._load_model()
            except Exception as exc:
                if not _is_cuda_oom(exc) or self._model is None:
                    raise
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                model = self._model.to("cpu")

            callback = kwargs.pop("on_token", None)
            label = "Planning score" if phase == "abc" else "Generating song"

            use_graph = self.backend != "torch-eager" and next(model.parameters()).device.type == "cuda"
            if use_graph and torch.cuda.is_available():
                try:
                    free_bytes, _ = torch.cuda.mem_get_info(self.device)
                    branches = 1 if kwargs.get("cfg_scale", 1.0) == 1.0 else 2
                    capacity = len(prefix) + int(sampling.max_tokens)
                    cfg = model.config
                    kv_bytes = (
                        branches
                        * capacity
                        * 2
                        * cfg.num_hidden_layers
                        * cfg.num_key_value_heads
                        * cfg.head_dim
                        * 2
                    )
                    # Skip static CUDAGraph capture when KV cache will spill into Windows Shared System RAM
                    if free_bytes < kv_bytes + (512 * 2**20):
                        use_graph = False
                except Exception:
                    pass

            with self._status(label, unit="tokens") as status:
                def on_output(token_phase, token):
                    status.advance()
                    if callback is not None:
                        callback(token_phase, token)

                observed = on_output if self.progress else callback
                try:
                    result = generate_tokens(
                        model,
                        prefix,
                        sampling,
                        seed,
                        phase,
                        use_cuda_graph=use_graph,
                        on_token=observed,
                        **kwargs,
                    )
                except Exception as exc:
                    if not _is_cuda_oom(exc):
                        raise
                    gc.collect()
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    status.update(0)
                    result = None
                    if use_graph:
                        try:
                            result = generate_tokens(
                                model,
                                prefix,
                                sampling,
                                seed,
                                phase,
                                use_cuda_graph=False,
                                on_token=observed,
                                **kwargs,
                            )
                        except Exception as exc2:
                            if not _is_cuda_oom(exc2):
                                raise
                            result = None

                    if result is None:
                        if self.quantization != "none":
                            from yue2.quantization import restore_ar

                            restore_ar(model)
                        gc.collect()
                        model.to("cpu")
                        if torch.cuda.is_available():
                            torch.cuda.empty_cache()
                        status.update(0)
                        result = generate_tokens(
                            model,
                            prefix,
                            sampling,
                            seed,
                            phase,
                            use_cuda_graph=False,
                            on_token=observed,
                            **kwargs,
                        )

                if result[2]:
                    status.finish(status="truncated")
                return result

        def synthesize(self, semantic, *, cancelled=None):
            if not self.allow_sysmem_fallback:
                return super().synthesize(semantic, cancelled=cancelled)

            from yue2.nar import synthesize as nar_synthesize
            from yue2.pipeline import SemanticResult
            from yue2.protocol import token_prefixes

            if self.backend == "vllm":
                from yue2.fast import close_vllm

                close_vllm(self)
            if not isinstance(semantic, SemanticResult):
                raise TypeError("Pass the SemanticResult returned by generate_semantic()")
            if token_prefixes(semantic.plan.request, self.tokenizer, semantic.plan.abc_ids) != semantic.plan.prefix:
                raise ValueError("Semantic result does not retain the request's exact prefix")
            if self.quantization != "none":
                from yue2.quantization import restore_ar

                restore_ar(self._model)
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            try:
                model = self._load_model(for_nar=True)
            except Exception as exc:
                if not _is_cuda_oom(exc) or self._model is None:
                    raise
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                model = self._model.to("cpu")

            model_on_cuda = next(model.parameters()).device.type == "cuda"
            q_chunk = self.nar_query_chunk_size
            if q_chunk is None and model_on_cuda and torch.cuda.is_available():
                try:
                    free_bytes, total_bytes = torch.cuda.mem_get_info(self.device)
                    if total_bytes <= 16 * (2**30) or free_bytes < 4 * (2**30):
                        q_chunk = 512
                except Exception:
                    q_chunk = 512

            with self._status("Synthesizing audio", unit="steps") as status:
                report = (lambda completed, total: status.update(completed, total=total)) if self.progress else None
                try:
                    result = nar_synthesize(
                        model,
                        semantic.plan.prefix,
                        semantic.tokens,
                        semantic.plan.request.seed,
                        steps=self.generation_config.ode_steps,
                        context=self.generation_config.context,
                        offload_ar=self.offload_ar if model_on_cuda else False,
                        cancelled=cancelled,
                        query_chunk_size=q_chunk if model_on_cuda else 256,
                        on_progress=report,
                    )
                except Exception as exc:
                    if not _is_cuda_oom(exc):
                        raise
                    gc.collect()
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    status.update(0)
                    try:
                        result = nar_synthesize(
                            model,
                            semantic.plan.prefix,
                            semantic.tokens,
                            semantic.plan.request.seed,
                            steps=self.generation_config.ode_steps,
                            context=self.generation_config.context,
                            offload_ar=True,
                            cancelled=cancelled,
                            query_chunk_size=128,
                            on_progress=report,
                        )
                    except Exception as exc2:
                        if not _is_cuda_oom(exc2):
                            raise
                        gc.collect()
                        model.to("cpu")
                        if torch.cuda.is_available():
                            torch.cuda.empty_cache()
                        status.update(0)
                        result = nar_synthesize(
                            model,
                            semantic.plan.prefix,
                            semantic.tokens,
                            semantic.plan.request.seed,
                            steps=self.generation_config.ode_steps,
                            context=self.generation_config.context,
                            offload_ar=False,
                            cancelled=cancelled,
                            query_chunk_size=256,
                            on_progress=report,
                        )
                return result.detach().float().cpu().numpy()

        def decode(self, latents, *, full=False, vae=None):
            if not self.allow_sysmem_fallback:
                return super().decode(latents, full=full, vae=vae)

            try:
                return super().decode(latents, full=full, vae=vae)
            except Exception as exc:
                if not _is_cuda_oom(exc):
                    raise
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                if not full and self.vae_core_frames > 64:
                    prev_frames = self.vae_core_frames
                    self.vae_core_frames = 64
                    try:
                        return super().decode(latents, full=False, vae=vae)
                    except Exception as exc2:
                        if not _is_cuda_oom(exc2):
                            raise
                    finally:
                        self.vae_core_frames = prev_frames

                # Ultimate fallback: decode tiles directly in System RAM (CPU FP32)
                from yue2.modeling_vae import YuE2VAE

                gc.collect()
                if self._model is not None:
                    self._model.to("cpu")
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                if vae is not None:
                    cpu_vae = YuE2VAE.from_pretrained(vae, decoder_only=True, device="cpu")
                else:
                    if self._vae is None:
                        self._vae = YuE2VAE.from_pretrained(
                            self.vae_dir, decoder_only=True, device="cpu", local_files_only=True
                        )
                    cpu_vae = self._vae.to("cpu")

                z = torch.as_tensor(latents, dtype=torch.float32)
                if z.ndim == 2 and z.shape[1] == 64:
                    z = z.T.unsqueeze(0)
                if z.ndim != 3 or z.shape[0] != 1 or z.shape[1] != 64:
                    raise ValueError("Expected latents [T,64] or [1,64,T]")

                core = min(128, max(32, self.vae_core_frames))
                tiles = (z.shape[-1] + core - 1) // core
                with self._status("Decoding audio (System RAM fallback)", total=tiles, unit="chunks") as status:
                    report = (lambda completed, total: status.update(completed, total=total)) if self.progress else None
                    with torch.inference_mode():
                        audio = cpu_vae.decode_tiled(
                            z,
                            core_frames=core,
                            halo_frames=16,
                            output_device="cpu",
                            on_progress=report,
                        )
                    if not torch.isfinite(audio).all():
                        raise ValueError("VAE produced non-finite audio")
                    return audio[0].float().clamp(-1, 1).T.contiguous().numpy()

    return TorchStudioYuE2Pipeline


def _read_song_entry(song_dir: Path) -> dict | None:
    audio_path = song_dir / "audio.flac"
    if not audio_path.is_file():
        return None

    result_data: dict[str, Any] = {}
    request_data: dict[str, Any] = {}
    config_data: dict[str, Any] = {}
    studio_meta: dict[str, Any] = {}

    for name, target in (
        ("result.json", result_data),
        ("request.json", request_data),
        ("config.json", config_data),
        ("studio_meta.json", studio_meta),
    ):
        p = song_dir / name
        if p.is_file():
            try:
                target.update(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                pass

    created_at = studio_meta.get("created_at")
    if not created_at:
        mtime = audio_path.stat().st_mtime
        created_at = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()

    gen_cfg = config_data.get("generation") or {}
    timing = result_data.get("timing") or {}
    score_path = song_dir / "score.abc"
    has_abc = score_path.is_file() and score_path.stat().st_size > 0

    plat = (studio_meta.get("platform") or "").strip().lower()
    if plat not in {"mac", "win", "linux"}:
        cfg_backend = (config_data.get("backend") or "").strip().lower()
        name_low = song_dir.name.lower()
        if "-mac-" in name_low or name_low.endswith("-mac") or cfg_backend == "mlx":
            plat = "mac"
        elif "-win-" in name_low or name_low.endswith("-win") or cfg_backend == "torch":
            plat = "win"
        else:
            plat = PLATFORM_TAG

    return {
        "id": song_dir.name,
        "title": studio_meta.get("title") or request_data.get("id") or song_dir.name,
        "platform": plat,
        "platform_label": PLATFORM_LABELS.get(plat, plat.upper()),
        "album_id": studio_meta.get("album_id"),
        "track_stem": studio_meta.get("track_stem"),
        "album_track_id": studio_meta.get("album_track_id"),
        "style": request_data.get("style", ""),
        "lyrics": request_data.get("lyrics", ""),
        "cot": request_data.get("cot") or config_data.get("cot") or "full",
        "seed": request_data.get("seed"),
        "instrumental": bool(studio_meta.get("instrumental", False)),
        "precision": config_data.get("ar_precision") or studio_meta.get("precision") or "8bit",
        "ode_steps": gen_cfg.get("ode_steps") or studio_meta.get("ode_steps") or 8,
        "sample_rate": result_data.get("sample_rate", 48000),
        "audio_seconds": round(float(result_data.get("audio_seconds", 0.0)), 2),
        "e2e_seconds": round(float(timing.get("e2e_seconds", 0.0)), 1),
        "timing": timing,
        "truncated": result_data.get("truncated") or {},
        "has_abc": has_abc,
        "file_size_mb": round(audio_path.stat().st_size / (1024 * 1024), 2),
        "created_at": created_at,
        "audio_url": f"/api/songs/{song_dir.name}/audio",
    }


def list_songs(outputs_dir: Path = OUTPUTS_DIR) -> list[dict]:
    if not outputs_dir.exists():
        return []
    items: list[dict] = []
    for child in outputs_dir.iterdir():
        if child.is_dir() and not child.name.startswith("."):
            entry = _read_song_entry(child)
            if entry is not None:
                items.append(entry)
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return items


def get_song_detail(song_id: str, outputs_dir: Path = OUTPUTS_DIR) -> dict | None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}", song_id) or song_id in {".", ".."}:
        return None
    song_dir = (outputs_dir / song_id).resolve()
    if song_dir.parent != outputs_dir.resolve() or not song_dir.is_dir():
        return None
    entry = _read_song_entry(song_dir)
    if entry is None:
        return None
    score_path = song_dir / "score.abc"
    entry["abc"] = score_path.read_text(encoding="utf-8") if score_path.is_file() else None
    return entry


def delete_song(song_id: str, outputs_dir: Path = OUTPUTS_DIR) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}", song_id) or song_id in {".", ".."}:
        return False
    song_dir = (outputs_dir / song_id).resolve()
    if song_dir.parent != outputs_dir.resolve() or not song_dir.is_dir():
        return False
    shutil.rmtree(song_dir)
    return True


@dataclass
class JobState:
    job_id: str = ""
    song_id: str = ""
    title: str = ""
    status: str = "idle"  # idle | running | completed | cancelled | failed
    stage: str = "idle"  # idle | loading | planning | semantic | synthesis | decoding | saving | completed
    stage_label: str = ""
    completed: int = 0
    total: int | None = None
    unit: str | None = None
    rate: float = 0.0
    estimated_audio_seconds: float | None = None
    overall_percent: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    song: dict | None = None
    params: dict = field(default_factory=dict)
    batch: dict | None = None

    def to_dict(self) -> dict:
        elapsed = 0.0
        if self.started_at is not None:
            elapsed = round(max(0.0, (self.finished_at or time.time()) - self.started_at), 1)
        return {
            "job_id": self.job_id,
            "song_id": self.song_id,
            "title": self.title,
            "status": self.status,
            "stage": self.stage,
            "stage_label": self.stage_label,
            "completed": self.completed,
            "total": self.total,
            "unit": self.unit,
            "rate": self.rate,
            "estimated_audio_seconds": self.estimated_audio_seconds,
            "overall_percent": round(min(100.0, max(0.0, self.overall_percent)), 1),
            "elapsed_seconds": elapsed,
            "error": self.error,
            "song": self.song,
            "params": self.params,
            "batch": self.batch,
        }


class GenerationManager:
    """Manages serial single & batch-queue YuE2 generation with live progress, skip & cancellation."""

    def __init__(
        self,
        model_dir: Path = DEFAULT_MODEL_DIR,
        vae_dir: Path = DEFAULT_VAE_DIR,
        outputs_dir: Path = OUTPUTS_DIR,
        on_event: Callable[[str, dict], None] | None = None,
    ):
        self.model_dir = model_dir
        self.vae_dir = vae_dir
        self.outputs_dir = outputs_dir
        self._on_event = on_event
        self._lock = threading.Lock()
        self._state = JobState()
        self._cancel_event = threading.Event()
        self._cancel_batch_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

    def snapshot(self) -> dict:
        with self._lock:
            return self._state.to_dict()

    def _emit(self, event_type: str, payload: dict) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event_type, payload)
            except Exception:
                pass

    def is_running(self) -> bool:
        with self._lock:
            return self._state.status == "running"

    def cancel(self, mode: str = "all") -> dict:
        """Cancel current track ('track' skips to next in batch) or stop entire batch ('all')."""
        with self._lock:
            if self._state.status == "running":
                self._cancel_event.set()
                is_batch_active = bool(self._state.batch and self._state.batch.get("active"))
                if mode == "track" and is_batch_active:
                    self._state.stage_label = "Skipping current track..."
                else:
                    self._cancel_batch_event.set()
                    self._state.stage_label = (
                        "Stopping batch queue..." if is_batch_active else "Cancelling generation..."
                    )
            snap = self._state.to_dict()
        self._emit("job", snap)
        return snap

    def skip_current(self) -> dict:
        return self.cancel(mode="track")

    def _make_job_state_for_item(
        self,
        params: GenerateParams,
        batch_info: dict | None = None,
    ) -> tuple[str, JobState]:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        short = uuid.uuid4().hex[:6]
        plat = (params.platform_tag or PLATFORM_TAG).strip().lower()
        if plat not in {"mac", "win", "linux"}:
            plat = PLATFORM_TAG
        params.platform_tag = plat
        song_id = f"{ts}-{_slugify(params.title or 'track')}-{plat}-{short}"
        seed = params.seed if params.seed is not None else random.randint(1, 2**31 - 1)
        params.seed = seed

        init_label = (
            "Initializing PyTorch CUDA pipeline (Win)..."
            if BACKEND == "torch"
            else "Initializing Apple Silicon MLX pipeline (Mac)..."
        )
        jstate = JobState(
            job_id=uuid.uuid4().hex[:12],
            song_id=song_id,
            title=params.title.strip() or "Untitled Track",
            status="running",
            stage="loading",
            stage_label=init_label,
            overall_percent=2.0,
            started_at=time.time(),
            params={
                "cot": params.cot,
                "precision": params.precision,
                "ode_steps": params.ode_steps,
                "max_tokens": params.max_tokens,
                "seed": seed,
                "instrumental": params.instrumental,
                "platform": plat,
                "album_id": params.album_id,
                "track_stem": params.track_stem,
            },
            batch=dict(batch_info) if batch_info is not None else None,
        )
        return song_id, jstate

    def start(self, params: GenerateParams) -> dict:
        return self._start_queue(
            [{"params": params, "album_title": None, "mode": "single"}],
            is_batch=False,
            album_filter=None,
        )

    def start_batch(self, items: list[dict[str, Any]], album_filter: str | None = None) -> dict:
        if not items:
            raise ValueError("No ungenerated tracks found to queue.")
        return self._start_queue(items, is_batch=True, album_filter=album_filter)

    def _start_queue(
        self,
        items: list[dict[str, Any]],
        *,
        is_batch: bool,
        album_filter: str | None,
    ) -> dict:
        model_info = inspect_models(self.model_dir, self.vae_dir)
        if not model_info["ready"]:
            raise RuntimeError(
                "YuE2-3B weights are not downloaded yet. Click 'Download Weights' first."
            )

        with self._lock:
            if self._state.status == "running":
                raise RuntimeError("A song or batch queue is already running. Wait for it to finish or stop it first.")

            self._cancel_event = threading.Event()
            self._cancel_batch_event = threading.Event()

            first_entry = items[0]
            first_params: GenerateParams = first_entry["params"]
            total = len(items)
            batch_info: dict | None = None
            if is_batch:
                upcoming = [
                    (it["params"].title.strip() or "Untitled")
                    for it in items[1:6]
                ]
                batch_info = {
                    "active": True,
                    "is_batch": True,
                    "total": total,
                    "current_index": 1,
                    "completed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "remaining": max(0, total - 1),
                    "album_filter": album_filter,
                    "current_album_id": first_params.album_id,
                    "current_album_title": first_entry.get("album_title"),
                    "current_mode": first_entry.get("mode", "draft"),
                    "upcoming": upcoming,
                    "errors": [],
                }

            first_song_id, jstate = self._make_job_state_for_item(first_params, batch_info=batch_info)
            self._state = jstate
            self._worker_thread = threading.Thread(
                target=self._run_queue,
                args=(items, is_batch, album_filter, first_song_id),
                name=f"yue2-queue-{first_song_id}",
                daemon=True,
            )
            self._worker_thread.start()
            snap = self._state.to_dict()

        self._emit("job", snap)
        return snap

    def _handle_stage_update(self, info: dict, params: GenerateParams) -> None:
        stage_key = _stage_key_for_label(info["label"])
        completed = info["completed"]
        total = info["total"]

        # Smooth overall progress approximation across the 5 stages:
        # loading: 0-8%, planning: 8-22%, semantic: 22-55%, synthesis: 55-90%, decoding: 90-98%
        pct = 5.0
        est_audio = None
        if stage_key == "loading":
            pct = 6.0
        elif stage_key == "planning":
            frac = min(1.0, completed / 600.0)
            pct = 8.0 + 14.0 * frac
        elif stage_key == "semantic":
            denom = max(300, params.max_tokens)
            frac = min(1.0, completed / float(denom))
            pct = 22.0 + 33.0 * frac
            est_audio = round(completed / 25.0, 1)
        elif stage_key == "synthesis":
            denom = total or params.ode_steps or 8
            frac = min(1.0, completed / float(max(1, denom)))
            pct = 55.0 + 35.0 * frac
        elif stage_key == "decoding":
            denom = total or 4
            frac = min(1.0, completed / float(max(1, denom)))
            pct = 90.0 + 8.0 * frac

        with self._lock:
            if self._state.status != "running":
                return
            self._state.stage = stage_key
            self._state.stage_label = info["label"]
            self._state.completed = completed
            self._state.total = total
            self._state.unit = info["unit"]
            self._state.rate = info["rate"]
            if est_audio is not None:
                self._state.estimated_audio_seconds = est_audio
            self._state.overall_percent = max(self._state.overall_percent, pct)
            snap = self._state.to_dict()
        self._emit("job", snap)

    def _run_queue(
        self,
        items: list[dict[str, Any]],
        is_batch: bool,
        album_filter: str | None,
        first_song_id: str,
    ) -> None:
        total = len(items)
        completed_count = 0
        failed_count = 0
        skipped_count = 0
        errors: list[dict[str, str]] = []
        last_song_entry: dict | None = None

        for idx, entry in enumerate(items, start=1):
            if self._cancel_batch_event.is_set():
                break

            params: GenerateParams = entry["params"]
            if idx == 1:
                song_id = first_song_id
            else:
                with self._lock:
                    self._cancel_event = threading.Event()
                    batch_info = None
                    if is_batch:
                        upcoming = [
                            (it["params"].title.strip() or "Untitled")
                            for it in items[idx: idx + 5]
                        ]
                        batch_info = {
                            "active": True,
                            "is_batch": True,
                            "total": total,
                            "current_index": idx,
                            "completed": completed_count,
                            "failed": failed_count,
                            "skipped": skipped_count,
                            "remaining": max(0, total - idx),
                            "album_filter": album_filter,
                            "current_album_id": params.album_id,
                            "current_album_title": entry.get("album_title"),
                            "current_mode": entry.get("mode", "draft"),
                            "upcoming": upcoming,
                            "errors": list(errors),
                        }
                    song_id, jstate = self._make_job_state_for_item(params, batch_info=batch_info)
                    self._state = jstate
                    snap = self._state.to_dict()
                self._emit("job", snap)

            outcome, song_entry, album_export, err_msg = self._execute_single_song(params, song_id)

            if outcome == "completed":
                completed_count += 1
                last_song_entry = song_entry
                plat = (params.platform_tag or PLATFORM_TAG).strip().lower()
                more_in_batch = is_batch and idx < total and not self._cancel_batch_event.is_set()
                if not is_batch:
                    with self._lock:
                        self._state.status = "completed"
                        self._state.stage = "completed"
                        self._state.stage_label = "Song ready!"
                        self._state.overall_percent = 100.0
                        self._state.finished_at = time.time()
                        self._state.song = song_entry
                        snap = self._state.to_dict()
                    self._emit("job", snap)
                else:
                    with self._lock:
                        if self._state.batch is not None:
                            self._state.batch["completed"] = completed_count
                        self._state.song = song_entry
                        snap = self._state.to_dict()
                    self._emit("job", snap)

                self._emit(
                    "songs_updated",
                    {
                        "song_id": song_id,
                        "platform": plat,
                        "album_id": album_export.get("album_id") if album_export else None,
                        "album_track_id": album_export.get("album_track_id") if album_export else None,
                        "batch_active": more_in_batch,
                        "batch_completed": completed_count,
                        "batch_total": total if is_batch else 1,
                    },
                )

            elif outcome == "cancelled":
                if self._cancel_batch_event.is_set() or not is_batch:
                    if not is_batch:
                        with self._lock:
                            self._state.status = "cancelled"
                            self._state.stage = "idle"
                            self._state.stage_label = "Generation cancelled"
                            self._state.finished_at = time.time()
                            snap = self._state.to_dict()
                        self._emit("job", snap)
                    break
                else:
                    skipped_count += 1

            elif outcome == "failed":
                failed_count += 1
                errors.append({"title": params.title.strip() or song_id, "error": err_msg or "Unknown error"})
                errors = errors[-20:]
                if not is_batch:
                    with self._lock:
                        self._state.status = "failed"
                        self._state.stage = "idle"
                        self._state.stage_label = "Generation failed"
                        self._state.error = err_msg
                        self._state.finished_at = time.time()
                        snap = self._state.to_dict()
                    self._emit("job", snap)
                    return

        if is_batch:
            was_stopped = self._cancel_batch_event.is_set()
            with self._lock:
                final_batch = {
                    "active": False,
                    "is_batch": True,
                    "total": total,
                    "current_index": min(total, completed_count + failed_count + skipped_count),
                    "completed": completed_count,
                    "failed": failed_count,
                    "skipped": skipped_count,
                    "remaining": 0,
                    "album_filter": album_filter,
                    "current_album_id": None,
                    "current_album_title": None,
                    "current_mode": None,
                    "upcoming": [],
                    "errors": list(errors),
                }
                self._state.batch = final_batch
                self._state.finished_at = time.time()
                self._state.song = last_song_entry
                if was_stopped:
                    self._state.status = "cancelled"
                    self._state.stage = "idle"
                    self._state.stage_label = f"Batch stopped ({completed_count}/{total} generated)"
                elif completed_count == 0 and failed_count > 0:
                    self._state.status = "failed"
                    self._state.stage = "idle"
                    self._state.stage_label = f"Batch failed ({failed_count}/{total} errors)"
                    self._state.error = errors[-1]["error"] if errors else "Batch generation failed"
                else:
                    self._state.status = "completed"
                    self._state.stage = "completed"
                    self._state.overall_percent = 100.0
                    parts = [f"{completed_count}/{total} generated"]
                    if skipped_count:
                        parts.append(f"{skipped_count} skipped")
                    if failed_count:
                        parts.append(f"{failed_count} failed")
                    self._state.stage_label = f"Batch finished ({', '.join(parts)})"
                snap = self._state.to_dict()
            self._emit("job", snap)

    def _execute_single_song(
        self,
        params: GenerateParams,
        song_id: str,
    ) -> tuple[str, dict | None, dict | None, str | None]:
        destination = self.outputs_dir / song_id
        effective_precision = params.precision
        try:
            from yue2.protocol import GenerationConfig, Sampling
            from yue2.storage import identity

            _ensure_yue2_utf8_io()

            style = params.style.strip()
            lyrics = params.lyrics.strip()
            if params.instrumental:
                style = _format_style_instrumental(style)
                if not lyrics:
                    lyrics = "[Intro]\n\n[Instrumental]\n\n[Outro]"

            budget = params.memory_budget_gib or compute_safe_memory_budget_gib()
            semantic_sampling = Sampling(
                temperature=float(params.temperature),
                top_p=float(params.top_p),
                top_k=int(params.top_k),
                repetition_penalty=float(params.repetition_penalty),
                penalty_window=50,
                min_tokens=int(min(params.min_tokens, params.max_tokens)),
                max_tokens=int(params.max_tokens),
            )
            gen_config = GenerationConfig(
                semantic=semantic_sampling,
                ode_steps=int(params.ode_steps),
            )

            request_kwargs: dict[str, Any] = {
                "style": style,
                "lyrics": lyrics,
                "cot": params.cot,
                "seed": int(params.seed),
                "id": song_id,
            }
            if params.abc and params.abc.strip() and params.cot != "off":
                request_kwargs["abc"] = params.abc.strip()
            if params.cfg_scale is not None:
                request_kwargs["cfg_scale"] = float(params.cfg_scale)

            cancelled_fn = self._cancel_event.is_set

            if BACKEND == "torch":
                import torch
                from yue2.pipeline import SongResult

                torch_backend = os.environ.get("STUDIO_TORCH_BACKEND", "torch")
                can_fp8 = (
                    torch.cuda.is_available()
                    and torch.cuda.get_device_capability(0) >= (8, 9)
                )
                torch_quant = "fp8" if (params.precision == "fp8" and can_fp8) else "none"
                effective_precision = "fp8" if torch_quant == "fp8" else "bf16"
                offload_ar = budget <= 16.0
                nar_query_chunk = 512 if budget <= 16.0 else None
                vae_core_frames = 256 if budget <= 12.5 else 512
                if torch.cuda.is_available():
                    try:
                        free_vram_gib = torch.cuda.mem_get_info(0)[0] / (2**30)
                        if free_vram_gib < 3.5:
                            vae_core_frames = min(vae_core_frames, 128)
                            nar_query_chunk = 256
                    except Exception:
                        pass

                StudioPipe = _make_torch_studio_pipeline(
                    lambda info: self._handle_stage_update(info, params)
                )
                with StudioPipe.from_pretrained(
                    str(self.model_dir),
                    vae=str(self.vae_dir),
                    device="auto",
                    memory_budget_gib=budget,
                    backend=torch_backend,
                    quantization=torch_quant,
                    offload_ar=offload_ar,
                    allow_sysmem_fallback=CUDA_SYSMEM_FALLBACK,
                    nar_query_chunk_size=nar_query_chunk,
                    local_files_only=True,
                    generation_config=gen_config,
                    vae_core_frames=vae_core_frames,
                    progress=True,
                ) as pipe:
                    request = pipe._request(**request_kwargs)
                    effective_cfg = pipe.effective_config(request)
                    request_id = identity(
                        {"request": request.to_dict(), "config": effective_cfg, "weights": pipe.weights}
                    )

                    t0 = time.perf_counter()
                    plan = pipe.plan(request=request, cancelled=cancelled_fn)
                    semantic = pipe.generate_semantic(plan, cancelled=cancelled_fn)

                    with self._lock:
                        self._state.estimated_audio_seconds = round(len(semantic.tokens) / 25.0, 1)

                    nar_start = time.perf_counter()
                    latents = pipe.synthesize(semantic, cancelled=cancelled_fn)
                    nar_seconds = time.perf_counter() - nar_start

                    if cancelled_fn():
                        raise InterruptedError("Generation cancelled by user")

                    vae_start = time.perf_counter()
                    audio = pipe.decode(latents)
                    vae_seconds = time.perf_counter() - vae_start

                    timing = {
                        "abc": plan.timing,
                        "semantic": semantic.timing,
                        "nar_seconds": nar_seconds,
                        "vae_seconds": vae_seconds,
                        "load": dict(pipe.load_timing),
                        "e2e_seconds": time.perf_counter() - t0,
                    }
                    result = SongResult(
                        audio,
                        48000,
                        semantic,
                        latents,
                        effective_cfg,
                        pipe.weights,
                        timing,
                        request_id,
                    )
            else:
                import mlx.core as mx
                from lyra.pipeline import SongResult, initial_noise
                from .memory_guard import install_16gb_friendly_guard

                install_16gb_friendly_guard()

                StudioPipe = _make_studio_pipeline(
                    lambda info: self._handle_stage_update(info, params)
                )

                with StudioPipe.from_pretrained(
                    str(self.model_dir),
                    vae=str(self.vae_dir),
                    precision=params.precision,
                    local_files_only=True,
                    memory_budget_gib=budget,
                    vae_core_frames=256,
                    progress=True,
                    generation_config=gen_config,
                    require_ac=False,
                ) as pipe:
                    request = pipe._request(**request_kwargs)
                    effective_cfg = pipe.effective_config(request)
                    request_id = identity(
                        {"request": request.to_dict(), "config": effective_cfg, "weights": pipe.weights}
                    )

                    t0 = time.perf_counter()
                    plan = pipe.plan(request=request, cancelled=cancelled_fn)
                    semantic = pipe.generate_semantic(plan, cancelled=cancelled_fn)

                    # Update estimated final length once semantic tokens are complete
                    with self._lock:
                        self._state.estimated_audio_seconds = round(len(semantic.tokens) / 25.0, 1)

                    # Free 8-bit AR & KV cache before loading BF16 conditioning + NAR (~7.3 GB) on 16 GB Macs
                    if params.precision != "bf16" and getattr(pipe, "_ar", None) is not None:
                        pipe._ar = None
                        gc.collect()
                        mx.synchronize()
                        mx.clear_cache()

                    noise = initial_noise(len(semantic.tokens), request.seed)
                    nar_start = time.perf_counter()
                    latents = pipe.synthesize(semantic, cancelled=cancelled_fn, noise=noise)
                    nar_seconds = time.perf_counter() - nar_start

                    if cancelled_fn():
                        raise InterruptedError("Generation cancelled by user")

                    # Critical optimization for 16 GB Apple M1: release AR + NAR (~7.3 GB) before loading 48kHz FP32 VAE!
                    pipe._release_models()
                    gc.collect()
                    mx.clear_cache()

                    vae_start = time.perf_counter()
                    audio = pipe.decode(latents, cancelled=cancelled_fn)
                    vae_seconds = time.perf_counter() - vae_start

                    timing = {
                        "abc": plan.timing,
                        "semantic": semantic.timing,
                        "nar_seconds": nar_seconds,
                        "vae_seconds": vae_seconds,
                        "load": dict(pipe.load_timing),
                        "e2e_seconds": time.perf_counter() - t0,
                    }
                    result = SongResult(
                        audio,
                        48000,
                        semantic,
                        latents,
                        effective_cfg,
                        pipe.weights,
                        timing,
                        request_id,
                        noise,
                    )

            # Apply a smooth 1.5s cosine fade-out ONLY when generation hit max_tokens without MUSIC_END
            # so preview renders or capped tracks never end with an abrupt mid-waveform click.
            if getattr(result.semantic, "truncated", False) and len(result.audio) > 0:
                import numpy as np

                sr = int(result.sample_rate or 48000)
                fade_samples = min(int(sr * 1.5), len(result.audio) // 6)
                if fade_samples > 0:
                    curve = (0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_samples, dtype=np.float32))))[:, None]
                    faded = result.audio.copy()
                    faded[-fade_samples:] *= curve
                    result.audio = faded

            # Save artifacts outside GPUExecution context so disk I/O never fights the memory guard
            with self._lock:
                self._state.stage = "saving"
                self._state.stage_label = "Saving 48kHz lossless FLAC & ABC score..."
                self._state.overall_percent = 99.0
            self._emit("job", self.snapshot())

            self.outputs_dir.mkdir(parents=True, exist_ok=True)
            result.save_artifacts(destination)

            plat = (params.platform_tag or PLATFORM_TAG).strip().lower()
            rendered_seconds = round(len(result.audio) / float(result.sample_rate or 48000), 2)
            album_export = {"album_id": None, "track_stem": None, "album_track_id": None}
            if params.album_id:
                try:
                    album_export = _export_song_to_album(
                        flac_path=destination / "audio.flac",
                        score_path=destination / "score.abc",
                        params=params,
                        platform_tag=plat,
                        effective_precision=effective_precision,
                        audio_seconds=rendered_seconds,
                        truncated=result.truncated,
                        albums_dir=ALBUMS_DIR,
                    )
                except Exception:
                    album_export = {"album_id": None, "track_stem": None, "album_track_id": None}

            studio_meta = {
                "title": params.title.strip() or "Untitled Track",
                "platform": plat,
                "album_id": album_export.get("album_id"),
                "track_stem": album_export.get("track_stem"),
                "album_track_id": album_export.get("album_track_id"),
                "instrumental": bool(params.instrumental),
                "precision": effective_precision,
                "ode_steps": int(params.ode_steps),
                "max_tokens": int(params.max_tokens),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            (destination / "studio_meta.json").write_text(
                json.dumps(studio_meta, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            song_entry = get_song_detail(song_id, self.outputs_dir)
            return "completed", song_entry, album_export, None

        except InterruptedError:
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            return "cancelled", None, None, None

        except Exception as exc:
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            msg = str(exc)
            if isinstance(exc, MemoryError) or "memory" in msg.lower() or "swapping" in msg.lower() or "out of memory" in msg.lower():
                if BACKEND == "torch":
                    msg = (
                        f"{msg}. Tip for NVIDIA GPU on Windows: ensure System RAM has free headroom "
                        "(and NVIDIA Control Panel 'CUDA - Sysmem Fallback Policy' is not disabled), "
                        "or close other memory-heavy apps."
                    )
                else:
                    msg = (
                        f"{msg}. Tip for 16 GB Apple M1: close heavy browser tabs/apps, "
                        "use 8-bit precision, 8 ODE steps, and shorter max tokens (600–1200)."
                    )
            return "failed", None, None, msg

        finally:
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
