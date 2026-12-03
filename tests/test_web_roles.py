import stat
import time

import pytest
from fastapi.testclient import TestClient

from daikin.config import ADVANCED_DEFAULTS, data_dir
from daikin.controller import Controller
from daikin.database import database, get, initialize, put, settings
from daikin.faults import CRITICAL, observe
from daikin.security import COOKIE, REMEMBER_AGE, SESSION_AGE
from daikin.simulator import Simulator
from daikin.web import app, attempts


@pytest.fixture
def web(monkeypatch, tmp_path):
    monkeypatch.setenv("DAIKIN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DAIKIN_MODE", "simulation")
    monkeypatch.setenv("SMTP_ENABLED", "true")
    monkeypatch.setenv("SMTP_PASSWORD", "smtp-secret-fixture")
    attempts.clear()
    initialize()
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def sign_in(web, admin=False):
    username = "admin" if admin else "jkaras"
    assert web.post("/login", json={"username": username, "password": username}).status_code == 200
    route = "/api/admin/status" if admin else "/api/status"
    return {"X-CSRF-Token": web.get(route).json()["csrf"]}


def payload(values, baseline):
    return {"settings": values, "expected": baseline, "confirm_disable": False}


def test_standard_permissions(web):
    assert web.get("/admin", follow_redirects=False).headers["location"] == "/"
    assert web.get("/api/admin/status").status_code == 401
    assert web.get("/admin/login").status_code == 404
    assert web.post("/login", json={"username": "jkaras", "password": "admin"}).status_code == 401
    headers = sign_in(web)
    for route in ("/admin", "/api/admin/status", "/api/admin/events", "/api/events"):
        assert web.get(route).status_code == 403
    for route in ("/api/admin/test-email", "/api/test-email"):
        assert web.post(route, headers=headers).status_code == 403
    assert web.put("/api/admin/settings", headers=headers, json={}).status_code == 403
    assert web.get("/static/admin.html").status_code == 404
    assert set(web.get("/api/status").json()["settings"]) == {"enabled", "lower", "upper"}
    assert web.get("/api/status").json()["administrator"] is False
    malicious = payload({"lower": 50, "poll": 10}, {"lower": 49, "poll": 60})
    assert web.put("/api/settings", json=malicious, headers=headers).status_code == 403
    assert web.put("/api/settings", json=payload({"lower": 50}, {"lower": 49}), headers=headers).status_code == 200
    assert web.put("/api/settings", json=payload({"lower": 51}, {"lower": 49}), headers=headers).status_code == 409
    assert web.put("/api/settings", json=payload({"lower": 52}, {"lower": 50}), headers=headers).status_code == 422


def test_admin_access_and_csrf(web):
    headers = sign_in(web, admin=True)
    assert web.get("/admin").status_code == 200
    assert web.get("/api/status").json()["administrator"] is True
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


def test_signed_role_cannot_be_changed(web):
    sign_in(web)
    standard = web.cookies.get(COOKIE)
    web.cookies.clear()
    web.cookies.set(COOKIE, standard.replace(".user.", ".admin."))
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


@pytest.mark.parametrize("remember,age", [(True, REMEMBER_AGE), (False, SESSION_AGE)])
def test_remember_cookie_and_server_expiration(web, monkeypatch, remember, age):
    response = web.post("/login", json={"username": "jkaras", "password": "jkaras", "remember": remember})
    cookie = response.headers["set-cookie"]
    assert ("Max-Age=2592000" in cookie) is remember
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=strict"))
    expiry = int(web.cookies.get(COOKIE).split(".")[0])
    assert age - 2 <= expiry - time.time() <= age
    monkeypatch.setattr("daikin.security.time.time", lambda: expiry)
    assert web.get("/api/status").status_code == 401


def test_failed_logins_are_rate_limited(web, monkeypatch):
    clock = [10]
    monkeypatch.setattr("daikin.web.time.monotonic", lambda: clock[0])
    for _ in range(12):
        failure = web.post("/login", json={"username": "unknown", "password": "unrecognized"})
        assert failure.status_code == 401
        assert failure.json()["detail"] == "Incorrect username or password."
    credentials = {"username": "jkaras", "password": "jkaras"}
    assert web.post("/login", json=credentials).status_code == 429
    clock[0] += 61
    assert web.post("/login", json=credentials).status_code == 200


def test_remembered_session_survives_restart_with_private_key(monkeypatch, tmp_path):
    monkeypatch.setenv("DAIKIN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DAIKIN_MODE", "simulation")
    monkeypatch.setenv("WEB_SECRET_KEY", "old-signing-key" * 3)
    monkeypatch.setenv("WEB_PASSWORD_HASH", "old-password-hash")
    attempts.clear()
    credentials = {"username": "admin", "password": "admin"}
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json=credentials).status_code == 200
        session = client.cookies.get(COOKIE)
    path = data_dir() / "web-session.key"
    original_key = path.read_bytes()
    assert len(original_key) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with TestClient(app, base_url="https://testserver") as client:
        client.cookies.set(COOKIE, session)
        assert client.get("/api/admin/status").status_code == 200
    assert path.read_bytes() == original_key


def test_login_page_renders_native_form_and_versioned_assets(web):
    from html.parser import HTMLParser

    class LoginForm(HTMLParser):
        def __init__(self):
            super().__init__()
            self.form = {}
            self.inputs = {}
            self.assets = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "form":
                self.form = attrs
            elif tag == "input":
                self.inputs[attrs["name"]] = attrs
            elif tag in ("link", "script"):
                self.assets.append(attrs.get("href") or attrs["src"])

    response = web.get("/")
    assert response.headers["cache-control"] == "no-store"
    page = LoginForm()
    page.feed(response.text)
    assert page.form["action"] == "/login"
    assert page.form["method"] == "post"
    assert page.inputs["username"]["autocomplete"] == "username"
    assert page.inputs["password"]["type"] == "password"
    assert "checked" in page.inputs["remember"]
    assert len(page.assets) == 2
    for path in page.assets:
        assert "?v=" in path
        assert web.get(path).status_code == 200


@pytest.mark.parametrize("username,admin_status", [("jkaras", 403), ("admin", 200)])
def test_native_login_and_navigation(web, username, admin_status):
    response = web.post("/login", data={"username": username, "password": username, "remember": "on"},
                        headers={"Origin": "https://testserver"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    for path in ("/", "/history", "/settings", "/"):
        page = web.get(path, follow_redirects=False)
        assert page.status_code == 200
        assert 'id="logout"' in page.text
    assert web.get("/admin").status_code == admin_status
    assert web.get("/api/admin/status").status_code == admin_status


@pytest.mark.parametrize("credentials", [{"username": "jkaras", "password": "wrong"},
                                         {"username": "unknown", "password": "jkaras"},
                                         {"password": "admin"}])
def test_native_login_rejects_invalid_and_password_only_credentials(web, credentials):
    response = web.post("/login", data=credentials, follow_redirects=False)
    assert response.status_code == 401
    assert "Incorrect username or password." in response.text
    assert "set-cookie" not in response.headers
    assert web.get("/api/status").status_code == 401


def test_legacy_cookie_is_ignored_and_replaced(web):
    sign_in(web, admin=True)
    current = web.cookies.get(COOKIE)
    web.cookies.clear()
    web.cookies.set("daikin_session", current)
    assert web.get("/api/admin/status").status_code == 401
    assert 'name="username"' in web.get("/").text
    sign_in(web)
    assert web.get("/api/admin/status").status_code == 403


@pytest.mark.parametrize("setting", ["", "false"])
def test_http_login_cookie_is_usable(web, monkeypatch, setting):
    monkeypatch.setenv("WEB_SECURE_COOKIE", setting)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.post("/login", data={"username": "jkaras", "password": "jkaras"},
                               follow_redirects=False)
        assert response.status_code == 303
        assert "Secure" not in response.headers["set-cookie"]
        assert client.get("/api/status").status_code == 200
        assert client.get("/history", follow_redirects=False).status_code == 200


def test_https_only_configuration_reports_http_login_error(web, monkeypatch):
    monkeypatch.setenv("WEB_SECURE_COOKIE", "true")
    with TestClient(app, base_url="http://testserver") as client:
        response = client.post("/login", data={"username": "jkaras", "password": "jkaras"})
        assert response.status_code == 400
        assert "Use its HTTPS address to log in." in response.text
        assert "set-cookie" not in response.headers
