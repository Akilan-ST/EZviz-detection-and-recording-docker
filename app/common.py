import json, os, re
from datetime import datetime, timedelta
from pathlib import Path

REC = Path(os.getenv("REC_DIR", "/recordings"))
DATA = Path(os.getenv("DATA_DIR", "/data"))
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SUB, CLIPS = "recordings", "detection"   # inside each day folder
CLIP_RE = re.compile(r"^\d\d-\d\d-\d\d_[a-z+-]+(_\d+)?\.mp4$")
FILE_RE = re.compile(r"^(\d\d-\d\d-\d\d)_to_(\d\d-\d\d-\d\d|recording)(_\d+)?\.mp4$")

def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default

def write_json(path, value):
    tmp = Path(f"{path}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value))
    os.replace(tmp, path)

def lock_path(video):
    return video.with_name(video.name + ".lock")

def days():
    """Date folders that hold at least one EZ Cam video, oldest first."""
    return sorted(d for d in REC.iterdir()
                  if DAY_RE.match(d.name) and d.is_dir() and not d.is_symlink() and videos(d))

def videos(folder):
    """Full recordings of one day: the recordings/ subfolder, plus older files left in the day folder."""
    out = []
    for base in (folder / SUB, folder):
        if base.is_dir() and not base.is_symlink():
            out += [f for f in base.iterdir() if FILE_RE.match(f.name) and f.is_file() and not f.is_symlink()]
    return sorted(out, key=lambda f: f.name)

def video_file(day, name):
    if not (DAY_RE.match(day) and FILE_RE.match(name)):
        return None
    for base in (REC / day / SUB, REC / day):
        path = base / name
        if base.is_dir() and not base.is_symlink() and path.is_file() and not path.is_symlink():
            return path
    return None

def day_of(path):
    return path.parent.parent.name if path.parent.name == SUB else path.parent.name

def clips(day):
    """Detection clips of one day, oldest first."""
    base = REC / day / CLIPS
    if not base.is_dir() or base.is_symlink():
        return []
    return sorted((f for f in base.iterdir() if CLIP_RE.match(f.name) and f.is_file() and not f.is_symlink()),
                  key=lambda f: f.name)

def clip_days():
    return sorted(d for d in REC.iterdir() if DAY_RE.match(d.name) and d.is_dir() and not d.is_symlink() and clips(d.name))

def name_seconds(name):
    """Duration taken from a finished file name; None while recording."""
    m = FILE_RE.match(name)
    if not m or m[2] == "recording":
        return None
    a, b = (datetime.strptime(x, "%H-%M-%S") for x in (m[1], m[2]))
    return int(((b - a) % timedelta(days=1)).total_seconds())
