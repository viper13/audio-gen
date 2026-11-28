#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "${ROOT_DIR}"

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"
export MLX_ENABLE_TF32=0
export PYTHONUNBUFFERED=1

HOST_ADDR="${STUDIO_HOST:-0.0.0.0}"
PORT="${STUDIO_PORT:-8766}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lan)
      HOST_ADDR="0.0.0.0"
      shift
      ;;
    --local|--local-only)
      HOST_ADDR="127.0.0.1"
      shift
      ;;
    --host)
      HOST_ADDR="${2:?Missing value for --host}"
      shift 2
      ;;
    --port)
      PORT="${2:?Missing value for --port}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

MODELS_DIR="${ROOT_DIR}/models"
CACHE_DIR="${ROOT_DIR}/.cache"
HF_CACHE_DIR="${MODELS_DIR}/hf-cache"
TMP_DIR="${CACHE_DIR}/tmp"
LOGS_DIR="${ROOT_DIR}/logs"

mkdir -p \
  "${MODELS_DIR}" \
  "${CACHE_DIR}" \
  "${HF_CACHE_DIR}" \
  "${HF_CACHE_DIR}/hub" \
  "${CACHE_DIR}/torch" \
  "${CACHE_DIR}/xdg" \
  "${TMP_DIR}" \
  "${LOGS_DIR}"

export STUDIO_MODELS_DIR="${MODELS_DIR}"
export STUDIO_OUTPUTS_DIR="${ROOT_DIR}/outputs"
export STUDIO_CACHE_DIR="${CACHE_DIR}"
export HF_HOME="${HF_CACHE_DIR}"
export HF_HUB_CACHE="${HF_CACHE_DIR}/hub"
export HUGGINGFACE_HUB_CACHE="${HF_CACHE_DIR}/hub"
export HF_XET_CACHE="${HF_CACHE_DIR}/xet"
export TORCH_HOME="${CACHE_DIR}/torch"
export XDG_CACHE_HOME="${CACHE_DIR}/xdg"
export TMP="${TMP_DIR}"
export TEMP="${TMP_DIR}"
export STUDIO_HOST="${HOST_ADDR}"
export STUDIO_PORT="${PORT}"

PYTHON_EXE="${ROOT_DIR}/engine/.venv/bin/python"
if [[ ! -x "${PYTHON_EXE}" ]]; then
  echo "Error: Virtual environment not found at ${PYTHON_EXE}" >&2
  echo "Run: uv sync --directory engine --frozen --no-dev" >&2
  exit 1
fi

STDOUT_LOG="${LOGS_DIR}/studio.log"
STDERR_LOG="${LOGS_DIR}/studio.err.log"
PID_FILE="${LOGS_DIR}/studio.pid"

# Rotate logs > 5 MB so disk usage stays bounded
MAX_LOG_BYTES=$((5 * 1024 * 1024))
for log_path in "${STDOUT_LOG}" "${STDERR_LOG}"; do
  if [[ -f "${log_path}" ]]; then
    size="$(stat -f%z "${log_path}" 2>/dev/null || echo 0)"
    if (( size > MAX_LOG_BYTES )); then
      mv -f "${log_path}" "${log_path}.old"
    fi
  fi
done

exec >>"${STDOUT_LOG}" 2>>"${STDERR_LOG}"

STAMP="$(date '+%Y-%m-%d %H:%M:%S')"
echo "[${STAMP}] Starting YuE2 Studio (macOS) service at http://${STUDIO_HOST}:${STUDIO_PORT}"
echo "$$" > "${PID_FILE}"

exec "${PYTHON_EXE}" -u -m studio.server
