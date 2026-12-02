import time

import pytest
from fastapi.testclient import TestClient

from daikin.config import ADVANCED_DEFAULTS
from daikin.controller import Controller
from daikin.database import database, get, initialize, put, settings
from daikin.faults import CRITICAL, observe
from daikin.security import COOKIE, password_hash
from daikin.simulator import Simulator
from daikin.web import app, attempts


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv("DAIKIN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DAIKIN_MODE", "simulation")
    monkeypatch.setenv("WEB_PASSWORD_HASH", password_hash("test-household-password"))
    monkeypatch.setenv("WEB_ADMIN_PASSWORD_HASH", password_hash("test-admin-password"))
    monkeypatch.setenv("WEB_SECRET_KEY", "signing-key-fixture" * 3)
    monkeypatch.setenv("SMTP_ENABLED", "true")
    monkeypatch.setenv("SMTP_PASSWORD", "smtp-secret-fixture")
    attempts.clear()
    initialize()
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def sign_in(web, admin=False):
    route = "/admin/login" if admin else "/login"
    password = "test-admin-password" if admin else "test-household-password"
    assert web.post(route, json={"password": password}).status_code == 200
    route = "/api/admin/status" if admin else "/api/status"
    return {"X-CSRF-Token": web.get(route).json()["csrf"]}


def payload(values, baseline):
    return {"settings": values, "expected": baseline, "confirm_disable": False}


def test_standard_permissions(web):
    assert web.get("/admin", follow_redirects=False).headers["location"] == "/admin/login"
    assert web.get("/api/admin/status").status_code == 401
    assert web.post("/admin/login", json={"password": "test-household-password"}).status_code == 401
    assert web.post("/login", json={"password": "test-admin-password"}).status_code == 401
    headers = sign_in(web)
    for route in ("/admin", "/api/admin/status", "/api/admin/events", "/api/events"):
        assert web.get(route).status_code == 403
    for route in ("/api/admin/test-email", "/api/test-email"):
        assert web.post(route, headers=headers).status_code == 403
    assert web.put("/api/admin/settings", headers=headers, json={}).status_code == 403
    assert web.get("/static/admin.html").status_code == 404
    assert set(web.get("/api/status").json()["settings"]) == {"enabled", "lower", "upper"}
    malicious = payload({"lower": 50, "poll": 10}, {"lower": 49, "poll": 60})
    assert web.put("/api/settings", json=malicious, headers=headers).status_code == 403
    assert web.put("/api/settings", json=payload({"lower": 50}, {"lower": 49}), headers=headers).status_code == 200
    assert web.put("/api/settings", json=payload({"lower": 51}, {"lower": 49}), headers=headers).status_code == 409
    assert web.put("/api/settings", json=payload({"lower": 52}, {"lower": 50}), headers=headers).status_code == 422


def test_admin_access_and_csrf(web):
    headers = sign_in(web, admin=True)
    assert web.get("/admin").status_code == 200
    assert web.get("/api/admin/events").status_code == 200
    response = web.get("/api/admin/status")
    config = response.json()["settings"]
    assert "smtp-secret-fixture" not in response.text
    body = payload(config | {"poll": 40, "retry_initial": 7, "email_alerts": False}, config)
    assert web.put("/api/admin/settings", json=body).status_code == 403
    assert web.post("/api/admin/test-email").status_code == 403
    assert web.put("/api/admin/settings", json=body, headers=headers).status_code == 200
    assert web.post("/api/admin/test-email", headers=headers).status_code == 200
    with database() as db:
        assert settings(db)["poll"] == 40
        assert settings(db)["retry_initial"] == 7
        assert settings(db)["email_alerts"] is False
        assert not set(ADVANCED_DEFAULTS).intersection(get(db, "settings"))
    assert web.post("/api/logout", headers=headers).status_code == 200
    assert web.get("/api/admin/status").status_code == 401


def test_signed_role_cannot_be_changed_and_password_rotation_revokes_session(web, monkeypatch):
    sign_in(web)
    standard = web.cookies.get(COOKIE)
    web.cookies.clear()
    web.cookies.set(COOKIE, standard.replace(".user.", ".admin."))
    assert web.get("/api/admin/status").status_code == 401
    sign_in(web, admin=True)
    monkeypatch.setenv("WEB_ADMIN_PASSWORD_HASH", password_hash("rotated-admin-password"))
    assert web.get("/api/admin/status").status_code == 401


def test_existing_data_and_friendly_critical_faults(web):
    with database(write=True) as db:
        old_config = {key: value for key, value in settings(db).items() if key not in ADVANCED_DEFAULTS}
        old_config |= {"lower": 50, "poll": 55, "retention": 200}
        put(db, "settings", old_config)
        observe(db, "verification", CRITICAL, "Internal verification detail")
    Controller(Simulator()).cycle()
    initialize()
    sign_in(web)
    response = web.get("/api/status").json()
    assert response["settings"] == {"lower": 50, "upper": 53, "enabled": False}
    assert response["warnings"][0] == {
        "message": "Unable to confirm that the heat was turned on or off.", "severity": CRITICAL,
    }
    with database() as db:
        assert get(db, "settings") == old_config
        assert settings(db)["retention"] == 200
    end = time.time()
    history = web.get("/api/history", params={"start": end - 3600, "end": end, "zone": "America/New_York"}).json()
    assert history["points"][0]["indoor"] is not None
    assert history["daily"][0]["minimum"] is not None


def test_pausing_automatic_email_preserves_queue_and_allows_test_email(web, monkeypatch):
    from daikin import health
    from daikin.faults import queue

    delivered = []
    monkeypatch.setattr(health, "deliver", lambda subject, body: delivered.append(subject))
    headers = sign_in(web, admin=True)
    config = web.get("/api/admin/status").json()["settings"]
    assert web.put("/api/admin/settings", json=payload(config | {"email_alerts": False}, config),
                   headers=headers).status_code == 200
    with database(write=True) as db:
        queue(db, "Automatic notification")
    assert web.post("/api/admin/test-email", headers=headers).status_code == 200
    health.send_pending()
    assert delivered == ["Daikin dashboard test email"]
    with database() as db:
        assert db.execute("SELECT sent FROM queue WHERE subject='Automatic notification'").fetchone()[0] is None
