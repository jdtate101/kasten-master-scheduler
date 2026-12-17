"""Framework-free service layer. main.py maps HTTP onto these functions."""
from __future__ import annotations

import asyncio
import json
import os

from . import collector as C, db, presets as P, schedule as S
from .kasten import KastenError

PALETTE = ["#1a9fff", "#00c896", "#bb86fc", "#ffc040", "#ff7c2a", "#4dd0e1", "#f06292", "#9ccc65"]


class ServiceError(Exception):
    def __init__(self, status: int, message: str, detail=None):
        super().__init__(message)
        self.status, self.message, self.detail = status, message, detail


def _cluster(cid: int) -> dict:
    c = db.get_cluster(cid)
    if not c:
        raise ServiceError(404, f"cluster {cid} not found")
    return c


def _kerr(e: KastenError) -> ServiceError:
    return ServiceError(502 if e.status in (0, 500, 503) else (e.status or 502), e.message)


# ─── startup ───────────────────────────────────────────────────────────────
def bootstrap() -> None:
    db.db()
    if C.DEMO and not db.list_clusters():
        from .demo import DEMO_CLUSTERS
        for c in DEMO_CLUSTERS:
            db.x("INSERT INTO clusters(name,api_url,in_cluster,colour,created) VALUES(?,?,?,?,?)",
                 (c["name"], c["api_url"], c["in_cluster"], c["colour"], db.now_iso()))
    local = os.environ.get("LOCAL_CLUSTER_NAME", "").strip()
    if local and not C.DEMO and not any(c["in_cluster"] for c in db.list_clusters()):
        db.x("INSERT INTO clusters(name,api_url,in_cluster,colour,kasten_ns,created) "
             "VALUES(?,?,?,?,?,?)",
             (local, "https://kubernetes.default.svc", 1, PALETTE[0],
              os.environ.get("LOCAL_KASTEN_NS", "kasten-io"), db.now_iso()))
    if C.DEMO and not db.q("SELECT 1 FROM manual_items"):
        for it in (
            {"name": "VBR — VMware production", "category": "vmware", "start": 22 * 60, "end": 2 * 60,
             "targets": ["VBR:192.168.1.153/Hardened-Bulk", "s3.kodu.uk"], "source_system": "VBR 192.168.1.153 / job VMware-Prod",
             "notes": "Backup copy to RustFS runs immediately after"},
            {"name": "OVE VMs (VBR plugin)", "category": "ove", "start": 90, "end": 180,
             "targets": ["s3.kodu.uk"], "source_system": "VBR 192.168.1.153 / job OVE-Cluster"},
            {"name": "Desktop agents", "category": "desktop", "start": 12 * 60 + 30, "end": 13 * 60 + 30,
             "targets": ["VBR:192.168.1.153/Fast-SSD"], "source_system": "Veeam Agent policy 'Laptops'"},
            {"name": "QNAP file share", "category": "nas", "frequency": "@weekly", "weekdays": [6],
             "start": 4 * 60, "end": 8 * 60, "targets": ["s3.kodu.uk"], "source_system": "VBR 192.168.1.153 / NAS job"},
        ):
            manual_create(it, "demo")
    if C.DEMO and not db.q("SELECT 1 FROM master_presets"):
        tmpl = {"comment": "Tier-1 apps, staggered",
                "backup": {"frequency": "@daily", "enableStaggering": True,
                           "backupWindow": {"start": {"hour": 1, "minute": 0}, "end": {"hour": 3, "minute": 0}},
                           "retention": {"daily": 7, "weekly": 4, "monthly": 12}},
                "exports": [{"exportData": {"enabled": True}, "retention": {"daily": 14, "weekly": 4}}]}
        mid = db.x("INSERT INTO master_presets(name,comment,spec_json,created,updated) VALUES(?,?,?,?,?)",
                   ("gold-daily", tmpl["comment"], json.dumps(tmpl), db.now_iso(), db.now_iso()))
        for name, prof in (("openshift2", "rustfs-s3"), ("rke2-prod", "s3-kodu")):  # gold-daily → S3 only
            cid = db.q("SELECT id FROM clusters WHERE name=?", (name,))[0]["id"]
            db.x("INSERT INTO deployments(master_id,cluster_id,overrides_json,deployed_at) VALUES(?,?,?,?)",
                 (mid, cid, json.dumps({"export_profiles": [prof]}), db.now_iso()))


# ─── view / refresh ────────────────────────────────────────────────────────
def view(include_policies: bool = True) -> dict:
    return C.build_view(include_policies)


async def refresh() -> dict:
    await C.refresh_all()
    return C.build_view()


# ─── clusters ──────────────────────────────────────────────────────────────
FIELDS = ("name", "api_url", "kasten_ns", "verify_tls", "ca_cert", "in_cluster", "colour", "enabled")


def clusters_list() -> list[dict]:
    out = []
    for c in db.list_clusters():
        d = db.public_cluster(c)
        st = C.STATE["clusters"].get(c["id"])
        d["status"] = None if not st else {"ok": st["ok"], "error": st["error"],
                                           "k8s_version": st["k8s_version"],
                                           "presets": len(st["presets"]), "policies": len(st["policies"]),
                                           "collected_at": st["collected_at"]}
        out.append(d)
    return out


def _validate_cluster(d: dict, existing: dict | None) -> dict:
    name = (d.get("name") or (existing or {}).get("name") or "").strip()
    if not name:
        raise ServiceError(400, "name is required")
    in_cluster = bool(d.get("in_cluster", (existing or {}).get("in_cluster", False)))
    url = (d.get("api_url") or (existing or {}).get("api_url") or "").strip()
    if not in_cluster and not url.startswith("https://"):
        raise ServiceError(400, "api_url must start with https://")
    return {"name": name, "api_url": url if not in_cluster else "https://kubernetes.default.svc",
            "kasten_ns": (d.get("kasten_ns") or "kasten-io").strip(),
            "verify_tls": int(bool(d.get("verify_tls"))), "ca_cert": d.get("ca_cert") or "",
            "in_cluster": int(in_cluster), "colour": d.get("colour") or PALETTE[len(db.list_clusters()) % len(PALETTE)],
            "enabled": int(bool(d.get("enabled", True)))}


async def cluster_create(d: dict, user: str) -> dict:
    v = _validate_cluster(d, None)
    if db.q("SELECT 1 FROM clusters WHERE name=?", (v["name"],)):
        raise ServiceError(409, f"cluster {v['name']} already exists")
    token = (d.get("token") or "").strip()
    if not v["in_cluster"] and not token:
        raise ServiceError(400, "token is required for remote clusters")
    cid = db.x("INSERT INTO clusters(name,api_url,token_enc,kasten_ns,verify_tls,ca_cert,in_cluster,colour,enabled,created) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               (v["name"], v["api_url"], db.enc(token), v["kasten_ns"], v["verify_tls"], v["ca_cert"],
                v["in_cluster"], v["colour"], v["enabled"], db.now_iso()))
    db.audit(user, "cluster.create", v["name"], {k: v[k] for k in ("api_url", "kasten_ns", "in_cluster")})
    await C.refresh_one(cid)
    return db.public_cluster(db.get_cluster(cid))


async def cluster_update(cid: int, d: dict, user: str) -> dict:
    cur = _cluster(cid)
    v = _validate_cluster({**db.public_cluster(cur), **d}, cur)
    token = (d.get("token") or "").strip()
    token_enc = db.enc(token) if token else cur["token_enc"]
    db.x("UPDATE clusters SET name=?,api_url=?,token_enc=?,kasten_ns=?,verify_tls=?,ca_cert=?,in_cluster=?,colour=?,enabled=? WHERE id=?",
         (v["name"], v["api_url"], token_enc, v["kasten_ns"], v["verify_tls"], v["ca_cert"],
          v["in_cluster"], v["colour"], v["enabled"], cid))
    db.audit(user, "cluster.update", v["name"], {"token_changed": bool(token)})
    if v["enabled"]:
        await C.refresh_one(cid)
    else:
        C.STATE["clusters"].pop(cid, None)
    return db.public_cluster(db.get_cluster(cid))


def cluster_delete(cid: int, user: str) -> dict:
    c = _cluster(cid)
    db.x("DELETE FROM clusters WHERE id=?", (cid,))
    db.x("DELETE FROM deployments WHERE cluster_id=?", (cid,))
    db.x("DELETE FROM runs WHERE cluster_id=?", (cid,))
    C.STATE["clusters"].pop(cid, None)
    db.audit(user, "cluster.delete", c["name"])
    return {"deleted": c["name"]}


async def cluster_test(d: dict) -> dict:
    """Test unsaved settings (or a saved cluster when d has id and no new token)."""
    base = dict(db.get_cluster(int(d["id"]))) if d.get("id") else {}
    merged = {**base, **{k: d[k] for k in FIELDS if k in d}}
    merged.setdefault("name", "test")
    merged.setdefault("colour", PALETTE[0])
    if d.get("token"):
        merged["token_enc"] = db.enc(d["token"].strip())
    checks = []
    out = {"ok": False, "k8s_version": None, "kasten_version": None, "checks": checks}
    try:
        async with C.client_for(merged) as c:
            out["k8s_version"] = await c.version()
            checks.append({"name": "API server reachable", "ok": True, "detail": out["k8s_version"]})
            out["kasten_version"] = await c.kasten_version()
            for label, fn in (("List policy presets", c.list_presets), ("List policies", c.list_policies),
                              ("List location profiles", c.list_profiles), ("List RunActions", c.list_runactions)):
                try:
                    items = await fn()
                    checks.append({"name": label, "ok": True, "detail": f"{len(items)} found"})
                except KastenError as e:
                    checks.append({"name": label, "ok": False, "detail": f"{e.status}: {e.message}"})
            for verb in ("create", "patch", "delete"):
                try:
                    ok = await c.can_i(verb, "config.kio.kasten.io", "policypresets", merged.get("kasten_ns") or "kasten-io")
                    checks.append({"name": f"RBAC: {verb} policypresets", "ok": ok,
                                   "detail": "allowed" if ok else "denied — read-only for this cluster"})
                except KastenError as e:
                    checks.append({"name": f"RBAC: {verb} policypresets", "ok": False, "detail": e.message})
    except KastenError as e:
        checks.append({"name": "API server reachable", "ok": False, "detail": e.message})
    except Exception as e:  # noqa: BLE001
        checks.append({"name": "Connection", "ok": False, "detail": f"{type(e).__name__}: {e}"})
    out["ok"] = all(ch["ok"] for ch in checks if not ch["name"].startswith("RBAC")) and bool(checks)
    return out


def profiles(cid: int) -> list[dict]:
    st = C.STATE["clusters"].get(cid)
    if not st:
        raise ServiceError(404, "cluster not collected yet — refresh first")
    return st["profiles"]


# ─── preset detail ─────────────────────────────────────────────────────────
async def preset_detail(cid: int, source: str, name: str) -> dict:
    v = C.build_view()
    key = f"{cid}/{source}/{name}"
    row = next((r for r in v["rows"] if r["key"] == key), None)
    if not row:
        raise ServiceError(404, f"{source} {name} not found on cluster {cid}")
    cl = _cluster(cid)
    pr = C.find_preset(cid, name) if source == "preset" else None
    policies = []
    async with C.client_for(cl) as c:
        for p in row["policies"]:
            runs = db.policy_runs(cid, p["name"], limit=30)
            hist = [{"name": r["name"], "start": r["start"], "end": r["end"], "state": r["state"],
                     "duration": S.duration_minutes(r["start"], r["end"])} for r in runs]
            phases = []
            if runs:
                try:
                    for a in await c.list_subactions(runs[0]["name"]):
                        st = a.get("status") or {}
                        phases.append({"kind": a.get("kind") or "Action", "name": a["metadata"]["name"],
                                       "state": st.get("state"), "start": st.get("startTime"),
                                       "end": st.get("endTime"),
                                       "duration": S.duration_minutes(st.get("startTime"), st.get("endTime"))})
                except Exception:  # noqa: BLE001
                    pass
            policies.append({**p, "history": hist, "last_phases": phases})
    overlaps = [o for o in v["overlaps"] if key in (o["a"], o["b"])]
    names = {r["key"]: f"{r['cluster']}/{r['name']}" for r in v["rows"]}
    for o in overlaps:
        o["other"] = names.get(o["b"] if o["a"] == key else o["a"])
    return {"row": {**row, "policies": None}, "policies": policies, "spec": pr["spec"] if pr else None,
            "labels": pr["labels"] if pr else {}, "overlaps": overlaps, "now_minute": v["now_minute"]}


# ─── schedule edits ────────────────────────────────────────────────────────
def _window_patch(body: dict) -> dict:
    win = body.get("window")
    backup: dict = {}
    if win:
        s, e = int(win["start"]), int(win["end"])
        if s % 5 or e % 5:
            raise ServiceError(400, "window times must be multiples of 5 minutes")
        backup["backupWindow"] = {"start": {"hour": (s // 60) % 24, "minute": s % 60},
                                  "end": {"hour": (e // 60) % 24, "minute": e % 60}}
        backup["subFrequency"] = None if body.get("clear_subfrequency", True) else body.get("subFrequency")
        if "enableStaggering" in body:
            backup["enableStaggering"] = bool(body["enableStaggering"])
    else:
        backup["backupWindow"] = None
        backup["enableStaggering"] = None
        if body.get("subFrequency") is not None:
            backup["subFrequency"] = body["subFrequency"] or None
    return {"spec": {"backup": backup}}


async def patch_schedule(cid: int, name: str, body: dict, user: str) -> dict:
    cl = _cluster(cid)
    patch = _window_patch(body)
    cur = C.find_preset(cid, name)
    if cur:
        trial = json.loads(json.dumps(cur["backup"]))
        for k, v in patch["spec"]["backup"].items():
            if v is None:
                trial.pop(k, None)
            else:
                trial[k] = v
        errs = P.validate_backup(trial)
        if errs:
            raise ServiceError(400, "; ".join(errs))
    try:
        async with C.client_for(cl) as c:
            await c.patch_preset(name, patch)
    except KastenError as e:
        raise _kerr(e) from e
    db.audit(user, "preset.schedule", f"{cl['name']}/{name}", patch["spec"]["backup"])
    await C.refresh_one(cid)
    return {"ok": True, "cluster": cl["name"], "name": name}


async def apply_changes(changes: list[dict], user: str) -> dict:
    results = []
    for ch in changes:
        try:
            if ch.get("manual_id"):
                manual_update(int(ch["manual_id"]), {"start": ch["start"], "end": ch["end"]}, user)
                results.append({**ch, "ok": True})
                continue
            await patch_schedule(int(ch["cluster_id"]), ch["name"],
                                 {"window": {"start": ch["start"], "end": ch["end"]},
                                  **({"enableStaggering": ch["enableStaggering"]} if "enableStaggering" in ch else {})},
                                 user)
            results.append({**ch, "ok": True})
        except ServiceError as e:
            results.append({**ch, "ok": False, "error": e.message})
    return {"results": results}


# ─── deploy / delete ───────────────────────────────────────────────────────
async def _deploy_one(template: dict, name: str, target: dict, overwrite: bool,
                      labels: dict, user: str) -> dict:
    cl = _cluster(int(target["cluster_id"]))
    overrides = {"profile": target.get("profile") or "",
                 "export_profiles": target.get("export_profiles") or [],
                 "block_profiles": target.get("block_profiles") or []}
    spec = P.render_spec(template, overrides, cl["kasten_ns"])
    res = {"cluster_id": cl["id"], "cluster": cl["name"], "ok": False, "action": None, "spec": spec}
    try:
        async with C.client_for(cl) as c:
            try:
                await c.create_preset(name, spec, labels)
                res["action"] = "created"
            except KastenError as e:
                if e.status != 409:
                    raise
                if not overwrite:
                    res["error"] = "already exists (enable overwrite to replace)"
                    return res
                await c.replace_preset_spec(name, spec, labels)
                res["action"] = "replaced"
        res["ok"] = True
        db.audit(user, f"preset.{res['action']}", f"{cl['name']}/{name}", spec)
    except KastenError as e:
        res["error"] = f"{e.status}: {e.message}"
    res["overrides"] = overrides
    return res


async def deploy(body: dict, user: str) -> dict:
    name = (body.get("name") or "").strip()
    if not name or not all(ch.isalnum() or ch in "-." for ch in name) or name != name.lower():
        raise ServiceError(400, "name must be a lowercase DNS-1123 name")
    template = {"comment": body.get("comment", ""), "backup": body.get("backup") or {},
                "exports": body.get("exports") or []}
    errs = P.validate_backup(P.clean_backup(template["backup"]))
    for i, e in enumerate(template["exports"]):
        if e.get("frequency") and P.FREQS.index(e["frequency"]) < P.FREQS.index(template["backup"].get("frequency", "@daily")):
            errs.append(f"export {i + 1}: frequency cannot be more frequent than backup")
    if errs:
        raise ServiceError(400, "; ".join(errs))
    targets = body.get("targets") or []
    if not targets and not body.get("save_master"):
        raise ServiceError(400, "pick at least one target cluster or save as a master")
    master_id = body.get("master_id")
    labels = {C.MASTER_LABEL: name} if (body.get("save_master") or master_id) else {}
    results = await asyncio.gather(*(_deploy_one(template, name, t, bool(body.get("overwrite")), labels, user)
                                     for t in targets))
    if body.get("save_master") or master_id:
        master_id = _upsert_master(master_id, name, template, user)
        for r in results:
            if r["ok"]:
                db.x("INSERT INTO deployments(master_id,cluster_id,overrides_json,deployed_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(master_id,cluster_id) DO UPDATE SET overrides_json=excluded.overrides_json, "
                     "deployed_at=excluded.deployed_at",
                     (master_id, r["cluster_id"], json.dumps(r["overrides"]), db.now_iso()))
    await asyncio.gather(*(C.refresh_one(r["cluster_id"]) for r in results))
    return {"results": results, "master_id": master_id}


async def preset_delete(cid: int, name: str, force: bool, user: str) -> dict:
    cl = _cluster(cid)
    st = C.STATE["clusters"].get(cid) or {"policies": []}
    users = [p["name"] for p in st["policies"] if p["preset"] == name]
    if users and not force:
        raise ServiceError(409, f"preset is used by {len(users)} policies: {', '.join(users)}", users)
    try:
        async with C.client_for(cl) as c:
            await c.delete_preset(name)
    except KastenError as e:
        raise _kerr(e) from e
    db.x("DELETE FROM deployments WHERE cluster_id=? AND master_id IN (SELECT id FROM master_presets WHERE name=?)",
         (cid, name))
    db.audit(user, "preset.delete", f"{cl['name']}/{name}", {"policies": users})
    await C.refresh_one(cid)
    return {"deleted": name}


# ─── master library ────────────────────────────────────────────────────────
def _upsert_master(mid, name, template, user) -> int:
    js = json.dumps(template)
    row = db.q("SELECT id FROM master_presets WHERE id=? OR name=?", (mid or -1, name))
    if row:
        db.x("UPDATE master_presets SET name=?, comment=?, spec_json=?, updated=? WHERE id=?",
             (name, template.get("comment", ""), js, db.now_iso(), row[0]["id"]))
        db.audit(user, "master.update", name)
        return row[0]["id"]
    new = db.x("INSERT INTO master_presets(name,comment,spec_json,created,updated) VALUES(?,?,?,?,?)",
               (name, template.get("comment", ""), js, db.now_iso(), db.now_iso()))
    db.audit(user, "master.create", name)
    return new


def masters_list() -> list[dict]:
    out = []
    for m in db.q("SELECT * FROM master_presets ORDER BY name"):
        tmpl = json.loads(m["spec_json"])
        deps = []
        for d in db.q("SELECT d.*, c.name AS cluster, c.kasten_ns, c.colour FROM deployments d "
                      "JOIN clusters c ON c.id=d.cluster_id WHERE master_id=?", (m["id"],)):
            ov = json.loads(d["overrides_json"] or "{}")
            st = C.STATE["clusters"].get(d["cluster_id"])
            status, diffs = "unknown", []
            if st and st["ok"]:
                live = C.find_preset(d["cluster_id"], m["name"])
                if not live:
                    status = "missing"
                else:
                    expected = P.render_spec(tmpl, ov, d["kasten_ns"])
                    diffs = P.subset_diff(expected, live["spec"])
                    status = "drift" if diffs else "in-sync"
            deps.append({"cluster_id": d["cluster_id"], "cluster": d["cluster"], "colour": d["colour"],
                         "overrides": ov, "deployed_at": d["deployed_at"], "status": status, "diffs": diffs})
        out.append({"id": m["id"], "name": m["name"], "comment": m["comment"], "template": tmpl,
                    "created": m["created"], "updated": m["updated"], "deployments": deps})
    return out


def master_save(body: dict, user: str, mid: int | None = None) -> dict:
    name = (body.get("name") or "").strip()
    tmpl = {"comment": body.get("comment", ""), "backup": body.get("backup") or {},
            "exports": body.get("exports") or []}
    errs = P.validate_backup(P.clean_backup(tmpl["backup"]))
    if errs:
        raise ServiceError(400, "; ".join(errs))
    return {"id": _upsert_master(mid, name, tmpl, user)}


def master_delete(mid: int, user: str) -> dict:
    m = db.q("SELECT name FROM master_presets WHERE id=?", (mid,))
    if not m:
        raise ServiceError(404, "master not found")
    db.x("DELETE FROM master_presets WHERE id=?", (mid,))
    db.x("DELETE FROM deployments WHERE master_id=?", (mid,))
    db.audit(user, "master.delete", m[0]["name"], "presets on clusters left untouched")
    return {"deleted": m[0]["name"]}


async def master_deploy(mid: int, body: dict, user: str) -> dict:
    m = db.q("SELECT * FROM master_presets WHERE id=?", (mid,))
    if not m:
        raise ServiceError(404, "master not found")
    tmpl = json.loads(m[0]["spec_json"])
    return await deploy({**tmpl, "name": m[0]["name"], "targets": body.get("targets") or [],
                         "overwrite": bool(body.get("overwrite", True)), "master_id": mid}, user)


async def master_import(body: dict, user: str) -> dict:
    cid, name = int(body["cluster_id"]), body["name"]
    cl = _cluster(cid)
    live = C.find_preset(cid, name)
    if not live:
        raise ServiceError(404, "preset not found on cluster (refresh first?)")
    spec = live["spec"]
    backup = {k: v for k, v in (spec.get("backup") or {}).items() if k != "profile"}
    exports = [{k: v for k, v in e.items() if k not in ("profile", "blockModeProfile")} for e in C._exports(spec)]
    tmpl = {"comment": spec.get("comment", ""), "backup": backup, "exports": exports}
    mid = _upsert_master(None, name, tmpl, user)
    ov = {"profile": ((spec.get("backup") or {}).get("profile") or {}).get("name", ""),
          "export_profiles": [(e.get("profile") or {}).get("name", "") for e in C._exports(spec)],
          "block_profiles": [(e.get("blockModeProfile") or {}).get("name", "") for e in C._exports(spec)]}
    db.x("INSERT OR REPLACE INTO deployments(master_id,cluster_id,overrides_json,deployed_at) VALUES(?,?,?,?)",
         (mid, cid, json.dumps(ov), db.now_iso()))
    try:
        async with C.client_for(cl) as c:
            await c.patch_preset(name, {"metadata": {"labels": {C.MASTER_LABEL: name}}})
    except KastenError:
        pass  # read-only token: library entry still works, label is cosmetic
    db.audit(user, "master.import", f"{cl['name']}/{name}")
    await C.refresh_one(cid)
    return {"id": mid}


# ─── external / manual schedule items ─────────────────────────────────────
CATEGORY_COLOURS = {"vmware": "#00b336", "ove": "#f06292", "hyperv": "#4dd0e1", "ahv": "#26a69a",
                    "agent": "#ffc040", "desktop": "#ffb74d", "database": "#9575cd", "nas": "#a1887f",
                    "saas": "#64b5f6", "other": "#90a4ae"}


def _manual_values(d: dict) -> tuple:
    name = (d.get("name") or "").strip()
    if not name:
        raise ServiceError(400, "name is required")
    cat = d.get("category") or "other"
    if cat not in C.CATEGORY_LABELS:
        raise ServiceError(400, f"unknown category {cat}")
    freq = d.get("frequency") or "@daily"
    if freq not in ("@daily", "@weekly", "@monthly"):
        raise ServiceError(400, "frequency must be @daily, @weekly or @monthly")
    try:
        s, e = int(d["start"]) % S.DAY, int(d["end"]) % S.DAY
    except (KeyError, TypeError, ValueError) as ex:
        raise ServiceError(400, "start and end (minutes past midnight UTC) are required") from ex
    wd = sorted({int(x) % 7 for x in d.get("weekdays") or []})
    days = sorted({int(x) for x in d.get("days") or [] if 1 <= int(x) <= 31})
    if freq == "@weekly" and not wd:
        raise ServiceError(400, "pick at least one weekday")
    if freq == "@monthly" and not days:
        raise ServiceError(400, "give at least one day of the month")
    targets = [t.strip() for t in (d.get("targets") or []) if t and t.strip()]
    return (name, cat, d.get("colour") or CATEGORY_COLOURS.get(cat, "#90a4ae"), freq, s, e,
            json.dumps(wd), json.dumps(days), json.dumps(targets),
            (d.get("source_system") or "").strip(), (d.get("notes") or "").strip(),
            int(bool(d.get("enabled", True))))


def manual_list() -> list[dict]:
    return db.list_manual()


def manual_create(d: dict, user: str) -> dict:
    v = _manual_values(d)
    mid = db.x("INSERT INTO manual_items(name,category,colour,frequency,start_min,end_min,weekdays_json,"
               "days_json,targets_json,source_system,notes,enabled,created,updated) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", v + (db.now_iso(), db.now_iso()))
    db.audit(user, "external.create", v[0], {"window": f"{S.fmt_hm(v[4])}-{S.fmt_hm(v[5])}", "targets": json.loads(v[8])})
    return {"id": mid}


def manual_update(mid: int, d: dict, user: str) -> dict:
    cur = db.q("SELECT * FROM manual_items WHERE id=?", (mid,))
    if not cur:
        raise ServiceError(404, "external schedule not found")
    v = _manual_values({**db.manual_item(cur[0]), **d})
    db.x("UPDATE manual_items SET name=?,category=?,colour=?,frequency=?,start_min=?,end_min=?,weekdays_json=?,"
         "days_json=?,targets_json=?,source_system=?,notes=?,enabled=?,updated=? WHERE id=?",
         v + (db.now_iso(), mid))
    db.audit(user, "external.update", v[0], {"window": f"{S.fmt_hm(v[4])}-{S.fmt_hm(v[5])}"})
    return {"id": mid}


def manual_delete(mid: int, user: str) -> dict:
    cur = db.q("SELECT name FROM manual_items WHERE id=?", (mid,))
    if not cur:
        raise ServiceError(404, "external schedule not found")
    db.x("DELETE FROM manual_items WHERE id=?", (mid,))
    db.audit(user, "external.delete", cur[0]["name"])
    return {"deleted": cur[0]["name"]}


# ─── misc ──────────────────────────────────────────────────────────────────
def suggest(duration: int, cluster_ids: list[int] | None, exclude_key: str | None = None) -> dict:
    v = C.build_view()
    rows = [r for r in v["rows"] if (not cluster_ids or r["cluster_id"] in cluster_ids
                                      or r["source"] == "manual") and r["key"] != exclude_key]
    conc = S.concurrency(rows)
    return {"slots": S.suggest_slots(conc, duration), "concurrency": conc}


def audit_list(limit: int = 300) -> list[dict]:
    return db.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))


def report(tz_offset: int, tz_label: str, cluster_ids: list[int] | None, scope: str,
           include_policies: bool) -> bytes:
    from .pdf_report import build_pdf
    return build_pdf(C.build_view(include_policies), tz_offset, tz_label, cluster_ids, scope, include_policies)
