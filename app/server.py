"""Web server for the tracker page (aiohttp).

Listens on 127.0.0.1 only; the Home Toolbox hub bridges it to the home Wi-Fi.
Requests are accepted only for this Mac's own names (DNS-rebinding guard), and
changes need a same-origin request carrying the X-Tracker header (CSRF guard).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
from datetime import datetime, timedelta

from aiohttp import web
from yarl import URL

from . import config
from .engine import Engine
from .store import Store

log = logging.getLogger("tracker.server")


def _host_of(value: str) -> str:
    try:
        return (URL(f"http://{value}").host or "").lower().strip("[]")
    except Exception:
        return ""


def make_app(engine: Engine, trusted: set[str]) -> web.Application:
    allowed = {"localhost", "127.0.0.1", "::1"} | {h.lower() for h in trusted if h}

    @web.middleware
    async def guard(request: web.Request, handler):
        if _host_of(request.host) not in allowed:
            return web.Response(status=421, text="Unknown host")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("Origin")
            if origin and _host_of(URL(origin).raw_authority or "") not in allowed:
                return web.Response(status=403, text="Cross-site request refused")
            if request.headers.get("X-Tracker") != "1":
                return web.Response(status=403, text="Missing X-Tracker header")
        resp = await handler(request)
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        elif request.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"  # revalidate, so page updates reach phones
        return resp

    app = web.Application(middlewares=[guard])
    store = engine.store

    async def index(_):
        resp = web.FileResponse(config.WEB / "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    async def state(_):
        return web.json_response(engine.snapshot())

    async def history(request: web.Request):
        day = request.query.get("date")
        try:
            d0 = datetime.strptime(day, "%Y-%m-%d") if day else datetime.now()
        except ValueError:
            raise web.HTTPBadRequest(text="date must be YYYY-MM-DD")
        t0 = d0.replace(hour=0, minute=0, second=0, microsecond=0)
        t1 = t0 + timedelta(days=1)
        fixes = store.fixes_between(t0.timestamp(), t1.timestamp())
        events = [e for e in store.events(500, since=t0.timestamp()) if e["ts"] < t1.timestamp()]
        return web.json_response({"date": t0.strftime("%Y-%m-%d"), "fixes": fixes, "events": events})

    async def locate(_):
        if engine.watch.state != "ok":
            raise web.HTTPConflict(text=engine.watch.message or "The watch isn't connected yet.")
        engine.request_locate()
        return web.json_response({"ok": True})

    async def devices(_):
        return web.json_response({"devices": engine.watch.devices, "selected": engine.cfg["watch"].get("device_id")})

    async def settings(request: web.Request):
        body = await request.json()
        patch: dict = {}
        if "child_name" in body:
            patch["child_name"] = str(body["child_name"])[:40].strip() or "My daughter"
        if "device_id" in body:
            dev = next((d for d in engine.watch.devices if d["id"] == body["device_id"]), None)
            if dev is None:
                raise web.HTTPBadRequest(text="Unknown device")
            patch["watch"] = {"device_id": dev["id"], "device_name": dev["name"]}
        if "intervals" in body:
            iv = {}
            for k in ("watch_moving", "watch_at_place", "watch_quiet", "airtag"):
                if k in body["intervals"]:
                    iv[k] = max(2, min(240, int(body["intervals"][k])))
            if "quiet_hours" in body["intervals"]:
                qh = body["intervals"]["quiet_hours"]
                if isinstance(qh, list) and len(qh) == 2 and all(isinstance(x, str) and len(x) == 5 for x in qh):
                    iv["quiet_hours"] = qh
            patch["intervals"] = iv
        if "fresh_minutes" in body:
            patch["fresh_minutes"] = max(5, min(240, int(body["fresh_minutes"])))
        if "airtag_enabled" in body:
            patch["airtag"] = {"enabled": bool(body["airtag_enabled"])}
        if "ntfy_url" in body:
            url = (body["ntfy_url"] or "").strip()
            if url and not (url.startswith("https://") and len(URL(url).path.strip("/")) >= 12):
                raise web.HTTPBadRequest(text="Use an https ntfy URL with a long, hard-to-guess topic")
            patch["push"] = {"ntfy_url": url or None}
        config.update(patch)
        engine.reload_cfg()
        if "device_id" in body:
            engine._wake.set()  # read the newly picked watch right away
        return web.json_response({"ok": True})

    def _place_body(body: dict, partial: bool) -> dict:
        p = {}
        if "name" in body or not partial:
            p["name"] = str(body.get("name") or "").strip()[:40]
            if not p["name"]:
                raise web.HTTPBadRequest(text="A place needs a name")
        if "emoji" in body:
            p["emoji"] = str(body["emoji"] or "📍")[:4]
        for k in ("lat", "lon"):
            if k in body or not partial:
                p[k] = float(body[k])
        if "radius" in body:
            p["radius"] = max(25.0, min(2000.0, float(body["radius"])))
        if "alerts" in body:
            p["alerts"] = 1 if body["alerts"] else 0
        return p

    async def add_place(request: web.Request):
        pid = store.add_place(_place_body(await request.json(), partial=False))
        engine._update_places()
        return web.json_response({"id": pid})

    async def edit_place(request: web.Request):
        store.update_place(int(request.match_info["id"]), _place_body(await request.json(), partial=True))
        engine._update_places()
        return web.json_response({"ok": True})

    async def del_place(request: web.Request):
        store.delete_place(int(request.match_info["id"]))
        return web.json_response({"ok": True})

    async def test_push(_):
        if not (engine.cfg.get("push") or {}).get("ntfy_url"):
            raise web.HTTPConflict(text="Set an ntfy URL first")
        await engine._push({"ts": datetime.now().timestamp(), "kind": "arrive", "place_name": "🧪 Test place", "acc": 0})
        return web.json_response({"ok": True})

    app.router.add_get("/", index)
    app.router.add_static("/static/", config.WEB, show_index=False)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/history", history)
    app.router.add_get("/api/devices", devices)
    app.router.add_post("/api/locate", locate)
    app.router.add_post("/api/settings", settings)
    app.router.add_post("/api/places", add_place)
    app.router.add_put("/api/places/{id}", edit_place)
    app.router.add_delete("/api/places/{id}", del_place)
    app.router.add_post("/api/test-push", test_push)

    async def on_start(_):
        await engine.start()

    async def on_stop(_):
        await engine.stop()

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="Where's my daughter: watch + AirTag tracker")
    ap.add_argument("--port", type=int, default=5250)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--trusted-host", action="append", default=[], help="extra Host names to accept (LAN IP, home.local, …)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for noisy in ("pyicloud", "findmy", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    hn = socket.gethostname().split(".")[0]
    trusted = set(args.trusted_host) | {hn, f"{hn}.local"}
    config.ensure_dirs()
    engine = Engine(Store())
    app = make_app(engine, trusted)
    log.info("Tracker on http://%s:%d (trusted hosts: %s)", args.host, args.port, ", ".join(sorted(trusted)))
    web.run_app(app, host=args.host, port=args.port, print=None, access_log=None)


if __name__ == "__main__":
    asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())
    main()
