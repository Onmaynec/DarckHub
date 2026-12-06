"""Шифрование TOTP отдельным ключом FERNET, без передачи секретов наружу."""
import hashlib
import os
import re
import sqlite3
import stat
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

MIGRATION_7 = """
CREATE TABLE secret_config (
    id INTEGER PRIMARY KEY CHECK(id=1),
    fingerprint TEXT NOT NULL
);
CREATE TABLE git_operations_applied (
    id TEXT PRIMARY KEY
);
"""
PREFIX = 'fernet:v1:'
LEGACY = re.compile(r'[A-Z2-7]{32}\Z')


class SecretBox:
    def __init__(self, key):
        self.fernet = Fernet(key)
        self.fingerprint = hashlib.sha256(key).hexdigest()

    def seal(self, secret):
        if not LEGACY.fullmatch(secret):
            raise sqlite3.DatabaseError('Некорректный секрет TOTP')
        return PREFIX + self.fernet.encrypt(secret.encode('ascii')).decode('ascii')

    def open(self, stored):
        try:
            if not stored.startswith(PREFIX):
                raise ValueError()
            value = self.fernet.decrypt(stored[len(PREFIX):].encode('ascii')).decode('ascii')
            if not LEGACY.fullmatch(value):
                raise ValueError()
            return value
        except (InvalidToken, ValueError, UnicodeError) as exc:
            raise sqlite3.DatabaseError('Не удалось расшифровать TOTP; проверьте ключ') from exc


def key_path(root):
    return Path(os.environ.get('DARCKHUB_SECRET_KEY_FILE') or root / 'secrets.key').expanduser().absolute()


def setup(root, db, *, migrating):
    """Миграция под lock SQLite. Утерянный или заменённый ключ не генерируется заново."""
    path = key_path(root)
    config = db.execute('SELECT fingerprint FROM secret_config WHERE id=1').fetchone()
    if not config and not migrating:
        raise sqlite3.DatabaseError('Отсутствует конфигурация ключа TOTP')
    if not path.exists():
        if config or path.is_symlink():
            raise sqlite3.DatabaseError('Ключ TOTP отсутствует; восстановите его из резервной копии')
        if os.environ.get('DARCKHUB_SECRET_KEY_FILE'):
            raise sqlite3.DatabaseError('Внешний ключ TOTP должен быть предварительно создан')
        # SQLite lock сериализует инициализацию экземпляров с тем же data/.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(Fernet.generate_key() + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
    if path.is_symlink() or not path.is_file():
        raise sqlite3.DatabaseError('Недопустимый файл ключа TOTP')
    if os.name == 'posix' and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise sqlite3.DatabaseError('Файл ключа TOTP должен быть доступен только владельцу (0600)')
    try:
        box = SecretBox(path.read_bytes().strip())
    except (ValueError, OSError) as exc:
        raise sqlite3.DatabaseError('Некорректный ключ TOTP') from exc
    if config:
        if config['fingerprint'] != box.fingerprint:
            raise sqlite3.DatabaseError('Ключ TOTP не соответствует базе')
        return box
    # Не переписываем уже зашифрованные значения с неизвестным ключом.
    db.execute('PRAGMA secure_delete=ON')
    for table, field in (('account_totp', 'user_id'), ('account_totp_pending', 'session_hash')):
        for row in db.execute(f'SELECT {field},secret FROM {table}').fetchall():
            db.execute(f'UPDATE {table} SET secret=? WHERE {field}=?',
                       (box.seal(row['secret']), row[field]))
    db.execute('INSERT INTO secret_config VALUES(1,?)', (box.fingerprint,))
    return box

def verify(root, db):
    path = key_path(root)
    if path.is_symlink() or not path.is_file():
        return False
    if os.name == 'posix' and stat.S_IMODE(path.stat().st_mode) & 0o077:
        return False
    try:
        box = SecretBox(path.read_bytes().strip())
        config = db.execute('SELECT fingerprint FROM secret_config WHERE id=1').fetchone()
        if not config or config[0] != box.fingerprint:
            return False
        for table in ('account_totp', 'account_totp_pending'):
            for secret, in db.execute(f'SELECT secret FROM {table}'):
                box.open(secret)
        return True
    except (sqlite3.Error, ValueError, OSError):
        return False
