# Promotion Automation Scripts (`promo/`)

Local media generation and API publishing scripts for the [Promotion Playbook](../albums/artists/PROMOTION_PLAYBOOK.md) and [Manual Release Runbook](../albums/artists/MANUAL_RELEASE_RUNBOOK.md).

> **Git Ignore Policy:** All generated videos, thumbnails, and metadata bundles are written to `promo_output/` (excluded in `.gitignore`) and posted directly from this PC. Secret config files (`promo/config.json`, `promo/client_secrets.json`, `promo/youtube_token.json`) are also gitignored.

---

## 1. Generate a YouTube Full-Album Video (Works Locally Right Now)

Uses Python (`.venv`), Pillow, and FFmpeg (with automatic **NVIDIA NVENC** GPU acceleration if available, falling back to `libx264`).

### Fast Preview (5s per track, first 3 tracks — ~5 seconds to render)
```powershell
.\.venv\Scripts\python.exe promo\generate_youtube_album_video.py --album hundred-voices --preview 5 --max-tracks 3
```

### Full Album Render (1080p + Live Waveform Visualizer + Chapters + Thumbnail)
```powershell
.\.venv\Scripts\python.exe promo\generate_youtube_album_video.py --album hundred-voices --smart-link "https://ffm.to/duoaura"
```

### Ultra-Fast Static Mode (No Visualizer)
```powershell
.\.venv\Scripts\python.exe promo\generate_youtube_album_video.py --album opposites --mode static --smart-link "https://ffm.to/duoaura"
```

### Generated Output (`promo_output/<album-id>/`, gitignored)
- `<artist>_<album-id>_full_album.mp4` — `1920x1080`, `30fps`, `AAC 320 kbps`, `+faststart`
- `thumbnail_1280x720.png` — High-contrast 16:9 YouTube thumbnail
- `youtube_description.txt` — Smart Link on line 1 + exact `00:00` clickable chapters + tags
- `youtube_metadata.json` — Structured payload for `upload_youtube_draft.py`

---

## 2. Draft API Uploaders (Preview with `--dry-run`)

Copy `promo/config.example.json` to `promo/config.json` and fill in your API tokens when ready.

### YouTube Data API v3 Upload Draft
```powershell
# Preview upload payload without network calls:
.\.venv\Scripts\python.exe promo\upload_youtube_draft.py --album hundred-voices --dry-run

# Live upload (requires: pip install google-api-python-client google-auth-oauthlib):
.\.venv\Scripts\python.exe promo\upload_youtube_draft.py --album hundred-voices --privacy private --post-comment
```

### Multi-Platform Social Publisher Draft (Pinterest / X / Postiz Aggregator)
```powershell
# Preview release-day payloads:
.\.venv\Scripts\python.exe promo\publish_social_draft.py --album hundred-voices --stage release-day --targets pinterest x aggregator --dry-run

# Preview T+21 X Poll:
.\.venv\Scripts\python.exe promo\publish_social_draft.py --album hundred-voices --stage poll --targets x --dry-run
```
