#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.yue2.studio"
PORT="8766"
LAN_MODE="1"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lan)
      LAN_MODE="1"
      shift
      ;;
    --local|--local-only)
      LAN_MODE="0"
      shift
      ;;
    --port)
      PORT="${2:?Missing value for --port}"
      shift 2
      ;;
    --label)
      LABEL="${2:?Missing value for --label}"
      shift 2
      ;;
    -h|--help)
      cat <<EOF
Usage: ./install-service.sh [options]

Installs and starts YuE2 Studio as a macOS LaunchAgent (auto-starts at login).
Defaults to LAN access (0.0.0.0) on macOS port 8766.

Options:
  --lan           Expose service on local network (0.0.0.0) [default]
  --local         Bind only to localhost (127.0.0.1)
  --port <PORT>   TCP port to listen on (default: 8766)
  --label <NAME>  launchd agent label (default: com.yue2.studio)
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

RUNNER_SCRIPT="${ROOT_DIR}/service-runner.sh"
UNINSTALL_SCRIPT="${ROOT_DIR}/uninstall-service.sh"
PYTHON_EXE="${ROOT_DIR}/engine/.venv/bin/python"

if [[ ! -f "${RUNNER_SCRIPT}" ]]; then
  echo "Error: Missing runner script: ${RUNNER_SCRIPT}" >&2
  exit 1
fi
chmod +x "${RUNNER_SCRIPT}"

if [[ ! -x "${PYTHON_EXE}" ]]; then
  echo "Error: Virtual environment not found at ${PYTHON_EXE}" >&2
  echo "Run: uv sync --directory engine --frozen --no-dev" >&2
  exit 1
fi

# Stop and remove any existing service registration cleanly first
if [[ -f "${UNINSTALL_SCRIPT}" ]]; then
  chmod +x "${UNINSTALL_SCRIPT}"
  "${UNINSTALL_SCRIPT}" --label "${LABEL}" --quiet
fi

HOST_FLAG="--lan"
STUDIO_HOST_VAL="0.0.0.0"
if [[ "${LAN_MODE}" == "0" ]]; then
  HOST_FLAG="--local"
  STUDIO_HOST_VAL="127.0.0.1"
fi

AGENTS_DIR="${HOME}/Library/LaunchAgents"
PLIST_PATH="${AGENTS_DIR}/${LABEL}.plist"
LOGS_DIR="${ROOT_DIR}/logs"
mkdir -p "${AGENTS_DIR}" "${LOGS_DIR}"

cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>

  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>${RUNNER_SCRIPT}</string>
    <string>${HOST_FLAG}</string>
    <string>--port</string>
    <string>${PORT}</string>
  </array>

  <key>WorkingDirectory</key>
  <string>${ROOT_DIR}</string>

  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>MLX_ENABLE_TF32</key>
    <string>0</string>
    <key>STUDIO_HOST</key>
    <string>${STUDIO_HOST_VAL}</string>
    <key>STUDIO_PORT</key>
    <string>${PORT}</string>
  </dict>

  <key>RunAtLoad</key>
  <true/>

  <key>KeepAlive</key>
  <true/>

  <key>ThrottleInterval</key>
  <integer>10</integer>

  <key>ProcessType</key>
  <string>Interactive</string>

  <key>StandardOutPath</key>
  <string>${LOGS_DIR}/launchd.out.log</string>

  <key>StandardErrorPath</key>
  <string>${LOGS_DIR}/launchd.err.log</string>
</dict>
</plist>
EOF

DOMAIN="gui/$(id -u)"
launchctl bootstrap "${DOMAIN}" "${PLIST_PATH}"
launchctl enable "${DOMAIN}/${LABEL}" 2>/dev/null || true
launchctl kickstart -k "${DOMAIN}/${LABEL}"

LAN_IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
LOCAL_HOST="$(scutil --get LocalHostName 2>/dev/null || true)"

echo "Installed and started macOS LaunchAgent '${LABEL}'."
echo "  Plist   : ${PLIST_PATH}"
echo "  Trigger : At macOS login (auto-restarts on failure)"
echo "  Bind    : ${STUDIO_HOST_VAL}:${PORT}"
echo "  Local   : http://127.0.0.1:${PORT}"
if [[ "${STUDIO_HOST_VAL}" == "0.0.0.0" ]]; then
  [[ -n "${LAN_IP}" ]] && echo "  LAN IP  : http://${LAN_IP}:${PORT}"
  [[ -n "${LOCAL_HOST}" ]] && echo "  mDNS    : http://${LOCAL_HOST}.local:${PORT}"
fi
echo "  Logs    : ${LOGS_DIR}/studio.log"
echo "  Errors  : ${LOGS_DIR}/studio.err.log"
echo ""
echo "Useful commands:"
echo "  Status  : launchctl print ${DOMAIN}/${LABEL} | head -n 25"
echo "  Logs    : tail -f \"${LOGS_DIR}/studio.log\""
echo "  Remove  : ./uninstall-service.sh"
