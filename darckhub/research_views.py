"""Research Workspace: серверный HTML, данные только из проверенной области."""
import difflib

from . import markdown, research as r, views as v
from .collab_views import form

TABS={
    'catalog':('Каталог исследований','file'),
    'search':('Поиск по Workspace','search'),
    'accessible':('Доступные материалы','lock'),
    'mine':('Мои исследования','repo'),
    'drafts':('Черновики','file'),
    'bookmarks':('Закладки','star'),
    'snippets':('Snippets','file'),
    'notes':('Мои заметки','file'),
}
DESCRIPTIONS={
    'catalog':'Публичные технические публикации, исследования и инженерные материалы.',
    'accessible':'Опубликованные материалы, доступные вам с учётом текущих прав на репозитории.',
    'mine':'Ваши опубликованные и архивированные работы. Черновики вынесены в отдельный раздел.',
    'drafts':'Ваши личные черновики. Незавершённые редакции не видны другим пользователям.',
    'bookmarks':'Сохранённые доступные объекты. Если доступ отозван, материал исключается из списка.',
    'snippets':'Версионируемые фрагменты исходного кода.',
    'notes':'Ваше личное хранилище заметок.',
}


def options(values,selected='',empty=None):
    start=f'<option value="">{v.e(empty)}</option>' if empty is not None else ''
    return start+''.join(f'<option value="{v.e(key)}"{" selected" if key==selected else ""}>{v.e(label)}</option>'
                         for key,label in values.items())


def shell(ctx,tab,body,title=None,count=None):
    nav=''.join(f'<a class="list-link {"selected" if key==tab else ""}" href="{v.url("/research",tab=key)}"'
                f'{" aria-current=page" if key==tab else ""}>{v.icon(icon)} {v.e(label)}</a>'
                for key,(label,icon) in TABS.items() if ctx.user or key in ('catalog','search','snippets'))
    left=v.panel('Research Workspace','<nav class="research-nav" aria-label="Разделы Research Workspace">'+nav+'</nav>','research-navigation')
    if ctx.user and ctx.user['admin']:
        left+=v.panel('Модерация','<a class="list-link" href="/research/moderation">Модерация исследований</a>')
    if ctx.user:
        left+=v.panel('Личное пространство','<p class="muted">Черновики и личные заметки доступны только автору. Привязка к репозиторию не меняет его права.</p><a class="button primary" href="/research/new">Новый черновик</a>')
    else:
        left+=v.panel('Рабочее пространство','<p class="muted">Войдите, чтобы создавать черновики и сохранять материалы.</p><a class="button quiet" href="/login">Войти</a>')
    right=''
    if count is not None:
        right+=v.panel('Результаты','<div class="research-counter"><strong>'+str(count)+'</strong><span>В текущей выдаче</span></div><p class="muted">Счётчик учитывает фильтры и область доступа.</p>')
    cats=''.join(f'<a class="list-link" href="{v.url("/research",tab="catalog",category=key)}">{v.e(label)}</a>' for key,label in r.CATEGORIES.items())
    right+=v.panel('Категории',cats)
    right+=v.panel('Работа с материалами','<a class="list-link" href="/research?tab=search">'+v.icon('search')+' Поиск по всем разделам</a><p class="muted">Поиск учитывает текущие права. Для личных материалов выберите доступную область.</p><a class="list-link" href="/docs">Документация</a>')
    content=f'<div class="workspace explore-grid research-grid"><aside>{left}</aside><section class="panel research-panel"><div class="eyebrow">DARCKHUB / RESEARCH WORKSPACE</div>{body}</section><aside>{right}</aside></div>'
    return v.layout(ctx,title or TABS.get(tab,('Исследования',))[0],content,'research')


def filter_form(tab,opts):
    return f'''<form class="filters research-filters" method="get" action="/research"><input type="hidden" name="tab" value="{v.e(tab)}">
        <label class="filter-search">Поиск<input type="search" name="q" value="{v.e(opts["q"])}" maxlength="120" placeholder="Название, текст, автор, тег"></label>
        <label>Категория<select name="category">{options(r.CATEGORIES,opts["category"],"Все категории")}</select></label>
        <label>Тип материала<select name="kind">{options(r.KINDS,opts["kind"],"Все типы")}</select></label>
        {v.form_input("Автор (псевдоним)","author",value=opts["author"],attrs="maxlength=32")}
        {v.form_input("Тег","tag",value=opts["tag"],attrs="maxlength=32")}
        {v.form_input("Дата с","from",kind="date",value=opts["from"])}
        {v.form_input("Дата по","to",kind="date",value=opts["to"])}
        <label>Сортировка<select name="sort">{options({"recent":"Сначала новые","oldest":"Сначала старые","title":"По названию"},opts["sort"])}</select></label>
        <div class="actions"><button type="submit">Применить</button><a class="button quiet" href="{v.url("/research",tab=tab)}">Сбросить</a></div>
        </form>'''


def tags(db,row,draft=False):
    revision=None if draft else (row['revision'] if 'revision' in row.keys() else row['published_revision'])
    return ''.join(f'<span class="tag">{v.e(t)}</span>' for t in r.tags_for(db,row['id'],revision))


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
        'Даже при выборе публичной видимости черновик остаётся личным. Область доступа и привязка фиксируются при создании.</p>'+
        form(ctx,'/research','new',fields,'Создать черновик',primary=True))
    return shell(ctx,'drafts',body,'Новый черновик')


def confirmation(ctx,item,action,fields,label,description):
    return form(ctx,f'/research/work/{item}',action,
        f'<label class="choice"><input type="checkbox" name="confirm" value="yes" required>{v.e(description)}</label>',
        label,fields,primary=action in ('publish','restore'))


def metadata(row):
    return (f'<div class="research-card-meta"><a href="/u/{v.e(row["author"])}">{v.icon("user")} {v.e(row["author"])}</a>'
            f'<span>{v.date(row["display_at"])}</span></div>'
            f'<div class="research-tags"><span class="tag">{v.e(r.CATEGORIES[row["category"]])}</span>'
            f'<span class="tag">{v.e(r.KINDS[row["kind"]])}</span><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span></div>')


def content(row):
    body=f'<h2>Аннотация</h2><p class="discussion-text">{v.e(row["abstract"] or "Без аннотации")}</p>'
    if row['license']:
        body+=f'<p>Лицензия / условия: {v.e(row["license"])}</p>'
    body+='<h2>Содержание</h2>'+(markdown.render(row['body']) if row['body'] else '<p class="muted">Содержание пока пусто.</p>')
    return body


def detail(ctx,db,row,draft=False,git=None):
    if draft:
        return editor(ctx,db,row)
    state=row['state'];item=row['id']
    revision=row['revision'] if 'revision' in row.keys() else row['published_revision']
    path=f'/research/work/{item}'
    body=f'<a href="/research">← К каталогу</a><div class="heading-row research-title"><h1>{v.e(row["title"])}</h1><span class="research-state {state}">{v.e(r.STATES[state])}</span></div>'
    body+=metadata(row)+'<div class="research-tags">'+tags(db,row)+'</div>'
    if row['scope']=='repository':
        body+=f'<p class="muted">Репозиторий: <a href="/repo/{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}">{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}</a></p>'
    body+=f'<p class="muted">Опубликованная ревизия: {revision} · Текущая: {row["published_revision"]}</p>'
    body+=f'<div class="actions research-tools"><a class="button quiet" href="{path}/history">История</a><a class="button quiet" href="{path}/revision/{revision}/download">Скачать Markdown</a><a class="button quiet" href="{path}/revision/{revision}/export">JSON · Метаданные</a>'
    if revision!=row['published_revision']:
        body+=f'<a class="button quiet" href="{path}">Текущая ревизия</a>'
    body+='</div>'+content(row)
    from . import research_extra_views
    body+=research_extra_views.snapshot_sections(ctx,db,git,row)
    if row['state']=='published' and ctx.user:
        saved=r.is_bookmarked(db,r.uid(ctx),item)
        body+=form(ctx,'/research','bookmark','', 'Убрать из закладок' if saved else 'Сохранить в закладки',
                   {'item':item,'enabled':'no' if saved else 'yes'})
    if revision==row['published_revision'] and r.may_edit(db,ctx,row):
        body+='<section class="research-editor-actions"><h2>Управление публикацией</h2>'
        if db.execute('SELECT 1 FROM research_drafts WHERE publication_id=?',(item,)).fetchone():
            body+=f'<a class="button primary" href="/research/draft/{item}">Открыть черновик новой ревизии</a>'
        elif revision<r.MAX_REVISIONS:
            body+=form(ctx,path,'edit','<p class="muted">Создать личную копию текущей ревизии. Опубликованный материал не изменится.</p>',
                       'Создать черновик новой ревизии',{'revision':revision},primary=True)
        if state=='published':
            body+=confirmation(ctx,item,'archive',{'revision':revision},'Архивировать',
                'Снять работу и всю её историю с общего просмотра')
        else:
            body+=confirmation(ctx,item,'restore',{'revision':revision},'Восстановить публикацию',
                'Вернуть сохранённую ревизию и её историю в исходную область доступа')
        body+='</section>'
    return shell(ctx,'catalog' if state=='published' else 'mine',body,row['title'])


def editor(ctx,db,row,preview_tags=None):
    item=row['id'];path=f'/research/draft/{item}'
    preview=preview_tags is not None
    values=r.tags_for(db,item) if not preview else preview_tags
    body=f'<a href="/research?tab=drafts">← К черновикам</a><div class="heading-row research-title"><h1>{v.e(row["title"])}</h1><span class="research-state draft">Черновик</span></div>'
    body+=metadata(row)+f'<p class="muted">Версия черновика: {row["version"]} · Видимость только автору · Базовая ревизия: {row["base_revision"] or "первая публикация"}</p>'
    if row['scope']=='repository':
        body+=f'<p class="muted">Репозиторий: <a href="/repo/{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}">{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}</a></p>'
    if row['published_revision']:
        body+=f'<a class="button quiet" href="/research/work/{item}">К сохранённой публикации</a>'
    if preview:
        body+='<p class="alert">Предпросмотр несохранённых изменений. Публикация не изменена.</p>'
    if r.may_edit(db,ctx,row):
        body+=f'<section class="research-editor-actions"><h2>Воспроизводимость</h2><p class="muted">Сохраните текст перед переходом. Паспорт эксперимента, источники и Git-артефакты входят в общий снимок черновика.</p><a class="button quiet" href="{path}/metadata">Метаданные исследования</a></section>'
        fields=(v.form_input('Название','title',value=row['title'],attrs='required maxlength=120')+
            f'<label>Аннотация<textarea name="abstract" rows="4" maxlength="600">{v.e(row["abstract"])}</textarea></label>'+
            f'<label>Категория<select name="category">{options(r.CATEGORIES,row["category"])}</select></label>'+
            f'<label>Тип материала<select name="kind">{options(r.KINDS,row["kind"])}</select></label>'+
            v.form_input('Теги через запятую (до 12)','tags',value=', '.join(values),attrs='maxlength=512')+
            v.form_input('Лицензия / условия','license',value=row['license'],attrs='maxlength=120')+
            f'<label>Markdown<textarea class="research-source" name="body" rows="18" maxlength="65536" spellcheck="false">\n{v.e(row["body"])}</textarea></label>')
        help_text=('<details class="markdown-help"><summary>Поддерживаемый Markdown</summary><p># Заголовки, **жирный**, *курсив*, '
            '`код`, списки, &gt; цитаты, таблицы с разделителями |, блоки из трёх обратных кавычек, '
            'ссылки [текст](https://...). Источники можно перечислить в тексте или в отдельной форме метаданных. Внутренние ссылки на Wiki и Snippets не встраивают содержимое. HTML и изображения не загружаются. '
            'До 64 КиБ UTF-8, 4096 строк, до 4096 символов в строке.</p></details>')
        body+=f'<form class="stack research-editor" method="post" action="{path}/save">{v.csrf(ctx)}<input type="hidden" name="version" value="{row["version"]}"><input type="hidden" name="base_revision" value="{row["base_revision"] or 0}">{fields}{help_text}<div class="actions"><button type="submit" class="primary">Сохранить черновик</button><button type="submit" class="quiet" formaction="{path}/preview">Предпросмотр</button></div></form>'
    else:
        body+='<p class="alert">Нет текущего права записи в репозиторий.</p>'
    body+='<section class="research-preview"><div class="eyebrow">'+('ПРЕДПРОСМОТР · НЕ СОХРАНЕНО' if preview else 'СОХРАНЁННЫЙ СНИМОК ЧЕРНОВИКА')+'</div><h2>'+v.e(row['title'])+'</h2><div class="research-tags">'+''.join(f'<span class="tag">{v.e(t)}</span>' for t in values)+'</div>'+content(row)+'</section>'
    if not preview and r.may_edit(db,ctx,row) and row['body'].strip():
        body+='<section class="research-editor-actions"><h2>Публикация</h2><p class="muted">Будет опубликован только сохранённый снимок выше. Несохранённые поля редактора не войдут в ревизию.</p>'
        if row['state']=='archived':
            body+='<p class="alert">Публикация новой ревизии восстановит доступ к работе и её истории.</p>'
        body+=confirmation(ctx,item,'publish',{'version':row['version'],'base_revision':row['base_revision'] or 0},
                           'Опубликовать ревизию',f'Подтверждаю публикацию в области «{r.SCOPES[row["scope"]]}»')
        body+='</section>'
    return shell(ctx,'drafts',body,row['title'])


def history(ctx,row,revisions):
    item=row['id'];path=f'/research/work/{item}'
    body=f'<a href="{path}">← К публикации</a><h1>История ревизий</h1><p class="muted">{v.e(row["title"])} · {v.e(r.SCOPES[row["scope"]])}</p>'
    for rev in revisions:
        number=rev['revision']
        body+=f'<article class="discussion-row"><div><h3><a href="{path}/revision/{number}">r{number} · {v.e(rev["title"])}</a></h3><p class="muted">{v.date(rev["created_at"])}'+(' · Текущая' if number==row['published_revision'] else '')+'</p></div>'
        if number>1:
            body+=f'<a class="button quiet" href="{path}/compare?from={number-1}&amp;to={number}">Сравнить с r{number-1}</a>'
        body+='</article>'
    if len(revisions)>1:
        choices={str(rev['revision']):f'r{rev["revision"]}' for rev in revisions}
        body+=f'<form method="get" class="stack" action="{path}/compare"><h2>Сравнить ревизии</h2><label>От<select name="from">{options(choices,str(revisions[-1]["revision"]))}</select></label><label>До<select name="to">{options(choices,str(revisions[0]["revision"]))}</select></label><button type="submit">Сравнить</button></form>'
    return shell(ctx,'catalog',body,'История ревизий')


def compare(ctx,db,left,right,git=None):
    path=f'/research/work/{left["id"]}'
    a,b=left['revision'],right['revision']
    body=f'<a href="{path}/history">← История</a><h1>Сравнение r{a} → r{b}</h1><p class="muted">Изменения метаданных и текста</p>'
    for key,label in (('title','Название'),('abstract','Аннотация'),('license','Лицензия'),('category','Категория'),('kind','Тип')):
        if left[key]!=right[key]:
            body+=f'<h3>{label}</h3><div class="research-diff"><pre class="diff-del">− {v.e(left[key])}</pre><pre class="diff-add">+ {v.e(right[key])}</pre></div>'
    lt,rt=r.tags_for(db,left['id'],a),r.tags_for(db,right['id'],b)
    if lt!=rt:
        body+='<h3>Теги</h3><p>'+v.e(', '.join(lt))+' → '+v.e(', '.join(rt))+'</p>'
    from . import research_extra_views
    body+=research_extra_views.compare_metadata(ctx,db,git,left,right)
    if left['body']==right['body']:
        body+='<p class="muted">Текст не изменился.</p>'
    else:
        old,new=left['body'].split('\n'),right['body'].split('\n')
        body+='<h2>Изменения текста</h2><div class="research-diff">'
        if len(old)+len(new)>2000:
            # Граница сложности SequenceMatcher. Полные снимки всегда доступны.
            body+=f'<p>Большой материал: сравните полные снимки.</p><div class="actions"><a href="{path}/revision/{a}">r{a}</a><a href="{path}/revision/{b}">r{b}</a></div>'
        else:
            for line in difflib.unified_diff(old,new,fromfile=f'r{a}',tofile=f'r{b}',lineterm=''):
                cls='diff-add' if line.startswith('+') else 'diff-del' if line.startswith('-') else 'diff-context'
                body+=f'<pre class="{cls}">{v.e(line)}</pre>'
        body+='</div>'
    return shell(ctx,'catalog',body,'Сравнение ревизий')
