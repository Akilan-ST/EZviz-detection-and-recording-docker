"""Detection rules. No file or camera access here, so every rule can be tested on its own."""
from collections import deque
import cv2, numpy as np

W, H = 640, 360
CLASSES = {0: "person", 1: "vehicle", 2: "vehicle", 3: "vehicle", 5: "vehicle", 7: "vehicle",
           14: "bird", 15: "cat", 16: "dog"}
from levels import *

def overlap(a, b):
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)

def iou(a, b):
    i = overlap(a, b)
    return i / (a[2] * a[3] + b[2] * b[3] - i) if i else 0.0

class YoloxNano:
    def __init__(self, path, threads=2):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads, opts.inter_op_num_threads = threads, 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.sess = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.key, self.size = self.sess.get_inputs()[0].name, 416
        grids, steps = [], []
        for s in (8, 16, 32):
            n = self.size // s
            ys, xs = np.mgrid[0:n, 0:n]
            grids.append(np.stack([xs.ravel(), ys.ravel()], 1))
            steps.append(np.full((n * n, 1), s))
        self.grid, self.stride = np.concatenate(grids), np.concatenate(steps)

    def detect(self, img, conf):
        """Returns [(label, score, (x, y, w, h))] in the pixels of img."""
        h, w = img.shape[:2]
        r = min(self.size / w, self.size / h)
        canvas = np.full((self.size, self.size, 3), 114, np.uint8)
        small = cv2.resize(img, (int(w * r), int(h * r)))
        canvas[:small.shape[0], :small.shape[1]] = small
        blob = np.ascontiguousarray(canvas.astype(np.float32).transpose(2, 0, 1)[None])
        out = self.sess.run(None, {self.key: blob})[0][0]
        centre = (out[:, :2] + self.grid) * self.stride
        wh = np.exp(out[:, 2:4]) * self.stride
        boxes = np.concatenate([centre - wh / 2, wh], 1) / r
        scores = out[:, 4:5] * out[:, 5:]
        ids = scores.argmax(1)
        best = scores[np.arange(len(ids)), ids]
        pick = np.flatnonzero((best >= conf) & np.isin(ids, list(CLASSES)))
        if not len(pick):
            return []
        keep = cv2.dnn.NMSBoxes(boxes[pick].tolist(), best[pick].tolist(), conf, 0.5)
        return [(CLASSES[int(ids[i])], float(best[i]), tuple(float(v) for v in boxes[i]))
                for i in pick[np.array(keep).ravel()]]

def zoom_region(motion):
    """Crop around a small moving area so small things (cat, bird, distant person) get more pixels."""
    if not motion:
        return None
    x0, y0 = min(b[0] for b in motion), min(b[1] for b in motion)
    x1, y1 = max(b[0] + b[2] for b in motion), max(b[1] + b[3] for b in motion)
    if x1 - x0 > 0.45 * W or y1 - y0 > 0.6 * H:
        return None
    side = int(min(H, max(224, 1.6 * max(x1 - x0, y1 - y0))))
    left = int(min(W - side, max(0, (x0 + x1) / 2 - side / 2)))
    top = int(min(H - side, max(0, (y0 + y1) / 2 - side / 2)))
    return left, top, side, side

def detect_zoomed(model, frame, motion, conf):
    region = zoom_region(motion)
    if not region:
        return model.detect(frame, conf)
    left, top, w, h = region
    out = []
    for label, score, (x, y, bw, bh) in model.detect(frame[top:top + h, left:left + w], conf):
        # a vehicle cut off by the crop edge would look as if it moved, so leave it out
        cut = ((x <= 3 and left > 0) or (y <= 3 and top > 0) or
               (x + bw >= w - 3 and left + w < W) or (y + bh >= h - 3 and top + h < H))
        if not (label == "vehicle" and cut):
            out.append((label, score, (x + left, y + top, bw, bh)))
    return out

class Motion:
    def __init__(self):
        self.reset()
    def reset(self):
        self.bg = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=28, detectShadows=False)
        self.frames = 0
    def boxes(self, frame, level, zones):
        """Moving areas as 640x360 boxes. zones are ignored areas given as 0..1 [x, y, w, h]."""
        gray = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY), (5, 5), 0)
        self.bg.setVarThreshold(level["var"])
        mask = self.bg.apply(gray)
        self.frames += 1
        for x, y, w, h in zones:
            mask[int(y * 180):int((y + h) * 180), int(x * 320):int((x + w) * 320)] = 0
        if self.frames <= 25:
            return []
        if np.count_nonzero(mask) > 0.6 * mask.size:  # lights or night mode switched: relearn
            self.reset()
            return []
        mask = cv2.dilate(cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)),
                          np.ones((5, 5), np.uint8))
        found = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        return [tuple(2 * v for v in cv2.boundingRect(c)) for c in found
                if cv2.contourArea(c) >= level["motion"] * mask.size]

def in_zone(box, zones):
    cx, cy = (box[0] + box[2] / 2) / W, (box[1] + box[3] / 2) / H
    return any(x <= cx <= x + w and y <= cy <= y + h for x, y, w, h in zones)

class EventBuilder:
    def __init__(self):
        self.event, self.tracks = None, []
        self.recent = deque()      # (time, motion boxes) for the last 2 s
        self.window = deque(maxlen=10)
        self.last_moved = {}       # label -> last time it was seen on top of motion

    def _moved(self, box):
        return any(overlap(box, m) > 0.15 * min(box[2] * box[3], m[2] * m[3])
                   for _, boxes in self.recent for m in boxes)

    def _vehicle_moving(self, now, box):
        """True only while a vehicle's own box keeps shifting or changing size. Parked ones never count."""
        self.tracks = [t for t in self.tracks if now - t["seen"] <= 5]
        best = max(self.tracks, key=lambda t: iou(t["box"], box), default=None)
        if best is None or iou(best["box"], box) < 0.2:
            cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
            near = [t for t in self.tracks if now - t["seen"] <= 1.5 and
                    abs(t["box"][0] + t["box"][2] / 2 - cx) < box[2] and abs(t["box"][1] + t["box"][3] / 2 - cy) < box[3]]
            best = near[0] if near else None
        if best is None:
            best = {"history": deque(maxlen=12), "streak": 0}
            self.tracks.append(best)
        history = best["history"]
        history.append((now, box))
        best["box"], best["seen"] = box, now
        old = next((b for t, b in history if 0.4 <= now - t <= 2.5), None)
        moving = False
        if old is not None and self._moved(box):
            shift = np.hypot(box[0] + box[2] / 2 - old[0] - old[2] / 2, box[1] + box[3] / 2 - old[1] - old[3] / 2)
            ratio = box[2] * box[3] / max(1.0, old[2] * old[3])
            moving = shift > max(10, 0.15 * np.sqrt(box[2] * box[3])) or ratio > 1.35 or ratio < 0.74
        best["streak"] = best["streak"] + 1 if moving else 0
        return best["streak"] >= 2

    def update(self, now, motion, found, level, frame=None):
        """found is None on frames without an AI check. Returns a list of ('open'|'close', event)."""
        out = []
        self.window.append((now, bool(motion)))
        self.recent.append((now, motion))
        while self.recent and now - self.recent[0][0] > 2:
            self.recent.popleft()
        if self.event and now - self.event["last"] > MERGE_GAP:
            out.append(("close", self._close()))
        counted = []
        for label, score, box in found or []:
            if label == "vehicle":
                ok = self._vehicle_moving(now, box)
            elif self._moved(box):
                self.last_moved[label], ok = now, True
            else:  # standing still: keeps an existing event alive, never starts one
                ok = bool(self.event and label in self.event["best"] and
                          now - self.last_moved.get(label, 0) <= STILL_HOLD)
            if ok:
                counted.append((label, score, box))
        busy = [t for t, moved in self.window if moved]
        # frames delivered in one burst (after a reconnect) must not look like lasting movement
        sustained = bool(motion) and len(busy) >= 5 and busy[-1] - busy[0] >= MIN_SPAN
        if not (counted or sustained):
            return out
        if self.event and now - self.event["start"] >= MAX_LEN:   # split long activity
            out.append(("close", self._close(split_at=now)))
            self.event = self._new(now, pre=0)
            out.append(("open", self.event))
        elif not self.event:
            self.event = self._new(now, pre=PRE)
            out.append(("open", self.event))
        e = self.event
        e["last"] = now
        for label, score, _ in counted:
            e["best"][label] = max(score, e["best"].get(label, 0))
            if score >= level["confirm"]:
                e["hits"][label] = e["hits"].get(label, 0) + 1
                first = e["first"].setdefault(label, now)
                if e["hits"][label] >= CONFIRM_HITS and now - first >= MIN_SPAN:
                    e["sure"].add(label)
        if frame is not None:   # keep the most informative picture
            if counted:
                key = (2 if max(s for _, s, _ in counted) >= level["confirm"] else 1,
                       len({c[0] for c in counted}), max(s for _, s, _ in counted))
                boxes = counted
            else:
                key = (0, 0, sum(m[2] * m[3] for m in motion))
                boxes = [("motion", 0.0, m) for m in motion]
            if key > e["key"]:
                e["key"], e["picture"], e["boxes"], e["dirty"] = key, frame.copy(), boxes, True
        return out

    @staticmethod
    def _new(now, pre):
        return {"start": now, "last": now, "pre": pre, "post": POST, "best": {}, "hits": {}, "first": {}, "sure": set(),
                "key": (-1, 0, 0), "picture": None, "boxes": [], "dirty": False}

    def _close(self, split_at=None):
        e, self.event = self.event, None
        if split_at:
            e["last"], e["post"] = split_at, 0
        return e

    def flush(self):
        return [("close", self._close())] if self.event else []

def describe(e, open_=False):
    """Public record of an event."""
    labels = sorted(e["sure"])
    return {"start": e["start"], "end": e["last"], "clip_start": e["start"] - e["pre"],
            "clip_end": e["last"] + (0 if open_ else e["post"]), "open": open_,
            "status": "confirmed" if labels else "unsure",
            "label": "+".join(labels) if labels else "unsure-object", "labels": labels,
            "guess": {k: round(v, 2) for k, v in sorted(e["best"].items(), key=lambda i: -i[1])},
            "boxes": [[label, round(score, 2), round(x / W, 4), round(y / H, 4), round(w / W, 4), round(h / H, 4)]
                      for label, score, (x, y, w, h) in e["boxes"]]}
