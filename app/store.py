"""SQLite storage: every fix from every source, saved places, arrive/leave events."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS fixes (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,          -- 'watch' | 'airtag'
  ts REAL NOT NULL,              -- when the position was measured (epoch seconds)
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  acc REAL NOT NULL,             -- horizontal accuracy radius, metres
  kind TEXT,                     -- watch: GPS / Wifi / Cell ...; airtag: 'network'
  battery REAL,                  -- 0..1 when known
  extra TEXT,                    -- JSON with the raw source fields we keep
  fetched_at REAL NOT NULL,
  UNIQUE(source, ts, lat, lon)
);
CREATE INDEX IF NOT EXISTS fixes_ts ON fixes(ts);
CREATE TABLE IF NOT EXISTS places (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  emoji TEXT,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  radius REAL NOT NULL DEFAULT 100,
  alerts INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS place_state (
  place_id INTEGER PRIMARY KEY,
  inside INTEGER NOT NULL,
  since REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ts REAL NOT NULL,
  place_id INTEGER,
  place_name TEXT,
  kind TEXT NOT NULL,            -- 'arrive' | 'leave'
  lat REAL, lon REAL, acc REAL,
  source TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""


class Store:
    def __init__(self, path=None) -> None:
        config.ensure_dirs()
        db_path = str(path or config.DB_FILE)
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        import os

        os.chmod(db_path, 0o600)  # the kid's location history: owner-only
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def _q(self, sql: str, args=()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _x(self, sql: str, args=()) -> int:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur.lastrowid or cur.rowcount

    # ---- fixes -------------------------------------------------------------
    def add_fix(self, fix: dict[str, Any]) -> bool:
        """Insert a fix; returns False when it was already stored."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO fixes(source, ts, lat, lon, acc, kind, battery, extra, fetched_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    fix["source"],
                    float(fix["ts"]),
                    float(fix["lat"]),
                    float(fix["lon"]),
                    float(fix["acc"]),
                    fix.get("kind"),
                    fix.get("battery"),
                    json.dumps(fix.get("extra") or {}),
                    time.time(),
                ),
            )
            self._db.commit()
            return cur.rowcount > 0

    def fixes_between(self, t0: float, t1: float, source: str | None = None) -> list[dict]:
        sql = "SELECT * FROM fixes WHERE ts >= ? AND ts < ?"
        args: list[Any] = [t0, t1]
        if source:
            sql += " AND source = ?"
            args.append(source)
        rows = self._q(sql + " ORDER BY ts", args)
        for r in rows:
            r["extra"] = json.loads(r["extra"] or "{}")
        return rows

    def latest_fix(self, source: str) -> dict | None:
        rows = self._q("SELECT * FROM fixes WHERE source = ? ORDER BY ts DESC LIMIT 1", (source,))
        if not rows:
            return None
        rows[0]["extra"] = json.loads(rows[0]["extra"] or "{}")
        return rows[0]

    def count_since(self, source: str, t0: float) -> int:
        return self._q("SELECT COUNT(*) AS n FROM fixes WHERE source = ? AND ts >= ?", (source, t0))[0]["n"]

    # ---- places ------------------------------------------------------------
    def places(self) -> list[dict]:
        return self._q("SELECT * FROM places ORDER BY name")

    def add_place(self, p: dict) -> int:
        return self._x(
            "INSERT INTO places(name, emoji, lat, lon, radius, alerts) VALUES (?,?,?,?,?,?)",
            (p["name"], p.get("emoji") or "📍", p["lat"], p["lon"], p.get("radius", 100), int(p.get("alerts", 1))),
        )

    def update_place(self, pid: int, p: dict) -> None:
        cols = [c for c in ("name", "emoji", "lat", "lon", "radius", "alerts") if c in p]
        if not cols:
            return
        sets = ", ".join(f"{c} = ?" for c in cols)
        self._x(f"UPDATE places SET {sets} WHERE id = ?", [p[c] for c in cols] + [pid])
        # geometry changed: forget the inside/outside state so it is re-derived quietly
        self._x("DELETE FROM place_state WHERE place_id = ?", (pid,))

    def delete_place(self, pid: int) -> None:
        self._x("DELETE FROM places WHERE id = ?", (pid,))
        self._x("DELETE FROM place_state WHERE place_id = ?", (pid,))

    def place_states(self) -> dict[int, dict]:
        return {r["place_id"]: r for r in self._q("SELECT * FROM place_state")}

    def set_place_state(self, pid: int, inside: bool, since: float) -> None:
        self._x(
            "INSERT INTO place_state(place_id, inside, since) VALUES (?,?,?)"
            " ON CONFLICT(place_id) DO UPDATE SET inside = excluded.inside, since = excluded.since",
            (pid, int(inside), since),
        )

    # ---- events ------------------------------------------------------------
    def add_event(self, e: dict) -> int:
        return self._x(
            "INSERT INTO events(ts, place_id, place_name, kind, lat, lon, acc, source) VALUES (?,?,?,?,?,?,?,?)",
            (e["ts"], e["place_id"], e["place_name"], e["kind"], e.get("lat"), e.get("lon"), e.get("acc"), e.get("source")),
        )

    def events(self, limit: int = 30, since: float | None = None) -> list[dict]:
        if since is not None:
            return self._q("SELECT * FROM events WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (since, limit))
        return self._q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
