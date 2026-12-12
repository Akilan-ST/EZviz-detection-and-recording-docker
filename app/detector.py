"""Phase 1 detector: watches the local stream and records events. It never touches recordings."""
import os, queue, shlex, signal, statistics, subprocess, threading, time
from collections import deque
from datetime import datetime
import cv2, numpy as np
from common import *
from detect_core import *
from events_store import *

SOURCE = os.getenv("DETECT_URL", "rtsp://127.0.0.1:8654/ezviz_cam?video=h264")
INPUT_ARGS = os.getenv("INPUT_ARGS", "-rtsp_transport tcp -timeout 15000000")
MODEL = os.getenv("MODEL_PATH", "/models/yolox_nano.onnx")
HWDEC = os.getenv("HW_DECODE", "auto")       # auto | off
FPS, AI_HZ = 5, 2
quit_flag = threading.Event()

class Frames(threading.Thread):
    def __init__(self, hw):
        super().__init__(daemon=True)
        self.hw = hw
        accel = ["-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128",
                 "-hwaccel_output_format", "vaapi"] if hw else []
        chain = f"fps={FPS},scale_vaapi=w={W}:h={H},hwdownload,format=nv12" if hw else f"fps={FPS},scale={W}:{H}"
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *accel, *shlex.split(INPUT_ARGS),
               "-i", SOURCE, "-an", "-vf", chain, "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=open(DATA / "detector-ffmpeg.log", "w"))
        self.q, self.got, self.dropped = queue.Queue(maxsize=FPS * 2), 0, 0
        self.start()
    def run(self):
        size = W * H * 3
        while True:
            raw = self.proc.stdout.read(size)
            if len(raw) < size:
                break
            self.got += 1
            item = (time.time(), np.frombuffer(raw, np.uint8).reshape(H, W, 3))
            try:
                self.q.put_nowait(item)
            except queue.Full:
                self.dropped += 1
        self.proc.wait()
    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

def write_jpg(path, frame):
    ok, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if ok:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data.tobytes())
        os.replace(tmp, path)

def new_id(start):
    base = f"{datetime.fromtimestamp(start):%Y-%m-%d_%H-%M-%S}"
    event_id, n = base, 2
    while event_path(event_id).exists():
        event_id, n = f"{base}_{n}", n + 1
    return event_id

def save(e, open_):
    folder = event_path(e["id"]).parent
    folder.mkdir(parents=True, exist_ok=True)
    if e["dirty"] and e["picture"] is not None:
        write_jpg(event_path(e["id"], ".jpg"), e["picture"])
        e["dirty"] = False
    write_json(event_path(e["id"]), describe(e, open_))

class Coverage:
    """Which times were really analysed. Later cleanup must never treat other times as 'nothing found'."""
    def __init__(self):
        self.day, self.spans, self.saved = None, [], 0
    def add(self, t):
        day = f"{datetime.fromtimestamp(t):%Y-%m-%d}"
        if day != self.day:
            self.save()
            self.day, self.spans = day, read_json(ROOT / day / "coverage.spans", [])
        if self.spans and 0 <= t - self.spans[-1][1] <= 3:
            self.spans[-1][1] = t
        else:
            self.spans.append([t, t])
        if t - self.saved > 10:
            self.save()
            self.saved = t
    def save(self):
        if self.day:
            (ROOT / self.day).mkdir(parents=True, exist_ok=True)
            write_json(ROOT / self.day / "coverage.spans", self.spans)

def close_leftovers():
    """Events left open by a crash or power cut are closed with what was saved."""
    for e in load_events():
        if e["open"]:
            path = event_path(e["id"])
            record = read_json(path, {})
            record.update(open=False, clip_end=record.get("end", 0) + POST)
            write_json(path, record)

def housekeeping():
    rec = read_json(DATA / "status.json", {})
    if rec.get("state") != "recording" or time.time() - rec.get("beat", 0) > 15:
        return
    recorded = [d.name for d in days()]
    for day in prune_events(recorded, int(rec.get("keep_days", 5)), f"{datetime.now():%Y-%m-%d}"):
        print(f"Removed old review data for {day}", flush=True)

def main():
    signal.signal(signal.SIGTERM, lambda *_: quit_flag.set())
    signal.signal(signal.SIGINT, lambda *_: quit_flag.set())
    cv2.setNumThreads(1)
    ROOT.mkdir(parents=True, exist_ok=True)
    close_leftovers()
    model = YoloxNano(MODEL)
    motion, builder, coverage = Motion(), EventBuilder(), Coverage()
    use_hw = HWDEC != "off" and os.path.exists("/dev/dri/renderD128")
    src, started, last_frame, first_frame = None, 0, 0, 0
    next_ai = last_status = last_save = last_latest = last_clean = 0
    ai_ms, ai_times, frame_times = deque(maxlen=60), deque(), deque()
    error, last_motion = "", 0

    def apply(changes):
        for kind, e in changes:
            if kind == "open":
                e["id"] = new_id(e["start"])
                print(f"Event {e['id']} started", flush=True)
            else:
                save(e, False)
                r = describe(e)
                print(f"Event {e['id']}: {r['label']}, {round(r['end'] - r['start'])} s", flush=True)
                continue
            save(e, True)

    def stop_source():
        nonlocal src
        if src:
            src.close()
            src = None
        apply(builder.flush())
        motion.reset()

    print("Detector started", flush=True)
    while not quit_flag.is_set():
        now = time.time()
        s = settings()
        profile = profile_now(s)
        level = LEVELS[s[profile]]
        state = "off"
        if s["enabled"]:
            if src is None:
                src, started, last_frame, first_frame = Frames(use_hw), now, 0, 0
            item = None
            try:
                item = src.q.get(timeout=1)
            except queue.Empty:
                pass
            if item:
                t, frame = item
                last_frame, error = t, ""
                frame_times.append(t)
                coverage.add(t)
                first_frame = first_frame or t
                moving = motion.boxes(frame, level, s["zones"])
                if t - first_frame < 3:  # a new connection starts with a burst of old frames
                    moving = []
                if moving:
                    last_motion = t
                found = None
                if (builder.event or t - last_motion < 2) and t >= next_ai:
                    next_ai = max(next_ai + 1 / AI_HZ, t + 0.5 / AI_HZ)  # no catch-up bursts
                    began = time.perf_counter()
                    found = [d for d in detect_zoomed(model, frame, moving, level["see"])
                             if not in_zone(d[2], s["zones"])]
                    ai_ms.append((time.perf_counter() - began) * 1000)
                    ai_times.append(t)
                apply(builder.update(t, moving, found, level, frame))
                if t - last_latest > 10:
                    write_jpg(DATA / "latest.jpg", frame)
                    last_latest = t
                if builder.event and t - last_save > 5:
                    save(builder.event, True)
                    last_save = t
            stalled = time.time() - (last_frame or started) > (20 if last_frame else 30)
            if src and (stalled or (src.proc.poll() is not None and src.q.empty())):
                if src.got == 0 and src.hw:
                    use_hw = False
                    print("Intel graphics decoding gave no video; using software decoding", flush=True)
                error = "No video from the stream; retrying"
                stop_source()
                quit_flag.wait(5)
            state = "running" if last_frame and time.time() - last_frame < 5 else "waiting_video"
        else:
            stop_source()
            quit_flag.wait(1)
        now = time.time()
        for q in (ai_times, frame_times):
            while q and now - q[0] > 30:
                q.popleft()
        if now - last_status > 2:
            span = max(1.0, min(30.0, now - frame_times[0])) if frame_times else 30.0
            write_json(DATA / "detector.json", {
                "beat": now, "state": state, "error": error, "profile": profile, "level": s[profile],
                "decode": ("Intel graphics" if use_hw else "software"), "fps": round(len(frame_times) / span, 1),
                "ai_per_s": round(len(ai_times) / span, 1),
                "ai_ms": round(statistics.median(ai_ms)) if ai_ms else None,
                "dropped": src.dropped if src else 0, "event_open": bool(builder.event)})
            last_status = now
        if now - last_clean > 300:
            try:
                housekeeping()
            except OSError as exc:
                print(f"Cleanup problem: {exc}", flush=True)
            last_clean = now
    stop_source()
    coverage.save()
    print("Detector stopped", flush=True)

if __name__ == "__main__":
    main()
