import argparse
import os
import sqlite3
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .config import live
from .database import database, get
from .security import load_session_secret
from .web_assets import verify_assets


def verify_running(expected, started_after=None):
    host = os.getenv("WEB_HOST") or "127.0.0.1"
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in host:
        host = f"[{host}]"
    port = int(os.getenv("WEB_PORT") or "8080")
    opener = build_opener(ProxyHandler({}))
    for _ in range(10):
        try:
            page = expected.encode("utf-8")
            with opener.open(f"http://{host}:{port}/", timeout=2) as result:
                web_ready = result.read(len(page) + 1) == page
            if web_ready and (started_after is None or services_reporting(started_after)):
                return
        except (URLError, OSError, sqlite3.Error):
            pass
        time.sleep(1)
    raise SystemExit("Deployment readiness check failed. Check the web, controller, and health service journals.")


def services_reporting(started_after):
    with database() as db:
        return all(
            get(db, service + "_heartbeat", 0) >= started_after and
            get(db, service + "_started", 0) >= started_after
            for service in ("controller", "health")
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-running", action="store_true")
    parser.add_argument("--started-after", type=int)
    args = parser.parse_args()
    page = verify_assets()
    if args.verify_running:
        verify_running(page, args.started_after)
    else:
        if live() and not all(os.getenv(key) for key in
                              ("DAIKIN_EMAIL", "DAIKIN_INTEGRATOR_TOKEN", "DAIKIN_API_KEY")):
            raise SystemExit("Daikin credentials are required for live mode")
        load_session_secret()
