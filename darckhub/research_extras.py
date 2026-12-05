"""Метаданные личных черновиков и неизменяемых снимков Research."""
from datetime import date
import hashlib
import re
import time

from . import markdown, research as r
from .access import repository_read_sql
from .collaboration import fail, identifier, value
from .gitstore import GitError, OBJECT_ID, safe_path

FIELDS={
    'question':'Исследовательский вопрос',
    'hypothesis':'Гипотеза',
    'method':'Методика и шаги воспроизведения',
    'environment':'Среда и версии ПО',
    'expected_result':'Ожидаемый результат',
    'observed_result':'Наблюдаемый результат',
    'limitations':'Ограничения',
    'results':'Таблица результатов / измерения',
}
EXP_FIELDS=','.join(FIELDS)
SOURCE_FIELDS='title,author,url,accessed_on,license'
LINK_FIELDS='repo_id,commit_oid,file_path,sha256'
MAX_SOURCES=20
MAX_LINKS=8


def short(form,key,limit,required=False):
    data=value(form,key).strip()
    if len(data)>limit or (required and not data) or any(ord(ch)<32 or ord(ch)==127 for ch in data):
        fail('Проверьте заполнение и длину полей')
    return data


def long(form,key,limit,required=False):
    data=markdown.normalized(value(form,key))
    if (len(data)>limit or (required and not data.strip()) or not markdown.valid_text(data)
            or any((ord(ch)<32 and ch not in '\n\t') or ord(ch)==127 for ch in data)):
        fail(f'Проверьте текст: не более {limit} символов')
    return data


def experiment(db,row,draft=False):
    table='research_draft_experiments' if draft else 'research_experiments'
    where='publication_id=?' if draft else 'publication_id=? AND revision=?'
    args=(row['id'],) if draft else (row['id'],revision_of(row))
    item=db.execute(f'SELECT {EXP_FIELDS} FROM {table} WHERE {where}',args).fetchone()
    return dict(item) if item else {k:'' for k in FIELDS}


def revision_of(row):
    return row['revision'] if 'revision' in row.keys() else row['published_revision']


def sources(db,row,draft=False):
    table='research_draft_sources' if draft else 'research_sources'
    where='publication_id=?' if draft else 'publication_id=? AND revision=?'
    args=(row['id'],) if draft else (row['id'],revision_of(row))
    return db.execute(f'SELECT id,{SOURCE_FIELDS} FROM {table} WHERE {where} ORDER BY id LIMIT ?',(*args,MAX_SOURCES)).fetchall()


def raw_links(db,row,draft=False):
    table='research_draft_git_links' if draft else 'research_git_links'
    where='publication_id=?' if draft else 'publication_id=? AND revision=?'
    args=(row['id'],) if draft else (row['id'],revision_of(row))
    return db.execute(f'SELECT id,{LINK_FIELDS} FROM {table} WHERE {where} ORDER BY id LIMIT ?',(*args,MAX_LINKS)).fetchall()


def audience_sql(row):
    # Нельзя раскрыть закрытый сторонний проект через более широкую область.
    if row['scope']=='personal':
        return '1=1',[]
    if row['scope']=='repository':
        return "((r.visibility='public' AND r.hidden=0) OR r.id=?)",[row['repo_id']]
    return "(r.visibility='public' AND r.hidden=0)",[]


def link_repositories(db,ctx,row,repo_id=None):
    access,args=repository_read_sql(r.uid(ctx))
    audience,params=audience_sql(row)
    where=f' WHERE {access} AND {audience}'
    args=[*args,*params]
    if repo_id is not None:
        where+=' AND r.id=?';args.append(repo_id)
    return db.execute('SELECT r.id,r.name,r.storage_id,u.username FROM repositories r JOIN users u ON u.id=r.owner_id'+where+
                      ' ORDER BY u.username,r.name LIMIT ?',args+[1 if repo_id is not None else 100]).fetchall()


def check_link(db,ctx,git,row,link,verify_file=False,cache=None):
    repos=link_repositories(db,ctx,row,link['repo_id'])
    if not repos:
        return None
    repo=repos[0];oid=link['commit_oid'];key=(repo['id'],oid)
    try:
        if cache is None or key not in cache:
            git.reachable_commit(repo['storage_id'],oid)
            if cache is not None: cache[key]=True
        if verify_file and link['file_path']:
            body=git.read_at(repo['storage_id'],link['file_path'],oid)
            if hashlib.sha256(body.encode('utf-8')).hexdigest()!=link['sha256']:
                return None
    except GitError:
        return None
    return {**dict(link),'repo_owner':repo['username'],'repo_name':repo['name']}


def visible_links(db,ctx,git,row,draft=False):
    if git is None:
        return []
    found=[];cache={}
    for link in raw_links(db,row,draft):
        valid=check_link(db,ctx,git,row,link,verify_file=True,cache=cache)
        if valid is not None:
            found.append(valid)
        elif draft:
            # Только автору черновика: можно убрать связь после отзыва прав,
            # но не раскрывать имя, путь или SHA недоступного репозитория.
            found.append({'id':link['id'],'unavailable':True})
    return found


def update_metadata(db,ctx,git,item,action,form):
    row=r.checked_draft(db,ctx,item,form)
    if action=='experiment':
        data=[long(form,key,4000) for key in FIELDS]
        db.execute('DELETE FROM research_draft_experiments WHERE publication_id=?',(item,))
        if any(x.strip() for x in data):
            db.execute(f'INSERT INTO research_draft_experiments(publication_id,{EXP_FIELDS}) VALUES ({",".join("?" for _ in range(len(data)+1))})',(item,*data))
    elif action=='source-add':
        count=db.execute('SELECT count(*) FROM research_draft_sources WHERE publication_id=?',(item,)).fetchone()[0]
        if count>=MAX_SOURCES: fail('Лимит: 20 источников','409 Conflict')
        title=short(form,'title',160,True);author=short(form,'author',160)
        url=short(form,'url',1024);accessed=short(form,'accessed_on',10);license=short(form,'license',120)
        if url and not markdown.safe_url(url): fail('Допустим адрес http/https без учётных данных')
        if accessed:
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',accessed): raise ValueError
                date.fromisoformat(accessed)
            except ValueError: fail('Некорректная дата доступа')
        db.execute(f'INSERT INTO research_draft_sources(publication_id,{SOURCE_FIELDS}) VALUES (?,?,?,?,?,?)',(item,title,author,url,accessed,license))
    elif action=='git-add':
        count=db.execute('SELECT count(*) FROM research_draft_git_links WHERE publication_id=?',(item,)).fetchone()[0]
        if count>=MAX_LINKS: fail('Лимит: 8 Git-артефактов','409 Conflict')
        repo_id=identifier(value(form,'repo_id'));oid=short(form,'commit_oid',64,True);path=short(form,'file_path',240)
        if not OBJECT_ID.fullmatch(oid) or (path and not safe_path(path)):
            fail('Укажите полный SHA коммита и допустимый путь файла')
        repos=link_repositories(db,ctx,row,repo_id)
        if not repos: fail('Репозиторий недоступен для этой области','404 Not Found')
        repo=repos[0];sha=''
        try:
            git.reachable_commit(repo['storage_id'],oid)
            if path:
                sha=hashlib.sha256(git.read_at(repo['storage_id'],path,oid).encode('utf-8')).hexdigest()
        except GitError:
            fail('Коммит или текстовый файл не найден','404 Not Found')
        if db.execute('SELECT 1 FROM research_draft_git_links WHERE publication_id=? AND repo_id=? AND commit_oid=? AND file_path=?',(item,repo_id,oid,path)).fetchone():
            fail('Артефакт уже связан','409 Conflict')
        db.execute(f'INSERT INTO research_draft_git_links(publication_id,{LINK_FIELDS}) VALUES (?,?,?,?,?)',(item,repo_id,oid,path,sha))
    elif action in ('source-remove','git-remove'):
        table='research_draft_sources' if action=='source-remove' else 'research_draft_git_links'
        if db.execute(f'DELETE FROM {table} WHERE publication_id=? AND id=?',(item,identifier(value(form,'item')))).rowcount!=1:
            fail('Связь не найдена','404 Not Found')
    else:
        fail('Неизвестное действие','404 Not Found')
    r.action_limit(db,ctx)
    if db.execute('UPDATE research_drafts SET version=version+1,updated_at=? WHERE publication_id=? AND version=? AND base_revision IS ?',
                  (int(time.time()),item,row['version'],row['base_revision'])).rowcount!=1:
        fail('Черновик изменился','409 Conflict')


def copy_to_draft(db,item,revision):
    for draft,final,cols in (
        ('research_draft_experiments','research_experiments',EXP_FIELDS),
        ('research_draft_sources','research_sources',SOURCE_FIELDS),
        ('research_draft_git_links','research_git_links',LINK_FIELDS),
    ):
        db.execute(f'INSERT INTO {draft}(publication_id,{cols}) SELECT publication_id,{cols} FROM {final} WHERE publication_id=? AND revision=?',(item,revision))


def validate_for_publish(db,ctx,git,row):
    for table,limit in (('research_draft_sources',MAX_SOURCES),('research_draft_git_links',MAX_LINKS)):
        if db.execute(f'SELECT count(*) FROM {table} WHERE publication_id=?',(row['id'],)).fetchone()[0]>limit:
            fail('Превышен лимит метаданных черновика','409 Conflict')
    links=raw_links(db,row,True)
    if links and git is None:
        fail('Git недоступен для проверки артефактов','409 Conflict')
    cache={}
    for link in links:
        if not check_link(db,ctx,git,row,link,verify_file=True,cache=cache):
            fail('Git-артефакт недоступен: проверьте или удалите связь в метаданных','409 Conflict')


def publish_snapshot(db,item,revision):
    for draft,final,cols in (
        ('research_draft_experiments','research_experiments',EXP_FIELDS),
        ('research_draft_sources','research_sources',SOURCE_FIELDS),
        ('research_draft_git_links','research_git_links',LINK_FIELDS),
    ):
        db.execute(f'INSERT INTO {final}(publication_id,revision,{cols}) SELECT publication_id,?,{cols} FROM {draft} WHERE publication_id=?',(revision,item))


def manifest(db,ctx,git,row):
    # Вызывается только после проверки конкретной ревизии.
    return {
        'publication_id':row['id'],'revision':revision_of(row),'title':row['title'],
        'author':row['author'],'abstract':row['abstract'],'category':row['category'],'kind':row['kind'],
        'license':row['license'],'body':row['body'],
        'body_sha256':hashlib.sha256(row['body'].encode('utf-8')).hexdigest(),
        'tags':r.tags_for(db,row['id'],revision_of(row)),
        'experiment':experiment(db,row),
        'sources':[{key:x[key] for key in SOURCE_FIELDS.split(',')} for x in sources(db,row)],
        'git_artifacts':[{key:x[key] for key in ('repo_owner','repo_name','commit_oid','file_path','sha256')}
                         for x in visible_links(db,ctx,git,row)],
        'provenance':'Авторские данные; цитаты, результаты и лицензии не подтверждены платформой.',
    }
