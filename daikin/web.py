import json
import os
import shutil
import sqlite3
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, time as midnight, timedelta
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from .config import RANGES, data_dir, live, validate
from .database import database, event, get, initialize, lock, put, save_config, settings
from .faults import queue
from .security import COOKIE, REMEMBER_AGE, SESSION_AGE, authenticate, load_session_secret, new_session, verify_credentials

from .web_assets import STATIC, TEMPLATES, login_html

USER_FIELDS = ("enabled", "lower", "upper")
WEB_STARTED = time.time()
FAULT_MESSAGES = {
    "authentication": "Thermostat connection requires attention.",
    "communication": "Unable to connect to the thermostat.",
    "api_stale": "Unable to connect to the thermostat.",
    "thermostat": "Unable to connect to the thermostat.",
    "response": "Unable to read the thermostat.",
    "invalid_temperature": "Current temperature is unavailable.",
    "stale_temperature": "Current temperature is unavailable.",
    "command": "Unable to change the heat setting.",
    "verification": "Unable to confirm that the heat was turned on or off.",
    "controller_missing": "Automatic temperature protection is not responding.",
    "unexpected_mode": "The thermostat is in an unexpected mode.",
    "temperature_low": "The house is getting cold.",
    "temperature_critical": "The house is very cold. Check the heat.",
    "temperature_emergency": "The house is dangerously cold. Check the heat now.",
    "temperature_high": "The house is warmer than expected.",
    "failsafe": "Backup protection is keeping heat enabled.",
    "email": "Alert emails could not be sent.",
    "external_heartbeat": "Remote alerts may be unavailable.",
}


@asynccontextmanager
async def lifespan(app):
    initialize()
    app.state.session_secret = load_session_secret()
    with database(write=True) as db:
        put(db, "web_starts", get(db, "web_starts", 0) + 1)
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
    response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response


@app.exception_handler(sqlite3.Error)
def database_error(request, error):
    return JSONResponse({"detail": "Application database unavailable"}, status_code=503)


@app.get("/")
@app.get("/history")
@app.get("/settings")
def index(request: Request):
    try:
        authenticate(request)
    except HTTPException:
        if request.url.path != "/":
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(login_html())
    return FileResponse(TEMPLATES / "dashboard.html")


@app.get("/admin")
def administrator(request: Request):
    try:
        authenticate(request, admin=True)
    except HTTPException as error:
        if error.status_code == 401:
            return RedirectResponse("/", status_code=303)
        raise
    return FileResponse(TEMPLATES / "admin.html")


@app.post("/login")
async def login(request: Request):
    form = request.headers.get("content-type", "").split(";", 1)[0] == "application/x-www-form-urlencoded"
    try:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin)[:2] != urlsplit(str(request.url))[:2]:
            raise HTTPException(403, "Open Daikin Manager directly and try again.")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 8192:
                raise HTTPException(413, "Login request is too large.")
            raw.extend(chunk)
        if form:
            fields = parse_qs(raw.decode("utf-8"), max_num_fields=8, keep_blank_values=True)
            body = {key: values[0] for key, values in fields.items() if len(values) == 1}
            body["remember"] = body.get("remember") == "on"
        else:
            body = json.loads(raw)
        if not isinstance(body, dict) or type(body.get("remember", True)) is not bool:
            raise ValueError
        return await run_in_threadpool(login_response, request, body, form)
    except ValueError:
        error = HTTPException(400, "Enter your username and password.")
    except HTTPException as exc:
        error = exc
    if form:
        return HTMLResponse(login_html(error.detail), status_code=error.status_code)
    raise error


def login_response(request, body, form):
    secure = secure_cookie(request)
    if secure and request.url.scheme != "https":
        raise HTTPException(400, "This dashboard requires HTTPS. Use its HTTPS address to log in.")
    with attempt_lock:
        now = time.monotonic()
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 12:
            raise HTTPException(429, "Too many login attempts. Try again in one minute.")
        role = verify_credentials(body.get("username"), body.get("password"))
        if role is None:
            attempts.append(now)
            raise HTTPException(401, "Incorrect username or password.")
    remember = body.get("remember", True)
    age = REMEMBER_AGE if remember else SESSION_AGE
    response = RedirectResponse("/", status_code=303) if form else JSONResponse({"ok": True})
    response.set_cookie(COOKIE, new_session(request, role, age), max_age=age if remember else None,
                        httponly=True, samesite="strict", secure=secure)
    return response


def secure_cookie(request):
    return request.url.scheme == "https" or os.getenv("WEB_SECURE_COOKIE", "").strip().lower() == "true"


@app.post("/api/logout")
def logout(request: Request):
    authenticate(request, mutation=True)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=secure_cookie(request))
    return response


@app.get("/api/status")
def status(request: Request):
    csrf = authenticate(request)
    now = time.time()
    with database() as db:
        config = settings(db)
        sample = db.execute("SELECT * FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
        faults = db.execute("SELECT * FROM faults WHERE resolved IS NULL ORDER BY severity DESC").fetchall()
        heart = get(db, "controller_heartbeat")
        timestamp = get(db, "last_temperature")
        last_api = get(db, "last_api")
        stale = (timestamp is None or now - timestamp >= config["warn_after"] or
                 not sample or sample["indoor"] is None)
        controller_missing = heart is None or now - heart > 150
        warnings = {}
        for fault in faults:
            message = FAULT_MESSAGES.get(fault["code"], "The heating system needs attention.")
            warnings[message] = max(fault["severity"], warnings.get(message, 0))
        if controller_missing:
            warnings.setdefault(FAULT_MESSAGES["controller_missing"], 2)
        return {"csrf": csrf, "administrator": request.state.role == "admin",
                "settings": select(config, USER_FIELDS), "property": config["property"],
                "limits": select(RANGES, ("lower", "upper")), "simulation": not live(),
                "temperature": None if stale else sample["indoor"],
                "heating": None if stale or sample["equipment"] == "Unknown" else sample["equipment"] == "Heating",
                "warnings": [{"message": message, "severity": severity} for message, severity in warnings.items()],
                "connection_lost": last_api is None or now - last_api >= config["warn_after"],
                "command_in_progress": control_busy()}


def select(values, fields):
    return {key: values[key] for key in fields}


@app.get("/api/admin/status")
def admin_status(request: Request):
    csrf = authenticate(request, admin=True)
    now = time.time()
    with database() as db:
        config = settings(db)
        faults = [dict(row) for row in db.execute("SELECT * FROM faults WHERE resolved IS NULL ORDER BY severity DESC")]
        services = {"Web": {"state": "Running", "started": WEB_STARTED,
                            "restarts": max(0, get(db, "web_starts", 0) - 1)}}
        for name in ("controller", "health"):
            heartbeat = get(db, name + "_heartbeat")
            services[name.title()] = {
                "state": "Running" if heartbeat and now - heartbeat < 150 else "Unavailable",
                "started": get(db, name + "_started"),
                "restarts": max(0, get(db, name + "_starts", 0) - 1) if name == "health"
                else max(0, get(db, "starts", 0) - 1),
            }
        disk = shutil.disk_usage(data_dir())
        backups = sorted((data_dir() / "backups").glob("????-??-??.sqlite"))
        return {"csrf": csrf, "settings": config, "limits": RANGES, "faults": faults, "now": now,
                "services": services, "last_api": get(db, "last_api"), "last_email": get(db, "last_email"),
                "database": {"state": "Readable", "free": disk.free, "total": disk.total,
                             "latest_backup": backups[-1].stem if backups else None, "backups": len(backups)},
                "email_configured": os.getenv("SMTP_ENABLED", "").lower() == "true",
                "heartbeat_configured": os.getenv("EXTERNAL_HEARTBEAT_ENABLED", "").lower() == "true",
                "last_heartbeat": get(db, "last_external_heartbeat")}


def control_busy():
    try:
        with lock("control"):
            return False
    except BlockingIOError:
        return True


@app.put("/api/settings")
def update(request: Request, body: dict):
    authenticate(request, mutation=True)
    return save_settings(body, USER_FIELDS)


@app.put("/api/admin/settings")
def admin_update(request: Request, body: dict):
    authenticate(request, mutation=True, admin=True)
    return save_settings(body)


def save_settings(body, fields=None):
    if set(body) != {"settings", "expected", "confirm_disable"}:
        raise HTTPException(422, "Missing settings or revision")
    try:
        if not isinstance(body["settings"], dict):
            raise ValueError("Invalid settings")
        proposed = body["settings"]
        if fields is not None and (not proposed or set(proposed).difference(fields)):
            raise HTTPException(403, "You can only change the temperatures and away protection")
        with lock("control"), database(write=True) as db:
            old = settings(db)
            baseline = old if fields is None else select(old, proposed)
            if baseline != body["expected"]:
                raise HTTPException(409, "These settings changed elsewhere. Review the current settings and try again.")
            config = validate(proposed if fields is None else old | proposed)
            if old["enabled"] and not config["enabled"] and body["confirm_disable"] is not True:
                raise HTTPException(422, "Confirm that the thermostat will remain in its current mode")
            changes = {key: config[key] for key in config if config[key] != old[key]}
            if changes:
                save_config(db, config)
                event(db, "configuration", "Settings changed", changes)
            if config["enabled"] != old["enabled"]:
                queue(db, "Automatic control enabled" if config["enabled"] else "Automatic control disabled")
            if changes.keys() & {"lower", "upper", "low", "critical", "emergency", "high"}:
                queue(db, "Temperature thresholds changed", description=str(changes))
    except BlockingIOError:
        raise HTTPException(409, "Thermostat command or settings update in progress. Try again.")
    except ValueError as error:
        raise HTTPException(422, str(error))
    return config if fields is None else select(config, fields)


@app.post("/api/admin/test-email")
@app.post("/api/test-email")
def test_email(request: Request):
    authenticate(request, mutation=True, admin=True)
    from .notifications import enabled
    if not enabled():
        raise HTTPException(409, "SMTP delivery is disabled")
    with database(write=True) as db:
        queue(db, "Daikin dashboard test email")
    return {"queued": True}


@app.get("/api/history")
def history(request: Request, start: float, end: float, zone: str = "UTC"):
    authenticate(request)
    if not (0 <= start < end <= time.time() + 86400 and end - start <= 3650 * 86400):
        raise HTTPException(422, "Invalid history range")
    try:
        if len(zone) > 128:
            raise ValueError("Time zone is too long")
        tz = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, "Unrecognized time zone") from None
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
        last_day = datetime.fromtimestamp(end, tz).date()
        day = max(datetime.fromtimestamp(start, tz).date(), last_day - timedelta(days=365))
        daily = []
        while day <= last_day:
            next_day = day + timedelta(days=1)
            left = datetime.combine(day, midnight.min, tz).timestamp()
            right = datetime.combine(next_day, midnight.min, tz).timestamp()
            row = db.execute(
                "SELECT min(indoor) minimum,max(indoor) maximum,avg(indoor) average "
                "FROM samples WHERE ts>=? AND ts<? AND ts<=?",
                (max(start, left), right, end),
            ).fetchone()
            if row["minimum"] is not None:
                daily.append({"day": day.isoformat(), **dict(row)})
            day = next_day
    return {"gap_limit": gap_limit, "points": [dict(row) for row in points], "daily": daily[::-1]}


@app.get("/api/admin/events")
@app.get("/api/events")
def events(request: Request, category: str = "", before: int = 2**63 - 1):
    authenticate(request, admin=True)
    with database() as db:
        rows = db.execute("SELECT * FROM events WHERE id<? AND (?='' OR category=?) ORDER BY id DESC LIMIT 100",
                          (before, category, category)).fetchall()
        return [dict(row) for row in rows]


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("WEB_HOST") or "127.0.0.1",
                port=int(os.getenv("WEB_PORT") or "8080"), access_log=False)
