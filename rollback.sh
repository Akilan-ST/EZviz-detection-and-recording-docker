#!/usr/bin/env bash
# Go back to the version that ran before the detector and clip cutter.   Run: sudo bash rollback.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" = 0 ] || { echo "Run with: sudo bash rollback.sh"; exit 1; }
FOOTAGE="/home/lenovo/Downloads/Casa OS/EzCam/FootageStorage"
docker image inspect ezcam-app:v1 >/dev/null 2>&1 || { echo "No saved v1 image found. Nothing changed."; exit 1; }
docker rm -f ezcam-detector ezcam-clipper 2>/dev/null || true
docker compose stop recorder web || true     # lets the recorder finish its current file
# v1 only looks for videos directly in the day folder: move the recordings/ files back (nothing is deleted)
find "$FOOTAGE" -mindepth 3 -maxdepth 3 -path '*/recordings/*' -name '*.mp4' -print0 | while IFS= read -r -d '' f; do
  mv -n -- "$f" "$(dirname "$(dirname "$f")")/"; done
find "$FOOTAGE" -mindepth 2 -maxdepth 2 -name recordings -type d -empty -delete
docker tag ezcam-app:v1 ezcam-app:1
docker compose up -d --no-build --force-recreate go2rtc recorder web
docker compose ps
echo "v1 is running again. Recordings were not deleted. Detection clips stay in each day's detection/ folder (v1 cannot show them)."
echo "Running setup.sh again re-installs the new version."
