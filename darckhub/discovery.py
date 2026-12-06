"""Личный каталог: темы принадлежат аккаунту и не публикуются."""
import re
import unicodedata

from .access import can_personalize
from . import search_index

MIGRATION_5 = """
CREATE TABLE personal_repo_topics (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    topic TEXT NOT NULL CHECK(length(topic) BETWEEN 1 AND 24),
    PRIMARY KEY(user_id,repo_id,topic)
);
CREATE INDEX personal_repo_topics_filter ON personal_repo_topics(user_id,topic,repo_id);
"""
TABLES = {'personal_repo_topics'}
PAGE_SIZE = 20
TOPIC = re.compile(r'[^\W_][\w-]{0,23}\Z', re.UNICODE)
ORDERS = {
    'updated': 'r.updated_at DESC, r.id DESC',
    'created': 'r.created_at DESC, r.id DESC',
    'name': 'r.name ASC, u.username ASC, r.id ASC',
    'stars': 'star_count DESC, r.id DESC',
}
# Общий каталог не использует личные темы. Даже публичный проект другого
# пользователя должен иметь явно назначенную роль для попадания сюда.
SCOPE = """r.hidden=0 AND (r.owner_id=? OR EXISTS (
    SELECT 1 FROM repo_members m WHERE m.repo_id=r.id AND m.user_id=?
))"""


def value(params, key, default=''):
    return params.get(key, [default])[0]


def locale(params):
    return 'en' if value(params, 'ui') == 'en' else 'ru'


def normalize_topic(raw):
    topic = unicodedata.normalize('NFKC', raw.strip()).casefold()
    if not TOPIC.fullmatch(topic):
        raise ValueError('topic')
    return topic


def parse_topics(raw):
    if len(raw) > 240:
        raise ValueError('topic')
    parts = [part for part in raw.split(',') if part.strip()]
    if len(parts) > 8:
        raise ValueError('topic')
    return sorted({normalize_topic(part) for part in parts})


def permitted(db, repo, uid):
    return can_personalize(db, repo, uid)


def topics_for(db, repo_id, uid):
    return [r[0] for r in db.execute(
        'SELECT topic FROM personal_repo_topics WHERE user_id=? AND repo_id=? ORDER BY topic',
        (uid, repo_id))]


def replace_topics(db, repo_id, uid, topics):
    # Caller holds an immediate transaction and already checked current access.
    db.execute('DELETE FROM personal_repo_topics WHERE user_id=? AND repo_id=?', (uid, repo_id))
    db.executemany('INSERT INTO personal_repo_topics(user_id,repo_id,topic) VALUES (?,?,?)',
                   [(uid, repo_id, topic) for topic in topics])


def listing(db, uid, query, languages, repo_select):
    q = value(query, 'q')[:120].strip()
    lang = value(query, 'lang')[:50]
    lang = lang if lang in languages else ''
    sort = value(query, 'sort', 'updated')
    sort = sort if sort in ORDERS else 'updated'
    visibility = value(query, 'visibility')
    visibility = visibility if visibility in ('public', 'private') else ''
    role = value(query, 'role')
    role = role if role in ('owner', 'reader', 'contributor') else ''
    raw_topic = value(query, 'topic')[:120]
    try:
        topic = normalize_topic(raw_topic) if raw_topic.strip() else ''
    except ValueError:
        # Fail closed for a malformed topic rather than showing all results.
        topic = raw_topic
        topic_valid = False
    else:
        topic_valid = True
    try:
        page = max(1, min(1000, int(value(query, 'page', '1'))))
    except ValueError:
        page = 1

    scope_params = [uid, uid]
    where = [SCOPE]
    params = scope_params.copy()
    # Literal case-insensitive substring matching; no LIKE wildcards, SQL or FTS syntax.
    for term in q.split():
        predicate,args=search_index.any_fields(db,term,(('repositories','r','name'),('users','u','username'),
                                                         ('repositories','r','description')))
        topic_filter,topic_args=search_index.field(db,term,'personal_repo_topics','t','topic')
        where.append('('+predicate+' OR EXISTS (SELECT 1 FROM personal_repo_topics t WHERE t.user_id=? AND t.repo_id=r.id AND '+topic_filter+'))')
        params.extend([*args,uid,*topic_args])
    if lang:
        where.append('r.language=?')
        params.append(lang)
    if visibility:
        where.append('r.visibility=?')
        params.append(visibility)
    if role == 'owner':
        where.append('r.owner_id=?')
        params.append(uid)
    elif role:
        where.append('r.owner_id<>? AND EXISTS (SELECT 1 FROM repo_members m WHERE m.repo_id=r.id AND m.user_id=? AND m.role=?)')
        params.extend([uid, uid, role])
    if topic:
        where.append('EXISTS (SELECT 1 FROM personal_repo_topics t WHERE t.user_id=? AND t.repo_id=r.id AND t.topic=?)' if topic_valid else '0')
        if topic_valid:
            params.extend([uid, topic])

    predicate = ' AND '.join('('+part+')' for part in where)
    total = db.execute('SELECT count(*) FROM repositories r JOIN users u ON u.id=r.owner_id WHERE '+predicate, params).fetchone()[0]
    page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
    repos = db.execute(repo_select+' WHERE '+predicate+' ORDER BY '+ORDERS[sort]+' LIMIT ? OFFSET ?',
                       params+[PAGE_SIZE, (page-1)*PAGE_SIZE]).fetchall()
    # Facets are computed only within the same current-access scope, never across accounts.
    topic_counts = db.execute('SELECT t.topic,count(*) AS count FROM personal_repo_topics t JOIN repositories r ON r.id=t.repo_id WHERE t.user_id=? AND ('+SCOPE+') GROUP BY t.topic ORDER BY t.topic LIMIT 40',
                              [uid]+scope_params).fetchall()
    language_counts = db.execute('SELECT r.language,count(*) AS count FROM repositories r WHERE '+SCOPE+' GROUP BY r.language ORDER BY r.language',scope_params).fetchall()
    # Fetch labels for at most one page in one query.
    topics = {r['id']: [] for r in repos}
    if topics:
        placeholders = ','.join('?' for _ in topics)
        for row in db.execute('SELECT repo_id,topic FROM personal_repo_topics WHERE user_id=? AND repo_id IN ('+placeholders+') ORDER BY topic', [uid, *topics]):
            topics[row['repo_id']].append(row['topic'])
    available = db.execute('SELECT count(*) FROM repositories r WHERE '+SCOPE,scope_params).fetchone()[0]
    return dict(repos=repos, topics=topics, topic_counts=topic_counts, language_counts=language_counts,
                available=available, total=total, page=page, q=q, lang=lang, sort=sort,
                visibility=visibility, role=role, topic=topic, ui=locale(query))
