"""Личный план приёмки проекта. Не создаёт Git-теги и не публикует артефакты."""
import re
import time

from .gitstore import OBJECT_ID

TABLES = {'developer_release_drafts'}
MIGRATION_6 = """
CREATE TABLE developer_release_drafts (
    repo_id INTEGER PRIMARY KEY REFERENCES repositories(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision>=1),
    label TEXT NOT NULL CHECK(length(label) BETWEEN 1 AND 32),
    commit_oid TEXT NOT NULL CHECK(length(commit_oid) IN (40,64)),
    notes TEXT NOT NULL CHECK(length(notes)<=2000),
    checks INTEGER NOT NULL CHECK(checks BETWEEN 0 AND 15),
    updated_at INTEGER NOT NULL
);
"""
LABEL = re.compile(r'v?(?:0|[1-9][0-9]{0,7})\.(?:0|[1-9][0-9]{0,7})\.(?:0|[1-9][0-9]{0,7})(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,19})?\Z')
CHECKS = (
    ('review', 'Изменения просмотрены'),
    ('tests', 'Тесты выполнены и результаты проверены'),
    ('docs', 'Документация и совместимость проверены'),
    ('license', 'Лицензии, зависимости и риски проверены'),
)
DOCS = {
    'readme': ('README', 'README.md', 'README.rst', 'README.txt'),
    'license': ('LICENSE', 'LICENSE.md', 'LICENSE.txt', 'COPYING'),
    'changelog': ('CHANGELOG', 'CHANGELOG.md', 'CHANGELOG.rst', 'CHANGES.md'),
}


def permitted(repo, uid):
    return repo is not None and not repo['hidden'] and repo['owner_id'] == uid


def value(form, key, default=''):
    return form.get(key, [default])[0]


def draft_for(db, repo_id):
    return db.execute('SELECT * FROM developer_release_drafts WHERE repo_id=?',(repo_id,)).fetchone()


def inspect(git, repo):
    """Только фиксированный список имён корневых файлов; ничего не читаем и не запускаем."""
    sid = repo['storage_id']
    oid = git.resolve(sid)
    targets = [name for names in DOCS.values() for name in names]
    raw = git.run(git.folder(sid), 'ls-tree', '-z', oid, '--', *targets)
    present = set()
    for entry in raw.split(b'\0'):
        if not entry:
            continue
        meta, name = entry.split(b'\t', 1)
        mode, kind, _ = meta.split()
        if mode in (b'100644', b'100755') and kind == b'blob':
            present.add(name.decode('ascii', 'replace'))
    return {'main_commit': oid, 'documents': {key: any(name in present for name in names) for key, names in DOCS.items()}}


def progress(draft, current):
    if not draft:
        return {'state':'not_started','completed':0,'total':len(CHECKS)}
    done = int(draft['checks']).bit_count()
    if draft['commit_oid'] != current['main_commit']:
        state = 'stale'
    elif done == len(CHECKS) and all(current['documents'].values()):
        state = 'checklist_complete'
    else:
        state = 'in_progress'
    return {'state':state,'completed':done,'total':len(CHECKS)}


def manifest(repo, draft, current):
    # Explicit allowlist; no storage IDs, notes, session data, code, paths or account credentials.
    return {
        'schema':'darckhub.project-readiness.v1',
        'project': {'owner':repo['username'],'name':repo['name'],'language':repo['language'],'visibility':repo['visibility']},
        'main_commit': current['main_commit'],
        'documents': current['documents'],
        'draft': {'label':draft['label'],'revision':draft['revision'],'commit':draft['commit_oid']} if draft else None,
        'checklist': progress(draft,current),
        'local_only':True,
    }


class PlanError(Exception):
    def __init__(self,status,message):
        super().__init__(message)
        self.status=status
        self.message=message


def save(db, repo, draft, current, form):
    """Caller holds BEGIN IMMEDIATE. Save is CAS; updating a stale plan clears prior checks."""
    raw_revision=value(form,'revision')
    if not re.fullmatch(r'[0-9]{1,15}',raw_revision):
        raise PlanError('400 Bad Request','Некорректная версия черновика.')
    revision=int(raw_revision)
    if revision != (draft['revision'] if draft else 0):
        raise PlanError('409 Conflict','Черновик уже изменён. Откройте свежую версию.')
    head=value(form,'head')
    if not OBJECT_ID.fullmatch(head):
        raise PlanError('400 Bad Request','Некорректный SHA.')
    if head != current['main_commit']:
        raise PlanError('409 Conflict','Ветка main изменилась. Откройте свежую версию.')
    operation=value(form,'operation')
    if operation=='refresh':
        if not draft or draft['commit_oid']==head:
            raise PlanError('409 Conflict','Черновик уже привязан к текущей ревизии или отсутствует.')
        label,notes,checks=draft['label'],draft['notes'],0
    elif operation=='save':
        if draft and draft['commit_oid'] != head:
            raise PlanError('409 Conflict','Сначала обновите закреплённую ревизию; старые отметки будут сброшены.')
        label=value(form,'label').strip()
        notes=value(form,'notes').replace('\r\n','\n').replace('\r','\n')
        if len(label)>32 or not LABEL.fullmatch(label):
            raise PlanError('400 Bad Request','Укажите версию вида v1.2.3 или 1.2.3-rc.1 (до 32 символов).')
        if len(notes)>2000 or any(ord(ch)<32 and ch not in '\n\t' or ord(ch)==127 for ch in notes):
            raise PlanError('400 Bad Request','Заметки: до 2000 символов, без управляющих символов.')
        checks=0
        for bit,(name,_) in enumerate(CHECKS):
            flag=form.get('check_'+name,[])
            if flag not in ([],['1']):
                raise PlanError('400 Bad Request','Некорректная отметка чек-листа.')
            if flag:
                checks|=1<<bit
    else:
        raise PlanError('400 Bad Request','Неизвестная операция.')

    now=int(time.time())
    if draft:
        changed=db.execute('''UPDATE developer_release_drafts SET revision=revision+1,label=?,commit_oid=?,notes=?,checks=?,updated_at=?
                              WHERE repo_id=? AND revision=?''',
                           (label,head,notes,checks,now,repo['id'],revision)).rowcount
        if changed != 1:
            raise PlanError('409 Conflict','Черновик уже изменён.')
    else:
        db.execute('INSERT INTO developer_release_drafts(repo_id,revision,label,commit_oid,notes,checks,updated_at) VALUES (?,1,?,?,?,?,?)',
                   (repo['id'],label,head,notes,checks,now))
