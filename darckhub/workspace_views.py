"""Серверные страницы Wiki, сниппетов и персонального рабочего пространства."""
import difflib
from urllib.parse import quote

from . import markdown, research as r, research_views as rv, views as v, workspace as w
from .access import role_for
from .collab_views import form

REPO_TABS={'code':'Код','commits':'Коммиты','refs':'Ветки и теги','compare':'Сравнение','wiki':'Wiki','issues':'Issues','merge':'Merge Requests','members':'Участники','access':'Git-доступ'}


def tag_html(tags):
    return ''.join(f'<span class="tag">{v.e(t)}</span>' for t in tags)


def textarea(label,name,text='',rows=16,required=False,maxlength=65536):
    return f'<label>{v.e(label)}<textarea class="research-source" name="{name}" rows="{rows}" maxlength="{maxlength}" spellcheck="false" {"required" if required else ""}>\n{v.e(text)}</textarea></label>'


def bookmark_button(ctx,db,kind,item):
    if not ctx.user:
        return ''
    saved=w.is_bookmarked(db,ctx,kind,item)
    return form(ctx,'/research','collection','', 'Убрать из закладок' if saved else 'Сохранить в закладки',
                {'kind':kind,'item':item,'enabled':'no' if saved else 'yes'})


def wiki_path(repo,slug=''):
    return v.repo_url(repo)+'/wiki'+('/'+quote(slug,safe='') if slug else '')


def wiki_tree(repo,rows,search=False):
    if not rows:
        return '<div class="empty">Страниц нет.</div>'
    if search:
        return '<ul class="wiki-tree">'+''.join(f'<li><a href="{wiki_path(repo,x["slug"])}">{v.e(x["title"])}</a> <span class="muted">{v.e(x["slug"])}</span></li>' for x in rows)+'</ul>'
    children={}
    for row in rows:
        children.setdefault(row['parent_id'],[]).append(row)
    seen=set()
    def branch(parent,depth):
        if depth>=w.MAX_DEPTH: return ''
        items=[]
        for row in children.get(parent,[]):
            if row['id'] in seen: continue
            seen.add(row['id'])
            items.append(f'<li><a href="{wiki_path(repo,row["slug"])}">{v.e(row["title"])}</a>'+branch(row['id'],depth+1)+'</li>')
        return '<ul class="wiki-tree">'+''.join(items)+'</ul>' if items else ''
    return branch(None,0)


def wiki_shell(ctx,db,repo,body,title='Wiki'):
    path=v.repo_url(repo)
    role=role_for(db,repo,r.uid(ctx))
    tabs=''.join(f'<a class="{"selected" if key=="wiki" else ""}" href="{v.url(path,tab=key)}">{label}</a>' for key,label in REPO_TABS.items())
    left=v.panel('Wiki · Содержание',wiki_tree(repo,w.wiki_rows(db,repo)))
    if role in ('owner','contributor'):
        left+=v.panel('Документация',f'<a class="button primary" href="{wiki_path(repo)}/new">Новая страница</a>')
    right=v.panel('Репозиторий',f'<a href="{path}">{v.e(repo["username"])}/{v.e(repo["name"])}</a><p class="muted">История Wiki хранится отдельно от Git. Видимость наследуется от проекта.</p>'+bookmark_button(ctx,db,'repo',repo['id']))
    right+=v.panel('Research Workspace',f'<a class="list-link" href="{v.url("/research",tab="search",repo=repo["id"],scope="accessible" if ctx.user else "public")}">Материалы репозитория</a>')
    return v.layout(ctx,title,f'<div class="panel wiki-heading"><div class="eyebrow">DARCKHUB / REPOSITORY WIKI</div><h1>{v.e(repo["username"])}/{v.e(repo["name"])}</h1><div class="repo-tabs">{tabs}</div></div><div class="workspace explore-grid research-grid"><aside>{left}</aside><section class="panel research-panel">{body}</section><aside>{right}</aside></div>','repos')


def wiki_index(ctx,db,repo,query,sha):
    q=r.search_value(query,'q',120);rows=w.wiki_rows(db,repo,q)
    base=wiki_path(repo)
    body='<h1>Wiki</h1><p class="muted">Руководства, архитектура и документация проекта.</p>'
    body+=f'<form method="get" class="filters" action="{base}">{v.form_input("Поиск по Wiki","q",kind="search",value=q,attrs="maxlength=120")}<button>Найти</button></form><p class="muted">{len(rows)} результатов</p>'
    body+=wiki_tree(repo,rows,bool(q))
    if sha:
        link=v.repo_url(repo)+'/snapshot/'+sha
        body+=f'<h2>Снимок Git</h2><p class="muted">Закреплённая ссылка на текущий коммит main (не на подвижную ветку).</p><p><a href="{link}"><code>{v.e(sha)}</code></a></p><pre class="research-text">{v.e("[Снимок Git]("+link+")")}</pre>'
    return wiki_shell(ctx,db,repo,body)


def wiki_editor(ctx,db,repo,row=None):
    base=wiki_path(repo)
    new=row is None
    if new:
        fields=v.form_input('Адрес страницы','slug',attrs='required maxlength=120 pattern="[a-zA-Z0-9][a-zA-Z0-9_-]*"')
        parents={str(x['id']):x['title'] for x in w.wiki_rows(db,repo)}
        fields+=f'<label>Родительская страница<select name="parent_id">{rv.options(parents,empty="Корневой раздел")}</select></label>'
    else:
        fields=f'<p class="muted">Адрес: {v.e(row["slug"])} · Ревизия {row["head_revision"]}</p><input type="hidden" name="revision" value="{row["head_revision"]}">'
    fields+=v.form_input('Название','title',value='' if new else row['title'],attrs='required maxlength=120')
    fields+=textarea('Markdown','body','' if new else row['body'],required=True)
    label='Создать страницу' if new else 'Сохранить новую ревизию'
    body=f'<h1>{"Новая страница Wiki" if new else "Редактирование Wiki"}</h1><p class="muted">Markdown, локальные ссылки и ссылки на SHA. Сохранение не изменяет Git.</p>'+form(ctx,base if new else wiki_path(repo,row['slug']),'new' if new else 'edit',fields,label,primary=True)
    return wiki_shell(ctx,db,repo,body,label)


def wiki_page(ctx,db,repo,row):
    path=wiki_path(repo,row['slug']);revision=row['revision']
    body=f'<a href="{wiki_path(repo)}">← Содержание Wiki</a><h1>{v.e(row["title"])}</h1><p class="muted">r{revision} · {v.e(row["author"])} · {v.date(row["created_at"])}</p>'
    body+=f'<div class="actions research-tools"><a class="button quiet" href="{path}/history">История</a><a class="button quiet" href="{path}/revision/{revision}/download">Скачать Markdown</a>'
    if revision!=row['head_revision']:
        body+=f'<a class="button quiet" href="{path}">Текущая ревизия</a>'
    elif role_for(db,repo,r.uid(ctx)) in ('owner','contributor'):
        body+=f'<a class="button primary" href="{path}/edit">Редактировать</a>'
    body+='</div>'+markdown.render(row['body'])
    body+=bookmark_button(ctx,db,'wiki',row['id'])
    return wiki_shell(ctx,db,repo,body,row['title'])


def revision_history(path,row,revisions):
    body=f'<a href="{path}">← К материалу</a><h1>История ревизий</h1><p class="muted">{v.e(row["title"])}</p>'
    for rev in revisions:
        number=rev['revision']
        author=' · '+v.e(rev['author']) if 'author' in rev.keys() else ''
        body+=f'<article class="discussion-row"><div><h3><a href="{path}/revision/{number}">r{number} · {v.e(rev["title"])}</a></h3><p class="muted">{v.date(rev["created_at"])}{author}'+(' · Текущая' if number==row['head_revision'] else '')+'</p></div>'
        if number>1:
            body+=f'<a class="button quiet" href="{path}/compare?from={number-1}&amp;to={number}">Сравнить с r{number-1}</a>'
        body+='</article>'
    if len(revisions)>1:
        choices={str(x['revision']):f'r{x["revision"]}' for x in revisions}
        body+=f'<form class="stack" action="{path}/compare" method="get"><label>От<select name="from">{rv.options(choices,str(revisions[-1]["revision"]))}</select></label><label>До<select name="to">{rv.options(choices,str(revisions[0]["revision"]))}</select></label><button>Сравнить</button></form>'
    return body


def revision_compare(path,left,right,content_key,fields,tags=None):
    a,b=left['revision'],right['revision']
    body=f'<a href="{path}/history">← История</a><h1>Сравнение r{a} → r{b}</h1>'
    for key,label in fields:
        if left[key]!=right[key]:
            body+=f'<h3>{label}</h3><div class="research-diff"><pre class="diff-del">− {v.e(left[key])}</pre><pre class="diff-add">+ {v.e(right[key])}</pre></div>'
    if tags and tags[0]!=tags[1]:
        body+='<h3>Теги</h3><p>'+v.e(', '.join(tags[0]))+' → '+v.e(', '.join(tags[1]))+'</p>'
    if left[content_key]==right[content_key]:
        return body+'<p class="muted">Текст не изменился.</p>'
    old,new=left[content_key].split('\n'),right[content_key].split('\n')
    body+='<h2>Изменения текста</h2><div class="research-diff">'
    if len(old)+len(new)>2000:
        body+=f'<p>Большой материал: сравните полные снимки.</p><div class="actions"><a href="{path}/revision/{a}">r{a}</a><a href="{path}/revision/{b}">r{b}</a></div>'
    else:
        for line in difflib.unified_diff(old,new,fromfile=f'r{a}',tofile=f'r{b}',lineterm=''):
            css='diff-add' if line.startswith('+') else 'diff-del' if line.startswith('-') else 'diff-context'
            body+=f'<pre class="{css}">{v.e(line)}</pre>'
    return body+'</div>'


def snapshot(ctx,repo,sha,files,filename,content,total,page):
    path=v.repo_url(repo);base=path+'/snapshot/'+sha
    body=f'<div class="panel research-panel"><a href="{path}?tab=wiki">← Wiki</a><h1>Снимок Git</h1><p><a href="{path}">{v.e(repo["username"])}/{v.e(repo["name"])}</a></p><pre class="research-text">{v.e(sha)}</pre><p class="muted">Закреплённая ревизия, только чтение.</p>'
    body+=''.join(f'<a class="file-link" href="{v.url(base,file=name,files_page=page)}">{v.icon("file")} {v.e(name)}</a>' for name,_ in files)
    from .gitstore import MAX_FILES
    body+=v.pagination(base,page,total,MAX_FILES,'files_page')
    if filename is not None:
        body+=f'<h2>{v.e(filename)}</h2><pre class="research-text">{v.e(content)}</pre>'
    return v.layout(ctx,'Снимок Git',body+'</div>','repos')


def snippet_path(item):
    return f'/research/snippet/{item}'


def snippet_listing(ctx,db,query):
    rows,count,page,opts=w.snippet_rows(db,ctx,query)
    modes={'public':'Публичные','accessible':'Доступные','mine':'Мои'} if ctx.user else {'public':'Публичные'}
    body='<div class="heading-row"><div><h1>Snippets</h1><p class="muted">Отдельные версионируемые фрагменты кода.</p></div>'
    if ctx.user:
        body+='<a class="button primary" href="/research/snippet/new">Новый фрагмент</a>'
    body+='</div><form class="filters research-filters" action="/research" method="get"><input type="hidden" name="tab" value="snippets">'
    body+=f'<label>Область<select name="scope">{rv.options(modes,opts["scope"])}</select></label>{v.form_input("Поиск","q",kind="search",value=opts["q"],attrs="maxlength=120")}<label>Язык<select name="language">{rv.options(w.LANGUAGES,opts["language"],"Все языки")}</select></label>{v.form_input("Тег","tag",value=opts["tag"],attrs="maxlength=32")}<button>Найти</button></form>'
    body+='<div class="research-card-list">'
    for row in rows:
        body+=f'<article class="research-card"><div class="research-tags"><span class="tag">{v.e(w.LANGUAGES.get(row["language"],row["language"]))}</span><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span></div><h3><a href="{snippet_path(row["id"])}">{v.e(row["title"])}</a></h3><p>{v.e(row["description"] or "Без описания")}</p><p class="muted">{v.e(row["author"])} · r{row["revision"]} · {v.date(row["updated_at"])}</p><div class="research-tags">{tag_html(w.snippet_tags(db,row["id"],row["revision"]))}</div></article>'
    if not rows: body+='<div class="empty">Фрагментов нет.</div>'
    body+='</div>'+rv.pagination('snippets',page,count,opts)
    return rv.shell(ctx,'snippets',body,'Snippets',count)


def snippet_editor(ctx,db,row=None):
    new=row is None
    fields=v.form_input('Название','title',value='' if new else row['title'],attrs='required maxlength=120')
    fields+=v.form_input('Описание','description',value='' if new else row['description'],attrs='maxlength=600')
    fields+=f'<label>Язык<select name="language">{rv.options(w.LANGUAGES,"text" if new else row["language"])}</select></label>'
    fields+=v.form_input('Теги через запятую','tags',value='' if new else ', '.join(w.snippet_tags(db,row['id'],row['revision'])),attrs='maxlength=512')
    if new:
        repos={str(x['id']):x['username']+'/'+x['name'] for x in r.writable_repositories(db,r.require(ctx))}
        fields+=f'<label>Видимость<select name="scope">{rv.options(r.SCOPES,"personal")}</select></label><label>Репозиторий<select name="repo_id">{rv.options(repos,empty="Не связывать")}</select></label>'
    else:
        fields+=f'<input type="hidden" name="revision" value="{row["revision"]}"><p class="muted">Область: {v.e(r.SCOPES[row["scope"]])} · r{row["revision"]}</p>'
    fields+=textarea('Код','code','' if new else row['code'],required=True)
    label='Новый фрагмент' if new else 'Редактировать фрагмент'
    body=f'<h1>{label}</h1><p class="muted">Сохранение создаёт ревизию в выбранной области. Код не исполняется.</p>'+form(ctx,'/research/snippet' if new else snippet_path(row['id']),'new' if new else 'edit',fields,'Создать фрагмент' if new else 'Сохранить новую ревизию',primary=True)
    return rv.shell(ctx,'snippets',body,label)


def snippet_page(ctx,db,row):
    item=row['id'];path=snippet_path(item);revision=row['revision']
    body=f'<a href="/research?tab=snippets">← Snippets</a><h1>{v.e(row["title"])}</h1><p class="muted">{v.e(row["author"])} · r{revision} · {v.date(row["created_at"])}</p><div class="research-tags"><span class="tag">{v.e(w.LANGUAGES.get(row["language"],row["language"]))}</span><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span>{tag_html(w.snippet_tags(db,item,revision))}</div><p>{v.e(row["description"] or "Без описания")}</p>'
    if row['scope']=='repository':
        body+=f'<p>Репозиторий: <a href="/repo/{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}">{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}</a></p>'
    body+=f'<div class="actions research-tools"><a class="button quiet" href="{path}/history">История</a><a class="button quiet" href="{path}/revision/{revision}/raw">Raw · копировать</a><a class="button quiet" href="{path}/revision/{revision}/download">Скачать</a>'
    if revision!=row['head_revision']:
        body+=f'<a class="button quiet" href="{path}">Текущая ревизия</a>'
    elif r.may_edit(db,ctx,row):
        body+=f'<a class="button primary" href="{path}/edit">Редактировать</a>'
    body+='</div><div class="code-view snippet-code" tabindex="0" aria-label="Исходный код">'
    filename=markdown.LANGUAGES.get(row['language'],'')
    for n,line in enumerate(row['code'].split('\n'),1):
        content=v.highlight(line,filename) if len(line)<=512 else v.e(line)
        body+=f'<div class="code-line"><span class="line-number" aria-hidden="true">{n}</span><span class="code-content">{content}</span></div>'
    body+='</div><p class="muted">Raw открывает текст без номеров строк для копирования средствами браузера.</p>'+bookmark_button(ctx,db,'snippet',item)
    return rv.shell(ctx,'snippets',body,row['title'])


def note_path(item):
    return f'/research/note/{item}'


def personal_notes(ctx,db,query):
    rows,total,page,opts=w.note_rows(db,ctx,query)
    folders={str(x['id']):x['name'] for x in w.folders(db,ctx)}
    label='Архив заметок' if opts['archive']=='1' else 'Мои заметки'
    body=f'<div class="heading-row"><div><h1>{label}</h1><p class="muted">Личное рабочее пространство</p></div><a class="button primary" href="/research/note/new">Новая заметка</a></div><div class="actions"><a class="button quiet" href="/research?tab=notes">Активные</a><a class="button quiet" href="/research?tab=notes&amp;archive=1">Архив</a></div>'
    body+=f'<form class="filters research-filters" action="/research" method="get"><input type="hidden" name="tab" value="notes"><input type="hidden" name="archive" value="{opts["archive"]}">{v.form_input("Поиск","q",kind="search",value=opts["q"],attrs="maxlength=120")}<label>Папка<select name="folder">{rv.options({"none":"Без папки",**folders},opts["folder"],"Все папки")}</select></label>{v.form_input("Тег","tag",value=opts["tag"],attrs="maxlength=32")}<button>Найти</button></form>'
    body+=''.join(f'<article class="discussion-row"><div><h3><a href="{note_path(row["id"])}">{v.e(row["title"])}</a></h3><p class="muted">{v.e(row["folder"] or "Без папки")} · {v.date(row["updated_at"])}</p>{tag_html(w.note_tags(db,row["id"]))}</div></article>' for row in rows) or '<div class="empty">Личных заметок пока нет.</div>'
    body+=rv.pagination('notes',page,total,opts)
    body+='<h2>Папки</h2>'+('<div class="research-tags">'+tag_html(folders.values())+'</div>' if folders else '<p class="muted">Папок пока нет.</p>')
    body+=form(ctx,'/research/note','folder',v.form_input('Название папки','name',attrs='required maxlength=80'),'Создать папку')
    return rv.shell(ctx,'notes',body,label,total)


def note_editor(ctx,db,row=None):
    new=row is None
    folders={str(x['id']):x['name'] for x in w.folders(db,ctx)}
    fields=v.form_input('Название','title',value='' if new else row['title'],attrs='required maxlength=120')
    fields+=f'<label>Папка<select name="folder_id">{rv.options(folders,"" if new or row["folder_id"] is None else str(row["folder_id"]),"Без папки")}</select></label>'
    fields+=v.form_input('Теги через запятую','tags',value='' if new else ', '.join(w.note_tags(db,row['id'])),attrs='maxlength=512')
    if not new: fields+=f'<input type="hidden" name="version" value="{row["version"]}">'
    fields+=textarea('Markdown · чек-листы - [ ] / - [x]','body','' if new else row['body'])
    label='Новая заметка' if new else 'Редактировать заметку'
    body=f'<h1>{label}</h1><p class="muted">Только для вашего аккаунта. Заметки не публикуются автоматически.</p>'+form(ctx,'/research/note' if new else note_path(row['id']),'new' if new else 'edit',fields,'Сохранить заметку',primary=True)
    return rv.shell(ctx,'notes',body,label)


def note_page(ctx,db,row):
    item=row['id'];path=note_path(item);archived=row['archived']
    body=f'<a href="/research?tab=notes{"&amp;archive=1" if archived else ""}">← Мои заметки</a><h1>{v.e(row["title"])}</h1><p class="muted">{v.date(row["updated_at"])} · Только вам · v{row["version"]} · {v.e(row["folder"] or "Без папки")}</p><div class="research-tags">{tag_html(w.note_tags(db,item))}</div>'
    if archived: body+='<p class="alert">Заметка в архиве.</p>'
    body+=f'<div class="actions research-tools"><a class="button quiet" href="{path}/download">Скачать Markdown</a><a class="button quiet" href="{path}/export">JSON</a>'
    if not archived: body+=f'<a class="button primary" href="{path}/edit">Редактировать</a>'
    body+='</div>'+markdown.render(row['body'])
    action='restore' if archived else 'archive'
    label='Восстановить заметку' if archived else 'Архивировать заметку'
    body+=form(ctx,path,action,'<label class="choice"><input type="checkbox" name="confirm" value="yes" required>Подтверждаю изменение статуса</label>',label,{'version':row['version']})
    return rv.shell(ctx,'notes',body,row['title'])


def collection(ctx,db,query):
    rows,total,page,opts=w.collection_rows(db,ctx,query)
    body='<h1>Закладки</h1><p class="muted">Личная коллекция доступных объектов: публикации, репозитории, Wiki и фрагменты кода.</p>'
    body+=f'<form class="filters" method="get" action="/research"><input type="hidden" name="tab" value="bookmarks"><label>Тип<select name="kind">{rv.options(w.BOOKMARKS,opts["kind"],"Все типы")}</select></label>{v.form_input("Поиск","q",kind="search",value=opts["q"],attrs="maxlength=120")}<button>Найти</button></form>'
    for row in rows:
        kind=row['kind'];item=row['item']
        if kind=='publication': path=f'/research/work/{item}'
        elif kind=='snippet': path=snippet_path(item)
        else:
            path=f'/repo/{v.e(row["author"])}/{v.e(row["repo"])}'
            if kind=='wiki': path+='/wiki/'+v.e(row['slug'])
        body+=f'<article class="research-card"><span class="tag">{w.BOOKMARKS[kind]}</span><h3><a href="{path}">{v.e(row["title"])}</a></h3><p class="muted">{v.e(row["author"])}</p>'+bookmark_button(ctx,db,kind,item)+'</article>'
    if not rows: body+='<div class="empty">Доступных закладок нет.</div>'
    return rv.shell(ctx,'bookmarks',body+rv.pagination('bookmarks',page,total,opts),'Закладки',total)
