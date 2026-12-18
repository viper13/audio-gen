"""FastAPI server for YuE2 MLX Studio (Generation + Audio Analysis + SSE + Web UI)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Literal

os.environ.setdefault("MLX_ENABLE_TF32", "0")

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .albums import (
    build_counterpart_generation_payload,
    build_draft_track_generation_payload,
    build_release_counterpart_generation_payload,
    collect_missing_album_jobs,
    collect_missing_release_jobs,
    collect_truncated_album_jobs,
    delete_album_track,
    delete_entire_album,
    get_album_track_detail,
    get_release_track_detail,
    list_albums,
    list_artists,
    list_releases,
    move_entire_album,
    move_track_to_album,
    resolve_album_track_flac_path,
    resolve_album_track_path,
    resolve_artist_image_path,
    resolve_release_image_path,
    resolve_release_track_flac_path,
    resolve_release_track_path,
    update_album_review,
    update_release_review,
    update_release_track_review,
    update_track_review,
    wipe_album_track,
)
from .analyzer import (
    ALLOWED_AUDIO_EXTS,
    AnalysisManager,
    check_analysis_dependencies,
    convert_audio_to_mp3,
    create_analysis_archive,
    delete_analysis,
    get_analysis_detail,
    list_analyses,
    resolve_analysis_artifact_path,
)
from .config import (
    ALBUMS_DIR,
    ANALYSES_DIR,
    BACKEND,
    DEFAULT_MODEL_DIR,
    DEFAULT_STUDIO_PORT,
    DEFAULT_VAE_DIR,
    OUTPUTS_DIR,
    PLATFORM_LABELS,
    PLATFORM_TAG,
    STATIC_DIR,
    TMP_DIR,
    TRANSCRIPTS_DIR,
    get_system_status,
)
from .lyrics_transcriber import (
    ALLOWED_LANGUAGES,
    ALLOWED_MEDIA_EXTS,
    ALLOWED_SEPARATION_MODES,
    ALLOWED_WHISPER_MODELS,
    LyricsTranscriptionManager,
    check_lyrics_dependencies,
    delete_transcript,
    get_transcript_detail,
    list_transcripts,
    resolve_transcript_file_path,
    resolve_transcript_stem_path,
)
from .generator import (
    GenerateParams,
    GenerationManager,
    delete_song,
    get_song_detail,
    list_songs,
)
from .model_manager import ModelDownloadManager
from .presets import SONG_PRESETS, STYLE_TAG_GROUPS


class EventBroker:
    """Broadcasts thread-safe events from worker threads to async SSE clients."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[tuple[str, dict]]] = set()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, event_type: str, data: dict) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _enqueue() -> None:
            for q in list(self._subscribers):
                try:
                    q.put_nowait((event_type, data))
                except asyncio.QueueFull:
                    pass

        loop.call_soon_threadsafe(_enqueue)

    def subscribe(self) -> asyncio.Queue[tuple[str, dict]]:
        q: asyncio.Queue[tuple[str, dict]] = asyncio.Queue(maxsize=128)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, dict]]) -> None:
        self._subscribers.discard(q)


class GenerateRequest(BaseModel):
    title: str = Field(default="Untitled Track", max_length=120)
    style: str = Field(..., min_length=2, max_length=2000)
    lyrics: str = Field(default="", max_length=12000)
    cot: Literal["full", "melody", "off"] = "melody"
    precision: Literal["8bit", "bf16", "4bit", "fp8"] = "8bit"
    ode_steps: int = Field(default=8, ge=1, le=64)
    max_tokens: int = Field(default=12000, ge=200, le=15000)
    min_tokens: int = Field(default=200, ge=0, le=15000)
    seed: int | None = Field(default=None, ge=0, le=2**63 - 1)
    instrumental: bool = False
    abc: str | None = None
    temperature: float = Field(default=1.0, ge=0.0, le=2.5)
    top_p: float = Field(default=0.95, gt=0.0, le=1.0)
    top_k: int = Field(default=100, ge=1, le=500)
    repetition_penalty: float = Field(default=1.2, gt=0.0, le=3.0)
    cfg_scale: float | None = Field(default=None, ge=0.0, le=20.0)
    album_id: str | None = Field(default=None, max_length=120)
    track_stem: str | None = Field(default=None, max_length=160)


class CounterpartGenerateRequest(BaseModel):
    source_track_id: str = Field(..., min_length=1, max_length=200)
    precision: Literal["8bit", "bf16", "4bit", "fp8"] | None = None


class BatchGenerateMissingRequest(BaseModel):
    album_id: str | None = Field(default=None, max_length=120)
    precision: Literal["8bit", "bf16", "4bit", "fp8"] | None = None


class BatchRegenerateTruncatedRequest(BaseModel):
    album_id: str | None = Field(default=None, max_length=120)
    exclude_albums: list[str] = Field(default_factory=lambda: ["examples"])
    fresh_from_txt: bool = True
    max_tokens: int = Field(default=12000, ge=200, le=15000)
    precision: Literal["8bit", "bf16", "4bit", "fp8"] | None = None


class ReviewUpdateRequest(BaseModel):
    state: str | None = Field(default=None, max_length=40)
    notes: str | None = Field(default=None, max_length=4000)


class MoveTargetRequest(BaseModel):
    target_album: Literal["examples"]


class WipeTrackRequest(BaseModel):
    clear_notes: bool = True


class DraftTrackGenerateRequest(BaseModel):
    precision: Literal["8bit", "bf16", "4bit", "fp8"] | None = None


broker = EventBroker()
model_manager = ModelDownloadManager(
    model_dir=DEFAULT_MODEL_DIR,
    vae_dir=DEFAULT_VAE_DIR,
    on_change=lambda snap: broker.publish("models", snap),
)
gen_manager = GenerationManager(
    model_dir=DEFAULT_MODEL_DIR,
    vae_dir=DEFAULT_VAE_DIR,
    outputs_dir=OUTPUTS_DIR,
    on_event=lambda etype, data: broker.publish(etype, data),
)
analysis_manager = AnalysisManager(
    analyses_dir=ANALYSES_DIR,
    on_event=lambda etype, data: broker.publish(etype, data),
)
lyrics_manager = LyricsTranscriptionManager(
    transcripts_dir=TRANSCRIPTS_DIR,
    on_event=lambda etype, data: broker.publish(etype, data),
)


def _enable_macos_dataless_materialization() -> None:
    """Allow launchd-managed processes on macOS to materialize cloud-backed (Google Drive / iCloud) dataless files."""
    if sys.platform != "darwin":
        return
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        # <sys/resource.h>: IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES=3, IOPOL_SCOPE_PROCESS=0, ON=2
        rc = libc.setiopolicy_np(3, 0, 2)
        if rc == 0:
            print("[studio] Enabled macOS VFS dataless file materialization (IOPOL_MATERIALIZE_DATALESS_FILES_ON)")
        else:
            print(f"[studio] Warning: setiopolicy_np(MATERIALIZE_DATALESS_FILES_ON) returned {rc}", file=sys.stderr)
    except Exception as exc:
        print(f"[studio] Warning: could not set macOS dataless materialization policy: {exc}", file=sys.stderr)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _enable_macos_dataless_materialization()
    broker.attach_loop(asyncio.get_running_loop())
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    ANALYSES_DIR.mkdir(parents=True, exist_ok=True)
    TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="YuE2 MLX Studio", version="1.2.0", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class _NoCacheUIAssetsMiddleware:
    """Pure ASGI middleware to disable caching on `/` and `/static/*` without wrapping FileResponse streams."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path != "/" and not path.startswith("/static/"):
            await self.app(scope, receive, send)
            return

        async def send_with_no_cache(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in (message.get("headers") or [])
                    if k.lower() not in (b"cache-control", b"pragma", b"expires")
                ]
                headers.extend(
                    [
                        (b"cache-control", b"no-cache, no-store, must-revalidate"),
                        (b"pragma", b"no-cache"),
                        (b"expires", b"0"),
                    ]
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_no_cache)


app.add_middleware(_NoCacheUIAssetsMiddleware)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/api/system")
async def api_system() -> dict:
    status = get_system_status()
    status["analysis"] = check_analysis_dependencies()
    status["lyrics"] = check_lyrics_dependencies()
    return status


@app.get("/api/presets")
async def api_presets() -> dict:
    return {"tag_groups": STYLE_TAG_GROUPS, "presets": SONG_PRESETS}


@app.get("/api/models")
async def api_models() -> dict:
    return model_manager.snapshot()


@app.post("/api/models/download")
async def api_models_download() -> dict:
    return model_manager.start_download()


# --- Generation Endpoints ---
@app.get("/api/jobs/current")
async def api_job_current() -> dict:
    return gen_manager.snapshot()


@app.post("/api/generate")
async def api_generate(req: GenerateRequest) -> dict:
    if analysis_manager.is_running() or lyrics_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis or lyrics transcription job is currently using the GPU. Wait for it to finish or cancel it first.",
        )
    if not req.instrumental and not req.lyrics.strip():
        raise HTTPException(
            status_code=400,
            detail="Please enter song lyrics or enable Instrumental mode.",
        )
    params = GenerateParams(
        title=req.title,
        style=req.style,
        lyrics=req.lyrics,
        cot=req.cot,
        precision=req.precision,
        ode_steps=req.ode_steps,
        max_tokens=req.max_tokens,
        min_tokens=min(req.min_tokens, req.max_tokens),
        seed=req.seed,
        instrumental=req.instrumental,
        abc=req.abc,
        temperature=req.temperature,
        top_p=req.top_p,
        top_k=req.top_k,
        repetition_penalty=req.repetition_penalty,
        cfg_scale=req.cfg_scale,
        album_id=req.album_id,
        track_stem=req.track_stem,
    )
    try:
        return gen_manager.start(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/jobs/cancel")
async def api_job_cancel() -> dict:
    return gen_manager.cancel(mode="all")


@app.post("/api/jobs/skip")
async def api_job_skip() -> dict:
    return gen_manager.skip_current()


@app.get("/api/albums")
async def api_albums() -> dict:
    albums = list_albums(ALBUMS_DIR)
    total_tracks = sum(a["track_count"] for a in albums)
    total_missing = sum(a.get("missing_for_host_count", 0) for a in albums)
    return {
        "albums": albums,
        "total_tracks": total_tracks,
        "total_missing_for_host": total_missing,
        "platform_tag": PLATFORM_TAG,
    }


# --- Releases & Artist Assets Endpoints ---
@app.get("/api/releases")
async def api_releases() -> dict:
    releases = list_releases(ALBUMS_DIR)
    artists = list_artists(ALBUMS_DIR)
    total_tracks = sum(r["track_count"] for r in releases)
    total_missing = sum(r.get("missing_for_host_count", 0) for r in releases)
    return {
        "releases": releases,
        "artists": artists,
        "total_tracks": total_tracks,
        "total_missing_for_host": total_missing,
        "platform_tag": PLATFORM_TAG,
    }


@app.get("/api/artists/{artist_slug}/image/{filename}")
async def api_artist_image(artist_slug: str, filename: str, download: int = 0) -> FileResponse:
    resolved = resolve_artist_image_path(artist_slug, filename, ALBUMS_DIR)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Artist image not found")
    img_path, media_type = resolved
    if download:
        return FileResponse(img_path, media_type=media_type, filename=img_path.name)
    return FileResponse(
        img_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/api/releases/{release_id}/image/{filename}")
async def api_release_image(release_id: str, filename: str, download: int = 0) -> FileResponse:
    resolved = resolve_release_image_path(release_id, filename, ALBUMS_DIR)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Release image not found")
    img_path, media_type = resolved
    if download:
        return FileResponse(img_path, media_type=media_type, filename=img_path.name)
    return FileResponse(
        img_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/api/releases/{release_id}/tracks/{track_id}")
async def api_release_track_detail(release_id: str, track_id: str) -> dict:
    detail = get_release_track_detail(release_id, track_id, ALBUMS_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Release track not found")
    return detail


@app.get("/api/releases/{release_id}/tracks/{track_id}/audio")
async def api_release_track_audio(
    release_id: str,
    track_id: str,
    download_name: str | None = None,
) -> FileResponse:
    resolved = resolve_release_track_path(release_id, track_id, ALBUMS_DIR)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Release audio not found")
    audio_path, media_type = resolved
    fname = f"{release_id}-{audio_path.name}"
    if download_name:
        clean_dl = "".join(c for c in download_name.strip() if c not in '\\/:*?"<>|\r\n')[:160].strip()
        if clean_dl:
            ext = audio_path.suffix.lower()
            fname = clean_dl if clean_dl.lower().endswith(ext) else f"{clean_dl}{ext}"
    disp = "attachment" if download_name else "inline"
    return FileResponse(audio_path, media_type=media_type, filename=fname, content_disposition_type=disp)


@app.get("/api/releases/{release_id}/tracks/{track_id}/flac")
async def api_release_track_flac(
    release_id: str,
    track_id: str,
    download_name: str | None = None,
) -> FileResponse:
    flac_path = resolve_release_track_flac_path(release_id, track_id, ALBUMS_DIR, OUTPUTS_DIR)
    if flac_path is None or not flac_path.is_file():
        raise HTTPException(status_code=404, detail="Lossless FLAC master not found for this track")
    fname = f"{release_id}-{Path(track_id).stem}.flac"
    if download_name:
        clean_dl = "".join(c for c in download_name.strip() if c not in '\\/:*?"<>|\r\n')[:160].strip()
        if clean_dl:
            fname = clean_dl if clean_dl.lower().endswith(".flac") else f"{clean_dl}.flac"
    disp = "attachment" if download_name else "inline"
    return FileResponse(flac_path, media_type="audio/flac", filename=fname, content_disposition_type=disp)


@app.patch("/api/releases/{release_id}/review")
async def api_update_release_review(release_id: str, req: ReviewUpdateRequest) -> dict:
    try:
        updated = update_release_review(
            release_id,
            state=req.state,
            notes=req.notes,
            albums_dir=ALBUMS_DIR,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Release not found")
    broker.publish("releases_updated", updated)
    return updated


@app.patch("/api/releases/{release_id}/tracks/{review_key}/review")
async def api_update_release_track_review(
    release_id: str,
    review_key: str,
    req: ReviewUpdateRequest,
) -> dict:
    try:
        updated = update_release_track_review(
            release_id,
            review_key,
            state=req.state,
            notes=req.notes,
            albums_dir=ALBUMS_DIR,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Release or track key not found")
    broker.publish("releases_updated", updated)
    return updated


@app.post("/api/releases/{release_id}/generate-counterpart")
async def api_release_generate_counterpart(release_id: str, req: CounterpartGenerateRequest) -> dict:
    if analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis job is currently using the GPU. Wait for it to finish or cancel it first.",
        )
    payload = build_release_counterpart_generation_payload(release_id, req.source_track_id, ALBUMS_DIR)
    if payload is None:
        raise HTTPException(status_code=404, detail="Source platform track not found")

    source_plat = payload.get("source_platform")
    target_plat = PLATFORM_TAG
    if source_plat == target_plat:
        target_other = "mac" if source_plat == "win" else "win"
        other_label = PLATFORM_LABELS.get(target_other, target_other.upper())
        raise HTTPException(
            status_code=400,
            detail=(
                f"This track is already a {PLATFORM_LABELS.get(source_plat, str(source_plat))} output. "
                f"Start YuE2 Studio on {other_label} to generate the _{target_other} version."
            ),
        )
    if not payload["style"]:
        raise HTTPException(status_code=400, detail="Source track has no style prompt metadata to generate from.")
    if not payload["instrumental"] and not payload["lyrics"].strip():
        raise HTTPException(status_code=400, detail="Source track has no lyrics metadata to generate from.")

    valid_torch = {"bf16", "fp8"}
    valid_mlx = {"8bit", "bf16", "4bit"}
    if BACKEND == "torch":
        precision = req.precision if req.precision in valid_torch else "bf16"
    else:
        precision = req.precision if req.precision in valid_mlx else "8bit"

    params = GenerateParams(
        title=payload["title"],
        style=payload["style"],
        lyrics=payload["lyrics"],
        cot=payload["cot"],
        precision=precision,
        ode_steps=payload["ode_steps"],
        max_tokens=payload["max_tokens"],
        min_tokens=payload["min_tokens"],
        seed=payload["seed"],
        instrumental=payload["instrumental"],
        abc=payload["abc"],
        temperature=payload["temperature"],
        top_p=payload["top_p"],
        top_k=payload["top_k"],
        repetition_penalty=payload["repetition_penalty"],
        cfg_scale=payload["cfg_scale"],
        album_id=payload["album_id"],
        track_stem=payload["track_stem"],
        platform_tag=target_plat,
    )
    try:
        job = gen_manager.start(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "job": job,
        "counterpart": {
            "album_id": payload["album_id"],
            "release_id": release_id,
            "track_stem": payload["track_stem"],
            "source_platform": source_plat,
            "target_platform": target_plat,
            "used_abc": payload["used_abc"],
            "used_sidecar": payload["used_sidecar"],
            "title": payload["title"],
            "style": payload["style"],
            "lyrics": payload["lyrics"],
            "cot": payload["cot"],
            "ode_steps": payload["ode_steps"],
            "max_tokens": payload["max_tokens"],
            "seed": params.seed,
            "instrumental": payload["instrumental"],
            "abc": payload["abc"],
            "precision": precision,
        },
    }


@app.post("/api/albums/generate-missing")
async def api_albums_generate_missing(req: BatchGenerateMissingRequest) -> dict:
    if analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis job is currently using the GPU. Wait for it to finish or cancel it first.",
        )

    jobs = collect_missing_album_jobs(
        albums_dir=ALBUMS_DIR,
        album_id=req.album_id or None,
        target_platform=PLATFORM_TAG,
    )
    if not jobs:
        scope = f"album '{req.album_id}'" if req.album_id else "all albums"
        raise HTTPException(
            status_code=400,
            detail=f"All tracks in {scope} are already generated for _{PLATFORM_TAG}.",
        )

    valid_torch = {"bf16", "fp8"}
    valid_mlx = {"8bit", "bf16", "4bit"}
    if BACKEND == "torch":
        precision = req.precision if req.precision in valid_torch else "bf16"
    else:
        precision = req.precision if req.precision in valid_mlx else "8bit"

    queue_items = []
    for j in jobs:
        p = GenerateParams(
            title=j["title"],
            style=j["style"],
            lyrics=j["lyrics"],
            cot=j["cot"],
            precision=precision,
            ode_steps=j["ode_steps"],
            max_tokens=j["max_tokens"],
            min_tokens=j["min_tokens"],
            seed=j["seed"],
            instrumental=j["instrumental"],
            abc=j["abc"],
            temperature=j["temperature"],
            top_p=j["top_p"],
            top_k=j["top_k"],
            repetition_penalty=j["repetition_penalty"],
            cfg_scale=j["cfg_scale"],
            album_id=j["album_id"],
            track_stem=j["track_stem"],
            platform_tag=PLATFORM_TAG,
        )
        queue_items.append(
            {
                "params": p,
                "album_title": j["album_title"],
                "mode": j["mode"],
            }
        )

    try:
        snap = gen_manager.start_batch(queue_items, album_filter=req.album_id or None)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "job": snap,
        "queued_count": len(queue_items),
        "platform": PLATFORM_TAG,
        "album_id": req.album_id or None,
        "tracks": [
            {
                "album_id": j["album_id"],
                "album_title": j["album_title"],
                "track_stem": j["track_stem"],
                "title": j["title"],
                "mode": j["mode"],
            }
            for j in jobs
        ],
    }


@app.post("/api/albums/regenerate-truncated")
async def api_albums_regenerate_truncated(req: BatchRegenerateTruncatedRequest) -> dict:
    if analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis job is currently using the GPU. Wait for it to finish or cancel it first.",
        )

    jobs = collect_truncated_album_jobs(
        albums_dir=ALBUMS_DIR,
        album_id=req.album_id or None,
        exclude_albums=req.exclude_albums,
        target_platform=PLATFORM_TAG,
        fresh_from_txt=req.fresh_from_txt,
        max_tokens=req.max_tokens,
    )
    if not jobs:
        scope = f"album '{req.album_id}'" if req.album_id else "selected albums"
        raise HTTPException(
            status_code=400,
            detail=f"No truncated _{PLATFORM_TAG} tracks found in {scope}.",
        )

    valid_torch = {"bf16", "fp8"}
    valid_mlx = {"8bit", "bf16", "4bit"}
    if BACKEND == "torch":
        precision = req.precision if req.precision in valid_torch else "bf16"
    else:
        precision = req.precision if req.precision in valid_mlx else "8bit"

    queue_items = [
        {
            "params": GenerateParams(
                title=j["title"],
                style=j["style"],
                lyrics=j["lyrics"],
                cot=j["cot"],
                precision=precision,
                ode_steps=j["ode_steps"],
                max_tokens=j["max_tokens"],
                min_tokens=j["min_tokens"],
                seed=j["seed"],
                instrumental=j["instrumental"],
                abc=j["abc"],
                temperature=j["temperature"],
                top_p=j["top_p"],
                top_k=j["top_k"],
                repetition_penalty=j["repetition_penalty"],
                cfg_scale=j["cfg_scale"],
                album_id=j["album_id"],
                track_stem=j["track_stem"],
                platform_tag=PLATFORM_TAG,
            ),
            "album_title": j["album_title"],
            "mode": j["mode"],
        }
        for j in jobs
    ]

    try:
        snap = gen_manager.start_batch(queue_items, album_filter=req.album_id or None)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "job": snap,
        "queued_count": len(queue_items),
        "platform": PLATFORM_TAG,
        "album_id": req.album_id or None,
        "excluded_albums": req.exclude_albums,
        "fresh_from_txt": req.fresh_from_txt,
        "max_tokens": req.max_tokens,
        "tracks": [
            {
                "album_id": j["album_id"],
                "album_title": j["album_title"],
                "track_stem": j["track_stem"],
                "title": j["title"],
                "mode": j["mode"],
            }
            for j in jobs
        ],
    }


@app.get("/api/albums/{album_id}/tracks/{track_id}")
async def api_album_track_detail(album_id: str, track_id: str) -> dict:
    detail = get_album_track_detail(album_id, track_id, ALBUMS_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Album track not found")
    return detail


@app.patch("/api/albums/{album_id}/review")
async def api_update_album_review(album_id: str, req: ReviewUpdateRequest) -> dict:
    try:
        updated = update_album_review(
            album_id,
            state=req.state,
            notes=req.notes,
            albums_dir=ALBUMS_DIR,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Album not found")
    broker.publish("albums_updated", updated)
    return updated


@app.patch("/api/albums/{album_id}/tracks/{review_key}/review")
async def api_update_track_review(album_id: str, review_key: str, req: ReviewUpdateRequest) -> dict:
    try:
        updated = update_track_review(
            album_id,
            review_key,
            state=req.state,
            notes=req.notes,
            albums_dir=ALBUMS_DIR,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Album or track key not found")
    broker.publish("albums_updated", updated)
    return updated


def _guard_active_generation_target(album_id: str, track_key: str | None = None) -> None:
    if not gen_manager.is_running():
        return
    snap = gen_manager.snapshot()
    active_alb = (snap.get("params") or {}).get("album_id")
    active_stem = (snap.get("params") or {}).get("track_stem")
    if active_alb == album_id and (track_key is None or active_stem == track_key):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot move or delete '{album_id}' while a track in it is actively generating.",
        )


@app.post("/api/albums/{album_id}/move")
async def api_move_album(album_id: str, req: MoveTargetRequest) -> dict:
    _guard_active_generation_target(album_id)
    try:
        res = move_entire_album(album_id, req.target_album, albums_dir=ALBUMS_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail="Album not found")
    broker.publish("albums_updated", res)
    return res


@app.delete("/api/albums/{album_id}")
async def api_delete_album(album_id: str) -> dict:
    _guard_active_generation_target(album_id)
    res = delete_entire_album(album_id, albums_dir=ALBUMS_DIR)
    if res is None:
        raise HTTPException(status_code=404, detail="Album not found")
    broker.publish("albums_updated", res)
    return res


@app.post("/api/albums/{album_id}/tracks/{track_key}/move")
async def api_move_album_track(album_id: str, track_key: str, req: MoveTargetRequest) -> dict:
    _guard_active_generation_target(album_id, track_key)
    try:
        res = move_track_to_album(album_id, track_key, req.target_album, albums_dir=ALBUMS_DIR)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail="Album or track not found")
    broker.publish("albums_updated", res)
    return res


@app.post("/api/albums/{album_id}/tracks/{track_key}/wipe")
async def api_wipe_album_track(
    album_id: str,
    track_key: str,
    req: WipeTrackRequest | None = None,
) -> dict:
    _guard_active_generation_target(album_id, track_key)
    clear_notes = True if req is None else bool(req.clear_notes)
    try:
        res = wipe_album_track(
            album_id,
            track_key,
            clear_notes=clear_notes,
            albums_dir=ALBUMS_DIR,
            outputs_dir=OUTPUTS_DIR,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if res is None:
        raise HTTPException(status_code=404, detail="Album or track not found")
    broker.publish("albums_updated", res)
    if res.get("wiped_outputs"):
        broker.publish("songs_updated", {"wiped": res["wiped_outputs"]})
    return res


@app.post("/api/albums/{album_id}/tracks/{track_key}/generate")
async def api_generate_album_draft_track(
    album_id: str,
    track_key: str,
    req: DraftTrackGenerateRequest | None = None,
) -> dict:
    if analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis job is currently using the GPU. Wait for it to finish or cancel it first.",
        )
    try:
        job_spec = build_draft_track_generation_payload(
            album_id,
            track_key,
            albums_dir=ALBUMS_DIR,
            target_platform=PLATFORM_TAG,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if job_spec is None:
        raise HTTPException(status_code=404, detail="Ungenerated album track prompt not found")

    req_prec = req.precision if req is not None else None
    valid_torch = {"bf16", "fp8"}
    valid_mlx = {"8bit", "bf16", "4bit"}
    if BACKEND == "torch":
        precision = req_prec if req_prec in valid_torch else "bf16"
    else:
        precision = req_prec if req_prec in valid_mlx else "8bit"

    params = GenerateParams(
        title=job_spec["title"],
        style=job_spec["style"],
        lyrics=job_spec["lyrics"],
        cot=job_spec["cot"],
        precision=precision,
        ode_steps=job_spec["ode_steps"],
        max_tokens=job_spec["max_tokens"],
        min_tokens=job_spec["min_tokens"],
        seed=job_spec["seed"],
        instrumental=job_spec["instrumental"],
        abc=job_spec["abc"],
        temperature=job_spec["temperature"],
        top_p=job_spec["top_p"],
        top_k=job_spec["top_k"],
        repetition_penalty=job_spec["repetition_penalty"],
        cfg_scale=job_spec["cfg_scale"],
        album_id=job_spec["album_id"],
        track_stem=job_spec["track_stem"],
        platform_tag=PLATFORM_TAG,
    )
    try:
        snap = gen_manager.start(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "job": snap,
        "track": {
            "album_id": job_spec["album_id"],
            "album_title": job_spec["album_title"],
            "track_stem": job_spec["track_stem"],
            "title": job_spec["title"],
            "style": job_spec["style"],
            "lyrics": job_spec["lyrics"],
            "cot": job_spec["cot"],
            "ode_steps": job_spec["ode_steps"],
            "max_tokens": job_spec["max_tokens"],
            "seed": params.seed,
            "instrumental": job_spec["instrumental"],
            "abc": job_spec["abc"],
            "precision": precision,
            "platform": PLATFORM_TAG,
            "mode": job_spec["mode"],
        },
    }


@app.delete("/api/albums/{album_id}/tracks/{track_key}")
async def api_delete_album_track(album_id: str, track_key: str) -> dict:
    _guard_active_generation_target(album_id, track_key)
    res = delete_album_track(album_id, track_key, albums_dir=ALBUMS_DIR)
    if res is None:
        raise HTTPException(status_code=404, detail="Album or track not found")
    broker.publish("albums_updated", res)
    return res


@app.get("/api/albums/{album_id}/tracks/{track_id}/audio")
async def api_album_track_audio(album_id: str, track_id: str) -> FileResponse:
    resolved = resolve_album_track_path(album_id, track_id, ALBUMS_DIR)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Album audio not found")
    audio_path, media_type = resolved
    return FileResponse(
        audio_path,
        media_type=media_type,
        filename=f"{album_id}-{audio_path.name}",
        content_disposition_type="inline",
    )


@app.get("/api/albums/{album_id}/tracks/{track_id}/flac")
async def api_album_track_flac(
    album_id: str,
    track_id: str,
    download_name: str | None = None,
) -> FileResponse:
    flac_path = resolve_album_track_flac_path(album_id, track_id, ALBUMS_DIR, OUTPUTS_DIR)
    if flac_path is None or not flac_path.is_file():
        raise HTTPException(status_code=404, detail="Lossless FLAC master not found for this track")
    fname = f"{album_id}-{Path(track_id).stem}.flac"
    if download_name:
        clean_dl = "".join(c for c in download_name.strip() if c not in '\\/:*?"<>|\r\n')[:160].strip()
        if clean_dl:
            fname = clean_dl if clean_dl.lower().endswith(".flac") else f"{clean_dl}.flac"
    disp = "attachment" if download_name else "inline"
    return FileResponse(flac_path, media_type="audio/flac", filename=fname, content_disposition_type=disp)


@app.post("/api/albums/{album_id}/generate-counterpart")
async def api_album_generate_counterpart(album_id: str, req: CounterpartGenerateRequest) -> dict:
    if analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="An audio analysis job is currently using the GPU. Wait for it to finish or cancel it first.",
        )

    payload = build_counterpart_generation_payload(album_id, req.source_track_id, ALBUMS_DIR)
    if payload is None:
        raise HTTPException(status_code=404, detail="Source platform track not found")

    source_plat = payload.get("source_platform")
    target_plat = PLATFORM_TAG
    if source_plat == target_plat:
        target_other = "mac" if source_plat == "win" else "win"
        other_label = PLATFORM_LABELS.get(target_other, target_other.upper())
        raise HTTPException(
            status_code=400,
            detail=(
                f"This track is already a {PLATFORM_LABELS.get(source_plat, str(source_plat))} output. "
                f"Start YuE2 Studio on {other_label} to generate the _{target_other} version."
            ),
        )

    if not payload["style"]:
        raise HTTPException(status_code=400, detail="Source track has no style prompt metadata to generate from.")
    if not payload["instrumental"] and not payload["lyrics"].strip():
        raise HTTPException(status_code=400, detail="Source track has no lyrics metadata to generate from.")

    valid_torch = {"bf16", "fp8"}
    valid_mlx = {"8bit", "bf16", "4bit"}
    if BACKEND == "torch":
        precision = req.precision if req.precision in valid_torch else "bf16"
    else:
        precision = req.precision if req.precision in valid_mlx else "8bit"

    params = GenerateParams(
        title=payload["title"],
        style=payload["style"],
        lyrics=payload["lyrics"],
        cot=payload["cot"],
        precision=precision,
        ode_steps=payload["ode_steps"],
        max_tokens=payload["max_tokens"],
        min_tokens=payload["min_tokens"],
        seed=payload["seed"],
        instrumental=payload["instrumental"],
        abc=payload["abc"],
        temperature=payload["temperature"],
        top_p=payload["top_p"],
        top_k=payload["top_k"],
        repetition_penalty=payload["repetition_penalty"],
        cfg_scale=payload["cfg_scale"],
        album_id=payload["album_id"],
        track_stem=payload["track_stem"],
        platform_tag=target_plat,
    )
    try:
        job = gen_manager.start(params)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "job": job,
        "counterpart": {
            "album_id": payload["album_id"],
            "track_stem": payload["track_stem"],
            "source_platform": source_plat,
            "target_platform": target_plat,
            "used_abc": payload["used_abc"],
            "used_sidecar": payload["used_sidecar"],
            "title": payload["title"],
            "style": payload["style"],
            "lyrics": payload["lyrics"],
            "cot": payload["cot"],
            "ode_steps": payload["ode_steps"],
            "max_tokens": payload["max_tokens"],
            "seed": params.seed,
            "instrumental": payload["instrumental"],
            "abc": payload["abc"],
            "precision": precision,
        },
    }


@app.get("/api/songs")
async def api_songs() -> dict:
    return {"songs": list_songs(OUTPUTS_DIR)}


@app.get("/api/songs/{song_id}")
async def api_song_detail(song_id: str) -> dict:
    detail = get_song_detail(song_id, OUTPUTS_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Song not found")
    return detail


@app.get("/api/songs/{song_id}/audio")
async def api_song_audio(song_id: str) -> FileResponse:
    detail = get_song_detail(song_id, OUTPUTS_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Song not found")
    audio_path = OUTPUTS_DIR / song_id / "audio.flac"
    return FileResponse(audio_path, media_type="audio/flac", filename=f"{song_id}.flac")


@app.delete("/api/songs/{song_id}")
async def api_song_delete(song_id: str) -> dict:
    if not delete_song(song_id, OUTPUTS_DIR):
        raise HTTPException(status_code=404, detail="Song not found")
    broker.publish("songs_updated", {"deleted": song_id})
    return {"deleted": song_id}


# --- Audio Analysis & Transcription Endpoints ---
@app.get("/api/analyses")
async def api_analyses() -> dict:
    return {"analyses": list_analyses(ANALYSES_DIR)}


@app.get("/api/analyses/job")
async def api_analysis_job() -> dict:
    return analysis_manager.snapshot()


@app.post("/api/analyses/cancel")
async def api_analysis_cancel() -> dict:
    return analysis_manager.cancel()


@app.post("/api/analyses/upload")
async def api_analysis_upload(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    task: str = Form(default="full"),
    max_seconds: str = Form(default=""),
) -> dict:
    if gen_manager.is_running() or lyrics_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="Another GPU job (generation or lyrics transcription) is currently running. Wait for it to finish or cancel it first.",
        )
    if task not in {"full", "melody-full", "melody-vocal"}:
        raise HTTPException(status_code=400, detail="Invalid analysis task")

    filename = file.filename or "audio.mp3"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio format {ext!r}. Use MP3, WAV, FLAC, M4A, AAC, OGG, OPUS, WEBM, or WEBA.",
        )

    parsed_max: float | None = None
    if max_seconds.strip():
        try:
            parsed_max = float(max_seconds.strip())
            if parsed_max <= 0:
                parsed_max = None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="max_seconds must be a positive number") from exc

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix="yue2-upload-", suffix=ext, dir=str(TMP_DIR))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        return analysis_manager.start(
            source_path=tmp_path,
            original_filename=filename,
            title=title.strip() or Path(filename).stem,
            task=task,
            max_seconds=parsed_max,
        )
    except RuntimeError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/analyses/convert-mp3")
async def api_analysis_convert_mp3(
    file: UploadFile = File(...),
    bitrate: str = Form(default="320k"),
) -> FileResponse:
    filename = file.filename or "audio.weba"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio format {ext!r}. Use WEBA, WEBM, OPUS, OGG, WAV, FLAC, M4A, AAC, or MP3.",
        )
    if bitrate not in {"192k", "256k", "320k"}:
        bitrate = "320k"

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    in_fd, in_name = tempfile.mkstemp(prefix="yue2-conv-in-", suffix=ext or ".audio", dir=str(TMP_DIR))
    out_fd, out_name = tempfile.mkstemp(prefix="yue2-conv-out-", suffix=".mp3", dir=str(TMP_DIR))
    os.close(out_fd)
    in_path = Path(in_name)
    out_path = Path(out_name)
    try:
        with os.fdopen(in_fd, "wb") as out_fh:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                out_fh.write(chunk)
        await asyncio.to_thread(
            convert_audio_to_mp3,
            in_path,
            out_path,
            bitrate=bitrate,
            sample_rate=48000,
        )
    except RuntimeError as exc:
        out_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        out_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    finally:
        in_path.unlink(missing_ok=True)

    clean_stem = "".join(c for c in (Path(filename).stem or "converted") if c not in '\\/:*?"<>|\r\n').strip() or "converted"
    return FileResponse(
        out_path,
        media_type="audio/mpeg",
        filename=f"{clean_stem}.mp3",
        background=BackgroundTask(lambda p=out_path: p.unlink(missing_ok=True)),
    )


@app.get("/api/analyses/{analysis_id}")
async def api_analysis_detail(analysis_id: str) -> dict:
    detail = get_analysis_detail(analysis_id, ANALYSES_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Analysis not found")
    return detail


@app.get("/api/analyses/{analysis_id}/audio")
async def api_analysis_audio(analysis_id: str) -> FileResponse:
    detail = get_analysis_detail(analysis_id, ANALYSES_DIR)
    if detail is None or not detail.get("has_source_audio") or not detail.get("source_audio_file"):
        raise HTTPException(status_code=404, detail="Source audio not found")
    audio_path = resolve_analysis_artifact_path(analysis_id, detail["source_audio_file"], ANALYSES_DIR)
    if audio_path is None:
        raise HTTPException(status_code=404, detail="Source audio not found")
    return FileResponse(
        audio_path,
        filename=detail.get("download_filename") or detail.get("source_filename") or audio_path.name,
    )


@app.get("/api/analyses/{analysis_id}/archive")
async def api_analysis_archive(analysis_id: str) -> FileResponse:
    archived = create_analysis_archive(analysis_id, ANALYSES_DIR, TMP_DIR)
    if archived is None:
        raise HTTPException(status_code=404, detail="Analysis record not found")
    zip_path, download_name = archived
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=download_name,
        background=BackgroundTask(lambda p=zip_path: p.unlink(missing_ok=True)),
    )


@app.get("/api/analyses/{analysis_id}/file/{filename:path}")
async def api_analysis_file(analysis_id: str, filename: str) -> FileResponse:
    path = resolve_analysis_artifact_path(analysis_id, filename, ANALYSES_DIR)
    if path is None:
        raise HTTPException(status_code=404, detail="Artifact not available for this analysis")
    safe_flat = filename.replace("/", "-")
    dl_name = f"{analysis_id}-{safe_flat}"
    suffix = path.suffix.lower()
    if suffix == ".mid":
        return FileResponse(path, media_type="audio/midi", filename=dl_name)
    if suffix == ".json":
        return FileResponse(path, media_type="application/json; charset=utf-8", filename=dl_name)
    if suffix == ".md":
        return FileResponse(path, media_type="text/markdown; charset=utf-8", filename=dl_name)
    if suffix in {".abc", ".lab", ".tsv", ".txt"}:
        return FileResponse(path, media_type="text/plain; charset=utf-8", filename=dl_name)
    return FileResponse(path, filename=dl_name)


@app.delete("/api/analyses/{analysis_id}")
async def api_analysis_delete(analysis_id: str) -> dict:
    if not delete_analysis(analysis_id, ANALYSES_DIR):
        raise HTTPException(status_code=404, detail="Analysis not found")
    broker.publish("analyses_updated", {"deleted": analysis_id})
    return {"deleted": analysis_id}


# --- Music Lyrics & Backing Vocal Transcription Endpoints ---
@app.get("/api/lyrics")
async def api_lyrics_list() -> dict:
    return {"transcripts": list_transcripts(TRANSCRIPTS_DIR)}


@app.get("/api/lyrics/job")
async def api_lyrics_job() -> dict:
    return lyrics_manager.snapshot()


@app.post("/api/lyrics/cancel")
async def api_lyrics_cancel() -> dict:
    return lyrics_manager.cancel()


@app.post("/api/lyrics/upload")
async def api_lyrics_upload(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    language: str = Form(default="auto"),
    whisper_model: str = Form(default="large-v3-turbo"),
    separation_mode: str = Form(default="lead_backing"),
    max_seconds: str = Form(default=""),
) -> dict:
    if gen_manager.is_running() or analysis_manager.is_running():
        raise HTTPException(
            status_code=409,
            detail="Another GPU job (song generation or music analysis) is currently running. Wait for it to finish or cancel it first.",
        )
    if language not in ALLOWED_LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language {language!r}")
    if whisper_model not in ALLOWED_WHISPER_MODELS:
        raise HTTPException(status_code=400, detail=f"Unsupported whisper_model {whisper_model!r}")
    if separation_mode not in ALLOWED_SEPARATION_MODES:
        raise HTTPException(status_code=400, detail=f"Unsupported separation_mode {separation_mode!r}")

    filename = file.filename or "video.mp4"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_MEDIA_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported media format {ext!r}. Use MP4, MKV, MOV, WEBM, MP3, WAV, FLAC, M4A, AAC, OGG, or OPUS.",
        )

    parsed_max: float | None = None
    if max_seconds.strip():
        try:
            parsed_max = float(max_seconds.strip())
            if parsed_max <= 0:
                parsed_max = None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="max_seconds must be a positive number") from exc

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix="yue2-lyrics-upload-", suffix=ext, dir=str(TMP_DIR))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        return lyrics_manager.start(
            source_path=tmp_path,
            original_filename=filename,
            title=title.strip() or Path(filename).stem,
            language=language,
            whisper_model=whisper_model,
            separation_mode=separation_mode,
            max_seconds=parsed_max,
        )
    except RuntimeError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/lyrics/{transcript_id}")
async def api_lyrics_detail(transcript_id: str) -> dict:
    detail = get_transcript_detail(transcript_id, TRANSCRIPTS_DIR)
    if detail is None:
        raise HTTPException(status_code=404, detail="Transcript not found")
    return detail


@app.get("/api/lyrics/{transcript_id}/stem/{stem}")
async def api_lyrics_stem(transcript_id: str, stem: str) -> FileResponse:
    path = resolve_transcript_stem_path(transcript_id, stem, TRANSCRIPTS_DIR)
    if path is None:
        raise HTTPException(status_code=404, detail="Audio stem not found")
    return FileResponse(path, media_type="audio/mpeg", filename=f"{transcript_id}-{stem}.mp3")


@app.get("/api/lyrics/{transcript_id}/file/{filename}")
async def api_lyrics_file(transcript_id: str, filename: str) -> FileResponse:
    path = resolve_transcript_file_path(transcript_id, filename, TRANSCRIPTS_DIR)
    if path is None:
        raise HTTPException(status_code=404, detail="Transcript file not found")
    dl_name = f"{transcript_id}-{filename}"
    if filename.endswith(".json"):
        return FileResponse(path, media_type="application/json; charset=utf-8", filename=dl_name)
    return FileResponse(path, media_type="text/plain; charset=utf-8", filename=dl_name)


@app.delete("/api/lyrics/{transcript_id}")
async def api_lyrics_delete(transcript_id: str) -> dict:
    if not delete_transcript(transcript_id, TRANSCRIPTS_DIR):
        raise HTTPException(status_code=404, detail="Transcript not found")
    broker.publish("lyrics_updated", {"deleted": transcript_id})
    return {"deleted": transcript_id}


# --- SSE Stream ---
@app.get("/api/events")
async def api_events() -> StreamingResponse:
    queue = broker.subscribe()

    async def event_stream():
        try:
            sys_snap = get_system_status()
            sys_snap["analysis"] = check_analysis_dependencies()
            sys_snap["lyrics"] = check_lyrics_dependencies()
            yield f"event: job\ndata: {json.dumps(gen_manager.snapshot())}\n\n"
            yield f"event: analysis_job\ndata: {json.dumps(analysis_manager.snapshot())}\n\n"
            yield f"event: lyrics_job\ndata: {json.dumps(lyrics_manager.snapshot())}\n\n"
            yield f"event: models\ndata: {json.dumps(model_manager.snapshot())}\n\n"
            yield f"event: system\ndata: {json.dumps(sys_snap)}\n\n"

            while True:
                try:
                    etype, data = await asyncio.wait_for(queue.get(), timeout=4.0)
                    yield f"event: {etype}\ndata: {json.dumps(data)}\n\n"
                except asyncio.TimeoutError:
                    sys_snap = get_system_status()
                    sys_snap["analysis"] = check_analysis_dependencies()
                    sys_snap["lyrics"] = check_lyrics_dependencies()
                    yield f"event: system\ndata: {json.dumps(sys_snap)}\n\n"
        finally:
            broker.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def main() -> None:
    import uvicorn

    host = os.environ.get("STUDIO_HOST", "127.0.0.1")
    port = int(os.environ.get("STUDIO_PORT", str(DEFAULT_STUDIO_PORT)))
    uvicorn.run("studio.server:app", host=host, port=port, reload=False, log_level="info")


if __name__ == "__main__":
    main()
