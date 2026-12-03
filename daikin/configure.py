import os

from .config import live
from .security import load_session_secret

if __name__ == "__main__":
    load_session_secret()
    if live() and not all(os.getenv(key) for key in
                          ("DAIKIN_EMAIL", "DAIKIN_INTEGRATOR_TOKEN", "DAIKIN_API_KEY")):
        raise SystemExit("Daikin credentials are required for live mode")
