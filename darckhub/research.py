"""Доменная модель Research: область доступа до фильтров, подсчётов и деталей.

Индекс опубликованных снимков, личные черновики, редактор и история ревизий.
"""
import re
import time
from datetime import date, datetime, timedelta, timezone

from . import search_index
from .access import repository_read_sql, role_for, can_contribute
from .collaboration import CollaborationError, fail, field, identifier, value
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


def search_value(query,key,limit):
    raw=value(query,key)
    if len(raw)>limit or any(ord(ch)<32 or ord(ch)==127 for ch in raw):
        fail('Некорректный или слишком длинный параметр поиска')
    return raw.strip()


def filters(query):
    data = {
        'q':search_value(query,'q',120), 'category':value(query,'category'),
        'kind':value(query,'kind'), 'author':search_value(query,'author',32).lower(),
        'tag':search_value(query,'tag',32).casefold(),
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
    tag_select=('SELECT 1 FROM research_draft_tags t WHERE t.publication_id=p.id' if draft else
                'SELECT 1 FROM research_revision_tags t WHERE t.publication_id=p.id AND t.revision=p.published_revision')
    if opts['q']:
        table='research_drafts' if draft else 'research_revisions'
        match,args=search_index.any_fields(db,opts['q'],[(table,'v',c) for c in ('title','abstract','body')]+[('users','u','username')])
        tag,args2=search_index.field(db,opts['q'],'research_draft_tags' if draft else 'research_revision_tags','t','tag')
        clauses.append('('+match+' OR EXISTS('+tag_select+' AND '+tag+'))')
        params.extend(args+args2)
    if opts['tag']:
        clauses.append('EXISTS('+tag_select+' AND t.tag=?)');params.append(opts['tag'])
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
    row=db.execute('SELECT '+FIELDS+',v.body,v.version,v.base_revision,v.updated_at display_at'+DRAFT+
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
        if not repo or not can_contribute(role_for(db,repo,user_id)):
            fail('Репозиторий не найден или недоступен для записи','404 Not Found')
    elif raw_repo:
        fail('Для личной или публичной работы не выбирайте репозиторий')
    title=field(form,'title',120);abstract=field(form,'abstract',600,False)
    if any(ord(ch)<32 and ch not in '\n\t' or ord(ch)==127 for ch in title+abstract):
        fail('Недопустимый управляющий символ')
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


# Publication Engine. Все операции записи вызываются в BEGIN IMMEDIATE;
# read routes используют единый снимок SQLite для проверки области и чтения.
MAX_REVISIONS=100


def may_edit(db,ctx,row):
    if uid(ctx)!=row['author_id']:
        return False
    if row['scope']!='repository':
        return True
    repo=db.execute('SELECT * FROM repositories WHERE id=?',(row['repo_id'],)).fetchone()
    return bool(repo and can_contribute(role_for(db,repo,uid(ctx))))


def require_edit(db,ctx,row):
    if not may_edit(db,ctx,row):
        fail('Материал не найден или недоступен для записи','404 Not Found')


def action_limit(db,ctx):
    if not consume_attempt(db,f'research-edit:{require(ctx)}',120,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')


def expected(form,key,allow_zero=False):
    raw=value(form,key)
    if not raw.isascii() or not raw.isdigit() or not 1<=len(raw)<=12:
        fail('Некорректная версия')
    number=int(raw)
    if number==0 and not allow_zero:
        fail('Некорректная версия')
    return number


def checked_draft(db,ctx,item,form):
    try:
        row=draft_detail(db,ctx,item)
    except CollaborationError as exc:
        if exc.status!='404 Not Found':
            raise
        # Повторный POST после публикации: только автору с актуальными
        # правами показываем конфликт, остальным по-прежнему 404.
        current=published_detail(db,ctx,item)
        require_edit(db,ctx,current)
        fail('Черновик уже опубликован или отсутствует','409 Conflict')
    require_edit(db,ctx,row)
    if (expected(form,'version')!=row['version'] or
        expected(form,'base_revision',True)!=(row['base_revision'] or 0) or
        row['base_revision']!=row['published_revision']):
        fail('Черновик изменился. Откройте актуальную версию, чтобы не потерять изменения.','409 Conflict')
    return row


def tags_for(db,item,revision=None):
    if revision is None:
        rows=db.execute('SELECT tag FROM research_draft_tags WHERE publication_id=? ORDER BY tag LIMIT 12',(item,))
    else:
        rows=db.execute('SELECT tag FROM research_revision_tags WHERE publication_id=? AND revision=? ORDER BY tag LIMIT 12',(item,revision))
    return [row['tag'] for row in rows]


def editor_fields(form):
    from . import markdown
    data={name:field(form,name,limit,required) for name,limit,required in (
        ('title',120,True),('abstract',600,False),('license',120,False))}
    data.update(category=value(form,'category'),kind=value(form,'kind'),body=markdown.normalized(value(form,'body')))
    if data['category'] not in CATEGORIES or data['kind'] not in KINDS:
        fail('Проверьте тип и категорию')
    if not markdown.valid_text(data['body']):
        fail('Текст: до 64 КиБ UTF-8, 4096 строк, до 4096 символов в строке','413 Payload Too Large')
    if any(ord(ch)<32 and ch not in '\n\t' or ord(ch)==127 for name in ('title','abstract','license','body') for ch in data[name]):
        fail('Недопустимый управляющий символ')
    raw=value(form,'tags')
    if len(raw)>512:
        fail('Теги: максимум 12, до 32 символов каждый')
    tags=sorted({tag.strip().casefold() for tag in raw.split(',') if tag.strip()})
    if len(tags)>12 or any(len(tag)>32 or any(ord(ch)<32 or ord(ch)==127 for ch in tag) for tag in tags):
        fail('Теги: максимум 12, до 32 символов каждый')
    return data,tags


def edit_draft(db,ctx,item,form,save):
    row=checked_draft(db,ctx,item,form)
    data,tags=editor_fields(form)
    action_limit(db,ctx)
    if not save:
        return {**dict(row),**data},tags
    now=int(time.time())
    updated=db.execute("""UPDATE research_drafts SET title=?,abstract=?,category=?,kind=?,body=?,license=?,
        version=version+1,updated_at=? WHERE publication_id=? AND version=? AND base_revision IS ?""",
        (data['title'],data['abstract'],data['category'],data['kind'],data['body'],data['license'],
         now,item,row['version'],row['base_revision']))
    if updated.rowcount!=1:
        fail('Черновик изменился','409 Conflict')
    db.execute('DELETE FROM research_draft_tags WHERE publication_id=?',(item,))
    db.executemany('INSERT INTO research_draft_tags(publication_id,tag) VALUES (?,?)',[(item,t) for t in tags])
    return None


def start_revision(db,ctx,item,form):
    row=published_detail(db,ctx,item)
    require_edit(db,ctx,row)
    if expected(form,'revision')!=row['published_revision']:
        fail('Опубликованная ревизия изменилась','409 Conflict')
    if row['published_revision']>=MAX_REVISIONS:
        fail('Достигнут лимит ревизий','409 Conflict')
    if db.execute('SELECT 1 FROM research_drafts WHERE publication_id=?',(item,)).fetchone():
        fail('Уже существует черновик этой работы','409 Conflict')
    action_limit(db,ctx)
    db.execute("""INSERT INTO research_drafts(publication_id,base_revision,title,abstract,category,kind,body,license,updated_at)
        SELECT publication_id,revision,title,abstract,category,kind,body,license,?
        FROM research_revisions WHERE publication_id=? AND revision=?""",(int(time.time()),item,row['published_revision']))
    db.execute("""INSERT INTO research_draft_tags(publication_id,tag)
        SELECT publication_id,tag FROM research_revision_tags WHERE publication_id=? AND revision=?""",(item,row['published_revision']))
    from . import research_extras
    research_extras.copy_to_draft(db,item,row['published_revision'])


def publish(db,ctx,item,form,git=None):
    row=checked_draft(db,ctx,item,form)
    if value(form,'confirm')!='yes':
        fail('Подтвердите публикацию сохранённого черновика')
    if not row['body'].strip():
        fail('Перед публикацией добавьте содержание')
    revision=(row['published_revision'] or 0)+1
    if revision>MAX_REVISIONS:
        fail('Достигнут лимит ревизий','409 Conflict')
    from . import research_extras
    research_extras.validate_for_publish(db,ctx,git,row)
    action_limit(db,ctx)
    now=int(time.time())
    db.execute("""INSERT INTO research_revisions(publication_id,revision,title,abstract,category,kind,body,license,created_at)
        SELECT publication_id,?,title,abstract,category,kind,body,license,? FROM research_drafts WHERE publication_id=?""",
        (revision,now,item))
    db.execute("""INSERT INTO research_revision_tags(publication_id,revision,tag)
        SELECT publication_id,?,tag FROM research_draft_tags WHERE publication_id=?""",(revision,item))
    research_extras.publish_snapshot(db,item,revision)
    db.execute("UPDATE research_publications SET state='published',published_revision=?,updated_at=? WHERE id=?",(revision,now,item))
    db.execute('DELETE FROM research_drafts WHERE publication_id=?',(item,))
    return revision


def change_state(db,ctx,item,form,action):
    row=published_detail(db,ctx,item)
    require_edit(db,ctx,row)
    before,after={'archive':('published','archived'),'restore':('archived','published')}[action]
    if value(form,'confirm')!='yes':
        fail('Подтвердите изменение статуса')
    if row['state']!=before or expected(form,'revision')!=row['published_revision']:
        fail('Состояние материала изменилось','409 Conflict')
    action_limit(db,ctx)
    db.execute('UPDATE research_publications SET state=?,updated_at=? WHERE id=?',(after,int(time.time()),item))


def revision_detail(db,ctx,item,revision):
    current=published_detail(db,ctx,item)
    row=db.execute('SELECT * FROM research_revisions WHERE publication_id=? AND revision=? AND revision<=?',
                   (item,revision,current['published_revision'])).fetchone()
    if not row:
        fail('Ревизия не найдена','404 Not Found')
    # Область/статус всегда текущие; контент исключительно выбранной ревизии.
    return {**dict(current),**{key:row[key] for key in ('title','abstract','category','kind','body','license')},
            'revision':row['revision'],'display_at':row['created_at']}


def history(db,ctx,item):
    row=published_detail(db,ctx,item)
    revisions=db.execute('SELECT revision,title,created_at FROM research_revisions WHERE publication_id=? AND revision<=? ORDER BY revision DESC LIMIT ?',
                         (item,row['published_revision'],MAX_REVISIONS)).fetchall()
    return row,revisions
