import logging
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import requests

from .config import data_dir
from .database import backup, database, event, get, initialize, lock, put, settings
from .faults import CRITICAL, WARNING, observe, resolve
from .notifications import deliver, enabled
from .runtime import setup, stop


def inspect():
    now = time.time()
    with database(write=True) as db:
        config = settings(db)
        startup = get(db, "controller_started", get(db, "health_started", now))
        if get(db, "health_started") is None:
            put(db, "health_started", now)
        healthy = True
        for code, key, warning, critical, description in (
            ("controller_missing", "controller_heartbeat", 150, 180, "Controller heartbeat missing"),
            ("stale_temperature", "last_temperature", config["warn_after"], config["critical_after"],
             "Temperature data is stale"),
            ("api_stale", "last_api", config["warn_after"], config["critical_after"],
             "No recent communication with the thermostat"),
        ):
            age = now - get(db, key, startup)
            if age >= warning:
                observe(db, code, CRITICAL if age >= critical else WARNING, description)
            else:
                resolve(db, code)
            healthy &= get(db, key) is not None and age < warning
        free = shutil.disk_usage(data_dir()).free
        if free < 128 * 1024 ** 2:
            observe(db, "storage", WARNING, "Database filesystem has less than 128 MiB available")
        else:
            resolve(db, "storage")
        healthy &= db.execute("SELECT count(*) FROM faults WHERE resolved IS NULL AND severity>=2").fetchone()[0] == 0
        put(db, "health_heartbeat", now)
    return healthy, config


def send_pending():
    if not enabled():
        return
    with database() as db:
        pending = db.execute(
            """SELECT * FROM queue WHERE sent IS NULL AND due<=?
                 AND (? OR subject='Daikin dashboard test email')
               ORDER BY priority DESC,due,id LIMIT 3""", (time.time(), settings(db)["email_alerts"])).fetchall()
    for item in pending:
        if stop.is_set():
            break
        now = time.time()
        try:
            deliver(item["subject"], item["body"])
        except (OSError, ValueError) as error:
            logging.warning("Email attempt failed (%s)", type(error).__name__)
            with database(write=True) as db:
                db.execute("UPDATE queue SET attempts=attempts+1,attempted=?,due=? WHERE id=?",
                           (now, now + min(3600, 30 * 2 ** min(7, item["attempts"])), item["id"]))
                observe(db, "email", WARNING, "Email delivery failed", notify=False)
        else:
            with database(write=True) as db:
                db.execute("UPDATE queue SET attempts=attempts+1,attempted=?,sent=? WHERE id=?",
                           (now, now, item["id"]))
                put(db, "last_email", now)
                resolve(db, "email")
                event(db, "notification", "Email delivered", {"queue_id": item["id"]})


def external_heartbeat(healthy):
    if os.getenv("EXTERNAL_HEARTBEAT_ENABLED", "false").lower() != "true":
        return
    try:
        url = urlsplit(os.getenv("EXTERNAL_HEARTBEAT_URL", ""))
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError("Invalid heartbeat URL")
        target = urlunsplit(url._replace(path=url.path.rstrip("/") + ("" if healthy else "/fail")))
        response = requests.get(target, timeout=(5, 10), allow_redirects=False)
        failed = not 200 <= response.status_code < 300
    except (requests.RequestException, ValueError):
        failed = True
    with database(write=True) as db:
        if failed:
            observe(db, "external_heartbeat", WARNING, "External heartbeat delivery failed")
        else:
            resolve(db, "external_heartbeat")
            put(db, "last_external_heartbeat", time.time())


def maintain(config):
    cutoff = time.time() - config["retention"] * 86400
    with database(write=True) as db:
        for table, column in (("samples", "ts"), ("events", "ts"), ("queue", "sent"), ("faults", "resolved")):
            db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE {column}<? LIMIT 5000)",
                       (cutoff,))
    folder = data_dir() / "backups"
    folder.mkdir(mode=0o750, exist_ok=True)
    target = folder / (datetime.now(timezone.utc).date().isoformat() + ".sqlite")
    if not target.exists():
        backup(target)
    for old in sorted(folder.glob("????-??-??.sqlite"))[:-7]:
        old.unlink()


def run():
    setup()
    initialize()
    next_heartbeat = next_maintenance = 0
    with lock("health"):
        with database(write=True) as db:
            put(db, "health_started", time.time())
            put(db, "health_starts", get(db, "health_starts", 0) + 1)
        while not stop.is_set():
            try:
                healthy, config = inspect()
                now = time.monotonic()
                if now >= next_heartbeat:
                    next_heartbeat = now + config["heartbeat_interval"]
                    external_heartbeat(healthy)
                if now >= next_maintenance:
                    next_maintenance = now + 3600
                    maintain(config)
                send_pending()
            except (sqlite3.Error, OSError, ValueError) as error:
                logging.error("Health operation failed (%s)", type(error).__name__)
            stop.wait(10)


if __name__ == "__main__":
    run()
