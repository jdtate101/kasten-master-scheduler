"""
Gathers presets / policies / profiles / runs from every cluster, keeps an
in-memory snapshot, persists run history, and builds the 24h schedule view.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from statistics import median

from . import db, schedule as S
from .kasten import KastenClient, KastenError

log = logging.getLogger("collector")
DEMO = os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes")
MASTER_LABEL = "kasten-scheduler/master"

STATE: dict = {"clusters": {}, "generated_at": None, "refreshing": False}
_refresh_lock = asyncio.Lock()


def client_for(cluster: dict):
    if DEMO:
        from .demo import DemoClient
        return DemoClient(cluster)
    return KastenClient(cluster, db.dec(cluster.get("token_enc", "")))


# ─── normalisers ───────────────────────────────────────────────────────────
def norm_profile(p: dict) -> dict:
    spec = p.get("spec", {}) or {}
    ls = spec.get("locationSpec", {}) or {}
    t = ls.get("type", spec.get("type", "?"))
    name = p["metadata"]["name"]
    if t == "ObjectStore":
        o = ls.get("objectStore", {}) or {}
        # contention happens at the endpoint, not the bucket
        ep = (o.get("endpoint") or o.get("region") or "").rstrip("/")
        target = f"{o.get('objectStoreType', 'S3')}:{ep}"
    elif t == "VBR":
        v = ls.get("vbr", {}) or {}
        # one VBR server fronts many repositories — keep the repo in the target
        repo = v.get("repoName") or v.get("repoId") or ""
        target = f"VBR:{v.get('serverAddress', name)}" + (f"/{repo}" if repo else "")
    elif t == "FileStore":
        target = f"NFS:{(ls.get('fileStore') or {}).get('claimName', name)}"
    else:
        target = f"profile:{name}"
    out = {"name": name, "type": t, "target": target,
           "validation": (p.get("status") or {}).get("validation")}
    if t == "VBR":
        v = ls.get("vbr", {}) or {}
        out.update({"vbr_server": v.get("serverAddress"), "vbr_repo": v.get("repoName")})
    return out


def export_profile_names(exports: list[dict]) -> list[str]:
    """profile + blockModeProfile (VBR) names referenced by preset exports."""
    names = []
    for e in exports or []:
        for k in ("profile", "blockModeProfile"):
            n = (e.get(k) or {}).get("name")
            if n:
                names.append(n)
    return names


def _exports(spec: dict) -> list[dict]:
    if spec.get("exports"):
        return spec["exports"]
    return [spec["export"]] if spec.get("export") else []


def norm_preset(item: dict) -> dict:
    spec = item.get("spec", {}) or {}
    b = spec.get("backup", {}) or {}
    st = item.get("status", {}) or {}
    md = item.get("metadata", {}) or {}
    return {
        "name": md.get("name"), "comment": spec.get("comment", ""),
        "labels": md.get("labels", {}) or {},
        "backup": b, "exports": _exports(spec), "spec": spec,
        "validation": st.get("validation"), "error": st.get("error"), "type": st.get("type"),
        "created": md.get("creationTimestamp"),
    }


def _selector_namespaces(spec: dict) -> list[str]:
    sel = spec.get("selector", {}) or {}
    out = []
    for k, v in (sel.get("matchLabels") or {}).items():
        if k == "k10.kasten.io/appNamespace":
            out.append(v)
    for e in sel.get("matchExpressions") or []:
        if e.get("key") in ("k10.kasten.io/appNamespace", "k10.kasten.io/virtualMachineRef"):
            out.extend(e.get("values") or [])
    return out


def _policy_profiles(spec: dict) -> list[str]:
    names = []
    for a in spec.get("actions", []) or []:
        for params in ("exportParameters", "backupParameters"):
            p = a.get(params) or {}
            for k in ("profile", "blockModeProfile"):
                n = (p.get(k) or {}).get("name")
                if n and n not in names:
                    names.append(n)
    return names


def norm_policy(item: dict) -> dict:
    spec = item.get("spec", {}) or {}
    md = item.get("metadata", {}) or {}
    ref = spec.get("presetRef") or {}
    return {
        "name": md.get("name"), "namespace": md.get("namespace"),
        "preset": ref.get("name"), "comment": spec.get("comment", ""),
        "frequency": spec.get("frequency"),
        "subFrequency": spec.get("subFrequency"),
        "backupWindow": spec.get("backupWindow"),
        "enableStaggering": spec.get("enableStaggering", False),
        "actions": [a.get("action") for a in spec.get("actions", []) or []],
        "targets": _selector_namespaces(spec),
        "profiles": _policy_profiles(spec),
        "validation": (item.get("status") or {}).get("validation"),
        "paused": bool(spec.get("paused")),
    }


def norm_run(item: dict) -> dict:
    md = item.get("metadata", {}) or {}
    st = item.get("status", {}) or {}
    return {
        "uid": md.get("uid") or md.get("name"), "name": md.get("name"),
        "policy": (md.get("labels") or {}).get("k10.kasten.io/policyName"),
        "start": st.get("startTime"), "end": st.get("endTime"), "state": st.get("state"),
    }


# ─── collection ────────────────────────────────────────────────────────────
async def collect_cluster(cluster: dict) -> dict:
    out = {"id": cluster["id"], "name": cluster["name"], "colour": cluster["colour"],
           "ok": False, "error": None, "presets": [], "policies": [], "profiles": [],
           "k8s_version": None, "collected_at": db.now_iso()}
    try:
        async with client_for(cluster) as c:
            out["k8s_version"] = await c.version()
            presets, policies, profiles = await asyncio.gather(
                c.list_presets(), c.list_policies(), c.list_profiles())
            out["presets"] = [norm_preset(p) for p in presets]
            out["policies"] = [norm_policy(p) for p in policies]
            out["profiles"] = [norm_profile(p) for p in profiles]
            try:
                runs = [norm_run(r) for r in await c.list_runactions()]
                db.upsert_runs(cluster["id"], runs)
            except KastenError as e:
                out["error"] = f"runactions: {e.message}"
            out["ok"] = True
    except KastenError as e:
        out["error"] = f"HTTP {e.status}: {e.message}" if e.status else e.message
    except Exception as e:  # noqa: BLE001 — surface anything to the UI
        out["error"] = f"{type(e).__name__}: {e}"
    return out


async def refresh_all() -> dict:
    async with _refresh_lock:
        STATE["refreshing"] = True
        try:
            clusters = db.list_clusters(enabled_only=True)
            results = await asyncio.gather(*(collect_cluster(c) for c in clusters))
            STATE["clusters"] = {r["id"]: r for r in results}
            STATE["generated_at"] = db.now_iso()
            db.prune_runs(int(db.get_settings().get("history_days", 90)))
        finally:
            STATE["refreshing"] = False
    return STATE


async def refresh_one(cluster_id: int) -> None:
    c = db.get_cluster(cluster_id)
    if c and c["enabled"]:
        STATE["clusters"][cluster_id] = await collect_cluster(c)


async def background_loop():
    while True:
        try:
            await refresh_all()
        except Exception:  # noqa: BLE001
            log.exception("refresh failed")
        secs = int(db.get_settings().get("refresh_seconds", 120))
        await asyncio.sleep(max(30, secs))


# ─── view building ─────────────────────────────────────────────────────────
def policy_stats(cluster_id: int, policy: str) -> dict:
    runs = db.policy_runs(cluster_id, policy, limit=20)
    durs = [d for d in (S.duration_minutes(r["start"], r["end"]) for r in runs
                        if r["state"] in ("Complete", "Failed", "AttemptFailed")) if d is not None]
    last = runs[0] if runs else None
    return {
        "last_start": last and last["start"], "last_end": last and last["end"],
        "last_state": last and last["state"],
        "last_duration": last and S.duration_minutes(last["start"], last["end"]),
        "median_duration": round(median(durs), 1) if durs else None,
        "max_duration": max(durs) if durs else None,
        "runs_recent": runs,
    }


def _actual_segments(runs: list[dict], since: datetime, now: datetime) -> list[dict]:
    out = []
    for r in runs:
        st = S.parse_ts(r["start"])
        if not st or st < since:
            continue
        for s, e in S.run_segments(r["start"], r["end"], now):
            out.append({"start": s, "end": e, "state": r["state"], "policy": r["policy"],
                        "run": r["name"], "at": r["start"]})
    return out


def _row(cl: dict, name: str, source: str, backup: dict, policies: list[dict],
         targets: list[str], settings: dict, now: datetime, extra: dict) -> dict:
    stats = {p["name"]: policy_stats(cl["id"], p["name"]) for p in policies}
    longest = [s["max_duration"] for s in stats.values() if s["max_duration"]]
    est = max(longest) if longest else int(settings.get("default_est_minutes", 15))
    if backup.get("frequency") == "@onDemand":
        days = int(settings.get("observed_days", 7))
        segs = []
        for p in policies:
            for r in db.policy_runs_since(cl["id"], p["name"], days):
                segs.extend(S.run_segments(r["start"], r["end"], now))
        seg = {"kind": "observed", "segments": S.merge(segs), "window_len": None, "points": []}
    else:
        seg = S.preset_segments(backup, est)
    win = S.window_minutes(backup.get("backupWindow"))
    since = now - timedelta(hours=24)
    actual = []
    for p in policies:
        actual.extend(_actual_segments(stats[p["name"]]["runs_recent"], since, now))
    fit = S.fit_status(seg["window_len"], longest, float(settings.get("fit_warn_pct", 80)))
    return {
        "key": f"{cl['id']}/{source}/{name}", "source": source,
        "cluster_id": cl["id"], "cluster": cl["name"], "colour": cl["colour"],
        "name": name, "frequency": backup.get("frequency", "@daily"),
        "days": S.days_label(backup), "kind": seg["kind"],
        "segments": seg["segments"], "points": seg["points"],
        "window": {"start": win[0], "end": win[1]} if win else None,
        "window_len": seg["window_len"], "staggering": bool(backup.get("enableStaggering")),
        "est_minutes": None if win else est,
        "policies": [{**p, **{k: v for k, v in stats[p["name"]].items() if k != "runs_recent"}}
                     for p in policies],
        "policy_count": len(policies), "fit": fit, "targets": targets, "actual": actual,
        **extra,
    }


CATEGORY_LABELS = {
    "vmware": "VMware", "ove": "OpenShift Virt / OVE", "hyperv": "Hyper-V", "ahv": "Nutanix AHV",
    "agent": "Physical / Agent", "desktop": "Desktop / Endpoint", "database": "Database",
    "nas": "NAS / File share", "saas": "M365 / SaaS", "other": "Other",
}


def manual_row(it: dict) -> dict:
    """An externally-run backup job entered by hand (VBR VMware job, agents, …)."""
    s, e = it["start"], it["end"]
    length = S.window_length(s, e)
    backup = {"frequency": it["frequency"]}
    if it["frequency"] == "@weekly":
        backup["subFrequency"] = {"weekdays": it["weekdays"] or [0]}
    elif it["frequency"] == "@monthly":
        backup["subFrequency"] = {"days": it["days"] or [1]}
    return {
        "key": f"ext/manual/{it['id']}", "source": "manual", "item_id": it["id"],
        "cluster_id": None, "cluster": "External", "colour": it["colour"],
        "name": it["name"], "frequency": it["frequency"], "days": S.days_label(backup),
        "category": it["category"], "category_label": CATEGORY_LABELS.get(it["category"], it["category"]),
        "kind": "window", "segments": S._wrap(s, s + length), "points": [],
        "window": {"start": s, "end": e}, "window_len": length, "staggering": False, "est_minutes": None,
        "policies": [], "policy_count": 0, "fit": {"util_pct": None, "status": "unknown", "longest": None},
        "targets": it["targets"], "actual": [], "comment": it["notes"], "validation": "Success",
        "error": None, "master": None, "exports": [], "retention": {},
        "source_system": it["source_system"], "manual": it,
    }


def build_view(include_unpreset: bool = True) -> dict:
    settings = db.get_settings()
    now = datetime.now(timezone.utc)
    rows: list[dict] = []
    clusters = []
    for cl in STATE["clusters"].values():
        clusters.append({k: cl[k] for k in ("id", "name", "colour", "ok", "error",
                                            "k8s_version", "collected_at")}
                        | {"preset_count": len(cl["presets"]), "policy_count": len(cl["policies"])})
        if not cl["ok"]:
            continue
        prof = {p["name"]: p["target"] for p in cl["profiles"]}
        for pr in cl["presets"]:
            pols = [p for p in cl["policies"] if p["preset"] == pr["name"]]
            names = [pr["backup"].get("profile", {}).get("name")] + export_profile_names(pr["exports"])
            targets = sorted({prof.get(n, f"profile:{n}") for n in names if n})
            rows.append(_row(cl, pr["name"], "preset", pr["backup"], pols, targets, settings, now, {
                "comment": pr["comment"], "validation": pr["validation"], "error": pr["error"],
                "master": pr["labels"].get(MASTER_LABEL), "exports": pr["exports"],
                "retention": pr["backup"].get("retention", {}),
            }))
        if include_unpreset:
            for p in cl["policies"]:
                if p["preset"]:
                    continue        # shown through its preset
                backup = {k: p[k] for k in ("frequency", "subFrequency", "backupWindow",
                                            "enableStaggering") if p.get(k)}
                backup["frequency"] = p["frequency"] or "@onDemand"
                ptargets = sorted({prof.get(n, f"profile:{n}") for n in p["profiles"]})
                rows.append(_row(cl, p["name"], "policy", backup, [p], ptargets, settings, now, {
                    "comment": p["comment"], "validation": p["validation"], "error": None,
                    "master": None, "exports": [], "retention": {},
                }))
    for it in db.list_manual(enabled_only=True):
        rows.append(manual_row(it))
    rows.sort(key=lambda r: (r["cluster_id"] is None, r["cluster_id"] or 0, r["source"] != "preset",
                             (r["window"] or {}).get("start", r["segments"][0][0] if r["segments"] else 0)))
    overlaps = S.find_overlaps(rows)
    flagged = {}
    for o in overlaps:
        for k in (o["a"], o["b"]):
            flagged.setdefault(k, set()).add("same" if o["same_cluster"] else
                                             ("target" if o["shared_targets"] else "cross"))
    for r in rows:
        r["overlap_flags"] = sorted(flagged.get(r["key"], []))
    per_cluster = {}
    for cid in {r["cluster_id"] for r in rows if r["cluster_id"] is not None}:
        per_cluster[cid] = S.concurrency([r for r in rows if r["cluster_id"] == cid])
    return {
        "generated_at": STATE["generated_at"], "refreshing": STATE["refreshing"],
        "now_minute": now.hour * 60 + now.minute, "settings": settings,
        "clusters": clusters, "rows": rows, "overlaps": overlaps,
        "concurrency": S.concurrency(rows), "concurrency_by_cluster": per_cluster,
        "endpoints": S.endpoint_load(rows), "manual_count": sum(r["source"] == "manual" for r in rows),
    }


def find_preset(cluster_id: int, name: str) -> dict | None:
    cl = STATE["clusters"].get(cluster_id)
    if not cl:
        return None
    return next((p for p in cl["presets"] if p["name"] == name), None)
