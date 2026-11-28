#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.yue2.studio"
QUIET="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --label)
      LABEL="${2:?Missing value for --label}"
      shift 2
      ;;
    --quiet|-q)
      QUIET="1"
      shift
      ;;
    -h|--help)
      cat <<EOF
Usage: ./uninstall-service.sh [--label <NAME>] [--quiet]

Stops and removes the YuE2 Studio macOS LaunchAgent.
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

DOMAIN="gui/$(id -u)"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
PID_FILE="${ROOT_DIR}/logs/studio.pid"

launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true
if [[ -f "${PLIST_PATH}" ]]; then
  launchctl bootout "${DOMAIN}" "${PLIST_PATH}" 2>/dev/null || true
  rm -f "${PLIST_PATH}"
fi

if [[ -f "${PID_FILE}" ]]; then
  PID_VAL="$(head -n 1 "${PID_FILE}" 2>/dev/null || true)"
  if [[ "${PID_VAL}" =~ ^[0-9]+$ ]] && kill -0 "${PID_VAL}" 2>/dev/null; then
    kill "${PID_VAL}" 2>/dev/null || true
    sleep 1
    kill -9 "${PID_VAL}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
fi

# Clean up any leftover studio.server process (relative or absolute python invocation)
pkill -f "python.*-m studio\\.server" 2>/dev/null || true
sleep 1
pkill -9 -f "python.*-m studio\\.server" 2>/dev/null || true

if [[ "${QUIET}" == "0" ]]; then
  echo "Stopped and removed macOS LaunchAgent '${LABEL}'."
fi
