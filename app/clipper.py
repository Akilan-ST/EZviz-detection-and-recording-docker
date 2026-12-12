"""Phase 2 clip cutter. Copies finished events out of FINISHED hourly recordings into <day>/detection/.
Recordings are only read. Clips are stream copies (no re-encoding), so cut points snap to the nearest keyframe."""
import os, shutil, signal, subprocess, sys, tempfile, threading, time
from datetime import datetime
from common import *
from events_store import *
import insights

TICK = int(os.getenv("CLIP_TICK", "20"))
SETTLE = 5                 # seconds after an event's end before cutting
MAX_PER_TICK = 6
MIN_FREE_GB = float(os.getenv("CLIP_MIN_FREE_GB", "3"))
quit_flag = threading.Event()

def log(msg):
    print(f"{datetime.now():%d %b %H:%M:%S}  {msg}", flush=True)

def segments():
    """(start, end, path) of every recording, oldest first. end is None while the file is still recording."""
    out = []
    for d in days():
        for v in videos(d):
            start = datetime.strptime(f"{d.name} {v.name[:8]}", "%Y-%m-%d %H-%M-%S").timestamp()
            n = name_seconds(v.name)
            out.append((start, None if n is None else start + n, v))
    return sorted(out, key=lambda s: s[0])

def plan(clip_start, clip_end, segs, now):
    """-> ("wait",) | ("missing",) | ("cut", [(path, seek, length)])"""
    parts = []
    for start, end, path in segs:
        if start >= clip_end:
            continue
        if end is None:                       # still being written: it holds part of this span
            return ("wait",)
        if end <= clip_start:
            continue
        seek, stop = max(0.0, clip_start - start), min(end - start, clip_end - start)
        if stop - seek >= 1:
            parts.append((path, seek, stop - seek))
    if parts:
        return ("cut", parts)
    return ("wait",) if now - clip_end < 900 else ("missing",)

def run(cmd):
    subprocess.run(["nice", "-n", "15", *cmd], check=True, timeout=900,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, timeout=120)
    try:
        return float(r.stdout)
    except ValueError:
        return 0.0

def cut(parts, out):
    """Write out atomically. Returns its length in seconds."""
    tmp = out.with_name(out.name + ".tmp")
    work = Path(tempfile.mkdtemp(prefix="cut-", dir=out.parent))
    try:
        pieces = []
        for i, (path, seek, length) in enumerate(parts):
            piece = work / f"p{i}.mp4"
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{seek:.2f}", "-i", str(path), "-t", f"{length:.2f}",
                 "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart",
                 "-f", "mp4", str(piece)])
            pieces.append(piece)
        if len(pieces) == 1:
            shutil.move(str(pieces[0]), tmp)
        else:
            lst = work / "list.txt"
            lst.write_text("".join(f"file '{p}'\n" for p in pieces))
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                 "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(tmp)])
        seconds = duration(tmp)
        if seconds < 0.5 * sum(p[2] for p in parts):
            raise RuntimeError(f"clip too short ({seconds:.1f} s)")
        os.replace(tmp, out)
        return seconds
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)

def clip_name(e):
    suffix = e["id"][19:]                     # "_2" when two events began in the same second
    return f"{datetime.fromtimestamp(e['start']):%H-%M-%S}_{e['label']}{suffix}.mp4"

def process(e, segs, now):
    """Returns 'cut', 'skip' or 'wait'."""
    mark = event_path(e["id"], ".clip.json")
    old = e.get("clip") or {}
    if old.get("status") in ("done", "missing", "skipped") or old.get("tries", 0) >= 3:
        return "skip"
    review = (e.get("review") or {}).get("labels") or []
    if review == ["false_alarm"]:
        write_json(mark, {"status": "skipped", "why": "false alarm", "at": now})
        return "skip"
    if now < e["clip_end"] + SETTLE:
        return "wait"
    decision = plan(e["clip_start"], e["clip_end"], segs, now)
    if decision[0] == "wait":
        return "wait"
    if decision[0] == "missing":
        write_json(mark, {"status": "missing", "at": now})
        log(f"No recording covers event {e['id']}")
        return "skip"
    day = f"{datetime.fromtimestamp(e['start']):%Y-%m-%d}"
    folder = REC / day / CLIPS
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / clip_name(e)
    try:
        seconds = duration(out) if out.exists() else cut(decision[1], out)   # finished before a crash: just record it
    except Exception as exc:
        err = getattr(exc, "stderr", b"") or b""
        detail = (err.decode(errors="replace").strip().splitlines() or [str(exc)])[-1][:160]
        write_json(mark, {"status": "failed", "tries": old.get("tries", 0) + 1, "error": detail, "at": now})
        log(f"Cut failed for {e['id']}: {detail}")
        return "skip"
    write_json(mark, {"status": "done", "date": day, "name": out.name, "seconds": round(seconds, 1), "at": now})
    log(f"Clip {day}/{CLIPS}/{out.name} ({round(seconds)} s)")
    return "cut"

def clip_file(e):
    mark = e.get("clip") or {}
    name = mark.get("name", "")
    if mark.get("status") != "done" or "/" in name or "\\" in name or not name:
        return None
    return REC / mark.get("date", e["date"]) / CLIPS / name

def drop_event(e):
    for suffix in (".json", ".review.json", ".jpg", ".clip.json"):
        event_path(e["id"], suffix).unlink(missing_ok=True)

def retention(now=None):
    """Rules: false alarm = clip deleted at once; unsure/unreviewed 5 days; confirmed or reviewed 10 days.
    The event day is day 1. Age-based removal runs only while the recorder really records and the date looks right."""
    now = now or time.time()
    today = f"{datetime.fromtimestamp(now):%Y-%m-%d}"
    rec = read_json(DATA / "status.json", {})
    safe = rec.get("state") == "recording" and now - rec.get("beat", 0) <= 15
    recorded = [d.name for d in days()]
    safe = safe and bool(recorded) and recorded[-1] == today
    for e in load_events():
        keep = keep_days_for(e)
        if keep == 0:
            f = clip_file(e)
            if f and f.exists():
                f.unlink()
                log(f"False alarm: deleted clip {f.name}")
            if (e.get("clip") or {}).get("status") != "skipped":
                write_json(event_path(e["id"], ".clip.json"), {"status": "skipped", "why": "false alarm", "at": now})
            continue
        if safe and age_days(e["date"], today) >= keep and not e["open"]:
            f = clip_file(e)
            if f:
                f.unlink(missing_ok=True)
            drop_event(e)
            log(f"Expired {e['id']} after {keep} days")
    if not safe:
        return
    for d in clip_days():
        if (datetime.fromisoformat(today) - datetime.fromisoformat(d.name)).days >= MAX_AGE_DAYS:
            for f in clips(d.name):
                f.unlink(missing_ok=True)
            for leftover in (d / CLIPS, d / SUB, d):
                try:
                    leftover.rmdir()
                except OSError:
                    pass
            log(f"Removed clips older than {MAX_AGE_DAYS} days: {d.name}")
        elif d.name != today and not clips(d.name):
            try:
                (d / CLIPS).rmdir()
            except OSError:
                pass
    sweep_old_days(today)

def sweep_old_days(today):
    """Delete a day folder (summary.txt and empty sub-folders included) once it is MAX_AGE_DAYS old and holds no video."""
    for d in sorted(REC.iterdir()):
        if not (DAY_RE.match(d.name) and d.is_dir()):
            continue
        if (datetime.fromisoformat(today) - datetime.fromisoformat(d.name)).days < MAX_AGE_DAYS:
            continue
        if any(d.rglob("*.mp4")):
            continue
        shutil.rmtree(d, ignore_errors=True)
        log(f"Removed empty day folder {d.name}")

def write_summaries(now=None):
    """summary.txt in today's and yesterday's day folder: when each kind was detected."""
    now = now or time.time()
    for back in (0, 1):
        day = f"{datetime.fromtimestamp(now - back * 86400):%Y-%m-%d}"
        if (REC / day).is_dir():
            text = insights.daily_summary(day)["text"] + "\n"
            target = REC / day / "summary.txt"
            if not target.exists() or target.read_text() != text:
                target.write_text(text)

def tick(state):
    now = time.time()
    events = [e for e in load_events() if not e["open"] and e.get("clip_end")]
    age = lambda e: (datetime.now() - datetime.fromtimestamp(e["start"])).days
    todo = [e for e in reversed(events) if age(e) < MAX_AGE_DAYS and
            (e.get("clip") or {}).get("status") not in ("done", "missing", "skipped") and (e.get("clip") or {}).get("tries", 0) < 3]
    if todo and shutil.disk_usage(REC).free / 1e9 >= MIN_FREE_GB:
        segs, cut_now = segments(), 0
        for e in todo:
            if cut_now >= MAX_PER_TICK or quit_flag.is_set():
                break
            if process(e, segs, now) == "cut":
                cut_now += 1
                state["cut"] += 1
                state["last"] = clip_name(e)
        todo = [e for e in load_events() if not e["open"] and e.get("clip_end") and age(e) < MAX_AGE_DAYS and
                (e.get("clip") or {}).get("status") not in ("done", "missing", "skipped") and (e.get("clip") or {}).get("tries", 0) < 3]
    state["pending"] = len(todo)
    write_json(DATA / "clipper.json", {"beat": time.time(), "pending": state["pending"], "cut": state["cut"],
                                       "last": state["last"]})

def main():
    signal.signal(signal.SIGTERM, lambda *_: quit_flag.set())
    signal.signal(signal.SIGINT, lambda *_: quit_flag.set())
    state, last_clean = {"cut": 0, "last": "", "pending": 0}, 0
    for stale in REC.glob(f"????-??-??/{CLIPS}/*.tmp"):
        stale.unlink(missing_ok=True)
    for stale in REC.glob(f"????-??-??/{CLIPS}/cut-*"):
        shutil.rmtree(stale, ignore_errors=True)
    log("Clip cutter started")
    while not quit_flag.is_set():
        try:
            tick(state)
            if time.time() - last_clean > 300:
                retention()
                write_summaries()
                last_clean = time.time()
        except Exception as exc:       # never stop: report and try again
            log(f"Problem: {type(exc).__name__}: {exc}")
        if "--once" in sys.argv:
            break
        quit_flag.wait(TICK)
    log("Clip cutter stopped")

if __name__ == "__main__":
    main()
