"""Локальная защита аккаунта: TOTP, резервные коды и отзыв полномочий."""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time

from .security import TOKEN, digest, token

MIGRATION_4 = """
CREATE TABLE account_totp (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    secret TEXT NOT NULL, last_counter INTEGER NOT NULL
);
CREATE TABLE account_totp_pending (
    session_hash TEXT PRIMARY KEY REFERENCES sessions(token_hash) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    secret TEXT NOT NULL, expires_at INTEGER NOT NULL
);
CREATE TABLE account_backup_codes (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL, PRIMARY KEY(user_id,code_hash)
);
CREATE TABLE account_security_events (
    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    action TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX account_events_user ON account_security_events(user_id,id DESC);
CREATE INDEX account_sessions_user ON sessions(user_id,expires_at);
"""
TABLES = {'account_totp','account_totp_pending','account_backup_codes','account_security_events'}
PERIOD = 30
BACKUP_COUNT = 8


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii')


def totp(secret, counter):
    key = base64.b32decode(secret)
    raw = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = raw[-1] & 15
    number = int.from_bytes(raw[offset:offset+4], 'big') & 0x7fffffff
    return f'{number % 1000000:06d}'


def matching_counter(secret, code, last=-1, now=None):
    if not re.fullmatch(r'[0-9]{6}', code):
        return None
    current = int(time.time() if now is None else now) // PERIOD
    for counter in (current, current-1, current+1):
        if counter >= 0 and counter > last and hmac.compare_digest(totp(secret,counter),code):
            return counter
    return None


def factor_enabled(db, user_id):
    return db.execute('SELECT 1 FROM account_totp WHERE user_id=?',(user_id,)).fetchone() is not None


def verify_factor(db, user_id, code):
    """Вызывать внутри транзакции записи. Код TOTP/резервный код одноразовый."""
    row = db.execute('SELECT * FROM account_totp WHERE user_id=?',(user_id,)).fetchone()
    if not row:
        return True
    code = code.strip()
    if TOKEN.fullmatch(code):
        return db.execute('DELETE FROM account_backup_codes WHERE user_id=? AND code_hash=?',
                          (user_id,digest(code))).rowcount == 1
    counter = matching_counter(db.secret_box.open(row['secret']),code,row['last_counter'])
    return counter is not None and db.execute(
        'UPDATE account_totp SET last_counter=? WHERE user_id=? AND last_counter<?',
        (counter,user_id,counter)).rowcount == 1


def renew_codes(db, user_id):
    codes = [token() for _ in range(BACKUP_COUNT)]
    db.execute('DELETE FROM account_backup_codes WHERE user_id=?',(user_id,))
    db.executemany('INSERT INTO account_backup_codes(user_id,code_hash) VALUES(?,?)',
                   [(user_id,digest(code)) for code in codes])
    return codes


def revoke_credentials(db, user_id):
    db.execute('DELETE FROM sessions WHERE user_id=?',(user_id,))
    db.execute('DELETE FROM git_tokens WHERE user_id=?',(user_id,))


def event(db,user_id,action):
    db.execute('INSERT INTO account_security_events(user_id,action,created_at) VALUES(?,?,?)',
               (user_id,action,int(time.time())))
    db.execute('DELETE FROM account_security_events WHERE user_id=? AND id NOT IN '
               '(SELECT id FROM account_security_events WHERE user_id=? ORDER BY id DESC LIMIT 100)',
               (user_id,user_id))


def overview(db,user_id):
    now=int(time.time())
    return {
        'enabled': factor_enabled(db,user_id),
        'backup_count': db.execute('SELECT count(*) FROM account_backup_codes WHERE user_id=?',(user_id,)).fetchone()[0],
        'sessions': db.execute('SELECT token_hash,expires_at FROM sessions WHERE user_id=? AND expires_at>? ORDER BY expires_at DESC',
                               (user_id,now)).fetchall(),
        'tokens': db.execute("""SELECT t.id,t.label,t.scope,t.expires_at,r.name,u.username
            FROM git_tokens t JOIN repositories r ON r.id=t.repo_id JOIN users u ON u.id=r.owner_id
            WHERE t.user_id=? AND t.expires_at>? ORDER BY t.expires_at DESC""",(user_id,now)).fetchall(),
        'events': db.execute('SELECT action,created_at FROM account_security_events WHERE user_id=? ORDER BY id DESC LIMIT 20',(user_id,)).fetchall(),
    }
