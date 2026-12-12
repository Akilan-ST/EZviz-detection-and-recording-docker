#!/usr/bin/env bash
# EZ Cam recording test: 10 minutes, hard time limit, live progress.
# Keeps the clip in FootageStorage/_test so you can play it and check the sound.
# Touches only its own container (ezcam-probe).  Run:  bash rectest.sh
DIR="$(cd "$(dirname "$0")" && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"
REPORT="$DIR/rectest-report-$STAMP.txt"
OUT="$DIR/../FootageStorage/_test"
FILE="sample-$STAMP.mp4"
IMG="alexxit/go2rtc"
NAME="ezcam-probe"

sudo -v || exit 1
read -rsp "Camera password (hidden): " CAM_PASS; echo
[ -n "$CAM_PASS" ] || { echo "No password entered."; exit 1; }
mkdir -p "$OUT" || exit 1
OUT="$(cd "$OUT" && pwd)"
cleanup() { sudo docker rm -f "$NAME" >/dev/null 2>&1; }
trap cleanup EXIT
trap 'exit 130' INT TERM

redact() {
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line//"$CAM_PASS"/****}"
    printf '%s\n' "$line" | sed -E 's#(rtsp://)[^/@ ]+@#\1****@#g'
  done
}
tool() { local bin="$1"; shift; sudo timeout 180 docker run --rm -v "$OUT:/out:ro" --entrypoint "$bin" "$IMG" "$@" 2>&1; }

{
  echo "=== Existing go2rtc stream names (names only) ==="
  curl -s -m 5 http://127.0.0.1:1984/api/streams \
    | python3 -c 'import json,sys; print(list(json.load(sys.stdin)) or "none")' 2>/dev/null \
    || echo "could not read (API may need a login)"

  echo "=== Recording test started $(date +%T) ==="
  cleanup
  if sudo docker run -d --name "$NAME" --network host -v "$OUT:/out" --entrypoint ffmpeg "$IMG" \
      -hide_banner -nostats -loglevel warning -rtsp_transport tcp -use_wallclock_as_timestamps 1 \
      -i "rtsp://admin:${CAM_PASS}@192.168.29.52:554/H.264" \
      -map 0:v:0 -map '0:a:0?' -c copy -t 600 \
      -movflags +frag_keyframe+empty_moov "/out/$FILE" >/dev/null; then
    START=$SECONDS
    while [ "$(sudo docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" = "true" ]; do
      if [ $((SECONDS - START)) -ge 660 ]; then
        echo "TIME LIMIT reached, stopping the test recorder."
        sudo docker stop -t 15 "$NAME" >/dev/null
        break
      fi
      sleep 30
      echo "after $((SECONDS - START))s: $(stat -c %s "$OUT/$FILE" 2>/dev/null || echo 0) bytes"
    done
    echo "ran_for=$((SECONDS - START))s exit_code=$(sudo docker inspect -f '{{.State.ExitCode}}' "$NAME")"
    echo "=== Recorder messages (last 20 lines) ==="
    sudo docker logs "$NAME" 2>&1 | tail -20
  else
    echo "Could not start the test container."
  fi

  if [ -s "$OUT/$FILE" ]; then
    BYTES=$(stat -c %s "$OUT/$FILE")
    SECS=$(tool ffprobe -v error -show_entries format=duration -of csv=p=0 "/out/$FILE")
    echo "=== Size and bitrate ==="
    awk -v b="$BYTES" -v s="$SECS" 'BEGIN { if (s+0>0) printf "bytes=%d seconds=%.1f avg_mbps=%.3f gb_per_day=%.2f gb_6_days=%.1f\n", b, s, b*8/s/1e6, b/s*86400/1e9, b/s*86400*6/1e9; else print "duration unreadable" }'
    echo "=== Streams in the file ==="
    tool ffprobe -v error -show_entries stream=codec_type,codec_name,start_time,duration -of compact "/out/$FILE"
    echo "=== Audio level ==="
    tool ffmpeg -hide_banner -nostats -i "/out/$FILE" -vn -af volumedetect -f null - | grep -E 'mean_volume|max_volume' || echo "no audio level measured"
    echo "=== Keyframe times (first 15) ==="
    tool ffprobe -v error -select_streams v:0 -show_entries packet=pts_time,flags -of csv=p=0 "/out/$FILE" | grep ',K' | head -15
  else
    echo "No video file was created."
  fi
  echo "=== Finished $(date +%T) ==="
} 2>&1 | redact | tee "$REPORT"

echo "Report: $REPORT"
echo "Clip:   $OUT/$FILE"
