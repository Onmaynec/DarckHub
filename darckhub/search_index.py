"""Опциональный производный индекс FTS5. Результат всегда проверяется SQL/ACL."""
import os
import sqlite3

# Only constant identifiers reach SQL. Store normalized columns separately:
# phrases may not match across field boundaries.
FIELDS = {
    'repositories': ('name','description'),
    'users': ('username',),
    'research_drafts': ('title','abstract','body'),
    'research_draft_tags': ('tag',),
    'research_revisions': ('title','abstract','body'),
    'research_wiki_revisions': ('title','body'),
    'research_wiki_pages': ('slug',),
    'research_snippet_revisions': ('title','description','code'),
    'research_notes': ('title','body'),
    'research_note_folders': ('name',),
    'research_revision_tags': ('tag',),
    'research_snippet_revision_tags': ('tag',),
    'research_note_tags': ('tag',),
    'personal_repo_topics': ('topic',),
}


def name(table):
    return 'dh_fts_'+table


def drop_triggers(db):
    for table in FIELDS:
        for suffix in ('ai','au','ad'):
            db.execute(f'DROP TRIGGER IF EXISTS {name(table)}_{suffix}')


def setup(db):
    """Build once on startup under the migration lock; DML maintains the copy."""
    drop_triggers(db)
    if os.environ.get('DARCKHUB_DISABLE_FTS') == '1':
        return False
    try:
        db.execute("CREATE VIRTUAL TABLE temp.dh_fts_probe USING fts5(value, tokenize='trigram case_sensitive 1')")
        db.execute('DROP TABLE temp.dh_fts_probe')
    except sqlite3.OperationalError as exc:
        # Some system SQLite builds omit FTS5/trigram. Other problems must fail closed.
        if not any(x in str(exc).lower() for x in ('no such module','no such tokenizer','error in tokenizer')):
            raise
        return False
    for table, fields in FIELDS.items():
        index = name(table)
        columns = ','.join(fields)
        normalize = lambda prefix: ','.join(f"replace(dh_casefold({prefix}{col}),char(0),' ')" for col in fields)
        db.execute(f'DROP TABLE IF EXISTS {index}')
        db.execute(f"CREATE VIRTUAL TABLE {index} USING fts5({columns}, tokenize='trigram case_sensitive 1')")
        db.execute(f'INSERT INTO {index}(rowid,{columns}) SELECT rowid,{normalize("")} FROM {table}')
        insert = f'INSERT INTO {index}(rowid,{columns}) VALUES(new.rowid,{normalize("new.")});'
        delete = f'DELETE FROM {index} WHERE rowid=old.rowid;'
        for suffix,action,sql in (('ai','INSERT',insert),('au','UPDATE OF '+columns,delete+insert),('ad','DELETE',delete)):
            db.execute(f'CREATE TRIGGER {index}_{suffix} AFTER {action} ON {table} BEGIN {sql} END')
    return True


def phrase(term):
    term = term.casefold()
    return '"' + term.replace('"','""') + '"'


def possible(db, term):
    return getattr(db,'fts_enabled',False) and len(term.casefold())>=3 and '\0' not in term


def field(db, term, table, alias, column):
    """Use FTS as candidate filter, never as the authority for exact text."""
    folded = term.casefold()
    exact = f'instr(dh_casefold({alias}.{column}),?)>0'
    if not possible(db,term):
        return exact,[folded]
    assert column in FIELDS[table]
    return (f'({alias}.rowid IN (SELECT rowid FROM {name(table)} WHERE {column} MATCH ?) AND {exact})',
            [phrase(term),folded])


def any_fields(db, term, fields):
    clauses, params = [], []
    for table,alias,column in fields:
        sql,args = field(db,term,table,alias,column)
        clauses.append(sql)
        params.extend(args)
    return '('+' OR '.join(clauses)+')',params


def repo_candidate(db, term):
    # A UNION of rowids rather than an OR across joined tables; selective terms
    # permit primary-key lookups. Exact instr checks remain at call sites.
    if not possible(db, term):
        return '',[]
    p = phrase(term)
    # A broad term can be slower with a posting list + exact checks.
    # Limit the probe: duplicates only cause a conservative scan fallback.
    broad = db.execute("""SELECT count(*) FROM (
        SELECT rowid FROM dh_fts_repositories WHERE dh_fts_repositories MATCH ?
        UNION ALL SELECT r2.id FROM repositories r2 WHERE r2.owner_id IN (
            SELECT rowid FROM dh_fts_users WHERE dh_fts_users MATCH ?) LIMIT 2001)""",(p,p)).fetchone()[0]
    if broad>2000:
        return '',[]
    return (''' AND r.id IN (
        SELECT rowid FROM dh_fts_repositories WHERE dh_fts_repositories MATCH ?
        UNION SELECT r2.id FROM repositories r2 WHERE r2.owner_id IN (
            SELECT rowid FROM dh_fts_users WHERE dh_fts_users MATCH ?))''',[p,p])
