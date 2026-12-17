"""SQLite persistence (stdlib) + Fernet encryption for cluster tokens."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken

DB_PATH = os.environ.get("DB_PATH", "/data/scheduler.db")
_lock = threading.RLock()

DEFAULT_SETTINGS = {
    "refresh_seconds": 120,
    "display_tz": "UTC",            # UTC | local
    "fit_warn_pct": 80,
    "history_days": 90,
    "overlap_scope": "same_cluster",  # same_cluster | all | shared_target
    "report_title": "Kasten Backup Schedule — 24h View",
    "report_org": "",
    "default_est_minutes": 15,
    "observed_days": 7,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS clusters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  api_url TEXT NOT NULL DEFAULT '',
  token_enc TEXT NOT NULL DEFAULT '',
  kasten_ns TEXT NOT NULL DEFAULT 'kasten-io',
  verify_tls INTEGER NOT NULL DEFAULT 0,
  ca_cert TEXT NOT NULL DEFAULT '',
  in_cluster INTEGER NOT NULL DEFAULT 0,
  colour TEXT NOT NULL DEFAULT '#00c896',
  enabled INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS master_presets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  comment TEXT NOT NULL DEFAULT '',
  spec_json TEXT NOT NULL,
  created TEXT NOT NULL,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deployments (
  master_id INTEGER NOT NULL,
  cluster_id INTEGER NOT NULL,
  overrides_json TEXT NOT NULL DEFAULT '{}',
  deployed_at TEXT NOT NULL,
  PRIMARY KEY (master_id, cluster_id)
);
CREATE TABLE IF NOT EXISTS runs (
  cluster_id INTEGER NOT NULL,
  uid TEXT NOT NULL,
  name TEXT NOT NULL,
  policy TEXT NOT NULL,
  start TEXT,
  end TEXT,
  state TEXT,
  PRIMARY KEY (cluster_id, uid)
);
CREATE INDEX IF NOT EXISTS runs_policy ON runs(cluster_id, policy, start);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  user TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS manual_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'other',
  colour TEXT NOT NULL DEFAULT '#90a4ae',
  frequency TEXT NOT NULL DEFAULT '@daily',
  start_min INTEGER NOT NULL,
  end_min INTEGER NOT NULL,
  weekdays_json TEXT NOT NULL DEFAULT '[]',
  days_json TEXT NOT NULL DEFAULT '[]',
  targets_json TEXT NOT NULL DEFAULT '[]',
  source_system TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  created TEXT NOT NULL,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


_db: sqlite3.Connection | None = None


def db() -> sqlite3.Connection:
    global _db
    with _lock:
        if _db is None:
            _db = _conn()
            _db.executescript(SCHEMA)
            _db.commit()
        return _db


def q(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        return [dict(r) for r in db().execute(sql, args).fetchall()]


def x(sql: str, args: tuple = ()) -> int:
    with _lock:
        cur = db().execute(sql, args)
        db().commit()
        return cur.lastrowid


# ─── encryption ────────────────────────────────────────────────────────────
_secret_cache: str | None = None


def app_secret() -> str:
    global _secret_cache
    if _secret_cache:
        return _secret_cache
    secret = os.environ.get("APP_SECRET", "")
    if not secret:
        # Persist a generated key next to the DB so restarts keep working.
        kp = os.path.join(os.path.dirname(DB_PATH) or ".", ".secret")
        if os.path.exists(kp):
            secret = open(kp).read().strip()
        else:
            secret = base64.urlsafe_b64encode(os.urandom(32)).decode()
            with open(kp, "w") as f:
                f.write(secret)
            os.chmod(kp, 0o600)
    _secret_cache = secret
    return secret


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(app_secret().encode()).digest())
    return Fernet(key)


def enc(s: str) -> str:
    return _fernet().encrypt(s.encode()).decode() if s else ""


def dec(s: str) -> str:
    if not s:
        return ""
    try:
        return _fernet().decrypt(s.encode()).decode()
    except InvalidToken:
        return ""


# ─── settings ──────────────────────────────────────────────────────────────
def get_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    for r in q("SELECT key, value FROM settings"):
        try:
            out[r["key"]] = json.loads(r["value"])
        except json.JSONDecodeError:
            out[r["key"]] = r["value"]
    return out


def put_settings(values: dict) -> dict:
    for k, v in values.items():
        if k in DEFAULT_SETTINGS:
            x("INSERT INTO settings(key,value) VALUES(?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, json.dumps(v)))
    return get_settings()


# ─── clusters ──────────────────────────────────────────────────────────────
def public_cluster(r: dict) -> dict:
    d = {k: v for k, v in r.items() if k != "token_enc"}
    d["has_token"] = bool(r.get("token_enc"))
    for b in ("verify_tls", "in_cluster", "enabled"):
        d[b] = bool(d.get(b))
    return d


def list_clusters(enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM clusters" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY id"
    return q(sql)


def get_cluster(cid: int) -> dict | None:
    r = q("SELECT * FROM clusters WHERE id=?", (cid,))
    return r[0] if r else None


def audit(user: str, action: str, target: str, detail: str | dict = "") -> None:
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, separators=(",", ":"))
    x("INSERT INTO audit(ts,user,action,target,detail) VALUES(?,?,?,?,?)",
      (now_iso(), user, action, target, detail[:4000]))


# ─── external / manual schedule items ─────────────────────────────────────
def manual_item(r: dict) -> dict:
    return {"id": r["id"], "name": r["name"], "category": r["category"], "colour": r["colour"],
            "frequency": r["frequency"], "start": r["start_min"], "end": r["end_min"],
            "weekdays": json.loads(r["weekdays_json"] or "[]"), "days": json.loads(r["days_json"] or "[]"),
            "targets": json.loads(r["targets_json"] or "[]"), "source_system": r["source_system"],
            "notes": r["notes"], "enabled": bool(r["enabled"]), "created": r["created"], "updated": r["updated"]}


def list_manual(enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM manual_items" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY start_min, name"
    return [manual_item(r) for r in q(sql)]


# ─── runs history ──────────────────────────────────────────────────────────
def upsert_runs(cluster_id: int, runs: list[dict]) -> None:
    with _lock:
        db().executemany(
            "INSERT INTO runs(cluster_id,uid,name,policy,start,end,state) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(cluster_id,uid) DO UPDATE SET end=excluded.end, state=excluded.state",
            [(cluster_id, r["uid"], r["name"], r["policy"], r["start"], r["end"], r["state"])
             for r in runs if r.get("uid") and r.get("policy")])
        db().commit()


def policy_runs(cluster_id: int, policy: str, limit: int = 30) -> list[dict]:
    return q("SELECT name,policy,start,end,state FROM runs WHERE cluster_id=? AND policy=? "
             "ORDER BY start DESC LIMIT ?", (cluster_id, policy, limit))


def policy_runs_since(cluster_id: int, policy: str, days: int) -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    return q("SELECT name,policy,start,end,state FROM runs WHERE cluster_id=? AND policy=? AND start>=? "
             "ORDER BY start DESC LIMIT 500", (cluster_id, policy, since))


def prune_runs(days: int) -> None:
    x("DELETE FROM runs WHERE start < datetime('now', ?)", (f"-{int(days)} days",))
