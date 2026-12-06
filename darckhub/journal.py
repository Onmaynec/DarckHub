"""Упреждающий журнал Git/SQLite. Git-история никогда не откатывается автоматически.

Основная БД держит BEGIN IMMEDIATE во время проверки ACL, записи намерения
и операции Git. Отдельная SQLite фиксирует намерение до изменения refs.
ID применения фиксируется в той же транзакции, что и бизнес-метаданные.
"""
import contextlib
import json
import sqlite3
import time
import uuid
from .gitstore import GitError



class Journal:
    NAME = 'git-journal.sqlite3'

    def __init__(self, root, *, create=False):
        self.path = root / self.NAME
        if self.path.is_symlink() or (not create and not self.path.is_file()):
            raise sqlite3.DatabaseError('Журнал Git отсутствует; восстановите резервную копию')
        with self.connect() as db:
            if create:
                db.execute('CREATE TABLE IF NOT EXISTS intents (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='intents'").fetchone()
            if not row or row[0] != 'CREATE TABLE intents (id TEXT PRIMARY KEY, payload TEXT NOT NULL)':
                raise sqlite3.DatabaseError('Повреждён журнал Git')

    @contextlib.contextmanager
    def connect(self):
        with contextlib.closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db

    def record(self, db, payload):
        if not db.in_transaction:
            raise sqlite3.DatabaseError('Нет транзакции для Git-операции')
        key = uuid.uuid4().hex
        with self.connect() as journal:
            journal.execute('INSERT INTO intents VALUES(?,?)',
                            (key, json.dumps(payload, ensure_ascii=False)))
        return key

    def applied(self, db, key):
        db.execute('INSERT OR IGNORE INTO git_operations_applied VALUES(?)', (key,))
        db.after_commit.append(lambda: self.remove(key))

    def remove(self, key):
        with self.connect() as journal:
            journal.execute('DELETE FROM intents WHERE id=?', (key,))

    def mark_uncertain(self, key):
        with self.connect() as journal:
            raw = journal.execute('SELECT payload FROM intents WHERE id=?',(key,)).fetchone()
            payload = json.loads(raw[0])
            payload['requires_restart'] = True
            journal.execute('UPDATE intents SET payload=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),key))

    def recover(self, db, git, *, startup=False):
        # Caller holds the main write lock. Never replays a ref update.
        with self.connect() as journal:
            entries = journal.execute('SELECT id,payload FROM intents ORDER BY rowid').fetchall()
        pending = {key for key, _ in entries}
        for key, in db.execute('SELECT id FROM git_operations_applied').fetchall():
            if key not in pending:
                db.execute('DELETE FROM git_operations_applied WHERE id=?', (key,))
        for key, raw in entries:
            if not db.execute('SELECT 1 FROM git_operations_applied WHERE id=?', (key,)).fetchone():
                try:
                    payload = json.loads(raw)
                    if payload.get('requires_restart') and not startup:
                        raise sqlite3.DatabaseError('Git завершился по таймауту; остановите процессы и перезапустите сервер')
                    self.reconcile(db, git, payload)
                except (KeyError, TypeError, ValueError, GitError) as exc:
                    raise sqlite3.DatabaseError('Невозможно безопасно сверить журнал Git') from exc
            self.applied(db, key)

    def reconcile(self, db, git, payload):
        if payload['kind'] == 'create':
            sid = payload['storage_id']
            folder = git.folder(sid)
            row = db.execute('SELECT * FROM repositories WHERE storage_id=?', (sid,)).fetchone()
            if not folder.exists() and not folder.is_symlink() and row is None:
                return
            # Import only the UUID recorded while access was authorized.
            from .doctor import valid_git
            if not valid_git(folder, deep=True):
                raise sqlite3.DatabaseError('Незавершённое создание Git; требуется проверка хранилища')
            if row:
                if row['owner_id'] != payload['owner_id'] or row['name'] != payload['name']:
                    raise sqlite3.DatabaseError('Несовпадение метаданных Git')
                return
            if payload.get('parent_id') is not None:
                # A crash may interrupt fork() immediately before remote.origin removal.
                try:
                    git.run(folder, 'config', '--get-regexp', r'^remote\.origin\.')
                except GitError:
                    pass
                else:
                    git.run(folder, 'config', '--remove-section', 'remote.origin')
            cursor = db.execute(
                'INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?)',
                tuple(payload[k] for k in ('owner_id','name','description','language','visibility','storage_id','created_at','created_at')))
            if payload.get('parent_id') is not None:
                db.execute('INSERT INTO forks VALUES(?,?)', (cursor.lastrowid, payload['parent_id']))
            return
        if payload['kind'] != 'refs':
            raise sqlite3.DatabaseError('Неизвестная операция в журнале Git')
        sid, rid = payload['storage_id'], payload['repo_id']
        repo = db.execute('SELECT storage_id FROM repositories WHERE id=?', (rid,)).fetchone()
        if not repo or repo['storage_id'] != sid:
            raise sqlite3.DatabaseError('Репозиторий операции не найден')
        changed = False
        for ref, old, new in payload['updates']:
            actual = git.raw_ref(sid, ref)
            if actual == new:
                changed |= old != new
            elif actual != old:
                raise sqlite3.DatabaseError('Неоднозначное изменение Git ref; требуется ручная сверка')
        if changed:
            now = payload['time']
            if payload.get('mr_id') is not None:
                mr = db.execute('SELECT * FROM merge_requests WHERE id=? AND repo_id=?',
                                (payload['mr_id'], rid)).fetchone()
                ref, old, new = payload['updates'][0]
                if not mr or mr['target_ref'] != ref or mr['target_oid'] != old:
                    raise sqlite3.DatabaseError('Снимок MR не соответствует журналу')
                if mr['state'] == 'open':
                    db.execute("UPDATE merge_requests SET state='merged',merged_oid=?,updated_at=? WHERE id=?",
                               (new, now, mr['id']))
                elif mr['state'] != 'merged' or mr['merged_oid'] != new:
                    raise sqlite3.DatabaseError('Состояние MR не соответствует журналу')
            db.execute('UPDATE repositories SET updated_at=max(updated_at,?) WHERE id=?', (now, rid))

    def prepare_create(self, db, sid, owner, name, description, language, visibility, now, parent_id=None):
        return self.record(db, dict(kind='create', storage_id=sid, owner_id=owner, name=name,
                                    description=description, language=language, visibility=visibility,
                                    created_at=now, parent_id=parent_id))

    def prepare_refs(self, db, repo, updates, mr_id=None):
        return self.record(db, dict(kind='refs', storage_id=repo['storage_id'], repo_id=repo['id'],
                                    updates=updates, mr_id=mr_id, time=int(time.time())))

    def ref_callback(self, db, repo, mr_id=None):
        keys = []
        def prepare(ref, old, new):
            keys.append(self.prepare_refs(db, repo, [(ref, old, new)], mr_id))
        def finish():
            for key in keys:
                self.applied(db, key)
        return prepare, finish
