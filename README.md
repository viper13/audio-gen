# YuE2 Studio (Windows CUDA & macOS Apple Silicon)

Local, Suno-style AI full-song generation, album/release management, music analysis, and lyrics/backing-vocal transcription studio powered by **YuE2-3B** (HKUST / Multimodal Art Projection).

> [!IMPORTANT]
> **Current Platform Status:** All active music generation and recent studio extensions run and are verified on **Windows (NVIDIA CUDA)** only. **macOS (Apple Silicon / MLX)** has **not been re-tested** after recent feature extensions; in the last checks on Mac M1, generated songs ended **logically unfinished / truncated**.

## Platform Verification & Reference Hardware

| Platform | Verification Status | Reference Hardware & OS | Backend / Runtime | Default Port |
| :--- | :--- | :--- | :--- | :--- |
| **Windows (NVIDIA CUDA)** | **Verified (Primary — Active)** | Windows 11, 16-core CPU, 64 GB RAM, **NVIDIA GeForce RTX 3060 (12 GB VRAM)**, Python 3.12, PyTorch `2.14.1+cu126` | PyTorch CUDA (`BACKEND="torch"`, `PLATFORM_TAG="win"`) | `8765` |
| **macOS (Apple Silicon)** | **Not Verified (Unverified after recent extensions)** | **MacBook Pro 13-inch (2020), Apple M1, 16 GB unified memory, macOS 27.2.1** | Apple MLX (`BACKEND="mlx"`, `PLATFORM_TAG="mac"`) | `8766` |

- **Known macOS M1 issue (last check):** Generated songs on Apple M1 were **logically unfinished / truncated**. Until re-tested and fixed, all song generation is performed on Windows.

## Supported Features by Platform

| Feature / Studio Tab | Windows (NVIDIA CUDA) | macOS (Apple M1 / MLX) | Notes |
| :--- | :--- | :--- | :--- |
| **✦ Create (YuE2-3B Song Generation)** | **Verified** (BF16 CUDA + AR offload) | **Unverified / Known issue** (last checks produced logically unfinished songs) | Uses `m-a-p/YuE2-3B` + `YuE2-Vae` on Win; `vanch007/mlx-Yue2-3B` (8-bit/BF16) on Mac. |
| **♫ Albums & Batch Queue** | **Verified** (`_win` track variants) | **Not re-tested** (`_mac` track variants) | Tracks are tagged per host platform (`_win` / `_mac`) and can store counterpart versions side-by-side. |
| **🚀 Release Manager** | **Verified** | **Not re-tested** | Pure Python/Web UI; reads local `albums/` & DistroKid metadata. |
| **🎛 Analyze & Cover Audio** | **Verified** (`torch_transcription.py` CUDA) | **Not re-tested** (`SheetSage2 + MERT-v2 MLX`) | Different transcription engines per backend (`studio/torch_transcription.py` on Win vs. MLX `lyra` on Mac). |
| **🎤 Lyrics & Backing Vocals (MP4/Audio → Text, UA/EN/RU)** | **Verified** (`audio-separator` CUDA + `faster-whisper` CUDA `float16`) | **Not tested** (expected: `audio-separator` PyTorch MPS + `faster-whisper` CPU `int8`) | Extracts audio via `ffmpeg`, splits Lead vs. Backing vocals (BS-RoFormer + Mel-Band-RoFormer Karaoke), and marks `[Back Vocal]` / `[+back vocal]`. |
| **Background LAN Service** | **Verified** (`install-service.ps1`, Task Scheduler) | **Not re-tested** (`install-service.sh`, `launchd`) | Separate ports (`8765` Win / `8766` Mac) prevent LAN collisions. |
| **Python Environment** | Root `.venv` (`requirements-cuda.txt`) | `engine/.venv` (`uv sync --directory engine`) | Launched via `.\start.ps1` (Win) or `./start.sh` (Mac). |

## Codebase Platform Differentiation (Win vs. Mac)

Top-level places where Windows (`torch` / `win`) and macOS (`mlx` / `mac`) diverge in the codebase:

| File / Area | How Win vs. Mac Differentiates |
| :--- | :--- |
| `studio/config.py` | Central platform detection: `BACKEND` (`"mlx"` on Apple Silicon macOS, `"torch"` on Windows/Linux), `PLATFORM_TAG` (`"mac"` / `"win"` / `"linux"`), default port (`8766` vs. `8765`), model repos & paths (`mlx-Yue2-3B` vs. `YuE2-3B` + `YuE2-Vae`), and GPU/VRAM telemetry. |
| `studio/generator.py` | Branches between MLX `lyra` generation pipeline (Mac) and PyTorch CUDA BF16 + AR offload pipeline (Win); enforces Windows CUDA sysmem fallback toggle. |
| `studio/model_manager.py` | Downloads & validates `vanch007/mlx-Yue2-3B` (~10.6 GB, Mac) vs. `m-a-p/YuE2-3B` + `m-a-p/YuE2-Vae` (~8.4 GB, Win). |
| `studio/analyzer.py` & `studio/torch_transcription.py` | Uses MLX SheetSage2/MERT-v2 on Mac vs. PyTorch CUDA `torch_transcription.py` on Windows. |
| `studio/lyrics_transcriber.py` | Uses CUDA `float16` (`faster-whisper` + `audio-separator`) on Windows; falls back to CPU `int8` (`faster-whisper`) + PyTorch MPS (`audio-separator`) on macOS. |
| `studio/albums.py` | Distinguishes platform-rendered takes (`_win` vs. `_mac` filename suffixes) and counterpart generation. |
| `studio/server.py` | Enables macOS `IOPOL_MATERIALIZE_DATALESS_FILES_ON` for Google Drive/iCloud files on `darwin` only. |
| Launchers & Services | Windows: `start.ps1`, `start.bat`, `install-service.ps1`, `service-runner.ps1`, `service-launcher.vbs`, `requirements-cuda.txt`. macOS: `start.sh`, `install-service.sh`, `service-runner.sh`. |

## Features

- **Dual Backend Engine (PyTorch CUDA on Windows / MLX on Apple Silicon)**:
  - **Windows (Verified):** Official `m-a-p/YuE2-3B` + `m-a-p/YuE2-Vae` in BF16 on NVIDIA CUDA with AR offload.
  - **macOS (Unverified after recent extensions):** [`vanch007/mlx-Yue`](https://github.com/vanch007/mlx-Yue) (YuE2-3B + 48kHz FP32 Oobleck VAE) with 8-bit quantization (`ar-8bit.safetensors`, ~2.66 GB) and Metal Steel SDPA kernels.
- **Suno-Style Web Studio UI**:
  - Genre / vocal / mood / instrument quick tag chips & multilingual presets (Ukrainian, English, Instrumental).
  - Lyrics editor with section insertion (`[Intro]`, `[Verse]`, `[Chorus]`, `[Bridge]`, `[Outro]`).
  - Supports **Melody Lead**, **Full Auto ABC Score**, **Direct**, **Instrumental**, and **Custom ABC Score** modes.
  - Fast **8-step** acoustic synthesis up to **32-step** studio fidelity.
  - Real-time SSE progress stepper, live token/s counter, cancel button, and one-click Hugging Face weight downloader.
  - Persistent bottom **Web Audio waveform player**, song library, album/release review workflow, ABC score inspector, and 48kHz lossless `.flac` export.
- **Analyze & Cover Any Audio Track (SheetSage2 + MERT-v2)**:
  - Drag-and-drop any `.mp3`, `.wav`, `.flac`, `.m4a`, `.aac`, or `.ogg` file in the **Analyze** tab.
  - Extracts **BPM**, **musical key**, **time signature**, **song structure timeline**, **timestamped chord progression**, **vocal & instrumental melodies**, downloadable **MIDI** (`.mid`), **ABC score** (`.abc`), and **`.lab`** annotations.
  - One-click **Cover in YuE2** button loads the extracted ABC score & tempo directly into the Composer so you can remix or re-arrange the track into a new style.
- **Lyrics & Backing Vocals Transcription (UA, EN, RU)**:
  - Drag-and-drop `.mp4` / video or audio files in the **Lyrics** tab.
  - Extracts audio via `ffmpeg`, isolates vocals (**BS-RoFormer**), splits **Lead vs. Backing vocals** (**Mel-Band-RoFormer Karaoke**), and transcribes with **`faster-whisper`** (`large-v3-turbo` / `large-v3` / `medium`).
  - Outputs clickable timestamped lyrics with `[Back Vocal]` and `[+back vocal]` chorus-double markers, solo-playable Lead & Backing MP3 stems, `.txt`, `.srt`, `.json`, and one-click **Send Lyrics to Create**.

## Quick Start

### Default Ports (macOS vs Windows)

| Platform | Default Port | Foreground Launcher | Auto-Startup LAN Service |
| :--- | :--- | :--- | :--- |
| **macOS (Apple Silicon / MLX)** | **`8766`** | `./start.sh` (`--lan` for LAN) | `./install-service.sh` / `./uninstall-service.sh` |
| **Windows (NVIDIA CUDA)** | **`8765`** | `.\start.ps1` (`-Lan` for LAN) | `.\install-service.ps1` / `.\uninstall-service.ps1` |

### 1. Run as a Background LAN System Service (Recommended)

Both service installers bind to `0.0.0.0` (accessible across your local network) and auto-start at login:

**macOS (LaunchAgent — port `8766`):**
```bash
./install-service.sh          # LAN service on 0.0.0.0:8766
./uninstall-service.sh        # Stop & remove LaunchAgent
```
*(Pass `--local` for localhost-only or `--port <N>` to override the port.)*

**Windows (Task Scheduler — port `8765`):**
```powershell
.\install-service.ps1         # LAN service on 0.0.0.0:8765 (run as Admin to auto-add Firewall rule)
.\uninstall-service.ps1       # Stop & remove scheduled task
```
*(Pass `-LocalOnly` for localhost-only or `-Port <N>` to override the port.)*

### 2. Or Launch Manually in the Foreground

```bash
# macOS (port 8766)
./start.sh --lan

# Windows (port 8765)
.\start.ps1 -Lan
```

Open **http://127.0.0.1:8766** (macOS) or **http://127.0.0.1:8765** (Windows), or use the printed LAN IP / `.local` URL from another device on the same network.

### 2. Download Model Weights (~10.6 GB, one-time)

Click **Download Weights** inside the Web UI, or run from terminal:

```bash
engine/.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('vanch007/mlx-Yue2-3B', local_dir='models/mlx-Yue2-3B')"
```

### 3. CLI Generation (Optional)

```bash
engine/.venv/bin/python generate.py \
  --title "Midnight Neon" \
  --style "indie synthpop, expressive female vocal, warm analog synths, 108 BPM" \
  --lyrics "[Verse]\nNeon lights reflect in the rain\n[Chorus]\nStay with me tonight" \
  --precision 8bit \
  --steps 8 \
  --max-tokens 900
```

Generated songs (48kHz `.flac` audio, `.abc` score, and metadata) are saved under `outputs/<song_id>/`.

## Tips for Apple M1 (16 GB Unified Memory)

- Close heavy apps/browser tabs before generating so at least **5–6 GB** of RAM is available.
- Keep **AR Quantization = 8-bit** and **Acoustic Steps = 8 Steps (Fast)** for smooth, fast generation.
- Always run with `MLX_ENABLE_TF32=0` (handled automatically by `./start.sh`, `studio/`, and `generate.py`).
