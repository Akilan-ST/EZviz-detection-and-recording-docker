#!/usr/bin/env bash
# Read-only health report. Changes nothing, restarts nothing.   Run: sudo bash diagnose.sh
[ "$(id -u)" = 0 ] || { echo "Run with: sudo bash diagnose.sh"; exit 1; }
CONF=/DATA/AppData/ezcam
FOOTAGE="/home/lenovo/Downloads/Casa OS/EzCam/FootageStorage"
CAMERA="$(sed -n 's/^ *CAMERA_HOST: *//p' "$(dirname "$(readlink -f "$0")")/docker-compose.yml" | head -1)"
mkdir -p "$FOOTAGE/_test"
OUT="$FOOTAGE/_test/diagnose-$(date +%Y%m%d-%H%M%S).txt"
SECRET=""
[ -r "$CONF/camera.env" ] && SECRET="$(sed -n "s/^CAM_PASS=//p" "$CONF/camera.env" | tr -d "'\"")"
DECODED="$(printf '%b' "${SECRET//%/\\x}")"
mask() { local line; while IFS= read -r line || [ -n "$line" ]; do
  [ -n "$SECRET" ] && line="${line//"$SECRET"/***}"
  [ "${#DECODED}" -ge 4 ] && line="${line//"$DECODED"/***}"
  printf '%s\n' "$line"; done | sed -E 's#(rtsps?://)[^/@ "]*@#\1***@#g; s#((CAM_PASS|UI_PASSWORD)=).*#\1***#'; }
sec() { printf '\n===== %s =====\n' "$1"; }
report() {
  sec "Time and laptop"; date; echo "laptop on since: $(uptime -s)"; echo "laptop addresses: $(hostname -I)"
  df -h "$FOOTAGE" | tail -1
  sec "Containers"
  docker ps -a --format '{{.Names}}' | grep -E 'ezcam|dazzling_sharlene' | while read -r n; do
    docker inspect -f '{{.Name}} {{.State.Status}} | started {{.State.StartedAt}} | finished {{.State.FinishedAt}} | exit {{.State.ExitCode}} | restarts {{.RestartCount}} | policy {{.HostConfig.RestartPolicy.Name}}' "$n"; done
  sec "Camera network"
  ping -c 3 -W 2 "$CAMERA" | tail -3
  if timeout 4 bash -c "</dev/tcp/$CAMERA/554" 2>/dev/null; then echo "camera video port 554: OPEN"; else echo "camera video port 554: NOT reachable"; fi
  ip neigh show "$CAMERA"
  sec "Recording switch and recorder status"
  cat "$CONF/data/control.json" 2>/dev/null || echo "no control.json (recording never switched on)"
  echo; cat "$CONF/data/status.json" 2>/dev/null; echo; echo "now (seconds): $(date +%s)"
  sec "Recorder ffmpeg messages"; tail -15 "$CONF/data/ffmpeg.log" 2>/dev/null
  sec "Stream service view"; curl -s -m 8 http://127.0.0.1:1985/api/streams | head -c 3000; echo
  sec "Test: video from local stream service"
  timeout 40 docker exec ezcam-recorder ffprobe -v error -rtsp_transport tcp -timeout 15000000 -show_entries stream=codec_name,width,height -of csv=p=0 rtsp://127.0.0.1:8654/ezviz_cam 2>&1 | tail -8
  echo "exit code ${PIPESTATUS[0]}"
  for n in ezcam-go2rtc ezcam-recorder ezcam-web ezcam-detector; do
    docker inspect "$n" >/dev/null 2>&1 || continue; sec "Log: $n (last 60 lines)"; docker logs -t --tail 60 "$n" 2>&1; done
  sec "Newest recordings"; ls -lt --time-style=long-iso "$FOOTAGE"/20*/*.mp4 2>/dev/null | head -5
}
echo "Collecting (about 1 minute)..."
report 2>&1 | mask > "$OUT"
chmod 666 "$OUT"
echo "Report saved: $OUT"
echo; sed -n '/===== Containers/,/===== Recorder ffmpeg/p' "$OUT"
