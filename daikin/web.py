import os
import sqlite3
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import live, validate
from .database import database, event, get, initialize, lock, put, settings
from .faults import queue
from .security import COOKIE, MAX_AGE, authenticate, new_session, verify_password

STATIC = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
attempts = deque(maxlen=30)
attempt_lock = Lock()


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response


@app.exception_handler(sqlite3.Error)
def database_error(request, error):
    return JSONResponse({"detail": "Application database unavailable"}, status_code=503)


@app.get("/")
def index(request: Request):
    try:
        authenticate(request)
    except HTTPException:
        return FileResponse(STATIC / "login.html")
    return FileResponse(STATIC / "index.html")


@app.post("/login")
def login(request: Request, body: dict):
    now = time.monotonic()
    with attempt_lock:
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 12:
            raise HTTPException(429, "Try again in one minute")
        attempts.append(now)
    password = body.get("password")
    if not isinstance(password, str) or not verify_password(password):
        raise HTTPException(401, "Invalid password")
    response = JSONResponse({"ok": True})
    response.set_cookie(COOKIE, new_session(), max_age=MAX_AGE, httponly=True, samesite="strict",
                        secure=os.getenv("WEB_SECURE_COOKIE", "true").lower() != "false")
    return response


@app.post("/api/logout")
def logout(request: Request):
    authenticate(request, mutation=True)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


@app.get("/api/status")
def status(request: Request):
    csrf = authenticate(request)
    now = time.time()
    with database() as db:
        config = settings(db)
        sample = db.execute("SELECT * FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
        faults = db.execute("SELECT * FROM faults WHERE resolved IS NULL ORDER BY severity DESC").fetchall()
        stats = db.execute("SELECT min(indoor) minimum,max(indoor) maximum,avg(indoor) average "
                           "FROM samples WHERE ts>=?", (now - 86400,)).fetchone()
        rows = db.execute("SELECT ts,mode,equipment FROM samples WHERE ts>=? ORDER BY ts",
                          (now - 86400,)).fetchall()
        heart = get(db, "controller_heartbeat")
        timestamp = get(db, "last_temperature")
        latest = dict(sample) if sample else None
        stale = timestamp is None or now - timestamp >= config["warn_after"] or not latest or latest["indoor"] is None
        if latest and stale:
            for key in ("indoor", "outdoor", "humidity", "outdoor_humidity", "mode"):
                latest[key] = None
            latest["equipment"] = "Unknown"
        metrics = dict(stats) | {"heat_seconds": 0, "active_seconds": 0, "cycles": 0, "known_equipment": False}
        for previous, following in zip(rows, rows[1:]):
            seconds = following["ts"] - previous["ts"]
            metrics["known_equipment"] |= previous["equipment"] != "Unknown"
            if seconds <= config["warn_after"]:
                metrics["heat_seconds"] += seconds if previous["mode"] == 1 else 0
                metrics["active_seconds"] += seconds if previous["equipment"] == "Heating" else 0
                metrics["cycles"] += int(previous["equipment"] != "Heating" and
                                         following["equipment"] == "Heating" and previous["equipment"] != "Unknown")
        return {"csrf": csrf, "settings": config, "simulation": not live(), "sample": latest,
                "faults": [dict(fault) for fault in faults], "stats": metrics, "stale": stale,
                "now": now, "last_api": get(db, "last_api"), "last_temperature": timestamp,
                "failsafe": get(db, "failsafe", False), "controller_missing": heart is None or now - heart > 150,
                "started": get(db, "controller_started"), "restarts": max(0, get(db, "starts", 0) - 1),
                "command_in_progress": control_busy()}


def control_busy():
    try:
        with lock("control"):
            return False
    except BlockingIOError:
        return True


@app.put("/api/settings")
def update(request: Request, body: dict):
    authenticate(request, mutation=True)
    if set(body) != {"settings", "expected", "confirm_disable"}:
        raise HTTPException(422, "Missing settings or revision")
    try:
        if not isinstance(body["settings"], dict):
            raise ValueError("Invalid settings")
        config = validate(body["settings"])
        with lock("control"), database(write=True) as db:
            old = settings(db)
            if old != body["expected"]:
                raise HTTPException(409, "Settings changed; reload before saving")
            if old["enabled"] and not config["enabled"] and body["confirm_disable"] is not True:
                raise HTTPException(422, "Confirm that the thermostat will remain in its current mode")
            changes = {key: config[key] for key in config if config[key] != old[key]}
            if changes:
                put(db, "settings", config)
                event(db, "configuration", "Settings changed", changes)
            if config["enabled"] != old["enabled"]:
                queue(db, "Automatic control enabled" if config["enabled"] else "Automatic control disabled")
            if changes.keys() & {"lower", "upper", "low", "critical", "emergency", "high"}:
                queue(db, "Temperature thresholds changed", description=str(changes))
    except BlockingIOError:
        raise HTTPException(409, "Thermostat command or settings update in progress. Try again.")
    except ValueError as error:
        raise HTTPException(422, str(error))
    return config


@app.post("/api/test-email")
def test_email(request: Request):
    authenticate(request, mutation=True)
    from .notifications import enabled
    if not enabled():
        raise HTTPException(409, "SMTP delivery is disabled")
    with database(write=True) as db:
        queue(db, "Daikin dashboard test email")
    return {"queued": True}


@app.get("/api/history")
def history(request: Request, start: float, end: float):
    authenticate(request)
    if not (0 <= start < end <= time.time() + 86400 and end - start <= 3650 * 86400):
        raise HTTPException(422, "Invalid history range")
    width = max(1, int((end - start) / 600))
    with database() as db:
        gap_limit = settings(db)["poll"] * 2.5
        points = db.execute("""
            WITH ordered AS (
                SELECT *, ts-lag(ts) OVER (ORDER BY ts) AS gap
                FROM samples WHERE ts BETWEEN ? AND ?
            )
            SELECT cast((ts-?)/? AS INTEGER) bucket,min(ts) ts, max(ts) latest,
               avg(indoor) indoor, avg(lower) lower, avg(upper) upper,
               avg(mode=1) heat, avg(CASE WHEN equipment!='Unknown' THEN equipment='Heating' END) activity,
               count(indoor) valid, count(*) total, max(coalesce(gap,0)) largest_gap
            FROM ordered GROUP BY bucket ORDER BY bucket
            """, (start, end, start, width)).fetchall()
    return {"gap_limit": gap_limit, "points": [dict(row) for row in points]}


@app.get("/api/events")
def events(request: Request, category: str = "", before: int = 2**63 - 1):
    authenticate(request)
    with database() as db:
        rows = db.execute("SELECT * FROM events WHERE id<? AND (?='' OR category=?) ORDER BY id DESC LIMIT 100",
                          (before, category, category)).fetchall()
        return [dict(row) for row in rows]


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("WEB_HOST") or "127.0.0.1",
                port=int(os.getenv("WEB_PORT") or "8080"), access_log=False)
