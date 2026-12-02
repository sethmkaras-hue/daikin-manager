"""Daikin Skyport protocol, isolated from control policy."""
import logging
import math
import random
import time
from dataclasses import dataclass
from urllib.parse import quote

import requests

BASE = "https://integrator-api.daikinskyport.com"
OFF, HEAT = 0, 1
MODES = {0: "Off", 1: "Heat", 2: "Cool", 3: "Auto", 4: "Emergency heat"}
EQUIPMENT = {1: "Cooling", 2: "Overcooling", 3: "Heating", 4: "Fan", 5: "Idle"}


class Fault(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def temperature(value):
    if type(value) in (float, int) and -70 <= value <= 80:
        return value * 9 / 5 + 32
    return None


def humidity(value):
    if type(value) in (float, int) and 0 <= value <= 100:
        return value
    return None


@dataclass
class Reading:
    mode: int
    indoor: float | None
    outdoor: float | None = None
    humidity: float | None = None
    outdoor_humidity: float | None = None
    equipment: str = "Unknown"


class Client:
    def __init__(self, email, integrator_token, api_key, device_id="", *, session=None,
                 pause=time.sleep, progress=lambda: None):
        self.session = session if session is not None else requests.Session()
        self.headers = {"Content-Type": "application/json", "x-api-key": api_key}
        self.credentials = {"email": email, "integratorToken": integrator_token}
        self.token = None
        self.device_id = device_id
        self.pause = pause
        self.progress = progress
        self.timeout = 15

    def request(self, method, path, payload=None, *, authenticated=True, retry=True, deadline=None):
        if authenticated and not self.token:
            self.authenticate(deadline=deadline)
        refreshed = False
        attempts = 3 if retry and method != "PUT" else 1
        for attempt in range(attempts):
            while True:
                headers = dict(self.headers)
                if authenticated:
                    headers["Authorization"] = f"Bearer {self.token}"
                remaining = self.timeout + 5 if deadline is None else deadline - time.monotonic()
                if remaining <= 0:
                    raise Fault("communication", "Daikin request deadline exceeded")
                connect_timeout = min(5, self.timeout, remaining / 2)
                read_timeout = min(self.timeout, remaining - connect_timeout)
                self.progress()
                try:
                    result = self.session.request(
                        method, BASE + path, headers=headers, json=payload,
                        timeout=(connect_timeout, read_timeout),
                        verify=True, allow_redirects=False,
                    )
                except requests.RequestException:
                    error = Fault("communication", "Daikin request failed")
                    retry_after = 0
                    break
                status = result.status_code
                if status == 401 and authenticated and not refreshed:
                    refreshed = True
                    self.authenticate(deadline=deadline)
                    continue
                if status in (401, 403):
                    raise Fault("authentication", f"Daikin denied access (HTTP {status})")
                if status == 429 or 500 <= status <= 599:
                    error = Fault("communication", f"Daikin returned HTTP {status}")
                    retry_after = retry_delay(result.headers.get("Retry-After"))
                    break
                if method == "PUT" and 200 <= status < 300:
                    return None
                if not 200 <= status < 300:
                    code = "command" if method == "PUT" else "thermostat"
                    raise Fault(code, f"Daikin returned HTTP {status}")
                try:
                    return result.json()
                except ValueError:
                    raise Fault("response", "Daikin returned invalid JSON") from None
            if attempt + 1 >= attempts:
                raise error
            delay = max(retry_after, 2 ** attempt + random.random())
            if deadline is not None and time.monotonic() + delay >= deadline:
                raise error
            self.pause(delay)
        raise AssertionError("Request attempts exhausted")

    def authenticate(self, *, deadline=None):
        self.token = None
        logging.info("Requesting Daikin access token")
        data = self.request("POST", "/v1/token", self.credentials, authenticated=False, deadline=deadline)
        token = data.get("accessToken") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token or not token.isascii() or not all(
            33 <= ord(character) <= 126 for character in token
        ):
            raise Fault("authentication", "Daikin did not return a valid access token")
        self.token = token

    def discover(self):
        data = self.request("GET", "/v1/devices")
        if not isinstance(data, list):
            raise Fault("response", "Invalid device list")
        ids = set()
        for group in data:
            if not isinstance(group, dict) or not isinstance(group.get("devices"), list):
                raise Fault("response", "Invalid device group")
            for device in group["devices"]:
                identifier = device.get("id") if isinstance(device, dict) else None
                if not isinstance(identifier, str) or not identifier:
                    raise Fault("response", "Invalid device ID")
                ids.add(identifier)
        if len(ids) != 1:
            raise Fault("thermostat", "No thermostat found" if not ids else "Configure an explicit device ID")
        return ids.pop()

    @property
    def device_path(self):
        if not self.device_id:
            raise Fault("thermostat", "No thermostat selected")
        return "/v1/devices/" + quote(self.device_id, safe="")

    def read(self, *, retry=True, deadline=None):
        data = self.request("GET", self.device_path, retry=retry, deadline=deadline)
        if not isinstance(data, dict) or type(data.get("mode")) is not int:
            raise Fault("response", "Missing or invalid thermostat mode")
        raw_equipment = data.get("equipmentStatus")
        equipment = EQUIPMENT.get(raw_equipment, "Unknown") if type(raw_equipment) is int else "Unknown"
        return Reading(data["mode"], temperature(data.get("tempIndoor")),
                       temperature(data.get("tempOutdoor")), humidity(data.get("humIndoor")),
                       humidity(data.get("humOutdoor")), equipment)

    def set_mode(self, mode):
        self.request("PUT", self.device_path + "/msp",
                     {"mode": mode, "heatSetpoint": 16.1, "coolSetpoint": 22.2})


def retry_delay(header):
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    try:
        seconds = float(header)
    except (TypeError, ValueError):
        try:
            seconds = (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0
    return max(0, min(seconds, 60)) if math.isfinite(seconds) else 0
