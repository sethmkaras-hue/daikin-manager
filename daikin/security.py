import hashlib
import hmac
import os
import secrets
import tempfile
import time

from fastapi import HTTPException

from .config import data_dir

COOKIE = "daikin_session_v2"
SESSION_AGE = 8 * 3600
REMEMBER_AGE = 30 * 86400

ACCOUNTS = {
    "jkaras": ("user", "2aed368530d1b9403dce263fcf3bc585:"
               "8988a801758b55779a1fe7b0b18ecf8ee23496d2a66301657a709c65e3dbbfb6147e91b2f07928d83121177565b1c6146c9cbdf7389a1ab95d24931f8838e354"),
    "admin": ("admin", "21d1141e15aee5610180b02fdd41808f:"
              "3d59cbf9e589ba925a1708ec40625b072694364d89650e269e5b6c3c0de1b777244fd06b712122867369d55592d91c76508878ace537e81dea15169e5cf7cecb"),
}


def verify_credentials(username, password):
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 256:
        return None
    account = ACCOUNTS.get(username)
    role, expected = account or ACCOUNTS["jkaras"]
    salt, digest = expected.split(":")
    try:
        encoded = password.encode()
    except UnicodeEncodeError:
        return None
    actual = hashlib.scrypt(encoded, salt=bytes.fromhex(salt), n=2**15, r=8, p=1,
                            maxmem=64 * 1024 * 1024)
    if hmac.compare_digest(actual, bytes.fromhex(digest)) and account:
        return role
    return None


def load_session_secret():
    path = data_dir() / "web-session.key"
    try:
        secret = path.read_bytes()
    except FileNotFoundError:
        # Publish the fully written private file atomically, even if two processes initialize at once.
        with tempfile.NamedTemporaryFile(dir=path.parent) as temporary:
            temporary.write(secrets.token_bytes(32))
            temporary.flush()
            os.fsync(temporary.fileno())
            try:
                os.link(temporary.name, path)
            except FileExistsError:
                pass
        secret = path.read_bytes()
    if len(secret) != 32:
        raise ValueError("Invalid stored web session key")
    return secret


def sign(request, content):
    return hmac.new(request.app.state.session_secret, content.encode(), hashlib.sha256).hexdigest()


def new_session(request, role, age):
    content = f"{int(time.time()) + age}.{secrets.token_urlsafe(32)}.{role}"
    return f"{content}.{sign(request, content)}"


def authenticate(request, *, mutation=False, admin=False):
    supplied = request.cookies.get(COOKIE, "")
    try:
        expiry, csrf, role, signature = supplied.split(".")
        content = f"{expiry}.{csrf}.{role}"
        valid = (role in ("user", "admin") and time.time() < int(expiry) and
                 hmac.compare_digest(signature, sign(request, content)))
    except (ValueError, UnicodeError):
        valid = False
    if not valid:
        raise HTTPException(401, "Please log in")
    if admin and role != "admin":
        raise HTTPException(403, "Administrator access is required")
    if mutation:
        header = request.headers.get("x-csrf-token", "")
        if not header.isascii() or not hmac.compare_digest(header, csrf):
            raise HTTPException(403, "Invalid CSRF token")
    request.state.role = role
    return csrf
