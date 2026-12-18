"""The kid's Apple Watch, read through iCloud Find My (pyicloud) with Family Sharing.

pyicloud is synchronous, so the engine calls this from one worker thread.
Logging in (password + 2FA) happens in the terminal with `./tracker login-icloud`;
this class only reuses the saved session and never asks for a code itself.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from . import config

log = logging.getLogger("tracker.watch")


def _summary(dev_data: dict[str, Any], members: dict[str, Any]) -> dict[str, Any]:
    prs = dev_data.get("prsId")
    member = members.get(prs) or {}
    owner = " ".join(x for x in (member.get("firstName"), member.get("lastName")) if x) or None
    loc = dev_data.get("location") or None
    return {
        "id": dev_data.get("id"),
        "name": dev_data.get("name"),
        "model": dev_data.get("deviceDisplayName"),
        "class": dev_data.get("deviceClass"),
        "owner": owner,
        "family": bool(member),
        "battery": dev_data.get("batteryLevel"),
        "has_location": bool(loc),
    }


def _fix(dev_data: dict[str, Any]) -> dict[str, Any] | None:
    loc = dev_data.get("location")
    if not loc or loc.get("latitude") is None or loc.get("timeStamp") is None:
        return None
    return {
        "source": "watch",
        "ts": loc["timeStamp"] / 1000.0,
        "lat": loc["latitude"],
        "lon": loc["longitude"],
        "acc": float(loc.get("horizontalAccuracy") or 999),
        "kind": loc.get("positionType") or "Unknown",
        "battery": dev_data.get("batteryLevel"),
        "extra": {
            k: loc.get(k)
            for k in ("isOld", "isInaccurate", "locationFinished", "locationType", "altitude", "floorLevel")
            if k in loc
        }
        | {"batteryStatus": dev_data.get("batteryStatus"), "deviceStatus": dev_data.get("deviceStatus")},
    }


class WatchSource:
    def __init__(self) -> None:
        self.api = None
        self._apple_id: str | None = None
        self.state = "not_set_up"
        self.message = "Run ./tracker login-icloud on the Mac."
        self.devices: list[dict[str, Any]] = []
        self.last_ok: float | None = None
        self.last_locate: float | None = None

    # ---- session -----------------------------------------------------------
    def _connect(self, cfg: dict[str, Any]):
        apple_id = cfg["watch"].get("apple_id")
        if not apple_id:
            self.state, self.message = "not_set_up", "Run ./tracker login-icloud on the Mac."
            return None
        if self.api is not None and self._apple_id == apple_id:
            return self.api
        from pyicloud import PyiCloudService  # slow import; keep it off the CLI's help path

        try:
            api = PyiCloudService(
                apple_id,
                cookie_directory=str(config.ICLOUD_DIR),
                with_family=True,
                refresh_interval=None,  # the engine decides when to refresh
                locate=False,
            )
        except Exception as exc:  # bad/missing password, Apple outage, locked account
            self.api = None
            self.state, self.message = "needs_login", f"iCloud sign-in failed ({exc.__class__.__name__}). Run ./tracker login-icloud."
            log.warning("iCloud connect failed: %r", exc)
            return None
        if api.requires_2fa or api.requires_2sa:
            self.api = None
            self.state, self.message = "needs_login", "iCloud wants a new 2FA code. Run ./tracker login-icloud."
            return None
        self.api, self._apple_id = api, apple_id
        return api

    def reset(self) -> None:
        self.api = None

    # ---- reading -----------------------------------------------------------
    def poll(self, cfg: dict[str, Any], locate: bool) -> dict[str, Any] | None:
        """Refresh Find My. With locate=True the watch is asked for a fresh fix,
        which arrives on a later read. Returns the target watch's current fix."""
        api = self._connect(cfg)
        if api is None:
            return None
        try:
            mgr = api.devices
            mgr.refresh(locate=locate)
            members = (mgr.user_info or {}).get("membersInfo") or {}
            datas = [dict(d.data) for d in mgr]
        except Exception as exc:
            name = exc.__class__.__name__
            log.warning("Find My refresh failed: %r", exc)
            if "Auth" in name or "Login" in name or "2FA" in name:
                self.api = None
                self.state, self.message = "needs_login", "iCloud session expired. Run ./tracker login-icloud."
            else:
                self.state, self.message = "error", f"Find My refresh failed: {name}"
            return None

        self.devices = [_summary(d, members) for d in datas]
        if locate:
            self.last_locate = time.time()
        target_id = cfg["watch"].get("device_id")
        target = next((d for d in datas if d.get("id") == target_id), None) if target_id else None
        if target is None:
            watches = [d for d in self.devices if d["class"] == "Watch" and d["family"]]
            hint = f" Candidates: {', '.join(w['name'] or '?' for w in watches)}." if watches else ""
            self.state = "no_device"
            self.message = "Pick the watch in Settings." + hint
            return None
        self.state, self.message = "ok", ""
        self.last_ok = time.time()
        fix = _fix(target)
        if fix is None:
            self.message = "Find My has no location for the watch right now."
        return fix

    def auto_pick(self) -> dict[str, Any] | None:
        """If exactly one family member's watch is visible, that's the kid's watch."""
        watches = [d for d in self.devices if d["class"] == "Watch" and d["family"]]
        return watches[0] if len(watches) == 1 else None

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "message": self.message,
            "last_ok": self.last_ok,
            "last_locate": self.last_locate,
        }
