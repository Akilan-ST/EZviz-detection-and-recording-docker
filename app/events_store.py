"""Event records and settings shared by the detector and the web app.
detect/<date>/<id>.json   written by the detector only
detect/<date>/<id>.review.json   written by the web app only
detect/<date>/<id>.jpg    clean review picture"""
import re, shutil
from datetime import date, datetime
from common import *
from levels import *

ROOT = DATA / "detect"
ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d\d-\d\d-\d\d(_\d+)?$")
REVIEW_LABELS = ["person", "vehicle", "cat", "dog", "bird", "other", "false_alarm"]
MAX_AGE_DAYS = 10
KEEP_UNSURE, KEEP_CONFIRMED = 5, 10   # days a clip and its review data are kept; the event day counts as day 1
DEFAULTS = {"enabled": True, "day_start": "06:00", "night_start": "18:30",
            "day": "medium", "night": "medium", "zones": []}

def settings():
    return {**DEFAULTS, **read_json(DATA / "detect_settings.json", {})}

def clean_settings(value):
    """Validate settings from the browser. Raises ValueError."""
    out = dict(DEFAULTS)
    if not isinstance(value, dict) or not isinstance(value.get("enabled"), bool):
        raise ValueError("enabled")
    out["enabled"] = value["enabled"]
    for key in ("day_start", "night_start"):
        datetime.strptime(str(value.get(key)), "%H:%M")
        out[key] = value[key]
    for key in ("day", "night"):
        if value.get(key) not in LEVELS:
            raise ValueError(key)
        out[key] = value[key]
    zones = value.get("zones")
    if not isinstance(zones, list) or len(zones) > 12:
        raise ValueError("zones")
    out["zones"] = []
    for z in zones:
        if (not isinstance(z, list) or len(z) != 4 or
                not all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in z)):
            raise ValueError("zone")
        out["zones"].append([round(float(v), 4) for v in z])
    return out

def profile_now(s, now=None):
    clock = f"{now or datetime.now():%H:%M}"
    a, b = s["day_start"], s["night_start"]
    is_day = a <= clock < b if a <= b else clock >= a or clock < b
    return "day" if is_day else "night"

def event_path(event_id, suffix=".json"):
    if not ID_RE.match(event_id):
        raise ValueError("bad id")
    return ROOT / event_id[:10] / (event_id + suffix)

def event_days():
    if not ROOT.is_dir():
        return []
    return sorted(d for d in ROOT.iterdir() if DAY_RE.match(d.name) and d.is_dir() and not d.is_symlink())

def load_events(only=None):
    """All events (or those of one day), newest first, with the review merged in."""
    out = []
    for folder in reversed(event_days()):
        if only and folder.name != only:
            continue
        for f in sorted(folder.glob("*.json"), reverse=True):
            if f.name.endswith(".review.json") or not ID_RE.match(f.stem):
                continue
            record = read_json(f, None)
            if record:
                record["id"], record["date"] = f.stem, folder.name
                record["review"] = read_json(folder / f"{f.stem}.review.json", None)
                record["clip"] = read_json(folder / f"{f.stem}.clip.json", None)
                out.append(record)
    return out

def waiting(e):
    return e["status"] == "unsure" and not e["review"] and not e["open"]

def age_days(day, today=None):
    return (date.fromisoformat(today or f"{datetime.now():%Y-%m-%d}") - date.fromisoformat(day)).days

def keep_days_for(e):
    """How long an event's clip and review data stay. 0 = delete now (marked false alarm).
    Confirmed by the detector, or answered by you: 10 days. Unsure and not reviewed: 5 days."""
    review = e.get("review")
    if review and review.get("labels") == ["false_alarm"]:
        return 0
    return KEEP_CONFIRMED if review or e["status"] == "confirmed" else KEEP_UNSURE

def expires_next_day(e, today=None):
    """True when the event is removed as soon as the next day starts (and nothing you did can change that except reviewing)."""
    keep = keep_days_for(e)
    return keep > 0 and age_days(e["date"], today) == keep - 1 and not e["review"]

def pending_clips(day):
    """Events of one day whose clip is not cut yet. Full recordings of that day must stay until this is 0."""
    count = 0
    for e in load_events(day):
        mark = e.get("clip") or {}
        review = e.get("review") or {}
        if review.get("labels") == ["false_alarm"] or mark.get("status") in ("done", "missing", "skipped") or mark.get("tries", 0) >= 3:
            continue
        count += 1
    return count

def prune_events(recorded, keep, today):
    """Delete event data of days MAX_AGE_DAYS or older. Clips and shorter rules are handled by clipper.py;
    how many days of full video are kept no longer matters here (keep is unused).
    Call only while the recorder is really recording. Returns dates removed."""
    removed = []
    if not recorded or recorded[-1] != today:
        return removed
    for folder in event_days():
        age = (date.fromisoformat(today) - date.fromisoformat(folder.name)).days
        if age >= MAX_AGE_DAYS:
            shutil.rmtree(folder)
            removed.append(folder.name)
    return removed
