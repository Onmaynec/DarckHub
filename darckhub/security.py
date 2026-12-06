"""Локальные аккаунты, scrypt, случайные сессии и CSRF."""
import hashlib
import hmac
import re
import secrets
import time

USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,31}\Z")
REPONAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}\Z")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
SALT_BYTES = 16
SESSION_SECONDS = 12 * 60 * 60
ANONYMOUS_SECONDS = 15 * 60
MAX_SESSIONS = 20


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def token():
    return secrets.token_urlsafe(32)


def password_hash(password):
    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8,
                             p=1, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt$32768$8$1${salt.hex()}${derived.hex()}"


def verify_password(password, encoded):
    try:
        name, n, r, p, salt, expected = encoded.split("$")
        if (name, n, r, p) != ("scrypt", "32768", "8", "1"):
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt),
                                n=32768, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


def valid_password(password):
    return 12 <= len(password) <= 128 and len(password.encode("utf-8")) <= 512


def issue_session(db, user_id):
    secret, csrf = token(), token()
    now = int(time.time())
    if user_id is not None:
        # Keep the new session and at most 19 previous active sessions.
        db.execute("DELETE FROM sessions WHERE user_id=? AND (expires_at<=? OR token_hash NOT IN "
                   "(SELECT token_hash FROM sessions WHERE user_id=? AND expires_at>? ORDER BY expires_at DESC,rowid DESC LIMIT ?))",
                   (user_id, now, user_id, now, MAX_SESSIONS-1))
    db.execute("INSERT INTO sessions VALUES (?,?,?,?)",
               (digest(secret), user_id, csrf, now + (SESSION_SECONDS if user_id is not None else ANONYMOUS_SECONDS)))
    return secret, csrf


def consume_attempt(db, subject, limit=8, window=600, *, remember=True):
    now = int(time.time())
    row = db.execute("SELECT count, window_start FROM attempts WHERE subject=?", (subject,)).fetchone()
    if row and row["window_start"] > now - window:
        if row["count"] >= limit:
            return False
        db.execute("UPDATE attempts SET count=count+1 WHERE subject=?", (subject,))
    else:
        db.execute("INSERT OR REPLACE INTO attempts VALUES (?,1,?)", (subject, now))
    if remember and hasattr(db, "remember_attempt"):
        db.remember_attempt(subject, limit, window)
    return True
