import logging
import os
import sqlite3
import time
import uuid

from .api import HEAT, OFF, Client, Fault
from .config import DEFAULTS, live
from .control_logic import decide
from .database import database, event, get, initialize, lock, put, settings
from .faults import CRITICAL, WARNING, observe, queue, resolve, temperature_alarms
from .runtime import notify, pause, progress, setup, stop
from .simulator import Simulator

API_FAULTS = ("authentication", "communication", "response", "thermostat")


def create_client():
    if not live():
        return Simulator()
    credentials = [os.getenv(name) for name in ("DAIKIN_EMAIL", "DAIKIN_INTEGRATOR_TOKEN", "DAIKIN_API_KEY")]
    if not all(credentials):
        raise ValueError("Live operation requires all Daikin credentials")
    return Client(*credentials, os.getenv("DAIKIN_DEVICE_ID", ""), pause=pause, progress=progress)


class Controller:
    def __init__(self, client):
        self.client = client
        self.mode = None
        self.changed = time.monotonic()
        self.failures = 0
        self.good = 0
        self.failsafe = False
        self.database_failed = False
        self.retry_initial = DEFAULTS["retry_initial"]
        self.retry_max = DEFAULTS["retry_max"]

    def cycle(self):
        with database() as db:
            config = settings(db)
            self.failsafe = get(db, "failsafe", False)
            discovered = get(db, "discovered_device")
        self.retry_initial, self.retry_max = config["retry_initial"], config["retry_max"]
        self.client.timeout = config["timeout"]
        if not self.client.device_id:
            self.client.device_id = discovered or self.client.discover()
            with database(write=True) as db:
                put(db, "discovered_device", self.client.device_id)
        reading = self.client.read()
        received = time.monotonic()
        if self.mode != reading.mode:
            self.mode, self.changed = reading.mode, received
        now = time.time()
        with database(write=True) as db:
            put(db, "last_api", now)
            for code in API_FAULTS:
                resolve(db, code)
            if reading.indoor is None:
                observe(db, "invalid_temperature", CRITICAL, "Invalid indoor temperature")
            else:
                resolve(db, "invalid_temperature")
                put(db, "last_temperature", now)
                temperature_alarms(db, config, reading.indoor)
            if reading.mode not in (OFF, HEAT) and config["enabled"]:
                observe(db, "unexpected_mode", WARNING, "Unexpected thermostat operating mode")
            else:
                resolve(db, "unexpected_mode")
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (now, reading.indoor, reading.outdoor, reading.humidity, reading.outdoor_humidity,
                        reading.mode, reading.equipment, config["enabled"], self.failsafe,
                        config["lower"], config["upper"]))
        logging.info("temperature_f=%s mode=%s equipment=%s", reading.indoor, reading.mode, reading.equipment)
        # All setting writes take the same lock as command issuance and verification.
        try:
            with lock("control"):
                try:
                    self.control(reading, received)
                except (sqlite3.Error, ValueError, InterruptedError):
                    raise
                except Exception:
                    logging.critical("Unexpected control failure; attempting authorized fail-safe")
                    self.emergency(reading)
                    raise
        except BlockingIOError:
            logging.info("Settings update in progress; skipped this control cycle")
        return config["poll"]

    def database_emergency(self):
        """Use fresh authorization under the control lock if SQLite remains readable."""
        try:
            with lock("control"):
                with database() as db:
                    config = settings(db)
                if not config["enabled"] or not self.client.device_id or stop.is_set():
                    return
                self.client.timeout = config["timeout"]
                reading = self.client.read(retry=False)
                self.failsafe = True
                logging.critical("Database write failed while armed; maintaining fail-safe heat")
                if reading.mode != HEAT:
                    self.command(config, reading, HEAT)
        except BlockingIOError:
            logging.info("Settings lock unavailable during database recovery")
        except (sqlite3.Error, ValueError):
            logging.critical("Database unavailable; fail-safe authorization or verification could not be persisted")
        except Fault as error:
            logging.critical("Database recovery could not reach thermostat (%s)", error.code)

    def emergency(self, reading):
        try:
            with database(write=True) as db:
                config = settings(db)
                if not config["enabled"]:
                    return
                self.transition(db, True)
            if reading.mode != HEAT:
                self.command(config, reading, HEAT)
        except (Fault, sqlite3.Error, ValueError, InterruptedError):
            logging.critical("Emergency heating attempt could not be confirmed")

    def control(self, reading, received):
        with database(write=True) as db:
            config = settings(db)
            stale = time.monotonic() - received >= config["warn_after"]
            bad_data = reading.indoor is None or stale
            recovering_command = self.failures >= 2
            if self.database_failed:
                observe(db, "database", CRITICAL, "The controller recovered access to its database")
            if config["enabled"] and (bad_data or recovering_command or self.database_failed):
                self.good = 0
                self.transition(db, True)
            elif not config["enabled"]:
                self.good = 0
                self.transition(db, False)
            if not self.database_failed:
                resolve(db, "database")
            desired = decide(config, reading, time.monotonic() - self.changed,
                             failsafe=self.failsafe, stale=stale)
        self.database_failed = False
        confirmed = desired is None or self.command(config, reading, desired)
        if self.failsafe and not bad_data and confirmed and (desired == HEAT or reading.mode == HEAT):
            self.failures = 0
            self.good += 1
            if self.good >= config["recover_cycles"]:
                with database(write=True) as db:
                    self.transition(db, False)
        elif not confirmed or bad_data:
            self.good = 0

    def transition(self, db, active):
        if active != self.failsafe:
            put(db, "failsafe", active)
            event(db, "failsafe", "Fail-safe heating activated" if active else "Fail-safe heating ended")
            self.failsafe = active
        if active:
            observe(db, "failsafe", CRITICAL, "Fail-safe heating active")
        else:
            resolve(db, "failsafe")

    def command(self, config, reading, desired):
        if stop.is_set():
            raise InterruptedError("Service stopping")
        error = None
        verified_mode = None
        # A timeout or gateway failure can be ambiguous. Verify without repeating the write.
        try:
            self.client.set_mode(desired)
        except Fault as exc:
            error = exc
        deadline = time.monotonic() + config["verify"]
        if error is None or error.code == "communication":
            while not stop.is_set():
                try:
                    verified_mode = self.client.read(retry=False, deadline=deadline).mode
                except Fault:
                    pass
                if verified_mode == desired or time.monotonic() >= deadline:
                    break
                progress()
                pause(min(3, max(0, deadline - time.monotonic())))
        success = verified_mode == desired
        self.failures = 0 if success else self.failures + 1
        if success:
            self.mode, self.changed = desired, time.monotonic()
        with database(write=True) as db:
            event(db, "command", "Mode confirmed" if success else "Mode unconfirmed",
                  {"previous": reading.mode, "requested": desired, "verified": verified_mode,
                   "temperature": reading.indoor, "reason": "fail-safe" if self.failsafe else "control policy",
                   "request_result": str(error) if error else "accepted", "confirmed": success})
            if success:
                put(db, "last_command", time.time())
                resolve(db, "verification")
                resolve(db, "command")
            else:
                if error:
                    observe(db, "command", CRITICAL, str(error))
                observe(db, "verification", CRITICAL, "Thermostat mode could not be verified")
        return success


def run():
    setup()
    initialize()
    with lock("controller"):
        controller = Controller(create_client())
        now = time.time()
        with database(write=True) as db:
            unclean = get(db, "controller_running", False)
            count = get(db, "starts", 0)
            put(db, "controller_running", True)
            put(db, "starts", count + 1)
            put(db, "controller_started", now)
            put(db, "controller_id", str(uuid.uuid4()))
            put(db, "controller_heartbeat", now)
            event(db, "service", "Controller started")
            if unclean:
                queue(db, "Unexpected controller restart", WARNING)
        notify("READY=1")
        retry = None
        try:
            while not stop.is_set():
                start = time.monotonic()
                progress()
                try:
                    delay = controller.cycle()
                    retry = None
                except Fault as error:
                    logging.warning("%s", error)
                    delay = controller.retry_initial if retry is None else min(retry, controller.retry_max)
                    retry = min(delay * 2, controller.retry_max)
                    try:
                        with database(write=True) as db:
                            config = settings(db)
                            observe(db, error.code, WARNING, str(error),
                                    delay=config["auth_after"] if error.code == "authentication"
                                    else config["warn_after"])
                    except (sqlite3.Error, ValueError):
                        logging.error("Could not persist API fault")
                except (sqlite3.Error, ValueError):
                    controller.database_failed = True
                    logging.critical("Database or settings operation failed")
                    controller.database_emergency()
                    delay = controller.retry_initial if retry is None else min(retry, controller.retry_max)
                    retry = min(delay * 2, controller.retry_max)
                try:
                    with database(write=True) as db:
                        put(db, "controller_heartbeat", time.time())
                except sqlite3.Error:
                    logging.error("Could not persist controller heartbeat")
                remaining = start + delay - time.monotonic()
                while remaining > 0 and not stop.is_set():
                    progress()
                    pause(min(30, remaining))
                    remaining = start + delay - time.monotonic()
        except InterruptedError:
            if not stop.is_set():
                raise
        if stop.is_set():
            notify("STOPPING=1")
            with database(write=True) as db:
                put(db, "controller_running", False)
                event(db, "service", "Controller stopped")


if __name__ == "__main__":
    run()
