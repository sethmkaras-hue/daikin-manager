import json
import time

from .api import HEAT, OFF, Fault, Reading
from .config import data_dir


class Simulator:
    """Optional simulation.json overrides, reread on each operation."""
    device_id = "simulated"

    def __init__(self):
        self.indoor = 51.0
        self.mode = OFF
        self.updated = time.monotonic()
        self.pending = None

    def scenario(self):
        path = data_dir() / "simulation.json"
        options = json.loads(path.read_text()) if path.exists() else {}
        failure = options.get("failure")
        if failure in {"authentication", "communication", "response", "thermostat"}:
            raise Fault(failure, f"Simulated {failure} failure")
        return options

    def read(self, *, retry=True, deadline=None):
        options = self.scenario()
        now = time.monotonic()
        if self.pending and now >= self.pending[0]:
            self.mode = self.pending[1]
            self.pending = None
        effective_mode = int(options.get("mode", self.mode))
        heating = effective_mode == HEAT and self.indoor < 61
        rate = options.get("heating_rate", 0.35) if heating else -options.get("cooling_rate", 0.15)
        self.indoor += rate * (now - self.updated) / 60
        self.updated = now
        value = options.get("indoor", self.indoor)
        if type(value) not in (float, int) or not -40 <= value <= 150:
            value = None
        return Reading(effective_mode, value, 25, 39, equipment="Heating" if heating else "Idle")

    def set_mode(self, mode):
        options = self.scenario()
        if options.get("failure") == "command":
            raise Fault("command", "Simulated command rejection")
        self.pending = (time.monotonic() + options.get("command_delay", 0), mode)
