import argparse
import os
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .config import live
from .security import load_session_secret
from .web_assets import verify_assets


def verify_running(expected):
    host = os.getenv("WEB_HOST") or "127.0.0.1"
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    if ":" in host:
        host = f"[{host}]"
    port = int(os.getenv("WEB_PORT") or "8080")
    opener = build_opener(ProxyHandler({}))
    for _ in range(10):
        try:
            with opener.open(f"http://{host}:{port}/", timeout=2) as result:
                if result.read() == expected.encode("utf-8"):
                    return
        except (URLError, OSError):
            pass
        time.sleep(1)
    raise SystemExit("The running web service did not serve the new login page. Check journalctl -u daikin-web.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-running", action="store_true")
    args = parser.parse_args()
    page = verify_assets()
    if args.verify_running:
        verify_running(page)
    else:
        if live() and not all(os.getenv(key) for key in
                              ("DAIKIN_EMAIL", "DAIKIN_INTEGRATOR_TOKEN", "DAIKIN_API_KEY")):
            raise SystemExit("Daikin credentials are required for live mode")
        load_session_secret()
