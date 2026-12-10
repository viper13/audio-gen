#!/usr/bin/env bash
# Links `albums/flac` to Google Drive for Desktop on macOS / Linux so lossless 24-bit/48kHz
# FLAC duplicates sync automatically between your Windows CUDA PC and Apple Silicon Mac.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ALBUMS_FLAC_PATH="${ROOT_DIR}/albums/flac"
FOLDER_NAME="YuE2-Albums-FLAC"
GDRIVE_PATH=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --gdrive-path)
      GDRIVE_PATH="$2"
      shift 2
      ;;
    --status)
      echo "=== YuE2 Studio — albums/flac Google Drive Sync Status ==="
      if [[ -L "${ALBUMS_FLAC_PATH}" ]]; then
        echo "Symlink    : ${ALBUMS_FLAC_PATH} -> $(readlink "${ALBUMS_FLAC_PATH}")"
      elif [[ -d "${ALBUMS_FLAC_PATH}" ]]; then
        echo "Directory  : ${ALBUMS_FLAC_PATH} (local folder, not linked yet)"
      else
        echo "Path       : ${ALBUMS_FLAC_PATH} (not created yet)"
      fi
      if [[ -e "${ALBUMS_FLAC_PATH}" ]]; then
        CNT="$(find -L "${ALBUMS_FLAC_PATH}" -name '*.flac' | wc -l | tr -d ' ')"
        echo "FLAC Count : ${CNT} files"
      fi
      exit 0
      ;;
    *)
      echo "Usage: $0 [--gdrive-path \"/path/to/My Drive/YuE2-Albums-FLAC\"] [--status]"
      exit 1
      ;;
  esac
done

if [[ -z "${GDRIVE_PATH}" ]]; then
  # 1. Check if Windows synced `albums/flac` via Google Drive "My Computer -> Add Folder"
  #    (mounts on macOS under ~/Library/CloudStorage/GoogleDrive-*/Other computers/<PC>/flac)
  for cand in \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/"Other computers"/*/"flac" \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/"Computers"/*/"flac" \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/"Інші комп’ютери"/*/"flac" \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/" Інші комп'ютери"/*/"flac"; do
    if [[ -d "${cand}" ]]; then
      GDRIVE_PATH="${cand}"
      echo "Auto-detected Windows-synced Google Drive folder: ${GDRIVE_PATH}"
      break
    fi
  done
fi

if [[ -z "${GDRIVE_PATH}" ]]; then
  # 2. Otherwise check macOS Google Drive "My Drive" mount
  for cand in \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/"My Drive" \
    "$HOME"/Library/CloudStorage/GoogleDrive-*/"Мій диск" \
    "$HOME/Google Drive/My Drive" \
    "$HOME/Google Drive"; do
    if [[ -d "${cand}" ]]; then
      if [[ -d "${cand}/flac" ]]; then
        GDRIVE_PATH="${cand}/flac"
      else
        GDRIVE_PATH="${cand}/${FOLDER_NAME}"
      fi
      break
    fi
  done
fi

if [[ -z "${GDRIVE_PATH}" ]]; then
  echo "Could not auto-detect Google Drive for Desktop under ~/Library/CloudStorage/."
  echo "Run with: ./setup-gdrive-flac.sh --gdrive-path \"/path/to/Google Drive/${FOLDER_NAME}\""
  exit 1
fi

mkdir -p "${GDRIVE_PATH}"
echo "Target Google Drive FLAC folder: ${GDRIVE_PATH}"

if [[ -L "${ALBUMS_FLAC_PATH}" ]]; then
  rm "${ALBUMS_FLAC_PATH}"
elif [[ -d "${ALBUMS_FLAC_PATH}" ]]; then
  echo "Syncing existing FLAC files from ${ALBUMS_FLAC_PATH} -> ${GDRIVE_PATH} ..."
  rsync -a "${ALBUMS_FLAC_PATH}/" "${GDRIVE_PATH}/"
  rm -rf "${ALBUMS_FLAC_PATH}"
fi

ln -s "${GDRIVE_PATH}" "${ALBUMS_FLAC_PATH}"
CNT="$(find -L "${ALBUMS_FLAC_PATH}" -name '*.flac' | wc -l | tr -d ' ')"
echo "Linked: ${ALBUMS_FLAC_PATH} -> ${GDRIVE_PATH} (${CNT} FLAC files)"
echo "Tip: Right-click '${FOLDER_NAME}' in Finder -> 'Make available offline' for instant local playback."
