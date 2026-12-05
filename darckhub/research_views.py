"""Research Workspace: серверный HTML, данные только из проверенной области."""
from . import research as r, views as v
from .collab_views import form

TABS={
    'catalog':('Каталог исследований','file'),
    'accessible':('Доступные материалы','lock'),
    'mine':('Мои исследования','repo'),
    'drafts':('Черновики','file'),
    'bookmarks':('Закладки','star'),
    'notes':('Мои заметки','file'),
}
DESCRIPTIONS={
    'catalog':'Публичные технические публикации, исследования и инженерные материалы.',
    'accessible':'Опубликованные материалы, доступные вам с учётом текущих прав на репозитории.',
    'mine':'Ваши опубликованные и архивированные работы. Черновики вынесены в отдельный раздел.',
    'drafts':'Ваши личные черновики. Незавершённые редакции не видны другим пользователям.',
    'bookmarks':'Сохранённые доступные публикации. Если доступ отозван, материал исключается из списка.',
    'notes':'Ваше личное хранилище заметок. Создание и редактирование появятся на этапе 07.',
}


def options(values,selected='',empty=None):
    start=f'<option value="">{v.e(empty)}</option>' if empty is not None else ''
    return start+''.join(f'<option value="{v.e(key)}"{" selected" if key==selected else ""}>{v.e(label)}</option>'
                         for key,label in values.items())


def shell(ctx,tab,body,title=None,count=None):
    nav=''.join(f'<a class="list-link {"selected" if key==tab else ""}" href="{v.url("/research",tab=key)}"'
                f'{" aria-current=page" if key==tab else ""}>{v.icon(icon)} {v.e(label)}</a>'
                for key,(label,icon) in TABS.items() if ctx.user or key=='catalog')
    left=v.panel('Research Hub',nav)
    if ctx.user:
        left+=v.panel('Личное пространство','<p class="muted">Черновики и личные заметки доступны только автору. Привязка к репозиторию не меняет его права.</p><a class="button primary" href="/research/new">Новый черновик</a>')
    else:
        left+=v.panel('Рабочее пространство','<p class="muted">Войдите, чтобы создавать черновики и сохранять материалы.</p><a class="button quiet" href="/login">Войти</a>')
    right=''
    if count is not None:
        right+=v.panel('Результаты','<div class="research-counter"><strong>'+str(count)+'</strong><span>В текущей выдаче</span></div><p class="muted">Счётчик учитывает фильтры и область доступа.</p>')
    cats=''.join(f'<a class="list-link" href="{v.url("/research",tab="catalog",category=key)}">{v.e(label)}</a>' for key,label in r.CATEGORIES.items())
    right+=v.panel('Категории',cats)
    right+=v.panel('Этап разработки','<span class="tag">v0.5.0 · Research Hub</span><p class="muted">Каталог и карточка черновика готовы. Редактор, публикация ревизий, Wiki и Snippets — следующие этапы.</p>')
    content=f'<div class="workspace explore-grid research-grid"><aside>{left}</aside><section class="panel research-panel"><div class="eyebrow">DARCKHUB / RESEARCH WORKSPACE</div>{body}</section><aside>{right}</aside></div>'
    return v.layout(ctx,title or TABS.get(tab,('Исследования',))[0],content,'research')


def filter_form(tab,opts):
    return f'''<form class="filters research-filters" method="get" action="/research"><input type="hidden" name="tab" value="{v.e(tab)}">
        <label class="filter-search">Поиск<input type="search" name="q" value="{v.e(opts["q"])}" maxlength="120" placeholder="Название, аннотация, автор"></label>
        <label>Категория<select name="category">{options(r.CATEGORIES,opts["category"],"Все категории")}</select></label>
        <label>Тип материала<select name="kind">{options(r.KINDS,opts["kind"],"Все типы")}</select></label>
        {v.form_input("Автор (псевдоним)","author",value=opts["author"],attrs="maxlength=32")}
        {v.form_input("Дата с","from",kind="date",value=opts["from"])}
        {v.form_input("Дата по","to",kind="date",value=opts["to"])}
        <label>Сортировка<select name="sort">{options({"recent":"Сначала новые","oldest":"Сначала старые","title":"По названию"},opts["sort"])}</select></label>
        <div class="actions"><button type="submit">Применить</button><a class="button quiet" href="{v.url("/research",tab=tab)}">Сбросить</a></div>
        </form>'''


def tags(db,row,draft=False):
    if draft:
        rows=db.execute('SELECT tag FROM research_draft_tags WHERE publication_id=? ORDER BY tag LIMIT 12',(row['id'],)).fetchall()
    else:
        rows=db.execute('SELECT tag FROM research_revision_tags WHERE publication_id=? AND revision=? ORDER BY tag LIMIT 12',(row['id'],row['published_revision'])).fetchall()
    return ''.join(f'<span class="tag">{v.e(t["tag"])}</span>' for t in rows)


def card(db,row,draft=False):
    item=row['id'];path=f'/research/draft/{item}' if draft else f'/research/work/{item}'
    state='draft' if draft else row['state']
    return f'''<article class="research-card">
        <div class="research-card-heading"><div><div class="actions"><span class="tag">{v.e(r.KINDS[row["kind"]])}</span><span class="research-state {state}">{v.e(r.STATES[state])}</span></div>
        <h3><a href="{path}">{v.e(row["title"])}</a></h3></div><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span></div>
        <p class="discussion-text">{v.e(row["abstract"] or "Без аннотации")}</p>
        <div class="research-card-meta"><a href="/u/{v.e(row["author"])}">{v.icon("user")} {v.e(row["author"])}</a><span>{v.icon("clock")} {v.date(row["display_at"])}</span></div>
        <div class="research-tags"><span class="tag">{v.e(r.CATEGORIES[row["category"]])}</span>{tags(db,row,draft)}</div></article>'''


def pagination(tab,page,total,params):
    links=''
    if page>1: links+=f'<a class="button quiet" href="{v.url("/research",tab=tab,page=page-1,**params)}">Назад</a>'
    if page*r.PAGE_SIZE<total: links+=f'<a class="button quiet" href="{v.url("/research",tab=tab,page=page+1,**params)}">Далее</a>'
    return f'<div class="pagination"><span class="muted">{total} результатов · страница {page}</span><div>{links}</div></div>'


def library(ctx,db,tab,query):
    rows,count,page,opts=r.listing(db,ctx,tab,query)
    add='<a class="button primary" href="/research/new">'+v.icon("plus")+' Черновик</a>' if ctx.user else ''
    body=f'<div class="heading-row"><div><h1>{v.e(TABS[tab][0])}</h1><p class="muted">{v.e(DESCRIPTIONS[tab])}</p></div>{add}</div>'
    body+=filter_form(tab,opts)
    if rows:
        body+='<div class="research-card-list">'+''.join(card(db,row,tab=='drafts') for row in rows)+'</div>'
    else:
        body+='<div class="empty">'+v.icon('file')+'<h3>Материалов нет</h3><p>Нет доступных работ, соответствующих этим фильтрам.</p>'
        if tab=='drafts': body+='<a class="button primary" href="/research/new">Создать черновик</a>'
        body+='</div>'
    return shell(ctx,tab,body+pagination(tab,page,count,opts),count=count)


def create_form(ctx,db):
    user_id=r.require(ctx)
    repos=r.writable_repositories(db,user_id)
    repo_options='<option value="">Не связывать с репозиторием</option>'+''.join(
        f'<option value="{x["id"]}">{v.e(x["username"])}/{v.e(x["name"])}</option>' for x in repos)
    fields=(v.form_input('Название','title',attrs='required maxlength=120')+
        '<label>Аннотация<textarea name="abstract" rows="4" maxlength="600"></textarea></label>'+
        f'<label>Категория<select name="category">{options(r.CATEGORIES,"development")}</select></label>'+
        f'<label>Тип материала<select name="kind">{options(r.KINDS,"article")}</select></label>'+
        f'<label>Планируемая видимость<select name="scope">{options(r.SCOPES,"personal")}</select></label>'+
        f'<label>Репозиторий (только для области «По правам репозитория»)<select name="repo_id">{repo_options}</select></label>')
    body=('<h1>Новый черновик</h1><p class="muted">Заполните карточку будущей работы. '
        'Даже при выборе публичной видимости черновик остаётся личным. Полный текст, история и публикация появятся на этапе 03.</p>'+
        form(ctx,'/research','new',fields,'Создать черновик',primary=True))
    return shell(ctx,'drafts',body,'Новый черновик')


def detail(ctx,db,row,draft=False):
    state='draft' if draft else row['state'];item=row['id']
    tab='drafts' if draft else 'catalog'
    body=f'<a href="{v.url("/research",tab=tab)}">← К каталогу</a><div class="heading-row research-title"><h1>{v.e(row["title"])}</h1><span class="research-state {state}">{v.e(r.STATES[state])}</span></div>'
    body+=f'<div class="research-card-meta"><a href="/u/{v.e(row["author"])}">{v.icon("user")} {v.e(row["author"])}</a><span>{v.date(row["display_at"])}</span></div><div class="research-tags"><span class="tag">{v.e(r.CATEGORIES[row["category"]])}</span><span class="tag">{v.e(r.KINDS[row["kind"]])}</span><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span>{tags(db,row,draft)}</div>'
    if row['scope']=='repository':
        body+=f'<p class="muted">Репозиторий: <a href="/repo/{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}">{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}</a></p>'
    body+=f'<h2>Аннотация</h2><p class="discussion-text">{v.e(row["abstract"] or "Без аннотации")}</p>'
    if draft:
        body+=f'<p class="muted">Версия черновика: {row["version"]} · Видимость только автору</p><p class="alert">Полный редактор и публикация — следующий этап разработки.</p>'
    else:
        body+=f'<p class="muted">Опубликованная ревизия: {row["published_revision"]}</p>'
    if row['license']:
        body+=f'<p>Лицензия / условия: {v.e(row["license"])}</p>'
    if row['body']:
        body+=f'<h2>Содержание</h2><pre class="research-text">{v.e(row["body"])}</pre>'
    if not draft and row['state']=='published' and ctx.user:
        saved=r.is_bookmarked(db,r.uid(ctx),item)
        body+=form(ctx,'/research','bookmark','', 'Убрать из закладок' if saved else 'Сохранить в закладки',
                   {'item':item,'enabled':'no' if saved else 'yes'})
    return shell(ctx,tab,body,row['title'])


def notes(ctx,db,query):
    rows,total,page,q=r.personal_notes(db,ctx,query)
    body=f'<h1>Мои заметки</h1><p class="muted">{v.e(DESCRIPTIONS["notes"])}</p><form class="filters" action="/research" method="get"><input type="hidden" name="tab" value="notes">{v.form_input("Поиск","q",kind="search",value=q,attrs="maxlength=120")}<button type="submit">Найти</button></form>'
    body+=''.join(f'<article class="discussion-row"><div><h3><a href="/research/note/{row["id"]}">{v.e(row["title"])}</a></h3><p class="muted">{v.e(row["folder"] or "Без папки")} · {v.date(row["updated_at"])}</p></div></article>' for row in rows) or '<div class="empty">Личных заметок пока нет.</div>'
    return shell(ctx,'notes',body+pagination('notes',page,total,{'q':q}),count=total)


def note(ctx,row):
    body=f'<a href="/research?tab=notes">← Мои заметки</a><h1>{v.e(row["title"])}</h1><p class="muted">{v.date(row["updated_at"])} · Только вам</p><pre class="research-text">{v.e(row["body"])}</pre>'
    return shell(ctx,'notes',body,row['title'])
