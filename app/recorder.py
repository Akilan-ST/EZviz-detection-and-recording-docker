import os, shlex, shutil, signal, subprocess, threading, time, queue
from collections import deque
from datetime import datetime, timedelta
from common import *
from events_store import pending_clips, age_days

SOURCE = os.getenv("SOURCE_URL", "rtsp://127.0.0.1:8654/ezviz_cam?video=h264&audio=aac")
INPUT_ARGS = os.getenv("INPUT_ARGS", "-rtsp_transport tcp -timeout 15000000 -analyzeduration 10000000 -probesize 10000000")
SEGMENT = int(os.getenv("SEGMENT_SECONDS", "3600"))
KEEP_DAYS = max(1, int(os.getenv("RETENTION_DAYS", "5")))
FLOOR = float(os.getenv("MIN_FREE_GB", "20"))
RESUME = FLOOR + float(os.getenv("RESUME_MARGIN_GB", "5"))
STALL = int(os.getenv("STALL_SECONDS", "45"))

events = deque(read_json(DATA / "events.json", []), maxlen=40)
jobs = queue.Queue()
quit_flag = threading.Event()

def log(msg):
    line = f"{datetime.now():%d %b %H:%M:%S}  {msg}"
    print(line, flush=True)
    events.appendleft(line)
    write_json(DATA / "events.json", list(events))

def free_gb():
    return shutil.disk_usage(REC).free / 1e9

def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=300)
    try:
        return float(r.stdout)
    except ValueError:
        return 0.0

def unique(path):
    stem, n, out = path.stem, 2, path
    while out.exists():
        out, n = path.with_name(f"{stem}_{n}.mp4"), n + 1
    return out

def finalize(path):
    """Rename a closed segment to start_to_end and queue the seek-friendly remux."""
    if not path.exists():
        return
    seconds = probe(path)
    if seconds <= 0:
        if path.stat().st_size == 0:
            path.unlink()
        else:  # unreadable: keep the bytes, set the file aside
            os.rename(path, path.with_name(path.name + ".bad"))
            log(f"Unreadable file kept as {path.name}.bad")
        return
    start = path.name.split("_to_")[0]
    t0 = datetime.strptime(f"{day_of(path)} {start}", "%Y-%m-%d %H-%M-%S")
    end = t0 + timedelta(seconds=round(seconds))
    final = unique(path.with_name(f"{start}_to_{end:%H-%M-%S}.mp4"))
    os.rename(path, final)
    log(f"Saved {day_of(path)}/{final.name}")
    jobs.put(final)

def remux_worker():
    while True:
        path = jobs.get()
        tmp = path.with_name(path.name + ".tmp")
        try:
            size = path.stat().st_size
            if free_gb() - size / 1e9 < FLOOR:
                continue
            subprocess.run(["nice", "-n", "15", "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path),
                            "-map", "0", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(tmp)],
                           check=True, timeout=1800)
            if path.exists() and abs(probe(tmp) - probe(path)) < 2:
                os.replace(tmp, path)
        except Exception as e:
            log(f"Optimise skipped for {path.name}: {type(e).__name__}")
        finally:
            tmp.unlink(missing_ok=True)

waiting_logged = {}

def cleanup(today):
    """Call only while today's video is growing. Keeps the newest KEEP_DAYS recorded days."""
    found = days()
    if not found or found[-1].name != today:
        return  # a later-dated folder exists: clock is suspect, delete nothing
    for folder in found[:-KEEP_DAYS]:
        try:     # clips not cut yet still need this day's video (give up waiting after 4 days)
            if pending_clips(folder.name) and age_days(folder.name, today) < 4:
                if waiting_logged.get(folder.name) != today:
                    waiting_logged[folder.name] = today
                    log(f"Cleanup: keeping {folder.name} until its clips are cut")
                continue
        except Exception as exc:
            log(f"Cleanup: clip check failed ({exc}); keeping {folder.name}")
            continue
        removed = kept = 0
        for video in videos(folder):
            if lock_path(video).exists():
                kept += 1
                continue
            video.unlink(missing_ok=True)
            removed += 1
        if removed:
            log(f"Cleanup: removed {removed} file(s) from {folder.name}" + (f", kept {kept} locked" if kept else ""))
        for leftover in (folder / SUB, folder):
            try:
                leftover.rmdir()  # succeeds only when empty; detection clips keep their day folder
            except OSError:
                pass

def make_folders():
    for offset in (0, 1):
        (REC / f"{datetime.now() + timedelta(days=offset):%Y-%m-%d}" / SUB).mkdir(parents=True, exist_ok=True)

def prune_empty_folders():
    for d in REC.iterdir():
        if DAY_RE.match(d.name) and d.is_dir():
            for leftover in (d / SUB, d / CLIPS, d):
                try:
                    leftover.rmdir()
                except OSError:
                    pass

def partials():
    found = list(REC.glob("????-??-??/*_to_recording*.mp4")) + list(REC.glob(f"????-??-??/{SUB}/*_to_recording*.mp4"))
    return sorted(found, key=lambda p: (day_of(p), p.name))

def migrate():
    """Move finished files from older versions (day folder) into the recordings/ subfolder."""
    for d in REC.iterdir():
        if not (DAY_RE.match(d.name) and d.is_dir() and not d.is_symlink()):
            continue
        for f in d.iterdir():
            if FILE_RE.match(f.name) and "_to_recording" not in f.name and f.is_file() and not f.is_symlink():
                (d / SUB).mkdir(exist_ok=True)
                target = d / SUB / f.name
                if not target.exists():
                    os.rename(f, target)
                    lock = lock_path(f)
                    if lock.exists():
                        os.rename(lock, lock_path(target))

audio_ok = None   # None = not checked yet; True/False = what the camera stream offered when ffmpeg started

def source_has_audio():
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-rw_timeout", "15000000", "-rtsp_transport", "tcp", "-analyzeduration", "10000000", "-probesize", "10000000", "-select_streams", "a",
                              "-show_entries", "stream=codec_name", "-of", "csv=p=0", SOURCE],
                             capture_output=True, text=True, timeout=30).stdout
        return bool(out.strip())
    except Exception:
        return False

def start_ffmpeg():
    global audio_ok
    make_folders()
    # ffmpeg decides its tracks once, at start. If the stream shows no audio yet (camera still connecting), wait and look again.
    for attempt in range(3):
        audio_ok = source_has_audio()
        if audio_ok or quit_flag.is_set():
            break
        time.sleep(4)
    if not audio_ok:
        log("Recording WITHOUT sound: the camera stream offers no audio (check the camera's microphone setting)")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *shlex.split(INPUT_ARGS),
           "-use_wallclock_as_timestamps", "1", "-i", SOURCE, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "48k",   # re-encode audio: the camera's raw AAC copies into an unreadable track
           "-f", "segment", "-segment_time", str(SEGMENT), "-segment_atclocktime", "1",
           "-reset_timestamps", "1", "-segment_format", "mp4",
           "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
           "-strftime", "1", str(REC / "%Y-%m-%d" / SUB / "%H-%M-%S_to_recording.mp4")]
    errlog = open(DATA / "ffmpeg.log", "w")
    return subprocess.Popen(cmd, stdout=errlog, stderr=errlog)

def stop_ffmpeg(proc):
    if proc and proc.poll() is None:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

def last_error():
    try:
        lines = (DATA / "ffmpeg.log").read_text(errors="replace").strip().splitlines()
        return lines[-1][:200] if lines else ""
    except OSError:
        return ""

def main():
    signal.signal(signal.SIGTERM, lambda *_: quit_flag.set())
    signal.signal(signal.SIGINT, lambda *_: quit_flag.set())
    for stale in list(REC.glob("????-??-??/*.mp4.tmp")) + list(REC.glob(f"????-??-??/{SUB}/*.mp4.tmp")):
        stale.unlink()
    for p in partials():
        finalize(p)
    try:
        migrate()
    except OSError as exc:
        log(f"Folder move skipped: {type(exc).__name__}")
    threading.Thread(target=remux_worker, daemon=True).start()

    proc = None
    state, since, error, low = "off", time.time(), "", False
    active, size, grew, started, retry_at, fails, last_clean = None, 0, 0, 0, 0, 0, 0
    samples = deque(maxlen=60)

    def halt():
        nonlocal proc, active, size
        stop_ffmpeg(proc)
        proc, active, size = None, None, 0
        samples.clear()
        for p in partials():
            finalize(p)

    log("Recorder service started")
    while not quit_flag.is_set():
        now = time.time()
        wanted = read_json(DATA / "control.json", {}).get("recording", False)
        free = free_gb()
        low = free < (RESUME if low else FLOOR)
        new = state
        if not wanted or low:
            if proc:
                halt()
                log("Recording stopped" + (": disk space low" if wanted else " by user"))
            new, error, fails, retry_at = ("low_disk" if wanted else "off"), "", 0, 0
        elif proc is None:
            new = "reconnecting" if fails else "starting"
            if now >= retry_at:
                proc, started, grew = start_ffmpeg(), now, now
        else:
            make_folders()
            parts = partials()
            newest = parts[-1] if parts else None
            for old in parts[:-1]:
                finalize(old)
            current = newest.stat().st_size if newest and newest.exists() else 0
            if newest != active:
                active, size = newest, 0
                samples.clear()
            if current > size:
                if size > 0:  # growth seen twice: video really is arriving
                    grew, new, error = now, "recording", ""
                    fails = 0
                    if now - last_clean > 60 or state != "recording":
                        cleanup(day_of(active))
                        last_clean = now
                size = current
                samples.append((now, current))
            if proc.poll() is not None or now - grew > STALL:
                error = last_error() or ("No video data arriving" if proc.poll() is None else "Recorder stopped")
                halt()
                fails += 1
                retry_at = now + (5, 10, 30, 60)[min(fails, 4) - 1]
                new = "reconnecting"
                if fails == 1:
                    log("Stream lost, retrying")
        if new != state:
            state, since = new, now
            if new == "recording":
                log("Recording")
        rate = 0.0
        if len(samples) > 1 and samples[-1][0] - samples[0][0] >= 10:
            rate = (samples[-1][1] - samples[0][1]) * 8 / (samples[-1][0] - samples[0][0]) / 1e6
        write_json(DATA / "status.json", {
            "beat": now, "wanted": wanted, "state": state, "since": since, "error": error,
            "file": f"{day_of(active)}/{active.name}" if active else None, "size": size,
            "mbps": round(rate, 3), "free_gb": round(free, 1), "floor_gb": FLOOR,
            "keep_days": KEEP_DAYS, "audio": audio_ok, "events": list(events)[:12]})
        quit_flag.wait(2)
    halt()
    prune_empty_folders()
    log("Recorder service stopped")

if __name__ == "__main__":
    main()
