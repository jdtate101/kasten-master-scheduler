"""Preset spec helpers: validation, per-cluster rendering, drift comparison."""
from __future__ import annotations

import copy

FREQS = ["@hourly", "@daily", "@weekly", "@monthly", "@yearly"]
RET_KEYS = ["hourly", "daily", "weekly", "monthly", "yearly"]


def validate_backup(b: dict) -> list[str]:
    errs = []
    f = b.get("frequency")
    if f not in FREQS:
        errs.append(f"frequency must be one of {', '.join(FREQS)}")
        return errs
    win = b.get("backupWindow")
    sub = b.get("subFrequency") or {}
    if win:
        for side in ("start", "end"):
            t = win.get(side) or {}
            h, m = t.get("hour"), t.get("minute")
            if not isinstance(h, int) or not 0 <= h <= 23:
                errs.append(f"backupWindow.{side}.hour must be 0-23")
            if not isinstance(m, int) or not 0 <= m <= 55 or m % 5:
                errs.append(f"backupWindow.{side}.minute must be 0-55 in steps of 5")
        if sub.get("minutes") or sub.get("hours"):
            errs.append("subFrequency minutes/hours cannot be combined with a backup window")
    elif b.get("enableStaggering"):
        errs.append("enableStaggering requires a backup window")
    if sub.get("minutes"):
        if any((not isinstance(m, int)) or m % 5 or not 0 <= m <= 55 for m in sub["minutes"]):
            errs.append("subFrequency.minutes must be multiples of 5 (0-55)")
    if sub.get("hours") and any((not isinstance(h, int)) or not 0 <= h <= 23 for h in sub["hours"]):
        errs.append("subFrequency.hours must be 0-23")
    ret = b.get("retention") or {}
    if not any(int(v or 0) > 0 for v in ret.values()):
        errs.append("retention needs at least one non-zero value")
    rank = FREQS.index(f)
    for k, v in ret.items():
        if k not in RET_KEYS:
            errs.append(f"unknown retention key {k}")
        elif int(v or 0) and RET_KEYS.index(k) < rank:
            errs.append(f"retention.{k} is not allowed for {f}")
    return errs


def clean_backup(b: dict) -> dict:
    """Drop empty bits the UI may send so Kasten validation stays happy."""
    b = copy.deepcopy(b)
    b["retention"] = {k: int(v) for k, v in (b.get("retention") or {}).items() if int(v or 0) > 0}
    sub = {k: v for k, v in (b.get("subFrequency") or {}).items() if v}
    if sub:
        b["subFrequency"] = sub
    else:
        b.pop("subFrequency", None)
    if not b.get("backupWindow"):
        b.pop("backupWindow", None)
        b.pop("enableStaggering", None)
    elif not b.get("enableStaggering"):
        b.pop("enableStaggering", None)
    if not (b.get("profile") or {}).get("name"):
        b.pop("profile", None)
    return b


def render_spec(template: dict, overrides: dict, kasten_ns: str) -> dict:
    """
    template  = {"comment", "backup", "exports": [...]}
    overrides = {"profile": "name", "export_profiles": ["name", ...],
                 "block_profiles": ["vbr-profile" | "", ...]}   # VBR repo per export
    Profile names differ per cluster, so they live in the per-cluster overrides.
    """
    spec = {"comment": template.get("comment", "")}
    spec["backup"] = clean_backup(template.get("backup", {}))
    if overrides.get("profile"):
        spec["backup"]["profile"] = {"name": overrides["profile"], "namespace": kasten_ns}
    exps = []
    names = overrides.get("export_profiles") or []
    blocks = overrides.get("block_profiles") or []
    for i, e in enumerate(template.get("exports") or []):
        e = copy.deepcopy(e)
        e.pop("blockModeProfile", None)
        name = names[i] if i < len(names) and names[i] else (e.get("profile") or {}).get("name")
        if not name:
            continue
        e["profile"] = {"name": name, "namespace": kasten_ns}
        if i < len(blocks) and blocks[i]:
            e["blockModeProfile"] = {"name": blocks[i], "namespace": kasten_ns}
        e["retention"] = {k: int(v) for k, v in (e.get("retention") or {}).items() if int(v or 0) > 0}
        if not e["retention"]:
            e.pop("retention")
        exps.append(e)
    if exps:
        spec["exports"] = exps
    if not spec["comment"]:
        spec.pop("comment")
    return spec


def subset_diff(expected, live, path="") -> list[str]:
    """Paths where `live` differs from `expected` (only keys present in expected)."""
    diffs = []
    if isinstance(expected, dict):
        if not isinstance(live, dict):
            return [path or "/"]
        for k, v in expected.items():
            diffs += subset_diff(v, live.get(k), f"{path}.{k}" if path else k)
    elif isinstance(expected, list):
        if not isinstance(live, list) or len(live) != len(expected):
            return [path]
        for i, (a, b) in enumerate(zip(expected, live)):
            diffs += subset_diff(a, b, f"{path}[{i}]")
    elif expected != live:
        diffs.append(path)
    return diffs
