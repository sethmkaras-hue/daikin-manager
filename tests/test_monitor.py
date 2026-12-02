import os
import sqlite3
import time
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
import requests
from fastapi.testclient import TestClient

from daikin.api import HEAT, OFF, Client, Fault, Reading
from daikin.config import DEFAULTS, data_dir
from daikin.control_logic import decide
from daikin.controller import Controller
from daikin.database import backup, database, initialize, lock, put, settings
from daikin.faults import CRITICAL, observe, queue, resolve
from daikin.maintenance import restore
from daikin.security import password_hash
from daikin.simulator import Simulator
from daikin.web import app


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("DAIKIN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DAIKIN_MODE", "simulation")
    monkeypatch.setattr(requests.sessions.Session, "request", Mock(side_effect=AssertionError("External HTTP forbidden")))
    initialize()


@pytest.mark.parametrize("temp,mode,elapsed,enabled,result", [
    (48, OFF, 301, True, HEAT), (49, OFF, 300, True, HEAT),
    (49.001, OFF, 300, True, None), (52.999, HEAT, 300, True, None),
    (53, HEAT, 300, True, OFF), (54, HEAT, 301, True, OFF),
    (53, HEAT, 299, True, None), (49, OFF, 299, True, None),
    (44, OFF, 0, True, HEAT), (44, OFF, 0, False, None),
    (50, 2, 301, True, HEAT), (54, OFF, 301, True, None),
    (48, HEAT, 301, True, None), (None, OFF, 0, True, HEAT),
    (None, OFF, 0, False, None),
])
def test_policy(temp, mode, elapsed, enabled, result):
    assert decide(DEFAULTS | {"enabled": enabled}, Reading(mode, temp), elapsed) == result


def test_stale_reading_never_turns_off_heat():
    assert decide(DEFAULTS | {"enabled": True}, Reading(HEAT, 60), 999, stale=True) is None


def response(status, json=None, headers=None):
    result = Mock(status_code=status, headers=headers or {})
    result.json.return_value = json
    return result


def client(*results):
    session = Mock()
    session.request.side_effect = results
    return Client("example@example.test", "test", "fixture", "device",
                  session=session, pause=Mock())


def test_authentication_refresh():
    api = client(response(200, {"accessToken": "first"}), response(401),
                 response(200, {"accessToken": "second"}), response(200, {"mode": 1, "tempIndoor": 10}))
    assert api.read() == Reading(1, 50)
    assert api.session.request.call_args.kwargs["headers"]["Authorization"] == "Bearer second"
    assert api.session.request.call_args.kwargs["verify"] is True


@pytest.mark.parametrize("status", [401, 403])
def test_auth_denied_and_refresh_bounded(status):
    api = client(response(200, {"accessToken": "first"}), response(status),
                 response(200, {"accessToken": "second"}), response(status))
    with pytest.raises(Fault, match=f"HTTP {status}"):
        api.read()
    assert api.session.request.call_count == (4 if status == 401 else 2)


@pytest.mark.parametrize("error", [
    response(500), response(429, headers={"Retry-After": "8"}),
    requests.ConnectTimeout(), requests.ReadTimeout(),
])
def test_transient_response(error):
    api = client(response(200, {"accessToken": "first"}), error, response(200, {"mode": 0, "tempIndoor": 10}))
    assert api.read().mode == OFF
    api.pause.assert_called_once()
    if getattr(error, "status_code", None) == 429:
        api.pause.assert_called_with(8)


@pytest.mark.parametrize("payload", [[], [{"devices": [{"id": "one"}, {"id": "two"}]}]])
def test_discovery_rejects_ambiguous_selection(payload):
    api = client(response(200, {"accessToken": "first"}), response(200, payload))
    with pytest.raises(Fault):
        api.discover()


def test_discovery_single():
    api = client(response(200, {"accessToken": "first"}), response(200, [{"devices": [{"id": "one"}]}]))
    assert api.discover() == "one"


def test_invalid_response():
    malformed = response(200)
    malformed.json.side_effect = ValueError()
    for item in (malformed, response(200, {})):
        api = client(response(200, {"accessToken": "first"}), item)
        with pytest.raises(Fault, match="JSON|mode"):
            api.read()


def test_timeout_verified_without_resend():
    api = client(response(200, {"accessToken": "first"}), requests.ReadTimeout(),
                 response(200, {"mode": HEAT, "tempIndoor": 10}))
    controller = Controller(api)
    assert controller.command(DEFAULTS, Reading(OFF, 48), HEAT)
    assert [call.args[0] for call in api.session.request.call_args_list] == ["POST", "PUT", "GET"]
    assert api.session.request.call_args_list[1].kwargs["json"] == {
        "mode": 1, "heatSetpoint": 16.1, "coolSetpoint": 22.2,
    }


def test_command_rejection_fault():
    api = client(response(200, {"accessToken": "first"}), response(400))
    assert not Controller(api).command(DEFAULTS, Reading(OFF, 48), HEAT)
    with database() as db:
        assert db.execute("SELECT count(*) FROM faults WHERE resolved IS NULL").fetchone()[0] == 2


def test_controller_fail_safe_and_recovery():
    with database(write=True) as db:
        put(db, "settings", DEFAULTS | {"enabled": True})
    simulator = Simulator()
    controller = Controller(simulator)
    scenario = data_dir() / "simulation.json"
    scenario.write_text('{"indoor": null}')
    controller.cycle()
    assert controller.failsafe
    assert simulator.read().mode == HEAT
    scenario.write_text('{"indoor": 55}')
    for _ in range(3):
        controller.cycle()
    assert not controller.failsafe
    assert simulator.read().mode == HEAT


def test_monitor_only_does_not_command():
    (data_dir() / "simulation.json").write_text('{"indoor": 38}')
    simulator = Simulator()
    Controller(simulator).cycle()
    assert simulator.read().mode == OFF
    with database() as db:
        assert db.execute("SELECT count(*) FROM faults").fetchone()[0] == 3


def test_persistence_and_backup(tmp_path):
    with database(write=True) as db:
        put(db, "settings", DEFAULTS | {"enabled": True, "lower": 50})
        observe(db, "fixture", CRITICAL, "Test fault")
        observe(db, "fixture", CRITICAL, "Test fault")
    initialize()
    Controller(Simulator()).cycle()
    snapshot = tmp_path / "snapshot.sqlite"
    backup(snapshot)
    with database(write=True) as db:
        resolve(db, "fixture")
        put(db, "settings", DEFAULTS)
    restore(snapshot)
    with database() as db:
        assert settings(db)["enabled"] is False
        assert settings(db)["lower"] == 50
        assert db.execute("SELECT occurrences FROM faults WHERE code='fixture' AND resolved IS NULL").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM queue WHERE fault='fixture'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM samples").fetchone()[0] == 1


def test_notification_retry(monkeypatch):
    from daikin import health
    monkeypatch.setenv("SMTP_ENABLED", "true")
    monkeypatch.setattr(health, "deliver", Mock(side_effect=OSError))
    with database(write=True) as db:
        queue(db, "Test")
    health.send_pending()
    with database(write=True) as db:
        row = db.execute("SELECT * FROM queue").fetchone()
        assert row["attempts"] == 1 and row["sent"] is None and row["due"] > time.time()
        db.execute("UPDATE queue SET due=0")
    monkeypatch.setattr(health, "deliver", Mock())
    health.send_pending()
    with database() as db:
        assert db.execute("SELECT sent FROM queue").fetchone()[0]


def test_auth_settings_and_command_lock(monkeypatch):
    monkeypatch.setenv("WEB_PASSWORD_HASH", password_hash("fixture-password"))
    monkeypatch.setenv("WEB_SECRET_KEY", "test-secret" * 5)
    with TestClient(app, base_url="https://testserver") as web:
        assert web.put("/api/settings", json={}).status_code == 401
        assert web.get("/api/status").status_code == 401
        assert web.post("/login", json={"password": "fixture-password"}).status_code == 200
        result = web.get("/api/status").json()
        assert "test-secret" not in str(result)
        assert result["simulation"] is True
        original = result["settings"]
        body = {"settings": {"enabled": True}, "expected": {"enabled": False}, "confirm_disable": False}
        assert web.put("/api/settings", json=body).status_code == 403
        headers = {"X-CSRF-Token": result["csrf"]}
        with lock("control"):
            assert web.put("/api/settings", json=body, headers=headers).status_code == 409
        assert web.put("/api/settings", json=body, headers=headers).status_code == 200
        body = {"settings": {"enabled": False}, "expected": {"enabled": True}, "confirm_disable": False}
        assert web.put("/api/settings", json=body, headers=headers).status_code == 422
        bad = {"settings": {"lower": 52}, "expected": {"lower": original["lower"]}, "confirm_disable": False}
        assert web.put("/api/settings", json=bad, headers=headers).status_code == 422
        body["confirm_disable"] = True
        assert web.put("/api/settings", json=body, headers=headers).status_code == 200


def test_api_outage_recovery(monkeypatch):
    scenario = data_dir() / "simulation.json"
    scenario.write_text('{"failure":"communication"}')
    controller = Controller(Simulator())
    with pytest.raises(Fault, match="communication"):
        controller.cycle()
    scenario.write_text('{"indoor":50}')
    controller.cycle()
    with database() as db:
        assert db.execute("SELECT indoor FROM samples").fetchone()[0] == 50


def test_external_failure_reported_without_live_request(monkeypatch):
    from daikin import health
    monkeypatch.setenv("EXTERNAL_HEARTBEAT_ENABLED", "true")
    monkeypatch.setenv("EXTERNAL_HEARTBEAT_URL", "https://heartbeat.example.test/private")
    ping = Mock(side_effect=requests.ConnectTimeout)
    monkeypatch.setattr(health.requests, "get", ping)
    health.external_heartbeat(False)
    assert ping.call_args.args[0].endswith("/fail")
    with database() as db:
        fault = db.execute("SELECT * FROM faults WHERE code='external_heartbeat'").fetchone()
        assert fault and "/private" not in str(dict(fault))


def test_controller_process_progress_restart_and_support_service_independence(monkeypatch, tmp_path):
    import socket
    import subprocess
    import sys

    address = "/tmp/daikin-notify-" + str(os.getpid()) + ".sock"
    config = DEFAULTS | {"enabled": True, "poll": 5, "min_off": 0}
    (data_dir() / "simulation.json").write_text('{"indoor": 48}')
    with database(write=True) as db:
        put(db, "settings", config)
    monkeypatch.setenv("NOTIFY_SOCKET", address)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as listener:
        listener.bind(address)
        listener.settimeout(8)
        process = None
        try:
            for restart in (False, True):
                process = subprocess.Popen([sys.executable, "-m", "daikin.controller"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                messages = set()
                while not {"READY=1", "WATCHDOG=1"} <= messages:
                    messages.add(listener.recv(128).decode())
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    with database() as db:
                        if db.execute("SELECT count(*) FROM events WHERE category='command'").fetchone()[0]:
                            break
                    time.sleep(0.05)
                else:
                    pytest.fail("Controller did not verify heat with web and health absent")
                if not restart:
                    process.kill()
                else:
                    process.terminate()
                assert process.wait(timeout=8) == (0 if restart else -9)
            with database() as db:
                assert settings(db)["enabled"]
                assert db.execute("SELECT count(*) FROM queue WHERE subject='Unexpected controller restart'").fetchone()[0] == 1
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=8)
            Path(address).unlink()


def test_delayed_application_verification(monkeypatch):
    from daikin import controller as module

    api = client(response(200, {"accessToken": "first"}), response(200),
                 response(200, {"mode": OFF, "tempIndoor": 9}),
                 response(200, {"mode": HEAT, "tempIndoor": 9}))
    wait = Mock()
    monkeypatch.setattr(module, "pause", wait)
    assert Controller(api).command(DEFAULTS, Reading(OFF, 48), HEAT)
    wait.assert_called_once()
    assert [call.args[0] for call in api.session.request.call_args_list].count("PUT") == 1


def test_gmail_starttls_and_recipients(monkeypatch):
    from daikin import notifications

    smtp = MagicMock()
    server = smtp.return_value.__enter__.return_value
    server.send_message.return_value = {}
    monkeypatch.setattr(notifications.smtplib, "SMTP", smtp)
    monkeypatch.setenv("SMTP_USERNAME", "sender@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "fixture-password")
    monkeypatch.setenv("EMAIL_TO", "one@example.test, two@example.test")
    notifications.deliver("Fixture", "Message")
    smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=15)
    assert server.starttls.call_args.kwargs["context"].check_hostname
    assert server.mock_calls[0][0] == "starttls"
    assert server.mock_calls[1][0] == "login"
    assert server.send_message.call_args.args[0]["To"] == "one@example.test, two@example.test"


def test_database_unavailable_does_not_authorize_heat():
    simulation = Simulator()
    (data_dir() / "simulation.json").write_text('{"indoor":38}')
    database_path = data_dir() / "monitor.sqlite"
    database_path.rename(database_path.with_suffix(".saved"))
    database_path.write_text("invalid SQLite")
    with pytest.raises(sqlite3.DatabaseError):
        Controller(simulation).cycle()
    assert simulation.read().mode == OFF


def test_simulation_cycles_inside_temperature_band(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    with database(write=True) as db:
        put(db, "settings", DEFAULTS | {"enabled": True})
    controller = Controller(Simulator())
    observed = []
    for _ in range(120):
        controller.cycle()
        observed.append(controller.client.indoor)
        clock[0] += 60
    assert min(observed) >= 48.8
    assert max(observed) <= 53.4
    with database() as db:
        modes = [row["mode"] for row in db.execute("SELECT DISTINCT mode FROM samples")]
        assert set(modes) == {OFF, HEAT}
        assert db.execute("SELECT count(*) FROM events WHERE category='command'").fetchone()[0] >= 4


@pytest.mark.parametrize("armed", [False, True])
def test_database_write_failure_uses_verified_authorization(monkeypatch, armed):
    from contextlib import contextmanager
    from daikin import controller as module

    with database(write=True) as db:
        put(db, "settings", DEFAULTS | {"enabled": armed})

    @contextmanager
    def writable_only_when_healthy(*, write=False):
        if write:
            raise sqlite3.OperationalError("database or disk is full")
        with database() as connection:
            yield connection

    monkeypatch.setattr(module, "database", writable_only_when_healthy)
    controller = Controller(Simulator())
    controller.database_emergency()
    assert controller.client.read().mode == (HEAT if armed else OFF)
