"""The polling engine: asks the watch for fresh fixes, downloads AirTag reports,
keeps the best guess, and turns place crossings into arrive/leave alerts."""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from . import config, geo
from .airtag import AirTagSource
from .store import Store
from .watch import WatchSource

log = logging.getLogger("tracker.engine")

# a normal cycle: one locate request, then read back until the new fix lands
CYCLE = {"duration": 50, "read_every": 15, "relocate_every": None, "good_acc": 30}
# "Locate now": keep asking for ~2 minutes; the watch's GPS needs time to settle
BURST = {"duration": 120, "read_every": 10, "relocate_every": 45, "good_acc": 15}


def _dir_sig(*paths) -> tuple:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append(st.st_mtime)
            if p.is_dir():
                sig.extend(sorted(c.stat().st_mtime for c in p.iterdir()))
        except FileNotFoundError:
            sig.append(0)
    return tuple(sig)


def _in_quiet_hours(spec: list[str], now: datetime) -> bool:
    try:
        a, b = ([int(x) for x in s.split(":")] for s in spec)
    except Exception:
        return False
    t = now.hour * 60 + now.minute
    s, e = a[0] * 60 + a[1], b[0] * 60 + b[1]
    return s <= t < e if s <= e else (t >= s or t < e)


class Engine:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.watch = WatchSource()
        self.airtag = AirTagSource()
        self.cfg = config.load()
        self._cfg_mtime = config.mtime()
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="icloud")
        self._wake = asyncio.Event()
        self._burst_requested = False
        self.locating: dict[str, Any] | None = None
        self.next_watch: float | None = None
        self.next_airtag: float | None = None
        self._tasks: list[asyncio.Task] = []
        self._http = None

    # ---- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._watch_loop(), name="watch"),
            asyncio.create_task(self._airtag_loop(), name="airtag"),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await self.airtag.close()
        if self._http is not None:
            await self._http.close()
        self._exec.shutdown(wait=False, cancel_futures=True)

    def reload_cfg(self) -> dict[str, Any]:
        m = config.mtime()
        if m != self._cfg_mtime:
            old_id = self.cfg["watch"].get("apple_id")
            self.cfg, self._cfg_mtime = config.load(), m
            if self.cfg["watch"].get("apple_id") != old_id:
                self.watch.reset()
        return self.cfg

    def request_locate(self) -> None:
        self._burst_requested = True
        self._wake.set()

    # ---- watch ---------------------------------------------------------------
    async def _watch_call(self, locate: bool) -> dict[str, Any] | None:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._exec, self.watch.poll, self.cfg, locate)

    async def _locate_cycle(self, p: dict[str, Any], burst: bool) -> None:
        t0 = time.time()
        self.locating = {"started": t0, "until": t0 + p["duration"], "burst": burst, "best_acc": None}
        try:
            fix = await self._watch_call(True)
            self._ingest([fix])
            last_locate = t0
            while time.time() - t0 < p["duration"] and self.watch.state == "ok":
                await asyncio.sleep(p["read_every"])
                again = bool(p["relocate_every"]) and time.time() - last_locate >= p["relocate_every"]
                if again:
                    last_locate = time.time()
                fix = await self._watch_call(again)
                self._ingest([fix])
                if fix and fix["ts"] >= t0 - 5:
                    best = self.locating["best_acc"]
                    self.locating["best_acc"] = fix["acc"] if best is None else min(best, fix["acc"])
                    if fix["acc"] <= p["good_acc"]:
                        break
        finally:
            self.locating = None

    def _watch_interval_s(self) -> float:
        iv = self.cfg["intervals"]
        guess = self.best_now()
        inside = [s for s in self.place_flags().values() if s]
        if guess and inside and guess["motion"] != "moving":
            if _in_quiet_hours(iv.get("quiet_hours") or [], datetime.now()):
                return max(5, iv["watch_quiet"]) * 60
            return max(5, iv["watch_at_place"]) * 60
        return max(3, iv["watch_moving"]) * 60

    async def _watch_loop(self) -> None:
        blocked_sig = None
        while True:
            self.reload_cfg()
            sig = _dir_sig(config.CONFIG_FILE, config.ICLOUD_DIR)
            if blocked_sig is not None and sig == blocked_sig and not self._burst_requested:
                # waiting for `./tracker login-icloud`; don't hammer Apple with logins meanwhile
                await self._sleep_or_wake(20)
                continue
            blocked_sig = None
            burst, self._burst_requested = self._burst_requested, False
            try:
                await self._locate_cycle(BURST if burst else CYCLE, burst)
            except Exception:
                log.exception("watch cycle crashed")
            if self.watch.state == "no_device":
                pick = self.watch.auto_pick()
                if pick:
                    log.info("Using %s (%s) as the kid's watch", pick["name"], pick["owner"])
                    config.update({"watch": {"device_id": pick["id"], "device_name": pick["name"]}})
                    continue
            if self.watch.state in ("not_set_up", "needs_login", "no_device"):
                blocked_sig = _dir_sig(config.CONFIG_FILE, config.ICLOUD_DIR)
                self.next_watch = None
                continue
            wait = self._watch_interval_s() if self.watch.state == "ok" else 120
            await self._sleep_or_wake(wait)

    async def _sleep_or_wake(self, seconds: float) -> None:
        self.next_watch = time.time() + seconds if seconds >= 60 else self.next_watch
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # ---- airtag --------------------------------------------------------------
    async def _airtag_loop(self) -> None:
        blocked_sig = None
        while True:
            self.reload_cfg()
            sig = _dir_sig(config.CONFIG_FILE, config.AIRTAG_DIR, config.FINDMY_ACCOUNT)
            if blocked_sig is not None and sig == blocked_sig:
                await asyncio.sleep(15)
                continue
            blocked_sig = None
            try:
                fixes = await self.airtag.poll(self.cfg)
                self._ingest(fixes)
            except Exception:
                log.exception("airtag poll crashed")
            if self.airtag.state in ("not_set_up", "needs_login", "no_keys", "off"):
                await self.airtag.close()
                blocked_sig = _dir_sig(config.CONFIG_FILE, config.AIRTAG_DIR, config.FINDMY_ACCOUNT)
                self.next_airtag = None
                continue
            wait = max(2, self.cfg["intervals"]["airtag"]) * 60 if self.airtag.state == "ok" else 300
            self.next_airtag = time.time() + wait
            await asyncio.sleep(wait)

    # ---- fixes, best guess, places --------------------------------------------
    def _ingest(self, fixes: list[dict[str, Any] | None]) -> None:
        new = [f for f in fixes if f and self.store.add_fix(f)]
        if new:
            self._update_places()

    def _fresh_s(self) -> float:
        return max(5, float(self.cfg.get("fresh_minutes", 30))) * 60

    def best_now(self) -> dict[str, Any] | None:
        now = time.time()
        fixes = self.store.fixes_between(now - self._fresh_s() - 25 * 60, now + 600)
        return geo.best_guess(fixes, now, self._fresh_s())

    def place_flags(self) -> dict[int, bool]:
        return {pid: bool(s["inside"]) for pid, s in self.store.place_states().items()}

    def _update_places(self) -> None:
        guess = self.best_now()
        if not guess:
            return
        states = self.store.place_states()
        for p in self.store.places():
            verdict = geo.place_verdict(guess, p)
            if verdict == "unsure":
                continue
            inside = verdict == "inside"
            prev = states.get(p["id"])
            if prev is None:
                self.store.set_place_state(p["id"], inside, guess["ts"])  # first look: no alert
                continue
            if bool(prev["inside"]) == inside:
                continue
            self.store.set_place_state(p["id"], inside, guess["ts"])
            ev = {
                "ts": guess["ts"],
                "place_id": p["id"],
                "place_name": f'{p["emoji"] or ""} {p["name"]}'.strip(),
                "kind": "arrive" if inside else "leave",
                "lat": guess["lat"],
                "lon": guess["lon"],
                "acc": guess["acc"],
                "source": "+".join(guess["sources"]),
            }
            self.store.add_event(ev)
            log.info("%s %s", ev["kind"], ev["place_name"])
            if p["alerts"]:
                asyncio.get_running_loop().create_task(self._push(ev))

    async def _push(self, ev: dict[str, Any]) -> None:
        url = (self.cfg.get("push") or {}).get("ntfy_url")
        if not url:
            return
        import aiohttp

        if self._http is None:
            self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        name = self.cfg.get("child_name") or "My kid"
        verb = "arrived at" if ev["kind"] == "arrive" else "left"
        when = datetime.fromtimestamp(ev["ts"]).strftime("%H:%M")
        # Only the place name and time leave the house, never coordinates.
        # JSON publishing (POST to the server root) keeps emoji in the title intact.
        from yarl import URL

        u = URL(url)
        body = {
            "topic": u.path.strip("/"),
            "title": f"{name} {verb} {ev['place_name']}",
            "message": f"{when} · ±{round(ev['acc'])} m",
            "tags": ["round_pushpin"],
        }
        try:
            async with self._http.post(str(u.origin()), json=body) as r:
                if r.status >= 400:
                    log.warning("push refused: HTTP %s", r.status)
        except Exception as exc:
            log.warning("push failed: %r", exc)

    # ---- what the page shows ------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        cfg = self.cfg
        guess = self.best_now()
        places = self.store.places()
        flags = self.place_flags()
        for p in places:
            p["inside"] = flags.get(p["id"])
            if guess:
                p["verdict"] = geo.place_verdict(guess, p)
                p["distance"] = round(geo.dist_m(guess["lat"], guess["lon"], p["lat"], p["lon"]))
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return {
            "now": now,
            "child_name": cfg.get("child_name"),
            "best": guess,
            "near": geo.nearest_place(guess, places) if guess and places else None,
            "watch": {
                **self.watch.status(),
                "fix": self.store.latest_fix("watch"),
                "device_name": cfg["watch"].get("device_name"),
                "today": self.store.count_since("watch", midnight),
            },
            "airtag": {
                **self.airtag.status(),
                "fix": self.store.latest_fix("airtag"),
                "today": self.store.count_since("airtag", midnight),
            },
            "locating": self.locating,
            "next_watch": self.next_watch,
            "next_airtag": self.next_airtag,
            "places": places,
            "events": self.store.events(20),
            "settings": {
                "intervals": cfg["intervals"],
                "fresh_minutes": cfg.get("fresh_minutes"),
                "device_id": cfg["watch"].get("device_id"),
                "apple_id_set": bool(cfg["watch"].get("apple_id")),
                "airtag_enabled": cfg["airtag"].get("enabled", True),
                "ntfy_set": bool((cfg.get("push") or {}).get("ntfy_url")),
            },
        }
