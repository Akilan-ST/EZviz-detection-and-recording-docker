#!/usr/bin/env bash
# First install and updates:  sudo bash setup.sh
# Change saved passwords:     sudo bash setup.sh --reset
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" = 0 ] || { echo "Run with: sudo bash setup.sh"; exit 1; }
CONF=/DATA/AppData/ezcam
FOOTAGE="/home/lenovo/Downloads/Casa OS/EzCam/FootageStorage"
[ -d "$FOOTAGE" ] || { echo "Missing folder: $FOOTAGE"; exit 1; }
mkdir -p "$CONF/data"
chown 1000:1000 "$CONF/data"; chmod 700 "$CONF/data"

urlencode() { local LC_ALL=C s="$1" i c; for ((i=0;i<${#s};i++)); do c="${s:i:1}"
  case "$c" in [a-zA-Z0-9._~-]) printf '%s' "$c";; *) printf '%%%02X' "'$c";; esac; done; }

if [ "${1:-}" = "--reset" ] || [ ! -f "$CONF/camera.env" ] || [ ! -f "$CONF/web.env" ]; then
  read -rsp "Camera password (hidden): " CAM; echo
  [ -n "$CAM" ] || { echo "Camera password is empty"; exit 1; }
  while :; do
    read -rsp "New EZ Cam screen password (8+ characters, no ' ): " UI; echo
    read -rsp "Repeat it: " UI2; echo
    [ "$UI" = "$UI2" ] && [ "${#UI}" -ge 8 ] && [[ "$UI" != *"'"* ]] && break
    echo "Did not match the rules, try again."
  done
  (umask 077
   printf "CAM_PASS='%s'\n" "$(urlencode "$CAM")" > "$CONF/camera.env"
   printf "UI_PASSWORD='%s'\n" "$UI" > "$CONF/web.env")
  chmod 600 "$CONF/camera.env" "$CONF/web.env"
  echo "Passwords saved in $CONF (admin-only, outside the shared folder)."
fi

if docker ps --format '{{.Names}}' | grep -qx dazzling_sharlene; then
  echo "WARNING: the old go2rtc app is running. Stop it in CasaOS so the camera is pulled only once."
fi
if ! docker ps --format '{{.Names}}' | grep -q '^ezcam-'; then
  for p in 8091 1985 8654 8655; do
    if ss -ltn | awk '{print $4}' | grep -q ":$p\$"; then echo "Port $p is already in use. Stopping."; exit 1; fi
  done
fi
# the detector needs the group that owns the Intel graphics device (not a secret)
if [ -e /dev/dri/renderD128 ]; then echo "RENDER_GID=$(stat -c %g /dev/dri/renderD128)" > .env
else echo "No Intel graphics device found; the detector cannot start on this machine."; exit 1; fi
# keep the version without a detector, once, so rollback.sh can restore it
if docker image inspect ezcam-app:1 >/dev/null 2>&1 && ! docker image inspect ezcam-app:v1 >/dev/null 2>&1 \
   && ! docker image inspect ezcam-detector:1 >/dev/null 2>&1; then
  docker tag ezcam-app:1 ezcam-app:v1; echo "Saved the current version as ezcam-app:v1"
fi
nice -n 10 docker compose build
docker compose up -d --force-recreate
sleep 15
docker compose ps
echo; echo "Open:  http://192.168.29.135:8091   (recording stays OFF until you press START)"
