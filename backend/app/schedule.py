"""
Pure schedule maths — no I/O, no framework imports.

All times are minutes-of-day in UTC (0..1440). Kasten stores backup windows
and sub-frequency hours in UTC; the frontend shifts for display only.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterable

DAY = 1440
SLOT = 5                     # Kasten window granularity is 5 minutes
SLOTS = DAY // SLOT          # 288
DEFAULT_EST_MIN = 15         # estimated run length when we have no history
NON_DAILY = {"@weekly", "@monthly", "@yearly", "@onDemand"}


# ─── segments ──────────────────────────────────────────────────────────────
def _wrap(start: int, end: int) -> list[tuple[int, int]]:
    """Split a possibly-wrapping [start, end) span into in-day segments."""
    length = end - start
    if length <= 0:
        return []
    if length >= DAY:
        return [(0, DAY)]
    s = start % DAY
    e = s + length
    if e <= DAY:
        return [(s, e)]
    return [(s, DAY), (0, e - DAY)]


def merge(segs: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(segs):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def window_minutes(window: dict | None) -> tuple[int, int] | None:
    """Return (start, end) minutes for a Kasten backupWindow dict, or None."""
    if not window or "start" not in window or "end" not in window:
        return None
    s = int(window["start"].get("hour", 0)) * 60 + int(window["start"].get("minute", 0))
    e = int(window["end"].get("hour", 0)) * 60 + int(window["end"].get("minute", 0))
    return s, e


def window_length(start: int, end: int) -> int:
    length = (end - start) % DAY
    return DAY if length == 0 else length


def run_points(frequency: str, sub: dict | None) -> list[int]:
    """Scheduled start minutes for a preset with no backup window."""
    sub = sub or {}
    minutes = sorted(sub.get("minutes") or [0])
    hours = sorted(sub.get("hours") or [0])
    if frequency == "@hourly":
        return [h * 60 + m for h in range(24) for m in minutes]
    return [h * 60 + m for h in hours for m in minutes]


def preset_segments(backup: dict, est_minutes: int | None) -> dict:
    """
    Turn a preset's spec.backup into timeline segments.

    kind = 'window'    → explicit backupWindow (Kasten starts runs inside it)
    kind = 'estimated' → no window; bars = scheduled start + estimated duration
    """
    freq = backup.get("frequency", "@daily")
    win = window_minutes(backup.get("backupWindow"))
    if win:
        s, e = win
        return {"kind": "window", "segments": _wrap(s, s + window_length(s, e)),
                "window_len": window_length(s, e), "points": []}
    dur = max(SLOT, int(est_minutes or DEFAULT_EST_MIN))
    pts = run_points(freq, backup.get("subFrequency"))
    segs: list[tuple[int, int]] = []
    for p in pts:
        segs.extend(_wrap(p, p + dur))
    return {"kind": "estimated", "segments": merge(segs), "window_len": None, "points": pts}


def days_label(backup: dict) -> str:
    freq = backup.get("frequency", "@daily")
    sub = backup.get("subFrequency") or {}
    names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    if freq == "@weekly":
        wd = sub.get("weekdays") or [0]
        return "Weekly: " + ",".join(names[d % 7] for d in wd)
    if freq == "@monthly":
        return "Monthly: day " + ",".join(str(d) for d in (sub.get("days") or [1]))
    if freq == "@yearly":
        return "Yearly"
    if freq == "@hourly":
        return "Hourly"
    if freq == "@onDemand":
        return "On-demand"
    return "Daily"


# ─── overlap / concurrency ─────────────────────────────────────────────────
def intersect_minutes(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    total = 0
    for s1, e1 in a:
        for s2, e2 in b:
            total += max(0, min(e1, e2) - max(s1, s2))
    return total


def intersections(a, b) -> list[tuple[int, int]]:
    out = []
    for s1, e1 in a:
        for s2, e2 in b:
            s, e = max(s1, s2), min(e1, e2)
            if e > s:
                out.append((s, e))
    return merge(out)


def concurrency(rows: list[dict]) -> list[int]:
    """Count of presets active in each 5-minute slot."""
    c = [0] * SLOTS
    for r in rows:
        for s, e in r["segments"]:
            for i in range(s // SLOT, -(-e // SLOT)):
                c[i % SLOTS] += 1
    return c


def find_overlaps(rows: list[dict]) -> list[dict]:
    out = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            a, b = rows[i], rows[j]
            mins = intersect_minutes(a["segments"], b["segments"])
            if not mins:
                continue
            shared = shared_targets(a.get("targets", []), b.get("targets", []))
            out.append({
                "a": a["key"], "b": b["key"],
                "minutes": mins,
                "spans": intersections(a["segments"], b["segments"]),
                "same_cluster": a["cluster_id"] is not None and a["cluster_id"] == b["cluster_id"],
                "shared_targets": shared,
                # weekly/monthly presets only collide on matching days
                "conditional": a["frequency"] in NON_DAILY or b["frequency"] in NON_DAILY,
            })
    out.sort(key=lambda o: (not o["same_cluster"], -o["minutes"]))
    return out


def target_key(t: str) -> str:
    """
    Normalise a backup target to the host that takes the load, so
    'S3:https://s3.kodu.uk', 's3.kodu.uk' and 'https://s3.kodu.uk:443/bucket'
    all match. NFS / profile:* keys stay as-is.
    """
    s = (t or "").strip().lower()
    m = re.match(r"^(s3|vbr|azure|gcs|objectstore|nfs|profile):", s)
    typ, rest = (m.group(1), s[m.end():]) if m else ("", s)
    if typ in ("nfs", "profile"):
        return s
    if typ == "vbr":                       # vbr:host[:port]/repo → host/repo
        host, _, repo = rest.partition("/")
        host = host.split(":")[0]
        return f"{host}/{repo.strip()}" if repo.strip() else host
    rest = re.sub(r"^[a-z][a-z0-9+.-]*://", "", rest or s)
    host = rest.split("/")[0].split(":")[0]
    return host or s


def keys_match(k1: str, k2: str) -> bool:
    """Same target, or a bare host vs one of its VBR repositories."""
    return k1 == k2 or k2.startswith(k1 + "/") or k1.startswith(k2 + "/")


def shared_targets(ta: list[str], tb: list[str]) -> list[str]:
    ka, kb = {target_key(t) for t in ta}, {target_key(t) for t in tb}
    out = set()
    for x in ka:
        for y in kb:
            if keys_match(x, y):
                out.add(x if len(x) >= len(y) else y)
    return sorted(out)


def endpoint_load(rows: list[dict]) -> list[dict]:
    """
    Per-target concurrency across Kasten presets and external jobs.
    VBR targets get one group per repository plus a server-wide group when
    the server has more than one repo (or a job names the bare server).
    """
    groups: dict[str, dict] = {}

    def add(key, label, r, kind):
        g = groups.setdefault(key, {"key": key, "labels": set(), "rows": [], "kind": kind})
        if label:
            g["labels"].add(label)
        if r["key"] not in g["rows"]:
            g["rows"].append(r["key"])

    for r in rows:
        for t in r.get("targets", []):
            k = target_key(t)
            add(k, t, r, "repo" if "/" in k else "host")
            if "/" in k:
                add(k.split("/")[0], None, r, "server")
    # bare-host groups also carry every repo on that host
    for k, g in list(groups.items()):
        if "/" in k:
            continue
        for k2, g2 in groups.items():
            if k2.startswith(k + "/"):
                for rk in g2["rows"]:
                    if rk not in g["rows"]:
                        g["rows"].append(rk)
    # drop server groups that add nothing over a single repo group
    for k, g in list(groups.items()):
        if g["kind"] == "server" and not g["labels"]:
            repos = [g2 for k2, g2 in groups.items() if k2.startswith(k + "/")]
            if len(repos) == 1 and sorted(repos[0]["rows"]) == sorted(g["rows"]):
                del groups[k]
    by_key = {r["key"]: r for r in rows}
    out = []
    for g in groups.values():
        conc = concurrency([by_key[k] for k in g["rows"]])
        peak = max(conc) if conc else 0
        out.append({"key": g["key"], "labels": sorted(g["labels"]), "rows": g["rows"], "kind": g["kind"],
                    "concurrency": conc, "peak": peak,
                    "peak_at": conc.index(peak) * SLOT if peak else None,
                    "busy_minutes": sum(1 for c in conc if c) * SLOT,
                    "contended_minutes": sum(1 for c in conc if c > 1) * SLOT})
    out.sort(key=lambda g: (-g["peak"], -g["contended_minutes"], g["key"]))
    return out


def suggest_slots(conc: list[int], duration: int, count: int = 3,
                  avoid: list[tuple[int, int]] | None = None) -> list[dict]:
    """Best start times (5-min aligned, circular) minimising summed load."""
    n = max(1, -(-int(duration) // SLOT))
    scored = []
    for start in range(SLOTS):
        load = sum(conc[(start + k) % SLOTS] for k in range(n))
        peak = max(conc[(start + k) % SLOTS] for k in range(n))
        scored.append((load, peak, start))
    scored.sort()
    picks: list[dict] = []
    for load, peak, start in scored:
        sm = start * SLOT
        # keep suggestions spread out (≥ 1h apart)
        if any(min(abs(sm - p["start"]), DAY - abs(sm - p["start"])) < 60 for p in picks):
            continue
        picks.append({"start": sm, "end": (sm + n * SLOT) % DAY, "load": load, "peak": peak})
        if len(picks) >= count:
            break
    return picks


# ─── fit / utilisation ─────────────────────────────────────────────────────
def fit_status(window_len: int | None, durations_min: list[float],
               warn_pct: float = 80.0) -> dict:
    longest = max(durations_min) if durations_min else None
    if window_len is None or longest is None:
        return {"util_pct": None, "status": "unknown", "longest": longest}
    pct = round(100.0 * longest / window_len, 1)
    status = "ok" if pct < warn_pct else ("warn" if pct <= 100 else "over")
    return {"util_pct": pct, "status": status, "longest": round(longest, 1)}


# ─── actual runs ───────────────────────────────────────────────────────────
def parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def run_segments(start: str | None, end: str | None,
                 now: datetime | None = None) -> list[tuple[int, int]]:
    st = parse_ts(start)
    if not st:
        return []
    en = parse_ts(end) or (now or datetime.now(timezone.utc))
    s = st.hour * 60 + st.minute
    length = max(1, int((en - st).total_seconds() // 60))
    return _wrap(s, s + min(length, DAY))


def duration_minutes(start: str | None, end: str | None) -> float | None:
    st, en = parse_ts(start), parse_ts(end)
    if not st or not en:
        return None
    return round((en - st).total_seconds() / 60.0, 2)


def fmt_hm(m: int) -> str:
    m %= DAY
    return f"{m // 60:02d}:{m % 60:02d}"
