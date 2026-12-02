import logging
import time
from datetime import datetime, timezone

from .database import event, get, settings

INFO, WARNING, CRITICAL, EMERGENCY = range(4)
SEVERITY = ("Information", "Warning", "Critical", "Emergency")


def queue(db, subject, priority=INFO, *, code=None, description="", first=None, occurrences=0):
    now = time.time()
    config = settings(db)
    sample = db.execute("SELECT * FROM samples WHERE indoor IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
    last = datetime.fromtimestamp(sample["ts"], timezone.utc).isoformat() if sample else "Unavailable"
    indoor = f"{sample['indoor']:.1f}°F at {last}" if sample else "Unavailable"
    body = "\n".join((
        description or subject, f"Property: {config['property']}",
        f"Severity: {SEVERITY[priority]}", f"Last valid temperature: {indoor}",
        f"Thermostat mode code at that reading: {sample['mode'] if sample else 'Unknown'}",
        f"Automatic control: {config['enabled']}", f"Fail-safe: {get(db, 'failsafe', False)}",
        f"Fault duration: {int(now - first) if first else 0} seconds",
        f"Occurrences: {occurrences}",
    ))
    db.execute("INSERT INTO queue(ts,priority,subject,body,due,fault) VALUES (?,?,?,?,?,?)",
               (now, priority, subject, body, now, code))


def observe(db, code, severity, description, *, delay=0, notify=True):
    now = time.time()
    previous = db.execute("SELECT * FROM faults WHERE code=?", (code,)).fetchone()
    first = previous["first"] if previous and previous["resolved"] is None else now
    active = previous and previous["resolved"] is None
    previous_severity = previous["severity"] if active else -1
    notified = previous["notified"] if active else None
    occurrences = previous["occurrences"] + 1 if active else 1
    if severity != previous_severity:
        event(db, "fault", description, {"code": code, "severity": severity})
        logging.log(logging.ERROR if severity >= CRITICAL else logging.WARNING, "%s: %s", code, description)
    if notify and now - first >= delay and (not notified or severity > previous_severity
            or severity >= CRITICAL and now - notified >= settings(db)["reminder"]):
        queue(db, description, severity, code=code, first=first, occurrences=occurrences)
        notified = now
    db.execute(
        "INSERT OR REPLACE INTO faults VALUES (?,?,?,?,?,?,?,?,?)",
        (code, code.split("_")[0], severity, description, first, now, occurrences, None, notified),
    )


def resolve(db, code):
    row = db.execute("SELECT * FROM faults WHERE code=? AND resolved IS NULL", (code,)).fetchone()
    if row:
        db.execute("UPDATE faults SET resolved=? WHERE code=?", (time.time(), code))
        description = f"Recovered: {row['description']}"
        event(db, "fault", description, {"code": code})
        if row["notified"] is not None:
            queue(db, description, code=code, first=row["first"], occurrences=row["occurrences"])


def alarm(db, code, active, recovered, severity, description):
    if active:
        observe(db, code, severity, description)
    elif recovered:
        resolve(db, code)


def temperature_alarms(db, config, value):
    hysteresis = config["alarm_hysteresis"]
    for code, severity in (("low", WARNING), ("critical", CRITICAL), ("emergency", EMERGENCY)):
        threshold = config[code]
        alarm(db, "temperature_" + code, value <= threshold, value > threshold + hysteresis,
              severity, f"{SEVERITY[severity]} low temperature")
    alarm(db, "temperature_high", value >= config["high"], value < config["high"] - hysteresis,
          WARNING, "Unexpected high temperature")
