"""Read-only summaries for the dashboard: review counts, storage forecast, camera outages."""
import shutil, time
from datetime import datetime
from common import *
from events_store import *

def keep_days(rec):
    return int(rec.get("keep_days", 5))

def event_list(rec):
    events = load_events()
    for e in events:
        e["expiring"] = expires_next_day(e)
    pending = [e for e in events if waiting(e)]
    return {"events": events[:1500], "total": len(events), "waiting": len(pending),
            "expiring": sum(e["expiring"] for e in pending)}

GAP = 300   # events of the same kind closer than this (seconds) are one period

def summary_days():
    return sorted({e["date"] for e in load_events()}, reverse=True)

def daily_summary(day):
    """Per kind, the periods during which it was detected. False alarms and still-open events are left out."""
    kinds = {}
    for e in load_events(day):
        review = e.get("review") or {}
        if e["open"] or review.get("labels") == ["false_alarm"]:
            continue
        names = review.get("labels") or e.get("labels") or ["unsure movement"]
        for name in names:
            kinds.setdefault(name, []).append((e["start"], e["end"]))
    out = []
    for name, spans in kinds.items():
        windows = []
        for a, b in sorted(spans):
            if windows and a - windows[-1][1] <= GAP:
                windows[-1][1] = max(windows[-1][1], b)
                windows[-1][2] += 1
            else:
                windows.append([a, b, 1])
        out.append({"kind": name, "count": sum(w[2] for w in windows), "periods": [
            {"from": f"{datetime.fromtimestamp(a):%H:%M:%S}", "to": f"{datetime.fromtimestamp(b):%H:%M:%S}", "events": n}
            for a, b, n in windows]})
    out.sort(key=lambda k: (k["kind"] == "unsure movement", k["kind"]))
    return {"date": day, "kinds": out, "text": summary_text(day, out)}

def summary_text(day, kinds):
    lines = [f"Summary {day}"]
    for k in kinds:
        label = k["kind"].capitalize()
        for p in k["periods"]:
            lines.append(f"{label}: {p['from']} - {p['to']}" + (f" ({p['events']} events)" if p["events"] > 1 else ""))
    if len(lines) == 1:
        lines.append("Nothing detected.")
    return "\n".join(lines)

def clip_index(day):
    """Per clip name: its event id, label, best detection confidence and boxes (for thumbnails)."""
    out = {}
    for e in load_events(day):
        mark = e.get("clip") or {}
        if mark.get("status") == "done" and mark.get("name"):
            guess, review = e.get("guess") or {}, e.get("review")
            out[mark["name"]] = {"id": e["id"], "label": e["label"], "status": e["status"],
                                 "conf": max(guess.values()) if guess else 0, "boxes": e.get("boxes", []),
                                 "review": review.get("labels") if review else None, "other": review.get("other") if review else None}
    return out

def clip_marks(day, name):
    """Where movement starts and ends inside a clip, in seconds from the clip's first frame (+-1 keyframe)."""
    for e in load_events(day):
        mark = e.get("clip") or {}
        if mark.get("status") == "done" and mark.get("name") == name and e.get("clip_start") is not None:
            return {"start": round(e["start"] - e["clip_start"], 1), "end": round(e["end"] - e["clip_start"], 1)}
    return {}

def locate(record):
    """The finished recording, and position in it, where an event's clip would begin."""
    for moment in (record.get("clip_start", 0), record.get("start", 0)):
        day = f"{datetime.fromtimestamp(moment):%Y-%m-%d}"
        folder = REC / day
        if not folder.is_dir():
            continue
        for v in videos(folder):
            start = datetime.strptime(f"{day} {v.name[:8]}", "%Y-%m-%d %H-%M-%S").timestamp()
            length = name_seconds(v.name)
            if length is None:
                if moment >= start:
                    return {"pending": True}
            elif start - 2 <= moment < start + length:
                return {"date": day, "name": v.name, "offset": max(0, round(moment - start, 1))}
    return {"missing": True}

def union_seconds(spans):
    total, end = 0.0, 0.0
    for a, b in sorted(spans):
        if b > end:
            total += b - max(a, end)
            end = b
    return total

def forecast(rec, events):
    recorded = days()
    finished = [(v.stat().st_size, name_seconds(v.name)) for d in recorded for v in videos(d)]
    used = sum(size for size, _ in finished)
    recent = [(size, secs) for size, secs in finished if secs][-24:]
    seconds = sum(secs for _, secs in recent)
    per_day = sum(size for size, _ in recent) / seconds * 86400 if seconds >= 600 else 0
    pictures = sum(f.stat().st_size for d in event_days() for f in d.iterdir() if f.is_file())
    clip_bytes = sum(f.stat().st_size for d in clip_days() for f in clips(d.name))
    free, floor = shutil.disk_usage(REC).free, float(rec.get("floor_gb", 20)) * 1e9
    analysed, spans = 0.0, {"confirmed": [], "unsure": []}
    for folder in event_days()[-7:]:
        covered = read_json(folder / "coverage.spans", [])
        analysed += sum(b - a for a, b in covered)
        for e in events:
            if e["date"] == folder.name and not e["open"]:
                spans[e["status"]].append((e["clip_start"], e["clip_end"]))
    out = {"keep_days": keep_days(rec), "per_day": per_day, "recordings": used, "pictures": pictures, "clips": clip_bytes,
           "room": max(0, free - floor), "analysed_hours": round(analysed / 3600, 1), "plan": None}
    if per_day and analysed >= 3600:
        share = {k: min(1.0, union_seconds(v) / analysed) for k, v in spans.items()}
        plan = {"full": keep_days(rec) * per_day, "confirmed": 10 * per_day * share["confirmed"],
                "unsure": 5 * per_day * share["unsure"]}
        plan["total"] = sum(plan.values())
        out["plan"] = plan
        out["share"] = {k: round(100 * v, 1) for k, v in share.items()}
    return out

def note_camera(up, misses):
    path = DATA / "camera.json"
    state = read_json(path, {})
    if misses == 1:
        return  # one missed check is not an outage yet
    if state.get("up") != up:
        stamp = f"{datetime.now():%d %b %H:%M}"
        history = state.get("log", [])
        if "up" in state or not up:
            history = [f"{stamp}  Camera {'back online' if up else 'offline'}"] + history[:19]
        write_json(path, {"up": up, "since": time.time(), "log": history})

def summary(rec):
    events = load_events()
    pending = [e for e in events if waiting(e)]
    detector = read_json(DATA / "detector.json", {})
    today = f"{datetime.now():%Y-%m-%d}"
    return {"detector": {**detector, "alive": time.time() - detector.get("beat", 0) < 20,
                         "enabled": settings()["enabled"]},
            "events_today": sum(e["date"] == today for e in events),
            "clipper": {**read_json(DATA / "clipper.json", {}), "alive": time.time() - read_json(DATA / "clipper.json", {}).get("beat", 0) < 90},
            "clips_today": len(clips(today)),
            "review": {"waiting": len(pending), "expiring": sum(expires_next_day(e) for e in pending)},
            "camera_info": read_json(DATA / "camera.json", {}), "forecast": forecast(rec, events)}
