"""Хранение метаданных и сессий; данные Git находятся отдельно."""
import contextlib
import sqlite3
import time
from pathlib import Path

from . import research_schema, account_security, discovery, developer, secrets_store, search_index
from .security import consume_attempt
from .journal import Journal

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL, recovery_hash TEXT NOT NULL,
    admin INTEGER NOT NULL DEFAULT 0, bio TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    csrf TEXT NOT NULL, expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS repositories (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL, description TEXT NOT NULL, language TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
    storage_id TEXT NOT NULL UNIQUE, hidden INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    UNIQUE(owner_id,name)
);
CREATE TABLE IF NOT EXISTS git_tokens (
    id INTEGER PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
    repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('read','write')),
    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS git_token_repo ON git_tokens(repo_id,user_id);
CREATE TABLE IF NOT EXISTS repo_members (
    repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('reader','contributor')),
    created_at INTEGER NOT NULL, PRIMARY KEY(repo_id,user_id)
);
CREATE INDEX IF NOT EXISTS repo_member_user ON repo_members(user_id,repo_id);
CREATE TABLE IF NOT EXISTS forks (
    repo_id INTEGER PRIMARY KEY REFERENCES repositories(id) ON DELETE CASCADE,
    parent_repo_id INTEGER NOT NULL REFERENCES repositories(id)
);
CREATE INDEX IF NOT EXISTS forks_parent ON forks(parent_repo_id);
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY, repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id), title TEXT NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','closed')),
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS issues_repo ON issues(repo_id,state,id);
CREATE TABLE IF NOT EXISTS issue_comments (
    id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS issue_comments_parent ON issue_comments(issue_id,id);
CREATE TABLE IF NOT EXISTS merge_requests (
    id INTEGER PRIMARY KEY, repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id), source_repo_id INTEGER NOT NULL REFERENCES repositories(id),
    source_ref TEXT NOT NULL, target_ref TEXT NOT NULL, source_oid TEXT NOT NULL, target_oid TEXT NOT NULL,
    title TEXT NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','closed','merged')),
    merged_oid TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS merge_requests_repo ON merge_requests(repo_id,state,id);
CREATE TABLE IF NOT EXISTS merge_comments (
    id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES merge_requests(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS merge_comments_parent ON merge_comments(request_id,id);
CREATE TABLE IF NOT EXISTS stars (
    user_id INTEGER NOT NULL REFERENCES users(id),
    repo_id INTEGER NOT NULL REFERENCES repositories(id), PRIMARY KEY(user_id,repo_id)
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY, reporter_id INTEGER NOT NULL REFERENCES users(id),
    repo_id INTEGER NOT NULL REFERENCES repositories(id), reason TEXT NOT NULL,
    created_at INTEGER NOT NULL, resolved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS moderation (
    id INTEGER PRIMARY KEY, admin_id INTEGER NOT NULL REFERENCES users(id),
    repo_id INTEGER NOT NULL REFERENCES repositories(id),
    action TEXT NOT NULL, reason TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS follows (
    follower_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    followed_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL, PRIMARY KEY(follower_id,followed_id),
    CHECK(follower_id<>followed_id)
);
CREATE INDEX IF NOT EXISTS follows_target ON follows(followed_id);
CREATE TABLE IF NOT EXISTS community_threads (
    id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES users(id),
    category TEXT NOT NULL CHECK(category IN ('development','help','ideas','research')),
    title TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','closed')),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS community_threads_list ON community_threads(hidden,category,updated_at DESC);
CREATE TABLE IF NOT EXISTS community_comments (
    id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL REFERENCES community_threads(id) ON DELETE CASCADE,
    author_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)), created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS community_comments_thread ON community_comments(thread_id,id);
CREATE TABLE IF NOT EXISTS organizations (
    id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, description TEXT NOT NULL,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
    hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)),
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS org_members (
    org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('manager','member')), created_at INTEGER NOT NULL,
    PRIMARY KEY(org_id,user_id)
);
CREATE INDEX IF NOT EXISTS org_members_user ON org_members(user_id,org_id);
CREATE TABLE IF NOT EXISTS org_invites (
    org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL, PRIMARY KEY(org_id,user_id)
);
CREATE INDEX IF NOT EXISTS org_invites_user ON org_invites(user_id,org_id);
CREATE TABLE IF NOT EXISTS org_teams (
    id INTEGER PRIMARY KEY, org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL, description TEXT NOT NULL, created_at INTEGER NOT NULL,
    UNIQUE(org_id,name), UNIQUE(org_id,id)
);
CREATE TABLE IF NOT EXISTS org_team_members (
    org_id INTEGER NOT NULL, team_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    PRIMARY KEY(org_id,team_id,user_id),
    FOREIGN KEY(org_id,team_id) REFERENCES org_teams(org_id,id) ON DELETE CASCADE,
    FOREIGN KEY(org_id,user_id) REFERENCES org_members(org_id,user_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS org_projects (
    org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    PRIMARY KEY(org_id,repo_id)
);
CREATE TABLE IF NOT EXISTS community_reports (
    id INTEGER PRIMARY KEY, reporter_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('thread','comment','org')), target_id INTEGER NOT NULL,
    reason TEXT NOT NULL, created_at INTEGER NOT NULL, resolved INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS community_report_pending ON community_reports(reporter_id,kind,target_id) WHERE resolved=0;
CREATE INDEX IF NOT EXISTS community_report_queue ON community_reports(resolved,id);
CREATE TABLE IF NOT EXISTS community_moderation (
    id INTEGER PRIMARY KEY, admin_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('thread','comment','org')), target_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('hide','resolve','restore')), reason TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    subject TEXT PRIMARY KEY, count INTEGER NOT NULL, window_start INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS repo_updated ON repositories(updated_at DESC);
CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires_at);
"""


def execute_schema(db, script):
    """DDL без неявного COMMIT, который выполняет sqlite3.executescript."""
    statement = ''
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ''
    if statement.strip():
        raise sqlite3.DatabaseError('Незавершённая команда миграции')


def migrations():
    return {1: research_schema.SCHEMA, 2: research_schema.MIGRATION_2,
            3: research_schema.MIGRATION_3, 4: account_security.MIGRATION_4,
            5: discovery.MIGRATION_5, 6: developer.MIGRATION_6, 7: secrets_store.MIGRATION_7}


def schema_objects(db):
    # SQLite stores DDL for explicit objects, including constraints and trigger bodies.
    return {(kind, name): ' '.join(sql.split()) for kind, name, sql in db.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND "
        "type IN ('table','index','trigger') AND name NOT LIKE 'sqlite_%'")}


def schema_errors(db, version=research_schema.SCHEMA_VERSION):
    """Compare with the schema produced by the official migration chain, in memory."""
    with contextlib.closing(sqlite3.connect(':memory:')) as expected:
        execute_schema(expected, SCHEMA)
        chain = migrations()
        for target in range(1, version + 1):
            execute_schema(expected, chain[target])
        required = schema_objects(expected)
    actual = schema_objects(db)
    return [f'{kind}:{name}' for (kind, name), ddl in sorted(required.items())
            if actual.get((kind, name)) != ddl]


class Connection(sqlite3.Connection):
    """Track rate-budget mutations so a failed business transaction cannot undo them."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.attempts_to_preserve = []
        self.after_commit = []
        self.secret_box = None

    def remember_attempt(self, subject, limit, window):
        self.attempts_to_preserve.append((subject, limit, window))

    def preserve_attempts(self):
        pending, self.attempts_to_preserve = self.attempts_to_preserve, []
        if pending:
            with self:
                self.execute('BEGIN IMMEDIATE')
                for subject, limit, window in pending:
                    consume_attempt(self, subject, limit, window, remember=False)


class Storage:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.repo_root = self.path / "repositories"
        self.repo_root.mkdir(mode=0o700, exist_ok=True)
        self.secret_box = None
        self.fts_enabled = False
        with self.connect() as db:
            # Один lock и одна транзакция: при ошибке не остаётся половины миграции.
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version > research_schema.SCHEMA_VERSION or version < 0:
                raise sqlite3.DatabaseError('Версия схемы не поддерживается; не изменяйте базу')
            # v0.1–0.4 used user_version=0. Only those databases (or new ones)
            # may receive missing baseline tables. A versioned schema must be intact.
            if version == 0:
                execute_schema(db, SCHEMA)
            elif schema_errors(db, version):
                raise sqlite3.DatabaseError('Повреждена обязательная схема; восстановите резервную копию')
            chain = migrations()
            for target in range(version+1, research_schema.SCHEMA_VERSION+1):
                if target not in chain:
                    raise sqlite3.DatabaseError('Отсутствует обязательная миграция')
                execute_schema(db, chain[target])
                db.execute(f'PRAGMA user_version={target}')
            if schema_errors(db):
                raise sqlite3.DatabaseError('Не найдена обязательная схема; восстановите резервную копию')
            self.secret_box = secrets_store.setup(self.path, db, migrating=version<7)
            self.journal = Journal(self.path, create=version<7)
            self.fts_enabled = search_index.setup(db)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path / "darckhub.sqlite3", timeout=10, factory=Connection)
        db.row_factory = sqlite3.Row
        db.secret_box = self.secret_box
        db.fts_enabled = self.fts_enabled
        db.create_function("dh_casefold",1,lambda text: text.casefold() if text else "",deterministic=True)
        db.execute("PRAGMA foreign_keys=ON")
        try:
            try:
                with db:
                    yield db
            except Exception:
                db.preserve_attempts()
                raise
            else:
                # Commit SQLite уже завершён; не удаляем намерение до него.
                for callback in db.after_commit:
                    try:
                        callback()
                    except sqlite3.Error:
                        # Повторный запуск удалит запись по маркеру применения.
                        pass
        finally:
            db.close()

    def cleanup(self):
        with self.connect() as db:
            now = int(time.time())
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM account_totp_pending WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM git_tokens WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM attempts WHERE window_start < ?", (now - 86400,))
            db.execute("DELETE FROM org_invites WHERE created_at <= ?", (now - 14 * 86400,))
