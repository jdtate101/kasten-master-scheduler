"""DEMO_MODE=true — fake clusters with realistic presets, policies and run history."""
from __future__ import annotations

import copy
import random
import uuid
from datetime import datetime, timedelta, timezone

from .kasten import KastenError

DEMO_CLUSTERS = [
    {"name": "openshift2", "api_url": "https://kubernetes.default.svc", "in_cluster": 1, "colour": "#1a9fff"},
    {"name": "rke2-prod", "api_url": "https://192.168.1.99:6443", "in_cluster": 0, "colour": "#00c896"},
    {"name": "k3s-edge", "api_url": "https://192.168.1.105:6443", "in_cluster": 0, "colour": "#bb86fc"},
]


def _w(h1, m1, h2, m2):
    return {"start": {"hour": h1, "minute": m1}, "end": {"hour": h2, "minute": m2}}


def _preset(name, backup, exports=None, comment="", labels=None):
    spec = {"comment": comment, "backup": backup}
    if exports:
        spec["exports"] = exports
    return {"apiVersion": "config.kio.kasten.io/v1alpha1", "kind": "PolicyPreset",
            "metadata": {"name": name, "namespace": "kasten-io", "uid": str(uuid.uuid4()),
                         "labels": labels or {}, "resourceVersion": "1",
                         "creationTimestamp": "2026-10-01T09:00:00Z"},
            "spec": spec, "status": {"validation": "Success", "type": "backup-export" if exports else "backup"}}


def _policy(name, preset=None, ns_targets=(), sched=None, actions=("backup", "export")):
    spec = {"comment": "", "actions": [{"action": a} for a in actions],
            "selector": {"matchExpressions": [{"key": "k10.kasten.io/appNamespace",
                                               "operator": "In", "values": list(ns_targets)}]}}
    if preset:
        spec["presetRef"] = {"name": preset, "namespace": "kasten-io"}
    if sched:
        spec.update(sched)
    if not preset and "export" in actions:
        for a in spec["actions"]:
            if a["action"] == "export":
                a["exportParameters"] = {"profile": {"name": "rustfs-s3" if "cicd-gitops" in name or "argocd" in name else "s3-kodu",
                                                     "namespace": "kasten-io"}, "exportData": {"enabled": True}}
    return {"metadata": {"name": name, "namespace": "kasten-io", "uid": str(uuid.uuid4())},
            "spec": spec, "status": {"validation": "Success"}}


def _profile(name, endpoint, bucket, typ="ObjectStore"):
    ls = {"type": typ}
    if typ == "ObjectStore":
        ls["objectStore"] = {"objectStoreType": "S3", "endpoint": endpoint, "name": bucket}
    else:
        ls["vbr"] = {"serverAddress": endpoint, "repoName": bucket}
    return {"metadata": {"name": name, "namespace": "kasten-io"},
            "spec": {"type": "Location", "locationSpec": ls}, "status": {"validation": "Success"}}


RET = {"daily": 7, "weekly": 4, "monthly": 12}
EXPV = lambda prof, vbr: [{"profile": {"name": prof, "namespace": "kasten-io"},  # noqa: E731
                           "blockModeProfile": {"name": vbr, "namespace": "kasten-io"},
                           "exportData": {"enabled": True}}]
EXP = lambda prof: [{"profile": {"name": prof, "namespace": "kasten-io"}, "exportData": {"enabled": True},  # noqa: E731
                     "retention": {"daily": 14, "weekly": 4}}]

SEED = {
    "openshift2": {
        "profiles": [_profile("rustfs-s3", "https://s3.kodu.uk", "kasten-ocp"),
                     _profile("vbr-bulk", "192.168.1.153", "Hardened-Bulk", "VBR"),
                     _profile("vbr-fast", "192.168.1.153", "Fast-SSD", "VBR")],
        "presets": [
            _preset("gold-daily", {"frequency": "@daily", "backupWindow": _w(1, 0, 3, 0),
                                   "enableStaggering": True, "retention": RET}, EXP("rustfs-s3"),
                    "Tier-1 apps, staggered", {"kasten-scheduler/master": "gold-daily"}),
            _preset("vm-nightly", {"frequency": "@daily", "backupWindow": _w(2, 30, 4, 0),
                                   "retention": RET}, EXPV("rustfs-s3", "vbr-bulk"), "KubeVirt VMs to VBR"),
            _preset("vm-critical", {"frequency": "@daily", "backupWindow": _w(1, 0, 2, 0),
                                    "retention": RET}, EXPV("rustfs-s3", "vbr-fast"), "Critical VMs to SSD repo"),
            _preset("db-hourly", {"frequency": "@hourly", "subFrequency": {"minutes": [15]},
                                  "retention": {"hourly": 24, "daily": 7}}, None, "Postgres/CNPG hourly"),
        ],
        "policies": [
            _policy("vault-backup", "gold-daily", ["vault"]),
            _policy("harbor-backup", "gold-daily", ["harbor"]),
            _policy("dreeve-backup", "gold-daily", ["dreeve"]),
            _policy("kasten-flr-ui-backup", "gold-daily", ["kasten-flr-ui"]),
            _policy("vm-windows-dc", "vm-nightly", ["vm-dc01"]),
            _policy("vm-mongo", "vm-nightly", ["vm-mongo"]),
            _policy("vm-sql01", "vm-critical", ["vm-sql01"]),
            _policy("cicd-gitops-apps", None, ["gitops"], {"frequency": "@onDemand"}),
            _policy("cnpg-hourly", "db-hourly", ["edb"], actions=("backup",)),
            _policy("argocd-adhoc", None, ["argocd"],
                    {"frequency": "@daily", "subFrequency": {"hours": [5], "minutes": [0]},
                     "retention": RET}),
        ],
    },
    "rke2-prod": {
        "profiles": [_profile("s3-kodu", "https://s3.kodu.uk", "kasten-rke2")],
        "presets": [
            _preset("gold-daily", {"frequency": "@daily", "backupWindow": _w(1, 0, 3, 0),
                                   "enableStaggering": True, "retention": RET}, EXP("s3-kodu"),
                    "Tier-1 apps, staggered", {"kasten-scheduler/master": "gold-daily"}),
            _preset("bronze-daily", {"frequency": "@daily", "backupWindow": _w(22, 0, 0, 30),
                                     "retention": {"daily": 3}}, EXP("s3-kodu"), "Low-priority apps"),
            _preset("weekly-archive", {"frequency": "@weekly", "subFrequency": {"weekdays": [0]},
                                       "backupWindow": _w(3, 0, 6, 0),
                                       "retention": {"weekly": 8, "monthly": 12}}, EXP("s3-kodu"),
                    "Sunday long-term"),
        ],
        "policies": [
            _policy("gitlab-backup", "gold-daily", ["gitlab"]),
            _policy("ghost-backup", "gold-daily", ["ghost"]),
            _policy("plane-backup", "gold-daily", ["plane"]),
            _policy("graylog-backup", "bronze-daily", ["graylog"]),
            _policy("nextcloud-backup", "bronze-daily", ["nextcloud"]),
            _policy("nextcloud-weekly", "weekly-archive", ["nextcloud"]),
            _policy("cicd-release-backup", None, ["payments"], {"frequency": "@onDemand"}),
        ],
    },
    "k3s-edge": {
        "profiles": [_profile("s3-kodu", "https://s3.kodu.uk", "kasten-k3s")],
        "presets": [
            _preset("edge-daily", {"frequency": "@daily", "backupWindow": _w(0, 0, 1, 30),
                                   "retention": RET}, EXP("s3-kodu"), "Edge workloads"),
        ],
        "policies": [
            _policy("homeassistant", "edge-daily", ["home-assistant"]),
            _policy("pihole-cfg", "edge-daily", ["pihole"]),
        ],
    },
}

# typical durations (minutes) used to fabricate run history
DURATIONS = {
    "vault-backup": 12, "harbor-backup": 48, "dreeve-backup": 9, "kasten-flr-ui-backup": 4,
    "vm-windows-dc": 62, "vm-mongo": 41, "cnpg-hourly": 6, "argocd-adhoc": 7,
    "gitlab-backup": 95, "ghost-backup": 8, "plane-backup": 22, "graylog-backup": 70,
    "nextcloud-backup": 55, "nextcloud-weekly": 140, "homeassistant": 18, "pihole-cfg": 3,
    "vm-sql01": 38, "cicd-gitops-apps": 11, "cicd-release-backup": 26,
}

_STATE: dict[str, dict] = {}


def _runs_for(cluster: str, data: dict) -> list[dict]:
    rnd = random.Random(cluster)
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    presets = {p["metadata"]["name"]: p["spec"]["backup"] for p in data["presets"]}
    runs = []
    for pol in data["policies"]:
        name = pol["metadata"]["name"]
        spec = pol["spec"]
        b = presets.get((spec.get("presetRef") or {}).get("name")) or spec
        base = DURATIONS.get(name, 15)
        if b.get("frequency") == "@onDemand":
            starts = []
            for d in range(0, 14):
                for hh in ((14, 16) if name == "cicd-gitops-apps" else (19,)):
                    t = (now - timedelta(days=d)).replace(hour=hh, minute=rnd.randint(0, 50))
                    if t < now and rnd.random() > 0.25:
                        starts.append(t)
        elif b.get("frequency") == "@hourly":
            starts = [now.replace(minute=15) - timedelta(hours=h) for h in range(1, 30)]
        else:
            win = b.get("backupWindow")
            h, m = ((win["start"]["hour"], win["start"]["minute"]) if win else
                    ((b.get("subFrequency") or {}).get("hours", [0])[0], 0))
            days = 7 if b.get("frequency") == "@weekly" else 1
            starts = []
            for d in range(0, 21, days):
                t = (now - timedelta(days=d)).replace(hour=h, minute=m)
                if t < now:
                    starts.append(t + timedelta(minutes=rnd.randint(0, 20) if b.get("enableStaggering") else 0))
        for i, st in enumerate(starts):
            grow = 1 + 0.015 * (len(starts) - i)  # gently growing over time
            dur = max(1, base * rnd.uniform(0.8, 1.15) / grow)
            state = "Complete" if rnd.random() > 0.06 else "Failed"
            runs.append({"metadata": {"name": f"policy-run-{uuid.uuid4().hex[:5]}", "uid": str(uuid.uuid4()),
                                      "labels": {"k10.kasten.io/policyName": name}},
                         "status": {"state": state,
                                    "startTime": st.isoformat().replace("+00:00", "Z"),
                                    "endTime": (st + timedelta(minutes=dur)).isoformat().replace("+00:00", "Z")}})
    return runs


def _state(cluster: str) -> dict:
    if cluster not in _STATE:
        data = copy.deepcopy(SEED.get(cluster, {"profiles": [], "presets": [], "policies": []}))
        data["runs"] = _runs_for(cluster, data)
        _STATE[cluster] = data
    return _STATE[cluster]


class DemoClient:
    def __init__(self, cluster: dict):
        self.name = cluster["name"]
        self.s = _state(self.name)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def close(self):
        return None

    async def version(self):
        return "v1.31.4 (demo)"

    async def kasten_version(self):
        return "8.5.11"

    async def can_i(self, verb, group, resource, namespace=None):
        return True

    async def list_presets(self):
        return copy.deepcopy(self.s["presets"])

    async def list_policies(self):
        return copy.deepcopy(self.s["policies"])

    async def list_profiles(self):
        return copy.deepcopy(self.s["profiles"])

    async def list_runactions(self):
        return copy.deepcopy(self.s["runs"])

    async def list_subactions(self, run_name):
        run = next((r for r in self.s["runs"] if r["metadata"]["name"] == run_name), None)
        if not run:
            return []
        st = datetime.fromisoformat(run["status"]["startTime"].replace("Z", "+00:00"))
        en = datetime.fromisoformat(run["status"]["endTime"].replace("Z", "+00:00"))
        mid = st + (en - st) * 0.45
        z = lambda d: d.isoformat().replace("+00:00", "Z")  # noqa: E731
        return [{"kind": "BackupAction", "metadata": {"name": run_name + "-backup"},
                 "status": {"state": "Complete", "startTime": z(st), "endTime": z(mid)}},
                {"kind": "ExportAction", "metadata": {"name": run_name + "-export"},
                 "status": {"state": run["status"]["state"], "startTime": z(mid), "endTime": z(en)}}]

    def _find(self, name):
        p = next((p for p in self.s["presets"] if p["metadata"]["name"] == name), None)
        if not p:
            raise KastenError(404, f'policypresets "{name}" not found')
        return p

    async def get_preset(self, name):
        return copy.deepcopy(self._find(name))

    async def create_preset(self, name, spec, labels=None):
        if any(p["metadata"]["name"] == name for p in self.s["presets"]):
            raise KastenError(409, f'policypresets "{name}" already exists')
        p = _preset(name, spec.get("backup", {}), spec.get("exports"), spec.get("comment", ""), labels)
        self.s["presets"].append(p)
        return copy.deepcopy(p)

    async def replace_preset_spec(self, name, spec, labels=None):
        p = self._find(name)
        p["spec"] = copy.deepcopy(spec)
        if labels:
            p["metadata"].setdefault("labels", {}).update(labels)
        return copy.deepcopy(p)

    async def patch_preset(self, name, patch):
        p = self._find(name)

        def merge(dst, src):
            for k, v in src.items():
                if v is None:
                    dst.pop(k, None)
                elif isinstance(v, dict) and isinstance(dst.get(k), dict):
                    merge(dst[k], v)
                else:
                    dst[k] = copy.deepcopy(v)
        merge(p, patch)
        return copy.deepcopy(p)

    async def delete_preset(self, name):
        p = self._find(name)
        self.s["presets"].remove(p)
        return {}
