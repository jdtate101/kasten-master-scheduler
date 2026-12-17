"""FastAPI routing + simple session auth. Logic lives in service.py."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import collector, db, service as svc

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
FRONTEND = Path(os.environ.get("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "12"))
COOKIE = "ks_session"


# ─── sessions ──────────────────────────────────────────────────────────────
def _sign(payload: str) -> str:
    return hmac.new(hashlib.sha256(("session:" + db.app_secret()).encode()).digest(),
                    payload.encode(), hashlib.sha256).hexdigest()


def make_session(user: str) -> str:
    payload = f"{user}|{int(time.time()) + SESSION_HOURS * 3600}"
    return f"{payload}|{_sign(payload)}"


def session_user(req: Request) -> str | None:
    if not ADMIN_PASSWORD:
        return "anonymous"
    raw = req.cookies.get(COOKIE, "")
    try:
        user, exp, sig = raw.rsplit("|", 2)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sign(f"{user}|{exp}")) or int(exp) < time.time():
        return None
    return user


@asynccontextmanager
async def lifespan(app: FastAPI):
    svc.bootstrap()
    task = asyncio.create_task(collector.background_loop())
    yield
    task.cancel()


app = FastAPI(title="Kasten Master Scheduler", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

OPEN = {"/login", "/api/login", "/healthz"}


@app.middleware("http")
async def auth_mw(req: Request, call_next):
    path = req.url.path
    if path in OPEN or path.startswith("/static/"):
        return await call_next(req)
    user = session_user(req)
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"error": "not authenticated"}, status_code=401)
        return RedirectResponse("/login")
    req.state.user = user
    return await call_next(req)


@app.exception_handler(svc.ServiceError)
async def service_error(_req: Request, e: svc.ServiceError):
    return JSONResponse({"error": e.message, "detail": e.detail}, status_code=e.status)


def U(req: Request) -> str:
    return getattr(req.state, "user", "anonymous")


# ─── pages ─────────────────────────────────────────────────────────────────
@app.get("/")
async def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/login")
async def login_page():
    return FileResponse(FRONTEND / "login.html")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.post("/api/login")
async def login(req: Request):
    body = await req.json()
    ok_user = hmac.compare_digest(body.get("username", ""), ADMIN_USER)
    ok_pw = hmac.compare_digest(body.get("password", ""), ADMIN_PASSWORD)
    if not ADMIN_PASSWORD or not (ok_user and ok_pw):
        await asyncio.sleep(1)
        return JSONResponse({"error": "invalid credentials"}, status_code=401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, make_session(ADMIN_USER), httponly=True, samesite="strict",
                    secure=os.environ.get("COOKIE_SECURE", "true") == "true", max_age=SESSION_HOURS * 3600)
    db.audit(ADMIN_USER, "login", "-", req.client.host if req.client else "")
    return resp


@app.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/api/me")
async def me(req: Request):
    return {"user": U(req), "demo": collector.DEMO, "auth": bool(ADMIN_PASSWORD)}


# ─── schedule ──────────────────────────────────────────────────────────────
@app.get("/api/view")
async def get_view(policies: int = 1):
    return svc.view(bool(policies))


@app.post("/api/refresh")
async def post_refresh():
    return await svc.refresh()


@app.get("/api/suggest")
async def get_suggest(duration: int, cluster_ids: str = "", exclude: str | None = None):
    ids = [int(c) for c in cluster_ids.split(",") if c.strip().isdigit()] or None
    return svc.suggest(duration, ids, exclude)


@app.post("/api/schedule/apply")
async def post_apply(req: Request):
    return await svc.apply_changes((await req.json()).get("changes", []), U(req))


@app.get("/api/report.pdf")
async def get_report(tz_offset: int = 0, tz_label: str = "UTC", clusters: str = "",
                     scope: str = "same_cluster", policies: int = 1):
    ids = [int(c) for c in clusters.split(",") if c.strip().isdigit()] or None
    pdf = await asyncio.to_thread(svc.report, tz_offset, tz_label, ids, scope, bool(policies))
    stamp = time.strftime("%Y%m%d-%H%M")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="kasten-schedule-{stamp}.pdf"'})


# ─── clusters ──────────────────────────────────────────────────────────────
@app.get("/api/clusters")
async def get_clusters():
    return svc.clusters_list()


@app.post("/api/clusters")
async def post_cluster(req: Request):
    return await svc.cluster_create(await req.json(), U(req))


@app.post("/api/clusters/test")
async def post_cluster_test(req: Request):
    return await svc.cluster_test(await req.json())


@app.put("/api/clusters/{cid}")
async def put_cluster(cid: int, req: Request):
    return await svc.cluster_update(cid, await req.json(), U(req))


@app.delete("/api/clusters/{cid}")
async def del_cluster(cid: int, req: Request):
    return svc.cluster_delete(cid, U(req))


@app.get("/api/clusters/{cid}/profiles")
async def get_profiles(cid: int):
    return svc.profiles(cid)


# ─── presets ───────────────────────────────────────────────────────────────
@app.get("/api/clusters/{cid}/{source}/{name}")
async def get_detail(cid: int, source: str, name: str):
    return await svc.preset_detail(cid, source, name)


@app.patch("/api/clusters/{cid}/presets/{name}/schedule")
async def patch_schedule(cid: int, name: str, req: Request):
    return await svc.patch_schedule(cid, name, await req.json(), U(req))


@app.delete("/api/clusters/{cid}/presets/{name}")
async def del_preset(cid: int, name: str, req: Request, force: int = 0):
    return await svc.preset_delete(cid, name, bool(force), U(req))


@app.post("/api/presets/deploy")
async def post_deploy(req: Request):
    return await svc.deploy(await req.json(), U(req))


# ─── masters ───────────────────────────────────────────────────────────────
@app.get("/api/masters")
async def get_masters():
    return svc.masters_list()


@app.post("/api/masters")
async def post_master(req: Request):
    return svc.master_save(await req.json(), U(req))


@app.post("/api/masters/import")
async def post_master_import(req: Request):
    return await svc.master_import(await req.json(), U(req))


@app.put("/api/masters/{mid}")
async def put_master(mid: int, req: Request):
    return svc.master_save(await req.json(), U(req), mid)


@app.delete("/api/masters/{mid}")
async def del_master(mid: int, req: Request):
    return svc.master_delete(mid, U(req))


@app.post("/api/masters/{mid}/deploy")
async def post_master_deploy(mid: int, req: Request):
    return await svc.master_deploy(mid, await req.json(), U(req))


# ─── external schedules ────────────────────────────────────────────────────
@app.get("/api/external")
async def get_external():
    return svc.manual_list()


@app.post("/api/external")
async def post_external(req: Request):
    return svc.manual_create(await req.json(), U(req))


@app.put("/api/external/{mid}")
async def put_external(mid: int, req: Request):
    return svc.manual_update(mid, await req.json(), U(req))


@app.delete("/api/external/{mid}")
async def del_external(mid: int, req: Request):
    return svc.manual_delete(mid, U(req))


# ─── audit / settings ──────────────────────────────────────────────────────
@app.get("/api/audit")
async def get_audit(limit: int = 300):
    return svc.audit_list(limit)


@app.get("/api/settings")
async def get_settings():
    return db.get_settings()


@app.put("/api/settings")
async def put_settings(req: Request):
    s = db.put_settings(await req.json())
    db.audit(U(req), "settings.update", "-", s)
    return s
