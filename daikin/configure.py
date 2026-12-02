import os

from .config import live

if __name__ == "__main__":
    if live() and not all(os.getenv(key) for key in
                          ("DAIKIN_EMAIL", "DAIKIN_INTEGRATOR_TOKEN", "DAIKIN_API_KEY")):
        raise SystemExit("Daikin credentials are required for live mode")
    if len(os.getenv("WEB_SECRET_KEY", "")) < 32 or not os.getenv("WEB_PASSWORD_HASH"):
        raise SystemExit("Dashboard password hash and session key are required")
