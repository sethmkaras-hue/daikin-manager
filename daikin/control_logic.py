from math import isfinite

from .api import OFF, HEAT


def decide(settings, reading, elapsed, *, failsafe=False, stale=False):
    if not settings["enabled"]:
        return None
    temperature, mode = reading.indoor, reading.mode
    if failsafe or stale or temperature is None or not isfinite(temperature):
        return None if mode == HEAT else HEAT
    if temperature <= settings["lower"]:
        if mode != HEAT and (elapsed >= settings["min_off"] or temperature <= settings["critical"]):
            return HEAT
    elif temperature >= settings["upper"]:
        if mode != OFF and elapsed >= settings["min_on"]:
            return OFF
    elif mode not in (OFF, HEAT) and elapsed >= settings["min_off"]:
        return HEAT
    return None
