import argparse
import getpass
import hashlib
import hmac
import os
import secrets
import time

from fastapi import HTTPException

COOKIE = "daikin_session"
MAX_AGE = 8 * 3600


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1,
                           maxmem=64 * 1024 * 1024)
    return f"{salt}:{value.hex()}"


def role_hash(role):
    return os.getenv("WEB_ADMIN_PASSWORD_HASH" if role == "admin" else "WEB_PASSWORD_HASH", "")


def verify_password(password, role="user"):
    expected = role_hash(role)
    if role == "admin" and verify_password(password):
        return False
    if not expected or len(password) > 256:
        return False
    try:
        return hmac.compare_digest(password_hash(password, expected.split(":")[0]), expected)
    except ValueError:
        return False


def sign(value):
    key = os.getenv("WEB_SECRET_KEY", "")
    if len(key) < 32:
        raise HTTPException(503, "Configure web session credentials")
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()


def new_session(role):
    content = f"{int(time.time()) + MAX_AGE}.{secrets.token_urlsafe(32)}.{role}"
    return f"{content}.{sign(content + ':' + role_hash(role))}"


def authenticate(request, *, mutation=False, admin=False):
    supplied = request.cookies.get(COOKIE, "")
    try:
        expiry, csrf, role, signature = supplied.split(".")
        material = f"{expiry}.{csrf}.{role}:" + role_hash(role)
        valid = (role in ("user", "admin") and bool(role_hash(role)) and
                 time.time() < int(expiry) and hmac.compare_digest(signature, sign(material)))
    except (ValueError, UnicodeError):
        valid = False
    if not valid:
        raise HTTPException(401, "Please sign in")
    if admin and role != "admin":
        raise HTTPException(403, "Administrator access is required")
    if mutation:
        header = request.headers.get("x-csrf-token", "")
        if not header.isascii() or not hmac.compare_digest(header, csrf):
            raise HTTPException(403, "Invalid CSRF token")
    return csrf


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--admin", action="store_true", help="Generate only the administrator password hash")
    args = parser.parse_args()
    password = getpass.getpass("Administrator password: " if args.admin else "Dashboard password: ")
    if len(password) < 12 or password != getpass.getpass("Confirm password: "):
        raise SystemExit("Use matching passwords of at least 12 characters")
    print(("WEB_ADMIN_PASSWORD_HASH=" if args.admin else "WEB_PASSWORD_HASH=") + password_hash(password))
    if not args.admin:
        print("WEB_SECRET_KEY=" + secrets.token_urlsafe(48))
