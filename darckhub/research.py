"""Доменная модель Research: область доступа до фильтров, подсчётов и деталей.

Этапы 01–02: индекс опубликованных снимков, создание карточки черновика,
личное рабочее пространство. Публикация и редактирование ревизий — этап 03.
"""
import re
import time
from datetime import date, datetime, timedelta, timezone

from .access import repository_read_sql, role_for
from .collaboration import fail, field, identifier, value
from .security import consume_attempt

CATEGORIES = {
    'development':'Разработка', 'systems':'Системы и инфраструктура',
    'networks':'Сети и протоколы', 'data':'Данные и базы данных', 'ai':'Искусственный интеллект',
    'security':'Исследования безопасности', 'science':'Наука', 'engineering':'Инженерия',
}
KINDS = {
    'article':'Статья', 'report':'Технический отчёт', 'guide':'Руководство',
    'experiment':'Эксперимент', 'case-study':'Инженерный разбор', 'fix-note':'Разбор исправления',
}
SCOPES = {'public':'Публичная', 'personal':'Личная', 'repository':'По правам репозитория'}
STATES = {'draft':'Черновик','published':'Опубликовано','archived':'Архив'}
PAGE_SIZE = 20

BASE = """ FROM research_publications p
 JOIN users u ON u.id=p.author_id
 LEFT JOIN repositories r ON r.id=p.repo_id
 LEFT JOIN users ru ON ru.id=r.owner_id """
PUBLISHED = BASE + """ JOIN research_revisions v ON v.publication_id=p.id AND v.revision=p.published_revision """
DRAFT = BASE + """ JOIN research_drafts v ON v.publication_id=p.id """
FIELDS = """p.id,p.author_id,p.scope,p.state,p.repo_id,p.published_revision,
 u.username author, r.name repo_name, ru.username repo_owner,
 v.title,v.abstract,v.category,v.kind,v.license"""


def uid(ctx):
    return ctx.user['id'] if ctx.user else None


def require(ctx):
    user_id = uid(ctx)
    if user_id is None:
        fail('Войдите в аккаунт','403 Forbidden')
    return user_id


def accessible_sql(user_id):
    """Доступ к объекту, который уже прошёл проверку состояния/скрытия."""
    repo_where,params = repository_read_sql(user_id)
    if user_id is None:
        return f"(p.scope='public' OR (p.scope='repository' AND ({repo_where})))",params
    return (f"(p.scope='public' OR (p.scope='personal' AND p.author_id=?) OR "
            f"(p.scope='repository' AND ({repo_where})))", [user_id,*params])


def public_sql():
    # Только публичная область, даже если у читателя есть доступ к приватному проекту.
    return "(p.scope='public' OR (p.scope='repository' AND r.visibility='public' AND r.hidden=0))"


def page_number(raw):
    try:
        return max(1,min(1000,int(raw)))
    except ValueError:
        return 1


def date_bound(raw,end=False):
    if not raw:
        return None
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',raw):
        fail('Укажите дату в формате ГГГГ-ММ-ДД')
    try:
        day = date.fromisoformat(raw)
        if end:
            day += timedelta(days=1)
        return int(datetime(day.year,day.month,day.day,tzinfo=timezone.utc).timestamp())
    except (ValueError,OverflowError,OSError):
        fail('Некорректная дата')


def filters(query):
    data = {
        'q':value(query,'q')[:120].strip(), 'category':value(query,'category'),
        'kind':value(query,'kind'), 'author':value(query,'author')[:32].strip().lower(),
        'from':value(query,'from'), 'to':value(query,'to'), 'sort':value(query,'sort','recent'),
    }
    if data['category'] not in CATEGORIES: data['category']=''
    if data['kind'] not in KINDS: data['kind']=''
    if data['sort'] not in ('recent','oldest','title'): data['sort']='recent'
    low,high = date_bound(data['from']),date_bound(data['to'],True)
    if low is not None and high is not None and low>=high:
        fail('Начальная дата должна быть не позже конечной')
    return data,low,high


def listing(db,ctx,tab,query):
    """Один и тот же WHERE для счётчика и строк; LIMIT применяется только после ACL."""
    user_id=uid(ctx)
    if tab not in ('catalog','accessible','mine','drafts','bookmarks'):
        fail('Раздел не найден','404 Not Found')
    if tab!='catalog':
        require(ctx)
    opts,low,high=filters(query)
    draft=tab=='drafts'
    source=DRAFT if draft else PUBLISHED
    timestamp='v.updated_at' if draft else 'v.created_at'
    clauses=['p.hidden=0']
    params=[]
    if tab=='catalog':
        clauses.extend(("p.state='published'",public_sql()))
    else:
        access,args=accessible_sql(user_id)
        clauses.append(access);params.extend(args)
        if tab=='accessible':
            clauses.append("p.state='published'")
        elif tab=='mine':
            clauses.extend(("p.author_id=?","p.state IN ('published','archived')"));params.append(user_id)
        elif tab=='drafts':
            clauses.append('p.author_id=?');params.append(user_id)
        elif tab=='bookmarks':
            clauses.extend(("p.state='published'","EXISTS(SELECT 1 FROM research_bookmarks b WHERE b.publication_id=p.id AND b.owner_id=?)"));params.append(user_id)
    if opts['q']:
        match=opts['q'].casefold()
        clauses.append("(instr(dh_casefold(v.title),?)>0 OR instr(dh_casefold(v.abstract),?)>0 OR instr(dh_casefold(u.username),?)>0)")
        params.extend([match]*3)
    if opts['category']: clauses.append('v.category=?');params.append(opts['category'])
    if opts['kind']: clauses.append('v.kind=?');params.append(opts['kind'])
    if opts['author']: clauses.append('u.username=?');params.append(opts['author'])
    if low is not None: clauses.append(timestamp+'>=?');params.append(low)
    if high is not None: clauses.append(timestamp+'<?');params.append(high)
    where=' WHERE '+' AND '.join(clauses)
    count=db.execute('SELECT count(*)'+source+where,params).fetchone()[0]
    page=page_number(value(query,'page','1'))
    order={'recent':timestamp+' DESC,p.id DESC','oldest':timestamp+' ASC,p.id ASC','title':'dh_casefold(v.title),p.id'}[opts['sort']]
    rows=db.execute('SELECT '+FIELDS+f',{timestamp} display_at'+source+where+' ORDER BY '+order+' LIMIT ? OFFSET ?',
                    params+[PAGE_SIZE,(page-1)*PAGE_SIZE]).fetchall()
    return rows,count,page,opts


def published_detail(db,ctx,item):
    user_id=uid(ctx)
    access,args=accessible_sql(user_id)
    # Архив — исключительно автору. Прежняя публичность не даёт доступ к архиву.
    row=db.execute('SELECT '+FIELDS+',v.body,v.created_at display_at'+PUBLISHED+
                   " WHERE p.id=? AND p.hidden=0 AND (p.state='published' OR (p.state='archived' AND p.author_id=?)) AND "+access,
                   [item,user_id,*args]).fetchone()
    if not row:
        fail('Материал не найден','404 Not Found')
    return row


def draft_detail(db,ctx,item):
    user_id=uid(ctx)
    if user_id is None:
        fail('Материал не найден','404 Not Found')
    access,args=accessible_sql(user_id)
    row=db.execute('SELECT '+FIELDS+',v.body,v.version,v.updated_at display_at'+DRAFT+
                   ' WHERE p.id=? AND p.hidden=0 AND p.author_id=? AND '+access,
                   [item,user_id,*args]).fetchone()
    if not row:
        fail('Материал не найден','404 Not Found')
    return row


def writable_repositories(db,user_id):
    # Создание репозиторного исследовательского объекта — владельцу/участнику,
    # не читателю; скрытые проекты видит только их владелец.
    return db.execute("""SELECT r.id,r.name,u.username FROM repositories r JOIN users u ON u.id=r.owner_id
        WHERE r.owner_id=? OR (r.hidden=0 AND EXISTS(SELECT 1 FROM repo_members m
          WHERE m.repo_id=r.id AND m.user_id=? AND m.role='contributor'))
        ORDER BY u.username,r.name LIMIT 100""",(user_id,user_id)).fetchall()


def create_draft(db,ctx,form):
    user_id=require(ctx)
    kind=value(form,'kind');category=value(form,'category');scope=value(form,'scope')
    if kind not in KINDS or category not in CATEGORIES or scope not in SCOPES:
        fail('Проверьте тип, категорию и область доступа')
    repo_id=None
    raw_repo=value(form,'repo_id')
    if scope=='repository':
        repo_id=identifier(raw_repo)
        repo=db.execute('SELECT * FROM repositories WHERE id=?',(repo_id,)).fetchone()
        if not repo or role_for(db,repo,user_id) not in ('owner','contributor'):
            fail('Репозиторий не найден или недоступен для записи','404 Not Found')
    elif raw_repo:
        fail('Для личной или публичной работы не выбирайте репозиторий')
    title=field(form,'title',120);abstract=field(form,'abstract',600,False)
    if db.execute('SELECT count(*) FROM research_publications WHERE author_id=?',(user_id,)).fetchone()[0]>=500:
        fail('Лимит: 500 исследовательских работ','409 Conflict')
    if not consume_attempt(db,f'research:{user_id}',60,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')
    now=int(time.time())
    item=db.execute("INSERT INTO research_publications(author_id,scope,repo_id,created_at,updated_at) VALUES (?,?,?,?,?)",
                    (user_id,scope,repo_id,now,now)).lastrowid
    db.execute('INSERT INTO research_drafts(publication_id,title,abstract,category,kind,updated_at) VALUES (?,?,?,?,?,?)',
               (item,title,abstract,category,kind,now))
    return item


def is_bookmarked(db,user_id,item):
    return bool(user_id is not None and db.execute('SELECT 1 FROM research_bookmarks WHERE owner_id=? AND publication_id=?',(user_id,item)).fetchone())


def set_bookmark(db,ctx,item,enabled):
    user_id=require(ctx)
    if enabled=='no':
        # Снять собственную закладку можно даже после отзыва доступа.
        db.execute('DELETE FROM research_bookmarks WHERE owner_id=? AND publication_id=?',(user_id,item))
        return
    if enabled!='yes': fail('Некорректное действие')
    row=published_detail(db,ctx,item)
    if row['state']!='published': fail('Материал не опубликован','409 Conflict')
    if not is_bookmarked(db,user_id,item) and db.execute('SELECT count(*) FROM research_bookmarks WHERE owner_id=?',(user_id,)).fetchone()[0]>=500:
        fail('Лимит: 500 закладок','409 Conflict')
    db.execute('INSERT OR IGNORE INTO research_bookmarks(owner_id,publication_id,created_at) VALUES (?,?,?)',
               (user_id,item,int(time.time())))


def personal_notes(db,ctx,query):
    user_id=require(ctx)
    page=page_number(value(query,'page','1'))
    where=" WHERE n.owner_id=? AND n.archived=0"
    params=[user_id]
    q=value(query,'q')[:120].strip()
    if q:
        where+=" AND instr(dh_casefold(n.title),?)>0";params.append(q.casefold())
    total=db.execute('SELECT count(*) FROM research_notes n'+where,params).fetchone()[0]
    rows=db.execute('''SELECT n.id,n.title,n.updated_at,f.name folder FROM research_notes n
        LEFT JOIN research_note_folders f ON f.id=n.folder_id AND f.owner_id=n.owner_id'''+where+
        ' ORDER BY n.updated_at DESC,n.id DESC LIMIT ? OFFSET ?',params+[PAGE_SIZE,(page-1)*PAGE_SIZE]).fetchall()
    return rows,total,page,q


def note_detail(db,ctx,item):
    user_id=uid(ctx)
    row=db.execute('SELECT id,title,body,updated_at,archived FROM research_notes WHERE id=? AND owner_id=?',(item,user_id)).fetchone()
    if not row: fail('Заметка не найдена','404 Not Found')
    return row
