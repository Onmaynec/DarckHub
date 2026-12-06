"""Общий слой метаданных репозитория и создания Git-хранилища."""
import time
import uuid

from .access import can_view, role_for

REPO_SELECT = """SELECT r.*, u.username, (SELECT count(*) FROM stars s WHERE s.repo_id=r.id) AS star_count
FROM repositories r JOIN users u ON u.id=r.owner_id"""


def find_repository(db, username, name):
    return db.execute(REPO_SELECT+" WHERE u.username=? AND r.name=?", (username,name)).fetchone()


def visible_repository(db, username, name, user_id):
    repo = find_repository(db, username, name)
    return repo if repo and can_view(repo, role_for(db, repo, user_id)) else None


def create(db, git, journal, owner, name, description, language, visibility, *, parent=None):
    """Транзакцию и проверку полномочий предоставляет вызывающий маршрут."""
    sid = uuid.uuid4().hex
    now = int(time.time())
    key = journal.prepare_create(db, sid, owner['id'], name, description, language, visibility,
                                 now, parent['id'] if parent else None)
    cursor = db.execute(
        'INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) '
        'VALUES(?,?,?,?,?,?,?,?)',
        (owner['id'],name,description,language,visibility,sid,now,now))
    if parent:
        db.execute('INSERT INTO forks VALUES(?,?)', (cursor.lastrowid,parent['id']))
        git.fork(parent['storage_id'], sid)
    else:
        git.init(sid,name,owner['username'])
    journal.applied(db,key)
    return sid
