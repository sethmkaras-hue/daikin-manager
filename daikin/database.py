import fcntl
import json
import os
import sqlite3
import time
from contextlib import contextmanager

from .config import ADVANCED_DEFAULTS, DEFAULTS, data_dir, validate

SCHEMA = """
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS samples(
 ts REAL PRIMARY KEY, indoor REAL, outdoor REAL, humidity REAL, outdoor_humidity REAL,
 mode INTEGER, equipment TEXT NOT NULL, enabled INTEGER NOT NULL, failsafe INTEGER NOT NULL,
 lower REAL NOT NULL, upper REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, ts REAL NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL,
 details TEXT);
CREATE INDEX IF NOT EXISTS events_category_ts ON events(category, ts);
CREATE TABLE IF NOT EXISTS faults(
 code TEXT PRIMARY KEY, category TEXT NOT NULL, severity INTEGER NOT NULL,
 description TEXT NOT NULL, first REAL NOT NULL, last REAL NOT NULL,
 occurrences INTEGER NOT NULL, resolved REAL, notified REAL);
CREATE TABLE IF NOT EXISTS queue(
 id INTEGER PRIMARY KEY, ts REAL NOT NULL, priority INTEGER NOT NULL, subject TEXT NOT NULL,
 body TEXT NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 attempted REAL, sent REAL, fault TEXT);
CREATE INDEX IF NOT EXISTS queue_due ON queue(due) WHERE sent IS NULL;
"""


@contextmanager
def database(*, write=False):
    conn = sqlite3.connect(data_dir() / "monitor.sqlite", timeout=3)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize():
    data_dir().mkdir(mode=0o750, parents=True, exist_ok=True)
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise ValueError("Database schema is newer than this application")
        if version == 0:
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "PRAGMA user_version=1;COMMIT;")


def get(db, key, default=None):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(db, key, value):
    db.execute("INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, allow_nan=False)))


def settings(db):
    return validate(DEFAULTS | get(db, "settings", {}) | get(db, "advanced_preferences", {}))


def save_config(db, config):
    put(db, "settings", {key: value for key, value in config.items() if key not in ADVANCED_DEFAULTS})
    put(db, "advanced_preferences", {key: config[key] for key in ADVANCED_DEFAULTS})


def event(db, category, message, details=None):
    db.execute("INSERT INTO events(ts,category,description,details) VALUES (?,?,?,?)",
               (time.time(), category, message, json.dumps(details, allow_nan=False)))


@contextmanager
def lock(name, *, blocking=False):
    with (data_dir() / (name + ".lock")).open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def backup(target):
    temporary = target.with_name(target.name + ".partial")
    if target.exists():
        raise FileExistsError(target)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with database() as source:
            output = sqlite3.connect(temporary)
            try:
                source.backup(output, pages=100, sleep=0.05)
                if output.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Backup failed integrity check")
            finally:
                output.close()
        os.link(temporary, target)
    finally:
        temporary.unlink()


if __name__ == "__main__":
    initialize()
