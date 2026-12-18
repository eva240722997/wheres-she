"""Geometry and the "best guess" that combines watch and AirTag fixes.

Every fix is a circle: a centre and an accuracy radius. A fix also gets worse
as it ages, because the kid may have walked on since it was measured, so its
circle is grown by `speed x age`. The best guess is the inverse-variance
average of the fresh circles that agree with the most precise one.
"""

from __future__ import annotations

import math
from typing import Any

EARTH_M = 6_371_000.0

# how fast the uncertainty of an old fix grows, metres per second
SPEED_STILL = 0.15  # pottering around a classroom or a playground
SPEED_UNKNOWN = 0.7
SPEED_MOVING = 1.4  # walking


def dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_M * math.asin(min(1.0, math.sqrt(a)))


def motion(fixes: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """Is the kid still or moving, judged from the good (≤100 m) fixes.

    Moving: the newest good fix is far from one of the last 10 minutes.
    Still: every good fix of the last 25 minutes agrees with the newest one.
    Returns {"state": "still"|"moving"|"unknown", "speed": m/s used to age fixes}.
    """
    good = [f for f in fixes if f["acc"] <= 100 and 0 <= now - f["ts"] <= 25 * 60]
    good.sort(key=lambda f: f["ts"])
    if len(good) < 2:
        return {"state": "unknown", "speed": SPEED_UNKNOWN}
    newest = good[-1]
    moved_recently = False
    all_agree = True
    best_speed = 0.0
    for f in good[:-1]:
        dt = newest["ts"] - f["ts"]
        d = dist_m(f["lat"], f["lon"], newest["lat"], newest["lon"])
        slack = f["acc"] + newest["acc"]
        if d > slack + 40:
            all_agree = False
            if 60 <= dt <= 10 * 60:
                moved_recently = True
                best_speed = max(best_speed, (d - slack) / dt)
    if moved_recently:
        return {"state": "moving", "speed": max(SPEED_MOVING, min(best_speed, 30.0))}
    if all_agree and newest["ts"] - good[0]["ts"] >= 4 * 60:
        return {"state": "still", "speed": SPEED_STILL}
    return {"state": "unknown", "speed": SPEED_UNKNOWN}


def effective_acc(fix: dict[str, Any], now: float, speed: float) -> float:
    return float(fix["acc"]) + speed * max(0.0, now - fix["ts"])


def best_guess(fixes: list[dict[str, Any]], now: float, fresh_s: float) -> dict[str, Any] | None:
    """Combine the fresh fixes into one circle. None when nothing is fresh."""
    m = motion(fixes, now)
    cands = []
    for f in fixes:
        age = now - f["ts"]
        if age < -120 or age > fresh_s:
            continue
        cands.append((f, effective_acc(f, now, m["speed"])))
    if not cands:
        return None
    anchor, anchor_eff = min(cands, key=lambda c: c[1])
    # Averaging fixes taken at different moments only makes sense while the kid stands
    # still; otherwise it would drag the dot back along the path walked.
    pool = cands if m["state"] == "still" else [c for c in cands if abs(c[0]["ts"] - anchor["ts"]) <= 180]
    agree = [
        (f, e)
        for f, e in pool
        if dist_m(f["lat"], f["lon"], anchor["lat"], anchor["lon"]) <= e + anchor_eff
    ]
    wsum = sum(1 / (e * e) for _, e in agree)
    lat = sum(f["lat"] / (e * e) for f, e in agree) / wsum
    lon = sum(f["lon"] / (e * e) for f, e in agree) / wsum
    acc = max(5.0, math.sqrt(1 / wsum))
    used = sorted({f["source"] for f, _ in agree})
    newest = max(f["ts"] for f, _ in agree)
    return {
        "lat": lat,
        "lon": lon,
        "acc": round(acc, 1),
        "ts": newest,
        "age": round(now - newest),
        "sources": used,
        "n": len(agree),
        "dropped": len(pool) - len(agree),
        "anchor": {"source": anchor["source"], "acc": anchor["acc"], "kind": anchor.get("kind")},
        "motion": m["state"],
    }


def place_verdict(guess: dict[str, Any], place: dict[str, Any]) -> str:
    """'inside' | 'outside' | 'unsure' for one saved place, with hysteresis margins."""
    d = dist_m(guess["lat"], guess["lon"], place["lat"], place["lon"])
    r, acc = float(place["radius"]), float(guess["acc"])
    if acc > max(3 * r, 400):
        return "unsure"  # the circle is far too big to say anything
    if d <= r + 0.5 * acc:
        return "inside"
    if d > r + acc + 50:
        return "outside"
    return "unsure"


def nearest_place(guess: dict[str, Any], places: list[dict[str, Any]]) -> dict[str, Any] | None:
    best = None
    for p in places:
        d = dist_m(guess["lat"], guess["lon"], p["lat"], p["lon"])
        if best is None or d < best["distance"]:
            best = {"id": p["id"], "name": p["name"], "emoji": p["emoji"], "distance": round(d)}
    return best
