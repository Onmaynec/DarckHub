"""Wiki, snippets, личные заметки и коллекции. Вызовы в транзакции Research."""
import re
import time

from . import markdown, research as r, search_index
from .access import can_view, repository_read_sql, role_for, can_contribute
from .collaboration import fail, identifier, value
from .security import consume_attempt

MAX_WIKI=200
MAX_DEPTH=8
MAX_SNIPPETS=500
MAX_NOTES=500
MAX_FOLDERS=100
SLUG=re.compile(r'[a-z0-9][a-z0-9_-]{0,119}\Z')
LANGUAGES={'text':'Текст','c':'C','cpp':'C++','python':'Python','rust':'Rust','go':'Go','javascript':'JavaScript',
           'typescript':'TypeScript','java':'Java','bash':'Shell','sql':'SQL','html':'HTML','css':'CSS','json':'JSON',
           'yaml':'YAML','markdown':'Markdown'}
BOOKMARKS={'publication':'Публикации','repo':'Репозитории','wiki':'Wiki','snippet':'Snippets'}
BOOKMARK_COLUMNS={'publication':'publication_id','repo':'repo_id','wiki':'wiki_page_id','snippet':'snippet_id'}


def now():
    return int(time.time())


def clean(form,key,limit,required=True):
    text=value(form,key).strip()
    if len(text)>limit or (required and not text) or any(ord(ch)<32 or ord(ch)==127 for ch in text):
        fail('Проверьте заполнение и длину полей')
    return text


def text_field(form,key='body',required=False):
    text=markdown.normalized(value(form,key))
    if not markdown.valid_text(text):
        fail('Текст: до 64 КиБ UTF-8, 4096 строк, до 4096 символов в строке','413 Payload Too Large')
    if (required and not text.strip()) or any((ord(ch)<32 and ch not in '\n\t') or ord(ch)==127 for ch in text):
        fail('Проверьте содержимое')
    return text


def tags_field(form):
    raw=value(form,'tags')
    tags=sorted({tag.strip().casefold() for tag in raw.split(',') if tag.strip()})
    if len(raw)>512 or len(tags)>12 or any(len(tag)>32 or any(ord(ch)<32 or ord(ch)==127 for ch in tag) for tag in tags):
        fail('Теги: максимум 12, до 32 символов каждый')
    return tags


def action_limit(db,ctx):
    if not consume_attempt(db,f'workspace:{r.require(ctx)}',120,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')


def repository(db,ctx,item):
    row=db.execute('SELECT r.*,u.username FROM repositories r JOIN users u ON u.id=r.owner_id WHERE r.id=?',(item,)).fetchone()
    if not row or not can_view(row,role_for(db,row,r.uid(ctx))):
        fail('Репозиторий не найден','404 Not Found')
    return row


def repository_edit(db,ctx,repo):
    if not can_contribute(role_for(db,repo,r.uid(ctx))):
        fail('Недостаточно прав для записи','403 Forbidden')


def new_scope(db,ctx,form):
    scope=value(form,'scope')
    raw=value(form,'repo_id')
    if scope not in r.SCOPES or (scope!='repository' and raw):
        fail('Некорректная область доступа')
    if scope=='repository':
        repo=repository(db,ctx,identifier(raw))
        repository_edit(db,ctx,repo)
        return scope,repo['id']
    return scope,None


# Wiki: отдельная от Git история, постоянный родитель/slug.
WIKI_JOIN=""" FROM research_wiki_pages p JOIN research_wiki_revisions v
 ON v.page_id=p.id AND v.revision=p.head_revision JOIN users u ON u.id=v.author_id """
WIKI_FIELDS="p.id,p.slug,p.parent_id,p.repo_id,p.head_revision,v.title,v.created_at,v.revision,u.username author"


def wiki_rows(db,repo,q=''):
    args=[repo['id']]
    where=' WHERE p.repo_id=?'
    if q:
        match,params=search_index.any_fields(db,q,(('research_wiki_revisions','v','title'),
            ('research_wiki_pages','p','slug'),('research_wiki_revisions','v','body')))
        where+=' AND '+match
        args.extend(params)
    return db.execute('SELECT '+WIKI_FIELDS+WIKI_JOIN+where+' ORDER BY dh_casefold(v.title),p.id LIMIT ?',args+[MAX_WIKI]).fetchall()


def wiki_detail(db,repo,slug,revision=None):
    if not SLUG.fullmatch(slug):
        fail('Страница Wiki не найдена','404 Not Found')
    current=db.execute('SELECT '+WIKI_FIELDS+',v.body'+WIKI_JOIN+' WHERE p.repo_id=? AND p.slug=?',(repo['id'],slug)).fetchone()
    if not current:
        fail('Страница Wiki не найдена','404 Not Found')
    if revision is None:
        return current
    row=db.execute('''SELECT v.revision,v.title,v.body,v.created_at,u.username author FROM research_wiki_revisions v
        JOIN users u ON u.id=v.author_id WHERE v.page_id=? AND v.revision=? AND v.revision<=?''',
        (current['id'],revision,current['head_revision'])).fetchone()
    if not row:
        fail('Ревизия Wiki не найдена','404 Not Found')
    return {**dict(current),**dict(row)}


def wiki_parent(db,repo,parent):
    if not parent:
        return None
    item=identifier(parent)
    cursor=item
    seen=set()
    # Нельзя создавать страницы глубже восьми уровней.
    while cursor is not None:
        if cursor in seen or len(seen)>=MAX_DEPTH-1:
            fail('Превышена глубина дерева Wiki')
        seen.add(cursor)
        row=db.execute('SELECT parent_id FROM research_wiki_pages WHERE repo_id=? AND id=? AND head_revision IS NOT NULL',(repo['id'],cursor)).fetchone()
        if not row:
            fail('Родительская страница не найдена','404 Not Found')
        cursor=row['parent_id']
    return item


def wiki_create(db,ctx,repo,form):
    repository_edit(db,ctx,repo)
    slug=clean(form,'slug',120).lower()
    if not SLUG.fullmatch(slug) or slug in ('new',):
        fail('Адрес: латинские буквы, цифры, дефис или подчёркивание')
    title=clean(form,'title',120);body=text_field(form,'body',True)
    parent=wiki_parent(db,repo,value(form,'parent_id'))
    if db.execute('SELECT 1 FROM research_wiki_pages WHERE repo_id=? AND slug=?',(repo['id'],slug)).fetchone():
        fail('Адрес страницы уже занят','409 Conflict')
    if db.execute('SELECT count(*) FROM research_wiki_pages WHERE repo_id=?',(repo['id'],)).fetchone()[0]>=MAX_WIKI:
        fail('Лимит: 200 страниц Wiki на репозиторий','409 Conflict')
    action_limit(db,ctx)
    stamp=now();user=r.require(ctx)
    item=db.execute('INSERT INTO research_wiki_pages(repo_id,slug,parent_id,created_by,created_at) VALUES (?,?,?,?,?)',
                    (repo['id'],slug,parent,user,stamp)).lastrowid
    db.execute('INSERT INTO research_wiki_revisions(page_id,revision,author_id,title,body,created_at) VALUES (?,1,?,?,?,?)',
               (item,user,title,body,stamp))
    db.execute('UPDATE research_wiki_pages SET head_revision=1 WHERE id=?',(item,))
    return slug


def wiki_save(db,ctx,repo,slug,form):
    repository_edit(db,ctx,repo)
    row=wiki_detail(db,repo,slug)
    head=row['head_revision']
    if r.expected(form,'revision')!=head:
        fail('Страница изменилась, откройте актуальную ревизию','409 Conflict')
    if head>=r.MAX_REVISIONS:
        fail('Лимит ревизий','409 Conflict')
    title=clean(form,'title',120);body=text_field(form,'body',True)
    action_limit(db,ctx)
    db.execute('INSERT INTO research_wiki_revisions(page_id,revision,author_id,title,body,created_at) VALUES (?,?,?,?,?,?)',
               (row['id'],head+1,r.require(ctx),title,body,now()))
    if db.execute('UPDATE research_wiki_pages SET head_revision=? WHERE id=? AND head_revision=?',
                  (head+1,row['id'],head)).rowcount!=1:
        fail('Страница изменилась','409 Conflict')


def wiki_history(db,repo,slug):
    row=wiki_detail(db,repo,slug)
    return row, list(db.execute('''SELECT v.revision,v.title,v.created_at,u.username author FROM research_wiki_revisions v
        JOIN users u ON u.id=v.author_id WHERE v.page_id=? AND v.revision<=? ORDER BY v.revision DESC LIMIT ?''',
        (row['id'],row['head_revision'],r.MAX_REVISIONS)))


# Snippets: список запрашивается только после применения области доступа.
SNIP_JOIN=""" FROM research_snippets p JOIN research_snippet_revisions v ON v.snippet_id=p.id AND v.revision=p.head_revision
 JOIN users u ON u.id=p.author_id LEFT JOIN repositories r ON r.id=p.repo_id LEFT JOIN users ru ON ru.id=r.owner_id """
SNIP_FIELDS="""p.id,p.author_id,p.scope,p.repo_id,p.head_revision,v.revision,v.title,v.description,v.language,v.created_at,
 p.updated_at,u.username author,r.name repo_name,ru.username repo_owner"""


def snippet_rows(db,ctx,query):
    mode=value(query,'scope','public')
    if mode not in ('public','accessible','mine'):
        mode='public'
    user=r.uid(ctx)
    if mode!='public' and user is None:
        fail('Войдите в аккаунт','403 Forbidden')
    access,args=r.accessible_sql(user)
    clauses=['p.hidden=0', access]
    if mode=='public':
        clauses.append(r.public_sql())
    elif mode=='mine':
        clauses.append('p.author_id=?');args.append(user)
    q=r.search_value(query,'q',120);lang=value(query,'language')
    tag=r.search_value(query,'tag',32).casefold()
    if q:
        match,params=search_index.any_fields(db,q,[('research_snippet_revisions','v',c) for c in ('title','description','code')])
        tag_match,tag_args=search_index.field(db,q,'research_snippet_revision_tags','t','tag')
        clauses.append('('+match+' OR EXISTS(SELECT 1 FROM research_snippet_revision_tags t WHERE t.snippet_id=p.id AND t.revision=p.head_revision AND '+tag_match+'))')
        args.extend(params+tag_args)
    if lang not in LANGUAGES: lang=''
    if lang:
        clauses.append('v.language=?');args.append(lang)
    if tag:
        clauses.append('EXISTS(SELECT 1 FROM research_snippet_revision_tags t WHERE t.snippet_id=p.id AND t.revision=p.head_revision AND t.tag=?)');args.append(tag)
    where=' WHERE '+' AND '.join(clauses)
    total=db.execute('SELECT count(*)'+SNIP_JOIN+where,args).fetchone()[0]
    page=r.page_number(value(query,'page','1'))
    rows=db.execute('SELECT '+SNIP_FIELDS+SNIP_JOIN+where+' ORDER BY p.updated_at DESC,p.id DESC LIMIT ? OFFSET ?',
                    args+[r.PAGE_SIZE,(page-1)*r.PAGE_SIZE]).fetchall()
    return rows,total,page,{'scope':mode,'q':q,'language':lang,'tag':tag}


def snippet_detail(db,ctx,item,revision=None):
    access,args=r.accessible_sql(r.uid(ctx))
    current=db.execute('SELECT '+SNIP_FIELDS+',v.code'+SNIP_JOIN+' WHERE p.id=? AND p.hidden=0 AND '+access,[item,*args]).fetchone()
    if not current:
        fail('Фрагмент не найден','404 Not Found')
    if revision is None:
        return current
    row=db.execute('''SELECT revision,title,description,language,code,created_at FROM research_snippet_revisions
        WHERE snippet_id=? AND revision=? AND revision<=?''',(item,revision,current['head_revision'])).fetchone()
    if not row:
        fail('Ревизия фрагмента не найдена','404 Not Found')
    return {**dict(current),**dict(row)}


def snippet_tags(db,item,revision):
    return [t[0] for t in db.execute('SELECT tag FROM research_snippet_revision_tags WHERE snippet_id=? AND revision=? ORDER BY tag LIMIT 12',(item,revision))]


def snippet_values(form):
    title=clean(form,'title',120);description=clean(form,'description',600,False)
    language=value(form,'language')
    if language not in LANGUAGES: fail('Выберите язык')
    return title,description,language,text_field(form,'code',True),tags_field(form)


def snippet_insert_revision(db,item,revision,values):
    title,description,language,code,tags=values
    stamp=now()
    db.execute('INSERT INTO research_snippet_revisions(snippet_id,revision,title,description,language,code,created_at) VALUES (?,?,?,?,?,?,?)',
               (item,revision,title,description,language,code,stamp))
    db.executemany('INSERT INTO research_snippet_revision_tags(snippet_id,revision,tag) VALUES (?,?,?)',
                   [(item,revision,t) for t in tags])
    return stamp


def snippet_create(db,ctx,form):
    user=r.require(ctx)
    scope,repo=new_scope(db,ctx,form);values=snippet_values(form)
    if db.execute('SELECT count(*) FROM research_snippets WHERE author_id=?',(user,)).fetchone()[0]>=MAX_SNIPPETS:
        fail('Лимит: 500 фрагментов','409 Conflict')
    action_limit(db,ctx)
    stamp=now()
    item=db.execute('INSERT INTO research_snippets(author_id,scope,repo_id,created_at,updated_at) VALUES (?,?,?,?,?)',
                    (user,scope,repo,stamp,stamp)).lastrowid
    snippet_insert_revision(db,item,1,values)
    db.execute('UPDATE research_snippets SET head_revision=1 WHERE id=?',(item,))
    return item


def snippet_save(db,ctx,item,form):
    row=snippet_detail(db,ctx,item)
    r.require_edit(db,ctx,row)
    head=row['head_revision']
    if r.expected(form,'revision')!=head:
        fail('Фрагмент изменился, откройте актуальную ревизию','409 Conflict')
    if head>=r.MAX_REVISIONS:
        fail('Лимит ревизий','409 Conflict')
    values=snippet_values(form);action_limit(db,ctx)
    stamp=snippet_insert_revision(db,item,head+1,values)
    if db.execute('UPDATE research_snippets SET head_revision=?,updated_at=? WHERE id=? AND head_revision=?',
                  (head+1,stamp,item,head)).rowcount!=1:
        fail('Фрагмент изменился','409 Conflict')


def snippet_history(db,ctx,item):
    row=snippet_detail(db,ctx,item)
    return row, list(db.execute('SELECT revision,title,created_at FROM research_snippet_revisions WHERE snippet_id=? AND revision<=? ORDER BY revision DESC LIMIT ?',
                                (item,row['head_revision'],r.MAX_REVISIONS)))


# Личные заметки: собственная папка, CAS при сохранении/архивировании.
NOTE_JOIN=""" FROM research_notes n LEFT JOIN research_note_folders f ON f.id=n.folder_id AND f.owner_id=n.owner_id """


def folders(db,ctx):
    return db.execute('SELECT id,name FROM research_note_folders WHERE owner_id=? ORDER BY dh_casefold(name),id LIMIT ?',(r.require(ctx),MAX_FOLDERS)).fetchall()


def folder_create(db,ctx,form):
    user=r.require(ctx);name=clean(form,'name',80)
    if db.execute('SELECT 1 FROM research_note_folders WHERE owner_id=? AND dh_casefold(name)=?',(user,name.casefold())).fetchone():
        fail('Папка уже существует','409 Conflict')
    if db.execute('SELECT count(*) FROM research_note_folders WHERE owner_id=?',(user,)).fetchone()[0]>=MAX_FOLDERS:
        fail('Лимит папок','409 Conflict')
    action_limit(db,ctx)
    db.execute('INSERT INTO research_note_folders(owner_id,name) VALUES (?,?)',(user,name))


def own_folder(db,user,raw):
    if not raw: return None
    item=identifier(raw)
    if not db.execute('SELECT 1 FROM research_note_folders WHERE owner_id=? AND id=?',(user,item)).fetchone():
        fail('Папка не найдена','404 Not Found')
    return item


def note_tags(db,item):
    return [t[0] for t in db.execute('SELECT tag FROM research_note_tags WHERE note_id=? ORDER BY tag LIMIT 12',(item,))]


def note_rows(db,ctx,query):
    user=r.require(ctx);archive='1' if value(query,'archive')=='1' else '0'
    q=r.search_value(query,'q',120);tag=r.search_value(query,'tag',32).casefold()
    folder=value(query,'folder')
    args=[user,int(archive)];clauses=['n.owner_id=?','n.archived=?']
    if folder=='none':
        clauses.append('n.folder_id IS NULL')
    elif folder:
        folder=str(own_folder(db,user,folder));clauses.append('n.folder_id=?');args.append(int(folder))
    if q:
        match,params=search_index.any_fields(db,q,[('research_notes','n',c) for c in ('title','body')])
        tag_match,tag_args=search_index.field(db,q,'research_note_tags','t','tag')
        clauses.append('('+match+' OR EXISTS(SELECT 1 FROM research_note_tags t WHERE t.note_id=n.id AND '+tag_match+'))')
        args.extend(params+tag_args)
    if tag:
        clauses.append('EXISTS(SELECT 1 FROM research_note_tags t WHERE t.note_id=n.id AND t.tag=?)');args.append(tag)
    where=' WHERE '+' AND '.join(clauses)
    count=db.execute('SELECT count(*)'+NOTE_JOIN+where,args).fetchone()[0]
    page=r.page_number(value(query,'page','1'))
    rows=db.execute('SELECT n.id,n.title,n.updated_at,n.archived,f.name folder'+NOTE_JOIN+where+
                    ' ORDER BY n.updated_at DESC,n.id DESC LIMIT ? OFFSET ?',args+[r.PAGE_SIZE,(page-1)*r.PAGE_SIZE]).fetchall()
    return rows,count,page,{'q':q,'tag':tag,'folder':folder,'archive':archive}


def note_detail(db,ctx,item):
    row=db.execute('SELECT n.*,f.name folder'+NOTE_JOIN+' WHERE n.id=? AND n.owner_id=?',(item,r.uid(ctx))).fetchone()
    if not row: fail('Заметка не найдена','404 Not Found')
    return row


def note_values(db,ctx,form):
    return clean(form,'title',120),text_field(form),own_folder(db,r.require(ctx),value(form,'folder_id')),tags_field(form)


def write_note_tags(db,item,tags):
    db.execute('DELETE FROM research_note_tags WHERE note_id=?',(item,))
    db.executemany('INSERT INTO research_note_tags(note_id,tag) VALUES (?,?)',[(item,t) for t in tags])


def note_create(db,ctx,form):
    user=r.require(ctx);title,body,folder,tags=note_values(db,ctx,form)
    if db.execute('SELECT count(*) FROM research_notes WHERE owner_id=?',(user,)).fetchone()[0]>=MAX_NOTES:
        fail('Лимит: 500 заметок','409 Conflict')
    action_limit(db,ctx)
    stamp=now()
    item=db.execute('INSERT INTO research_notes(owner_id,folder_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                    (user,folder,title,body,stamp,stamp)).lastrowid
    write_note_tags(db,item,tags)
    return item


def checked_note(db,ctx,item,form):
    row=note_detail(db,ctx,item)
    if r.expected(form,'version')!=row['version']:
        fail('Заметка изменилась','409 Conflict')
    return row


def note_save(db,ctx,item,form):
    row=checked_note(db,ctx,item,form)
    if row['archived']: fail('Сначала восстановите заметку из архива','409 Conflict')
    title,body,folder,tags=note_values(db,ctx,form);action_limit(db,ctx)
    if db.execute('UPDATE research_notes SET title=?,body=?,folder_id=?,version=version+1,updated_at=? WHERE id=? AND owner_id=? AND version=?',
                  (title,body,folder,now(),item,r.uid(ctx),row['version'])).rowcount!=1:
        fail('Заметка изменилась','409 Conflict')
    write_note_tags(db,item,tags)


def note_archive(db,ctx,item,form,archived):
    row=checked_note(db,ctx,item,form)
    if row['archived']==archived: fail('Состояние заметки изменилось','409 Conflict')
    if value(form,'confirm')!='yes': fail('Подтвердите изменение статуса')
    action_limit(db,ctx)
    if db.execute('UPDATE research_notes SET archived=?,version=version+1,updated_at=? WHERE id=? AND owner_id=? AND version=?',
                  (archived,now(),item,r.uid(ctx),row['version'])).rowcount!=1:
        fail('Заметка изменилась','409 Conflict')


# Коллекции: SQL-область применяется до UNION/COUNT/LIMIT.
def is_bookmarked(db,ctx,kind,item):
    col=BOOKMARK_COLUMNS[kind]
    return bool(ctx.user and db.execute(f'SELECT 1 FROM research_bookmarks WHERE owner_id=? AND {col}=?',(r.uid(ctx),item)).fetchone())


def set_bookmark(db,ctx,kind,item,enabled):
    user=r.require(ctx)
    if kind not in BOOKMARKS: fail('Неизвестный тип закладки')
    action_limit(db,ctx)
    if kind=='publication':
        return r.set_bookmark(db,ctx,item,enabled)
    col=BOOKMARK_COLUMNS[kind]
    if enabled=='no':
        db.execute(f'DELETE FROM research_bookmarks WHERE owner_id=? AND {col}=?',(user,item))
        return
    if enabled!='yes': fail('Некорректное действие')
    if kind=='repo':
        repository(db,ctx,item)
    elif kind=='wiki':
        page=db.execute('SELECT repo_id,slug FROM research_wiki_pages WHERE id=?',(item,)).fetchone()
        if not page: fail('Страница не найдена','404 Not Found')
        repo=repository(db,ctx,page['repo_id'])
        wiki_detail(db,repo,page['slug'])
    else:
        snippet_detail(db,ctx,item)
    if not is_bookmarked(db,ctx,kind,item) and db.execute('SELECT count(*) FROM research_bookmarks WHERE owner_id=?',(user,)).fetchone()[0]>=500:
        fail('Лимит: 500 закладок','409 Conflict')
    db.execute(f'INSERT OR IGNORE INTO research_bookmarks(owner_id,{col},created_at) VALUES (?,?,?)',(user,item,now()))


def collection_rows(db,ctx,query):
    user=r.require(ctx)
    access,ap=r.accessible_sql(user)
    repo_access,rp=repository_read_sql(user)
    # Каждый SELECT возвращает одинаковые колонки; значения slug и repo только после ACL.
    sources=[
        ("SELECT 'publication' kind,p.id item,v.title title,u.username author,'' repo,'' slug,b.created_at saved"+
         r.PUBLISHED+" JOIN research_bookmarks b ON b.publication_id=p.id WHERE b.owner_id=? AND p.hidden=0 AND p.state='published' AND "+access,[user,*ap]),
        ("SELECT 'repo' kind,r.id item,r.name title,u.username author,r.name repo,'' slug,b.created_at saved FROM repositories r JOIN users u ON u.id=r.owner_id JOIN research_bookmarks b ON b.repo_id=r.id WHERE b.owner_id=? AND "+repo_access,[user,*rp]),
        ("SELECT 'wiki' kind,p.id item,v.title title,u.username author,r.name repo,p.slug slug,b.created_at saved FROM research_wiki_pages p JOIN research_wiki_revisions v ON v.page_id=p.id AND v.revision=p.head_revision JOIN repositories r ON r.id=p.repo_id JOIN users u ON u.id=r.owner_id JOIN research_bookmarks b ON b.wiki_page_id=p.id WHERE b.owner_id=? AND "+repo_access,[user,*rp]),
        ("SELECT 'snippet' kind,p.id item,v.title title,u.username author,'' repo,'' slug,b.created_at saved"+SNIP_JOIN+" JOIN research_bookmarks b ON b.snippet_id=p.id WHERE b.owner_id=? AND p.hidden=0 AND "+access,[user,*ap]),
    ]
    args=[a for _,params in sources for a in params]
    sql=' FROM ('+' UNION ALL '.join(s for s,_ in sources)+')'
    kind=value(query,'kind');q=r.search_value(query,'q',120)
    clauses=[]
    if kind in BOOKMARKS:
        clauses.append('kind=?');args.append(kind)
    else: kind=''
    if q:
        clauses.append('instr(dh_casefold(title),?)>0');args.append(q.casefold())
    if clauses: sql+=' WHERE '+' AND '.join(clauses)
    count=db.execute('SELECT count(*)'+sql,args).fetchone()[0]
    page=r.page_number(value(query,'page','1'))
    rows=db.execute('SELECT *'+sql+' ORDER BY saved DESC,kind,item DESC LIMIT ? OFFSET ?',args+[r.PAGE_SIZE,(page-1)*r.PAGE_SIZE]).fetchall()
    return rows,count,page,{'kind':kind,'q':q}
