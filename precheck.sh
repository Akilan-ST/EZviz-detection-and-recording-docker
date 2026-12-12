#!/usr/bin/env bash
# EZ Cam pre-build check. Changes no services or settings.
# Records a 10-minute test clip to a temp folder, measures it, then removes it.
# Run on the Lenovo:  bash precheck.sh
DIR="$(cd "$(dirname "$0")" && pwd)"
REPORT="$DIR/precheck-report-$(date +%Y%m%d-%H%M).txt"
CAM_IP="192.168.29.52"

sudo -v || exit 1
read -rsp "Camera password (hidden): " CAM_PASS; echo
[ -n "$CAM_PASS" ] || { echo "No password entered."; exit 1; }
TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT

redact() {
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line//"$CAM_PASS"/****}"
    printf '%s\n' "$line" | sed -E 's#(rtsp://)[^/@ ]+@#\1****@#g'
  done
}
section() { printf '\n=== %s ===\n' "$1"; }

{
  section "Time"; date; timedatectl 2>/dev/null | grep -E 'Time zone|synchronized'

  section "Paths and disk"
  echo "Script folder: $DIR"
  ls -ld "$DIR" "$DIR/../FootageStorage"
  df -h "$DIR/../FootageStorage"
  id

  section "Containers and published ports"
  sudo docker ps --format '{{.Names}} | {{.Image}} | {{.Ports}}'

  section "Port owners"
  sudo ss -lntup | grep -E ':(8090|8091|1984|1985|8554|8654|8555|8655)\b'

  section "Existing go2rtc (no config or env values printed)"
  sudo docker inspect go2rtc --format 'image={{.Config.Image}} network={{.HostConfig.NetworkMode}} restart={{.HostConfig.RestartPolicy.Name}}
compose_project={{index .Config.Labels "com.docker.compose.project"}}
compose_dir={{index .Config.Labels "com.docker.compose.project.working_dir"}}
{{range .Mounts}}mount {{.Source}} -> {{.Destination}}
{{end}}'

  section "Disk health"
  if command -v smartctl >/dev/null; then
    sudo smartctl -H -A /dev/sda
  else
    echo "smartctl missing: sudo apt install smartmontools, then: sudo smartctl -H -A /dev/sda"
  fi

  section "10-minute recording test (please wait)"
  sudo docker run --rm --network host -v "$TMP:/out" --entrypoint ffmpeg alexxit/go2rtc \
    -hide_banner -loglevel error -rtsp_transport tcp \
    -i "rtsp://admin:${CAM_PASS}@${CAM_IP}:554/H.264" \
    -map 0:v:0 -map '0:a:0?' -c copy -t 600 /out/sample.mp4

  if [ -s "$TMP/sample.mp4" ]; then
    BYTES=$(stat -c %s "$TMP/sample.mp4")
    SECS=$(sudo docker run --rm -v "$TMP:/out:ro" --entrypoint ffprobe alexxit/go2rtc \
      -v error -show_entries format=duration -of csv=p=0 /out/sample.mp4)
    awk -v b="$BYTES" -v s="$SECS" 'BEGIN { if (s>0) printf "bytes=%d seconds=%.1f avg_mbps=%.3f gb_per_day=%.2f gb_15_days=%.1f\n", b, s, b*8/s/1e6, b/s*86400/1e9, b/s*86400*15/1e9 }'
    echo "Keyframe times (first 15, seconds):"
    sudo docker run --rm -v "$TMP:/out:ro" --entrypoint ffprobe alexxit/go2rtc \
      -v error -select_streams v:0 -show_entries packet=pts_time,flags -of csv=p=0 /out/sample.mp4 \
      | grep ',K' | head -15
  else
    echo "Recording test FAILED (see errors above)."
  fi
} 2>&1 | redact | tee "$REPORT"

echo
echo "Report saved: $REPORT"
