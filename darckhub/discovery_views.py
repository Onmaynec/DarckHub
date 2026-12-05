"""Локализованные экраны личного каталога. Только серверный HTML."""
from . import views as v
from .discovery import PAGE_SIZE


def tr(ui, ru, en):
    return en if ui == 'en' else ru


def switcher(path, ui, **params):
    return '<nav class="locale-switch" aria-label="Language / Язык">'+''.join(
        f'<a class="button quiet" lang="{lang}" {"aria-current=page" if ui==lang else ""} href="{v.url(path,ui=lang,**params)}">{lang.upper()}</a>'
        for lang in ('ru','en'))+'</nav>'


def option(value, text, selected):
    return f'<option value="{v.e(value)}"{" selected" if selected==value else ""}>{v.e(text)}</option>'


def catalog(ctx, data):
    ui=data['ui']
    t=lambda ru,en: tr(ui,ru,en)
    filters={key:data[key] for key in ('q','lang','sort','visibility','role','topic','ui')}
    link=lambda **updates: v.url('/mine',**{**filters,**updates})
    topic_links=''.join(f'<a class="list-link{" selected" if r["topic"]==data["topic"] else ""}" href="{link(topic=r["topic"])}"><span>{v.e(r["topic"])}</span><span class="muted">{r["count"]}</span></a>' for r in data['topic_counts'])
    left=v.panel(t('Личные темы','Personal topics'),
        f'<p class="muted">{t("Темы видны только вам.","Topics are only visible to you.")}</p>'
        f'<a class="list-link" href="{link(topic="")}">{t("Все темы","All topics")}</a>'
        +(topic_links or f'<p class="muted">{t("Добавьте темы к своим проектам.","Add topics to your projects.")}</p>'))
    left+=v.panel(t('Навигация','Navigation'),
                  f'<a class="list-link selected" href="/mine?ui={ui}">{v.icon("repo")} {t("Мои репозитории","My repositories")}</a>'
                  f'<a class="list-link" lang="ru" href="/">{v.icon("home")} Общий обзор</a>')
    options={
        'lang': [('', t('Все языки','All languages'))]+[(r['language'],t('Другой','Other') if r['language']=='Другой' else r['language']) for r in data['language_counts']],
        'role': [('',t('Все роли','All roles')),('owner',t('Владелец','Owner')),('reader',t('Читатель','Reader')),('contributor',t('Участник','Contributor'))],
        'visibility': [('',t('Любая','Any')),('public',t('Публичный','Public')),('private',t('Приватный','Private'))],
        'sort': [('updated',t('По обновлению','Recently updated')),('created',t('По созданию','Recently created')),('name',t('По имени','Name')),('stars',t('По звёздам','Stars'))],
    }
    # Preserve valid filters even if a selected language no longer has matching repositories.
    if data['lang'] and not any(x[0]==data['lang'] for x in options['lang']):
        options['lang'].append((data['lang'],data['lang']))
    def select(key,label):
        return f'<label>{label}<select name="{key}">'+''.join(option(value,text,data[key]) for value,text in options[key])+'</select></label>'
    rows=[]
    for repo in data['repos']:
        topics=''.join(f'<a class="tag topic-chip" href="{link(topic=topic)}">{v.e(topic)}</a>' for topic in data['topics'][repo['id']])
        rows.append(f'<article class="repo-row"><div class="repo-symbol">{v.icon("repo")}</div><div class="repo-details">'
                    f'<h3><a href="{v.repo_url(repo)}"><span class="muted">{v.e(repo["username"])} / </span>{v.e(repo["name"])}</a></h3>'
                    f'<p>{v.e(repo["description"] or t("Без описания","No description"))}</p>'
                    f'<div class="topic-list"><span class="tag">{v.e(t("Другой","Other") if repo["language"]=="Другой" else repo["language"])}</span>{topics}</div>'
                    f'<a class="topic-edit" href="{v.url(v.repo_url(repo)+"/labels",ui=ui)}">{t("Изменить личные темы","Edit personal topics")}</a></div>'
                    f'<div class="repo-meta"><span>{v.icon("star")} {repo["star_count"]}</span><span>{v.icon("clock")} {v.date(repo["updated_at"])}</span>'
                    f'<span class="tag">{v.icon("lock" if repo["visibility"]=="private" else "globe")} {t("Приватный","Private") if repo["visibility"]=="private" else t("Публичный","Public")}</span></div></article>')
    listing=''.join(rows) or f'<div class="empty">{v.icon("repo")}<h3>{t("Нет подходящих репозиториев","No matching repositories")}</h3><p>{t("Измените фильтры или создайте проект.","Change filters or create a project.")}</p><a class="button quiet" href="/mine?ui={ui}">{t("Сбросить фильтры","Reset filters")}</a></div>'
    page,total=data['page'],data['total']
    previous=f'<a class="button quiet" href="{link(page=page-1)}">{t("Назад","Previous")}</a>' if page>1 else ''
    following=f'<a class="button quiet" href="{link(page=page+1)}">{t("Далее","Next")}</a>' if page*PAGE_SIZE<total else ''
    pagination=f'<div class="pagination"><span class="muted">{total} {t("результатов · страница","results · page")} {page}</span><div>{previous}{following}</div></div>'
    title=t('Мои и доступные репозитории','My repositories')
    switch=switcher('/mine',ui,**{k:x for k,x in filters.items() if k!='ui'},page=page)
    center=f'''<section class="panel catalog discovery-catalog"><div class="eyebrow">DARCKHUB / DISCOVERY</div>
    <div class="heading-row"><div><h1>{title}</h1><p class="muted">{t("Личное рабочее пространство: собственные и назначенные проекты.","Your workspace: owned and assigned projects.")}</p></div>{switch}</div>
    <form class="filters discovery-filters" action="/mine" method="get"><input type="hidden" name="ui" value="{ui}">
    <label class="filter-search">{t("Поиск","Search")}<input type="search" name="q" value="{v.e(data["q"])}" maxlength="120" placeholder="{t("Имя, автор, описание, тема","Name, author, description, topic")}"></label>
    <label>{t("Тема","Topic")}<input name="topic" maxlength="24" value="{v.e(data["topic"])}" placeholder="{t("Все темы","All topics")}"></label>
    {select("lang",t("Язык кода","Language"))}{select("role",t("Роль","Role"))}{select("visibility",t("Видимость","Visibility"))}{select("sort",t("Сортировка","Sort"))}
    <div class="discovery-actions"><button type="submit" class="primary">{v.icon("search")} {t("Найти","Search")}</button><a class="button quiet" href="/mine?ui={ui}">{t("Сбросить","Reset")}</a></div></form>{listing}{pagination}</section>'''
    right=v.panel(t('Рабочее пространство','Workspace'),
                  f'<div class="stat-grid"><div><strong>{data["available"]}</strong><span>{t("Доступно","Available")}</span></div><div><strong>{total}</strong><span>{t("Найдено","Matched")}</span></div></div>'
                  f'<p class="muted">{t("Список обновляется при изменении прав. Скрытые проекты не отображаются.","The list reflects current access. Hidden projects are excluded.")}</p>'
                  f'<a class="button primary" href="/new">{v.icon("plus")} {t("Новый проект","New project")}</a>')
    return v.layout(ctx,title,f'<div class="workspace explore-grid discovery-grid"><aside>{left}</aside>{center}<aside>{right}</aside></div>','mine',locale=ui)


def edit(ctx, repo, topics, ui, error=False, saved=False):
    t=lambda ru,en: tr(ui,ru,en)
    path=v.repo_url(repo)+'/labels'
    title=t('Личные темы репозитория','Personal repository topics')
    message=v.error_box(t('До 8 тем, каждая от 1 до 24 символов: буквы, цифры, дефис или подчёркивание.','Up to 8 topics, each 1–24 characters: letters, digits, hyphens or underscores.') ) if error else ''
    if saved:
        message+=f'<div class="alert" role="status">{t("Темы сохранены.","Topics saved.")}</div>'
    body=f'''<div class="auth-wrap wide"><section class="panel auth"><div class="eyebrow">DISCOVERY / PERSONAL TOPICS</div>
    <div class="heading-row"><div><h1>{title}</h1><p class="muted">{v.e(repo["username"])} / {v.e(repo["name"])}</p></div>{switcher(path,ui)}</div>
    <p>{t("Используйте темы для личной классификации проектов. Другие аккаунты не видят эти данные.","Use topics to organize projects. Other accounts cannot see your labels.")}</p>{message}
    <form method="post" action="{path}" class="stack">{v.csrf(ctx)}<input type="hidden" name="ui" value="{ui}">
    <label>{t("Темы через запятую","Comma-separated topics")}<input name="topics" maxlength="240" value="{v.e(", ".join(topics))}" placeholder="docs, ui, testing"></label>
    <p class="muted">{t("Не более восьми тем. Пустое поле удаляет ваши темы.","Maximum eight topics. Leave blank to clear your labels.")}</p>
    <button class="primary" type="submit">{t("Сохранить темы","Save topics")}</button></form>
    <div class="auth-links"><a href="/mine?ui={ui}">{t("К моим проектам","Back to my projects")}</a><a href="{v.repo_url(repo)}">{t("Открыть репозиторий","Open repository")}</a></div></section></div>'''
    return v.layout(ctx,title,body,'mine',locale=ui)
