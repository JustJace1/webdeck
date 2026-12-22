"""Accounts: several people, one deck server.

A deck in a booth is shared — someone runs slides, someone else pans a camera —
but "who can see what" was all-or-nothing before: one access token, every deck.

Now a config can carry users. Each user has a password (stored as PBKDF2, never
in the clear) and a list of decks they may open. The owner (loopback, or the
access token) still sees everything, so the Mac itself and plugin processes are
never locked out.

Nothing here needs a package: ``hashlib.pbkdf2_hmac`` and ``hmac`` are stdlib,
which is the rule for this project.
"""

import hashlib
import hmac
import os
import re
import secrets
import time

ITERATIONS = 120_000          # ~60 ms on a Pi 4, ~40 ms on the Mac mini
SESSION_DAYS = 30
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,23}$")


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), ITERATIONS).hex()


def new_salt():
    return secrets.token_hex(16)


def hash_password(password, salt=None):
    """-> (salt, hash) — both hex."""
    salt = salt or new_salt()
    return salt, _hash(password, salt)


def check_password(user, password):
    if not user or not user.get("hash") or not user.get("salt"):
        return False
    try:
        return hmac.compare_digest(_hash(str(password or ""), user["salt"]),
                                   user["hash"])
    except (ValueError, TypeError):
        return False


def clean_name(name):
    text = re.sub(r"[^a-z0-9._-]+", "-", str(name or "").strip().lower())
    return text.strip("-._")[:24]


def clean_decks(value):
    """["main", "streaming"] or ["*"] — always a list of lowercase slugs."""
    if value == "*":
        return ["*"]
    if isinstance(value, str):
        value = [p for p in re.split(r"[,\s]+", value) if p]
    out = []
    for item in value or []:
        slug = str(item or "").strip().strip("/").lower()
        if slug == "*":
            return ["*"]
        if slug and slug not in out:
            out.append(slug[:40])
    return out


def public(user):
    """What the browser is allowed to know about an account."""
    return {"name": user.get("name"), "decks": user.get("decks") or [],
            "admin": bool(user.get("admin"))}


# -- sessions ---------------------------------------------------------------
def sign_session(secret, name, seconds=SESSION_DAYS * 86400):
    """A cookie value the client can't forge: name + expiry + HMAC."""
    expires = int(time.time()) + int(seconds)
    payload = f"{name}|{expires}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}|{sig[:32]}"


def read_session(secret, value):
    """-> the username, or "" when the cookie is missing, stale or forged."""
    if not value or not secret or value.count("|") != 2:
        return ""
    name, expires, sig = value.split("|")
    payload = f"{name}|{expires}"
    want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, want[:32]):
        return ""
    try:
        if int(expires) < time.time():
            return ""
    except ValueError:
        return ""
    return name


def owner_token():
    return os.environ.get("WEBDECK_TOKEN", "") or ""
