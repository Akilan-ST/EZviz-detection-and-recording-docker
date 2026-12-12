#!/usr/bin/env bash
# Point EZ Cam at a new camera address.   Run: sudo bash set-camera-ip.sh 192.168.29.53
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" = 0 ] || { echo "Run with: sudo bash set-camera-ip.sh NEW_IP"; exit 1; }
NEW="${1:-}"
[[ "$NEW" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "Give the camera address, e.g. 192.168.29.53"; exit 1; }
timeout 4 bash -c "</dev/tcp/$NEW/554" 2>/dev/null || { echo "Nothing answers on video port 554 at $NEW. Nothing changed."; exit 1; }
OLD="$(sed -n 's/^ *CAMERA_HOST: *//p' docker-compose.yml | head -1)"
cp docker-compose.yml docker-compose.yml.bak
sed -i "s/^\( *CAMERA_HOST: \).*/\1$NEW/" docker-compose.yml
apply() { docker compose up -d --no-build --no-deps --force-recreate go2rtc recorder web; }
video_ok() { for _ in 1 2 3; do sleep 5
  timeout 30 docker run --rm --network host ezcam-app:1 ffprobe -v error -rtsp_transport tcp -timeout 15000000 \
    -select_streams v -show_entries stream=codec_name -of csv=p=0 rtsp://127.0.0.1:8654/ezviz_cam 2>/dev/null | grep -q . && return 0
  done; return 1; }
if apply && video_ok; then
  echo; echo "OK: video is coming from $NEW (was $OLD). Refresh the dashboard."
  echo "Camera hardware (MAC) address, for the router reservation:"; ip neigh show "$NEW"
else
  cp docker-compose.yml.bak docker-compose.yml; apply || true
  echo "No video from $NEW, so the address was put back to $OLD."; exit 1
fi
