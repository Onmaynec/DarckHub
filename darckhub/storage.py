"""Хранение метаданных и сессий; данные Git находятся отдельно."""
import contextlib
import sqlite3
import time
from pathlib import Path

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
CREATE TABLE IF NOT EXISTS attempts (
    subject TEXT PRIMARY KEY, count INTEGER NOT NULL, window_start INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS repo_updated ON repositories(updated_at DESC);
CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires_at);
"""


class Storage:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.repo_root = self.path / "repositories"
        self.repo_root.mkdir(mode=0o700, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path / "darckhub.sqlite3", timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def cleanup(self):
        with self.connect() as db:
            now = int(time.time())
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM git_tokens WHERE expires_at <= ?", (now,))
            db.execute("DELETE FROM attempts WHERE window_start < ?", (now - 86400,))
