import os
from pathlib import Path

ADVANCED_DEFAULTS = {"retry_initial": 5, "retry_max": 60, "email_alerts": True}

DEFAULTS = {
    "enabled": False, "lower": 49, "upper": 53, "low": 47, "critical": 45,
    "emergency": 40, "high": 58, "alarm_hysteresis": 1,
    "poll": 60, "timeout": 15, "min_on": 300, "min_off": 300,
    "verify": 45, "recover_cycles": 3, "warn_after": 180,
    "critical_after": 600, "auth_after": 180, "reminder": 3600,
    "heartbeat_interval": 60, "retention": 365, "property": "Remote house",
    **ADVANCED_DEFAULTS,
}
RANGES = {
    "lower": (45, 57), "upper": (47, 60), "low": (38, 57), "critical": (35, 55),
    "emergency": (32, 50), "high": (50, 100), "alarm_hysteresis": (0.25, 4),
    "poll": (5, 120), "timeout": (2, 30), "min_on": (0, 3600), "min_off": (0, 3600),
    "verify": (5, 180), "recover_cycles": (2, 20), "warn_after": (30, 3600),
    "critical_after": (60, 7200), "auth_after": (0, 3600), "reminder": (60, 86400),
    "heartbeat_interval": (15, 3600), "retention": (1, 3650),
    "retry_initial": (1, 60), "retry_max": (5, 120),
}


def validate(settings):
    if set(settings) != set(DEFAULTS) or any(type(settings[key]) is not bool for key in ("enabled", "email_alerts")):
        raise ValueError("Invalid settings fields")
    name = settings["property"]
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValueError("Property name must contain 1–100 characters")
    for key, (minimum, maximum) in RANGES.items():
        value = settings[key]
        if type(value) not in (float, int) or not minimum <= value <= maximum:
            raise ValueError(f"{key} must be between {minimum} and {maximum}")
    for key in ("recover_cycles", "retention"):
        if int(settings[key]) != settings[key]:
            raise ValueError(f"{key} must be a whole number")
    if settings["upper"] - settings["lower"] < 2:
        raise ValueError("Control thresholds must be at least 2°F apart")
    if not settings["emergency"] < settings["critical"] < settings["low"] < settings["high"]:
        raise ValueError("Alarm thresholds must be in ascending order")
    if not settings["poll"] < settings["warn_after"] < settings["critical_after"]:
        raise ValueError("Polling must be shorter than the warning and critical time limits")
    if settings["retry_initial"] > settings["retry_max"]:
        raise ValueError("The first retry delay must be at most the maximum retry delay")
    return settings


def data_dir():
    return Path(os.getenv("DAIKIN_DATA_DIR") or "/var/lib/daikin") / ("live" if live() else "simulation")


def live():
    mode = os.getenv("DAIKIN_MODE") or "simulation"
    if mode == "simulation":
        return False
    if mode == "live" and os.getenv("DAIKIN_LIVE_AUTHORIZED") == "yes":
        return True
    raise ValueError("Live operation requires explicit authorization")
