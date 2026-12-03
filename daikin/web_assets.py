"""Load the login page and verify that the installed release includes its web assets."""
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"


def login_html(error=""):
    page = (TEMPLATES / "login.html").read_text(encoding="utf-8")
    for name in ("login.js", "style.css"):
        version = sha256((STATIC / name).read_bytes()).hexdigest()[:16]
        path = f"/static/{name}"
        page = page.replace(path, f"{path}?v={version}")
    return page.replace("<!-- login-error -->", escape(error))


def verify_assets():
    page = login_html()
    if not all(marker in page for marker in ('name="username"', 'name="password"', 'method="post"')):
        raise ValueError("Installed login page is missing the username/password form")
    for path in (TEMPLATES / "dashboard.html", TEMPLATES / "admin.html",
                 STATIC / "dashboard.js", STATIC / "admin.js", STATIC / "chart.umd.js"):
        if path.stat().st_size == 0:
            raise ValueError(f"Installed web asset is empty: {path.name}")
    return page
