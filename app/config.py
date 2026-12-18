"""Paths and the small JSON config the CLI and the web page both edit."""

from __future__ import annotations

import json
import os
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
WEB = ROOT / "web"

CONFIG_FILE = DATA / "config.json"
DB_FILE = DATA / "tracker.db"
ICLOUD_DIR = DATA / "icloud"  # pyicloud session cookies (no password)
FINDMY_ACCOUNT = DATA / "findmy-account.json"  # FindMy.py session, password stripped
ANISETTE_LIBS = DATA / "ani_libs.bin"
AIRTAG_DIR = DATA / "airtags"  # <name>.plist key files + <name>.state.json alignment

KEYRING_FINDMY = "home-tracker-findmy"  # Keychain service for the FindMy.py password

DEFAULTS: dict[str, Any] = {
    "child_name": "My kid",
    "watch": {
        "apple_id": None,  # the parent's Apple ID used for iCloud Find My
        "device_id": None,  # Find My id of the kid's watch (picked on the page or by the CLI)
        "device_name": None,
    },
    "airtag": {"enabled": True},
    "intervals": {
        # minutes between active "locate" requests to the watch
        "watch_moving": 5,  # away from saved places, or moving
        "watch_at_place": 15,  # still, inside a saved place
        "watch_quiet": 60,  # at a place during quiet hours
        "quiet_hours": ["21:00", "07:00"],
        "airtag": 5,  # minutes between AirTag report downloads (no battery cost to anyone)
    },
    "fresh_minutes": 30,  # fixes older than this are not used for the best guess
    "push": {"ntfy_url": None},  # e.g. https://ntfy.sh/<long-random-topic>; off when empty
}


def ensure_dirs() -> None:
    for d in (DATA, ICLOUD_DIR, AIRTAG_DIR):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)


def _merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


_lock = threading.Lock()


def load() -> dict[str, Any]:
    with _lock:
        try:
            raw = json.loads(CONFIG_FILE.read_text())
        except FileNotFoundError:
            raw = {}
        return _merge(DEFAULTS, raw)


def save(cfg: dict[str, Any]) -> None:
    ensure_dirs()
    with _lock:
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(CONFIG_FILE)


def update(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = _merge(load(), patch)
    save(cfg)
    return cfg


def mtime() -> float:
    try:
        return CONFIG_FILE.stat().st_mtime
    except FileNotFoundError:
        return 0.0
