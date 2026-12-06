"""Согласованные офлайн-копии: потоковое AES-GCM, аутентификация до распаковки."""
import os
import secrets
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .doctor import diagnose
from .operations import data_lock
from .secrets_store import key_path

MAGIC = b'DHBACKUP1'
BLOCK = 1024*1024
MAX_ARCHIVE = 16*1024**3
MAX_MEMBERS = 200000


def cipher(password, salt, nonce, tag=None):
    if len(password) < 12:
        raise ValueError('Пароль копии: не менее 12 символов')
    key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode('utf-8'))
    return Cipher(algorithms.AES(key), modes.GCM(nonce, tag))


class EncryptWriter:
    def __init__(self, output, password):
        self.output = output
        header = MAGIC + secrets.token_bytes(16) + secrets.token_bytes(12)
        self.ctx = cipher(password, header[len(MAGIC):-12], header[-12:]).encryptor()
        self.ctx.authenticate_additional_data(header)
        output.write(header)
        self.size = 0

    def write(self, data):
        self.size += len(data)
        if self.size > MAX_ARCHIVE:
            raise ValueError('Превышен размер копии')
        self.output.write(self.ctx.update(data))
        return len(data)

    def finish(self):
        self.output.write(self.ctx.finalize())
        self.output.write(self.ctx.tag)


def add_tree(archive, path, name, counter):
    info = path.lstat()
    counter[0] += 1
    if counter[0] > MAX_MEMBERS:
        raise ValueError('Слишком много объектов')
    if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError('Недопустимый объект в хранилище')
    metadata = tarfile.TarInfo(name)
    metadata.mode = 0o700 if path.is_dir() else 0o600
    if path.is_dir():
        metadata.type = tarfile.DIRTYPE
        archive.addfile(metadata)
        for child in sorted(path.iterdir()):
            add_tree(archive, child, name+'/'+child.name, counter)
    else:
        metadata.size = info.st_size
        with path.open('rb') as stream:
            archive.addfile(metadata, stream)


def backup(root, destination, password):
    root, destination = Path(root).resolve(), Path(destination).absolute()
    if destination.exists() or destination.is_symlink() or root in destination.resolve().parents:
        raise ValueError('Укажите новый файл вне каталога данных')
    if not root.is_dir():
        raise ValueError("Каталог данных не существует")
    with data_lock(root):
        if not diagnose(root, deep=True)['ok']:
            raise ValueError('Хранилище не прошло doctor --deep; сначала устраните ошибки')
        # Не сохраняем горячие журналы: CLI-сервер остановлен, SQLite закрыта.
        for name in ('darckhub.sqlite3','git-journal.sqlite3'):
            if any((root/(name+suffix)).exists() for suffix in ('-wal','-shm','-journal')):
                raise ValueError('Обнаружен незакрытый журнал SQLite')
        fd, tmp = tempfile.mkstemp(prefix='.dh-backup-', dir=destination.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                writer = EncryptWriter(stream, password)
                with tarfile.open(fileobj=writer, mode='w|') as archive:
                    counter = [0]
                    for name in ('darckhub.sqlite3','git-journal.sqlite3','repositories'):
                        add_tree(archive, root/name, name, counter)
                    add_tree(archive, key_path(root), 'secrets.key', counter)
                writer.finish()
                stream.flush()
                os.fsync(stream.fileno())
            # Atomic publication without replacing an existing backup.
            os.link(tmp, destination)
        finally:
            Path(tmp).unlink(missing_ok=True)


def decrypt(source, output, password):
    with Path(source).open('rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        header = stream.read(len(MAGIC)+28)
        remaining = size-len(header)-16
        if not header.startswith(MAGIC) or not 0 < remaining <= MAX_ARCHIVE or len(header)!=len(MAGIC)+28:
            raise ValueError('Неверный формат копии')
        stream.seek(-16, 2)
        tag = stream.read(16)
        stream.seek(len(header))
        ctx = cipher(password, header[len(MAGIC):-12], header[-12:], tag).decryptor()
        ctx.authenticate_additional_data(header)
        while remaining:
            data = stream.read(min(BLOCK,remaining))
            if not data:
                raise ValueError('Копия повреждена')
            output.write(ctx.update(data))
            remaining -= len(data)
        output.write(ctx.finalize())


def unpack(archive, root):
    seen = set()
    total = 0
    for member in archive:
        parts = member.name.split('/')
        if (len(seen)>=MAX_MEMBERS or member.name in seen or
                any(not x or x in ('.','..') or '\\' in x or ':' in x or x.endswith(('.', ' ')) for x in parts) or
                parts[0] not in ('darckhub.sqlite3','git-journal.sqlite3','repositories','secrets.key') or
                (parts[0]!='repositories' and (len(parts)!=1 or not member.isfile())) or
                not (member.isdir() or member.isfile())):
            raise ValueError('Недопустимый архив')
        seen.add(member.name)
        target = root.joinpath(*parts)
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError('Недопустимый путь')
        if member.isdir():
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
        else:
            total += member.size
            if total > MAX_ARCHIVE:
                raise ValueError('Превышен размер распакованной копии')
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output, BLOCK)
            target.chmod(0o600)


def restore(source, destination, password):
    destination = Path(destination).absolute()
    if os.environ.get('DARCKHUB_SECRET_KEY_FILE'):
        raise ValueError('Снимите DARCKHUB_SECRET_KEY_FILE: восстановленная копия содержит свой ключ')
    if destination.exists() or destination.is_symlink():
        raise ValueError('Восстановление только в новый каталог')
    # Временные plaintext-файлы находятся в закрытом каталоге на том же диске.
    with tempfile.TemporaryDirectory(prefix='.dh-restore-', dir=destination.parent) as temp:
        staging = Path(temp)/'data'
        staging.mkdir(mode=0o700)
        with tempfile.TemporaryFile(dir=temp) as plain:
            decrypt(source, plain, password)
            plain.seek(0)
            with tarfile.open(fileobj=plain, mode='r|') as archive:
                unpack(archive, staging)
        if not diagnose(staging, deep=True)['ok']:
            raise ValueError('Восстановленная копия не прошла doctor --deep')
        # Windows rename is no-replace; on POSIX reserve the target first.
        if os.name == 'nt':
            staging.rename(destination)
        else:
            destination.mkdir(mode=0o700)
            staging.replace(destination)
