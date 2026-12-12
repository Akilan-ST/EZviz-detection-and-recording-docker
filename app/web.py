import asyncio, hashlib, hmac, os, secrets, time
from urllib.parse import urlsplit
from aiohttp import web, ClientSession, ClientError, WSMsgType
from common import *
from events_store import *
import insights

PASSWORD = os.getenv("UI_PASSWORD", "")
GO2RTC = os.getenv("GO2RTC_URL", "http://127.0.0.1:1985")
CAMERA = (os.getenv("CAMERA_HOST", "192.168.29.52"), int(os.getenv("CAMERA_PORT", "554")))
STATIC = Path(__file__).parent / "static"
SESSION = 7 * 86400
fails = {}

def secret():
    f = DATA / "secret"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        f.chmod(0o600)
    return (f.read_text() + PASSWORD).encode()  # changing the password signs everyone out

def sign(expiry):
    return f"{expiry}." + hmac.new(secret(), str(expiry).encode(), hashlib.sha256).hexdigest()

def authed(req):
    token = req.cookies.get("ez", "")
    expiry = token.split(".")[0]
    return expiry.isdigit() and int(expiry) > time.time() and hmac.compare_digest(token, sign(int(expiry)))

@web.middleware
async def guard(req, handler):
    open_paths = ("/", "/health", "/api/login", "/icon.svg")
    if req.path not in open_paths and not authed(req):
        raise web.HTTPUnauthorized()
    if req.method not in ("GET", "HEAD") and req.headers.get("X-EZ") != "1":
        raise web.HTTPForbidden()
    resp = await handler(req)
    if not resp.prepared:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        if req.path.startswith("/api/") or req.path == "/":
            resp.headers["Cache-Control"] = "no-store"
    return resp

async def index(req):
    return web.FileResponse(STATIC / "index.html")

async def icon(req):
    return web.FileResponse(STATIC / "icon.svg")

async def health(req):
    return web.Response(text="ok")

async def login(req):
    ip, now = req.remote, time.time()
    recent = [t for t in fails.get(ip, []) if now - t < 300]
    if len(recent) >= 5:
        return web.json_response({"error": "Too many attempts. Wait 5 minutes."}, status=429)
    try:
        given = str((await req.json()).get("password", ""))
    except (ValueError, AttributeError):
        raise web.HTTPBadRequest()
    if not hmac.compare_digest(given.encode(), PASSWORD.encode()):
        fails[ip] = recent + [now]
        await asyncio.sleep(1)
        return web.json_response({"error": "Wrong password"}, status=401)
    fails.pop(ip, None)
    resp = web.json_response({"ok": True})
    resp.set_cookie("ez", sign(int(now) + SESSION), max_age=SESSION, httponly=True, samesite="Strict")
    return resp

async def logout(req):
    resp = web.json_response({"ok": True})
    resp.del_cookie("ez")
    return resp

async def camera_up():
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(*CAMERA), 2)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False

async def stream_up(app):
    try:
        async with app["http"].get(f"{GO2RTC}/api/streams", timeout=2) as r:
            return "ezviz_cam" in await r.json(content_type=None)
    except (ClientError, asyncio.TimeoutError, ValueError, TypeError):
        return False

def host_stats():
    temps = []
    for pattern in ("class/thermal/thermal_zone*/temp", "class/hwmon/hwmon*/temp*_input"):
        for f in Path("/sys").glob(pattern):
            try:
                t = int(f.read_text()) / 1000
                if 10 < t < 120:
                    temps.append(t)
            except (OSError, ValueError):
                pass
    return {"temp": round(max(temps)) if temps else None, "load": round(os.getloadavg()[0], 2),
            "cores": os.cpu_count(), "uptime": int(float(Path("/proc/uptime").read_text().split()[0]))}

def library():
    out = []
    for d in reversed(days()):
        vids = videos(d)
        out.append({"date": d.name, "count": len(vids), "bytes": sum(v.stat().st_size for v in vids)})
    return out

async def status(req):
    rec = read_json(DATA / "status.json", {})
    alive = time.time() - rec.get("beat", 0) < 15
    cam, stream = await asyncio.gather(camera_up(), stream_up(req.app))
    lib = await asyncio.to_thread(library)
    full = [d["bytes"] for d in lib[1:]]  # completed days only
    per_day = sum(full) / len(full) if full else rec.get("mbps", 0) * 10.8e9
    return web.json_response({
        "recorder": rec, "alive": alive, "wanted": read_json(DATA / "control.json", {}).get("recording", False),
        "camera": cam, "stream": stream, "host": host_stats(), "days": len(lib),
        "files": sum(d["count"] for d in lib), "used": sum(d["bytes"] for d in lib),
        "per_day": per_day, "now": time.time(), **(await asyncio.to_thread(insights.summary, rec))})

async def record(req):
    try:
        on = (await req.json())["recording"]
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest()
    if not isinstance(on, bool):
        raise web.HTTPBadRequest()
    write_json(DATA / "control.json", {"recording": on})
    return web.json_response({"recording": on})

def video_path(req):
    day, name = req.query.get("date", ""), req.query.get("name", "")
    if not (DAY_RE.match(day) and FILE_RE.match(name)):
        raise web.HTTPBadRequest()
    path = video_file(day, name)
    if path is None:
        raise web.HTTPNotFound()
    return path

def clip_path(req):
    day, name = req.query.get("date", ""), req.query.get("name", "")
    if not (DAY_RE.match(day) and CLIP_RE.match(name)):
        raise web.HTTPBadRequest()
    path = REC / day / CLIPS / name
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise web.HTTPNotFound()
    return path

async def api_days(req):
    return web.json_response(await asyncio.to_thread(library))

async def api_files(req):
    day = req.query.get("date", "")
    if not DAY_RE.match(day):
        raise web.HTTPBadRequest()
    folder = REC / day
    if not folder.is_dir() or folder.is_symlink():
        return web.json_response([])
    return web.json_response([{"name": v.name, "bytes": v.stat().st_size, "seconds": name_seconds(v.name),
                               "active": "_to_recording" in v.name}
                              for v in reversed(videos(folder))])

async def video(req):
    path = video_path(req)
    headers = {"Content-Type": "video/mp4"}
    if req.query.get("download"):
        headers["Content-Disposition"] = f'attachment; filename="{path.parent.name}_{path.name}"'
    return web.FileResponse(path, headers=headers)

async def delete(req):
    path = video_path(req)
    if "_to_recording" in path.name:
        return web.json_response({"error": "This file is still recording"}, status=409)
    try:
        path.unlink()
    except OSError:
        return web.json_response({"error": "No permission to delete this file"}, status=500)
    return web.json_response({"ok": True})

async def api_summary_days(req):
    return web.json_response(await asyncio.to_thread(insights.summary_days))

async def api_summary(req):
    day = req.query.get("date", "")
    if not DAY_RE.match(day):
        raise web.HTTPBadRequest()
    return web.json_response(await asyncio.to_thread(insights.daily_summary, day))

async def api_clip_marks(req):
    day, name = req.query.get("date", ""), req.query.get("name", "")
    if not (DAY_RE.match(day) and CLIP_RE.match(name)):
        raise web.HTTPBadRequest()
    return web.json_response(await asyncio.to_thread(insights.clip_marks, day, name))

async def api_clip_days(req):
    def build():
        return [{"date": d.name, "count": len(clips(d.name)), "bytes": sum(f.stat().st_size for f in clips(d.name))}
                for d in reversed(clip_days())]
    return web.json_response(await asyncio.to_thread(build))

async def api_clip_files(req):
    day = req.query.get("date", "")
    if not DAY_RE.match(day):
        raise web.HTTPBadRequest()
    index = await asyncio.to_thread(insights.clip_index, day)
    return web.json_response([{"name": f.name, "bytes": f.stat().st_size, **index.get(f.name, {})} for f in reversed(clips(day))])

async def clip_video(req):
    path = clip_path(req)
    headers = {"Content-Type": "video/mp4"}
    if req.query.get("download"):
        headers["Content-Disposition"] = f'attachment; filename="{path.parent.parent.name}_{path.name}"'
    return web.FileResponse(path, headers=headers)

async def clip_delete(req):
    path = clip_path(req)
    try:
        path.unlink()
    except OSError:
        return web.json_response({"error": "No permission to delete this clip"}, status=500)
    return web.json_response({"ok": True})

async def events(req):
    return web.json_response(await asyncio.to_thread(insights.event_list, read_json(DATA / "status.json", {})))

def find_event(req):
    try:
        path = event_path(req.query.get("id", ""))
    except ValueError:
        raise web.HTTPBadRequest()
    if not path.is_file():
        raise web.HTTPNotFound()
    return path

async def event_image(req):
    picture = find_event(req).with_suffix(".jpg")
    if not picture.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(picture)

async def event_video(req):
    record = read_json(find_event(req), {})
    return web.json_response(await asyncio.to_thread(insights.locate, record))

async def review(req):
    try:
        body = await req.json()
        ids, labels, other = body["ids"], body["labels"], str(body.get("other", "")).strip()[:40]
        if not (isinstance(ids, list) and 0 < len(ids) <= 200 and isinstance(labels, list)
                and all(x in REVIEW_LABELS for x in labels)):
            raise ValueError
        paths = [event_path(str(i)) for i in ids]
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest()
    if "false_alarm" in labels:
        labels = ["false_alarm"]
    done = 0
    for path in paths:
        record = read_json(path, None)
        if not record or record.get("open"):
            continue
        marker = path.with_name(path.stem + ".review.json")
        if labels:
            write_json(marker, {"labels": sorted(set(labels)), "other": other if "other" in labels else "",
                                "at": time.time()})
        else:
            marker.unlink(missing_ok=True)
        done += 1
    return web.json_response({"saved": done})

async def get_settings(req):
    return web.json_response(settings())

async def set_settings(req):
    try:
        value = clean_settings(await req.json())
    except (ValueError, TypeError, KeyError):
        return web.json_response({"error": "Check the times and ignore zones"}, status=400)
    write_json(DATA / "detect_settings.json", value)
    return web.json_response(value)

async def latest_frame(req):
    picture = DATA / "latest.jpg"
    if not picture.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(picture, headers={"Cache-Control": "no-store"})

async def camera_watch(app):
    """Remembers camera outages. Two failed checks in a row count as offline."""
    async def loop():
        misses = 0
        while True:
            misses = 0 if await camera_up() else misses + 1
            insights.note_camera(misses < 2, misses)
            await asyncio.sleep(15)
    task = asyncio.create_task(loop())
    yield
    task.cancel()

async def player_js(req):
    try:
        async with req.app["http"].get(f"{GO2RTC}/video-rtc.js", timeout=5) as r:
            r.raise_for_status()
            return web.Response(body=await r.read(), content_type="text/javascript")
    except (ClientError, asyncio.TimeoutError):
        raise web.HTTPBadGateway()

async def live_ws(req):
    """Relay the go2rtc websocket for one fixed stream; no other go2rtc API is reachable."""
    origin = req.headers.get("Origin")
    if origin and urlsplit(origin).netloc != req.host:
        raise web.HTTPForbidden()
    client = web.WebSocketResponse(max_msg_size=8 * 2**20, heartbeat=30)
    await client.prepare(req)

    async def pump(src, dst):
        async for msg in src:
            if msg.type == WSMsgType.TEXT:
                await dst.send_str(msg.data)
            elif msg.type == WSMsgType.BINARY:
                await dst.send_bytes(msg.data)
            else:
                break

    try:
        async with req.app["http"].ws_connect(f"{GO2RTC}/api/ws?src=ezviz_cam", max_msg_size=8 * 2**20) as up:
            tasks = [asyncio.create_task(pump(client, up)), asyncio.create_task(pump(up, client))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except (ClientError, ConnectionError):
        pass
    await client.close()
    return client

async def http_session(app):
    app["http"] = ClientSession()
    yield
    await app["http"].close()

def make_app():
    app = web.Application(middlewares=[guard], client_max_size=4096)
    app.cleanup_ctx.append(http_session)
    app.cleanup_ctx.append(camera_watch)
    app.add_routes([
        web.get("/", index), web.get("/icon.svg", icon), web.get("/health", health),
        web.post("/api/login", login), web.post("/api/logout", logout),
        web.get("/api/status", status), web.post("/api/record", record),
        web.get("/api/days", api_days), web.get("/api/files", api_files),
        web.get("/api/video", video), web.delete("/api/file", delete),
        web.get("/api/clip-days", api_clip_days), web.get("/api/summary-days", api_summary_days), web.get("/api/clip-marks", api_clip_marks), web.get("/api/summary", api_summary), web.get("/api/clip-files", api_clip_files),
        web.get("/api/clip", clip_video), web.delete("/api/clip", clip_delete),
        web.get("/api/events", events), web.get("/api/event-image", event_image),
        web.get("/api/event-video", event_video), web.post("/api/review", review),
        web.get("/api/detect/settings", get_settings), web.post("/api/detect/settings", set_settings),
        web.get("/api/detect/frame", latest_frame),
        web.get("/video-rtc.js", player_js), web.get("/api/live", live_ws)])
    return app

if __name__ == "__main__":
    if len(PASSWORD) < 8:
        raise SystemExit("UI_PASSWORD must be at least 8 characters")
    web.run_app(make_app(), port=int(os.getenv("WEB_PORT", "8091")), access_log=None)
