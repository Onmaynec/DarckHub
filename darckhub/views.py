"""Серверный HTML: пользовательские строки всегда экранируются."""
import re
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode, quote

from . import __version__
from .access import can_write_ref


def e(value):
    return escape(str(value), quote=True)


def url(path, **params):
    return e(path + ("?" + urlencode(params) if params else ""))


def page_number(raw):
    try:
        return max(1, min(1000000, int(raw)))
    except (ValueError,TypeError):
        return 1


def pagination(path, current_page, total, size, parameter='page', **params):
    page=current_page
    pages=max(1,(total+size-1)//size)
    links=[]
    if page>1:
        links.append(f'<a class="button quiet" href="{url(path,**params,**{parameter:page-1})}">Назад</a>')
    if page<pages:
        links.append(f'<a class="button quiet" href="{url(path,**params,**{parameter:page+1})}">Далее</a>')
    return f'<div class="pagination"><span class="muted">{total} · страница {page} / {pages}</span><div>{"".join(links)}</div></div>'


def repo_url(repo):
    return "/repo/" + quote(repo["username"], safe="") + "/" + quote(repo["name"], safe="")


def date(ts):
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def csrf(ctx):
    return f'<input type="hidden" name="csrf" value="{e(ctx.csrf)}">'


def panel(title, body, extra=""):
    return f'<section class="panel {extra}"><h2>{e(title)}</h2>{body}</section>'


ICONS = {
    "repo": '<path d="M6 3h12l2 3v15H4V6l2-3Z M4 8h16 M9 12h6 M9 16h6"/>',
    "search": '<circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/>',
    "code": '<path d="m8 6-6 6 6 6m8-12 6 6-6 6m-2-15-4 18"/>',
    "branch": '<path d="M6 6v12m0-4c8 0 12-4 12-8"/><circle cx="6" cy="4" r="2"/><circle cx="6" cy="20" r="2"/><circle cx="18" cy="4" r="2"/>',
    "star": '<path d="m12 2 3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1Z"/>',
    "file": '<path d="M6 2h8l5 5v15H6Z M14 2v6h5 M9 13h7 M9 17h7"/>',
    "lock": '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V6a4 4 0 0 1 8 0v4"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l4 2"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',
    "home": '<path d="m3 11 9-8 9 8v10H3Z M9 21v-7h6v7"/>',
}


def icon(name):
    return f'<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONS[name]}</svg>'


def layout(ctx, title, body, active="", *, locale="ru"):
    user = ctx.user
    t = lambda ru,en: en if locale=="en" else ru
    nav_items = [("explore", "/", t("Обзор","Explore")), ("repos", "/?sort=updated", t("Репозитории","Repositories")),
                 ("research", "/research", t("Исследования","Research")), ("community", "/community", t("Сообщество","Community"))]
    if active=="mine":
        nav_items.insert(1,("mine", "/mine?ui="+locale, t("Мои проекты","My projects")))
    nav = "".join(f'<a {"aria-current=page" if active == key else ""} href="{href}">{label}</a>'
                  for key, href, label in nav_items)
    if user:
        admin = f'<a class="button quiet" href="/admin">{t("Админ","Admin")}</a>' if user["admin"] else ""
        account = (f'{admin}<a class="button quiet" href="/u/{e(user["username"])}">{icon("user")} {e(user["username"])}</a>'
                   f'<a class="button quiet" href="/settings/security" aria-label="{t("Безопасность аккаунта","Account security")}">{icon("lock")} {t("Безопасность","Security")}</a>'
                   f'<a class="button primary" href="/new">{icon("plus")} {t("Репозиторий","Repository")}</a>'
                   f'<form class="inline" method="post" action="/logout">{csrf(ctx)}<button class="quiet" type="submit">{t("Выйти","Sign out")}</button></form>')
    else:
        account = f'<a class="button quiet" href="/login">{t("Войти","Sign in")}</a><a class="button primary" href="/register">{t("Регистрация","Register")}</a>'
    if active=="research":
        search_form=f'<form class="global-search" method="get" action="/research"><input type="hidden" name="tab" value="search"><input name="q" type="search" maxlength="120" aria-label="Поиск по Workspace" placeholder="Поиск по Workspace…"><button class="search-submit" type="submit" aria-label="Найти по Workspace">{icon("search")}</button></form>'
    elif active=="mine":
        search_form=f'<form class="global-search" method="get" action="/mine"><input type="hidden" name="ui" value="{locale}"><input name="q" type="search" maxlength="120" aria-label="{t("Поиск по моим проектам","Search my projects")}" placeholder="{t("Мои проекты…","My projects…")}"><button class="search-submit" type="submit" aria-label="{t("Найти проект","Find project")}">{icon("search")}</button></form>'
    else:
        search_form=f'<form class="global-search" method="get" action="/"><input name="q" type="search" maxlength="120" aria-label="Поиск репозиториев" placeholder="Поиск репозиториев…"><button class="search-submit" type="submit" aria-label="Найти репозиторий">{icon("search")}</button></form>'
    return f'''<!doctype html><html lang="{locale}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark"><meta name="description" content="{t("DarckHub — независимая платформа разработки","DarckHub — independent development platform")}"><title>{e(title)} — DarckHub</title><link rel="icon" href="/static/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/style.css"></head><body>
<a class="skip" href="#content">{t("Перейти к содержимому","Skip to content")}</a><header class="topbar"><a class="brand" href="/" aria-label="{t("DarckHub, главная","DarckHub, home")}"><img src="/static/logo.webp" alt="DarckHub"></a><nav aria-label="{t("Основная навигация","Main navigation")}">{nav}</nav>{search_form}<div class="account">{account}</div></header>
<div class="statusbar"><span><i class="status-dot"></i>{t("Локальный режим","Local mode")}</span><span class="status-detail">Code hosting / Research / Community</span><span class="version">DarckHub v{__version__} · Infrastructure &amp; Beta</span></div>
<main id="content" class="content" tabindex="-1">{body}</main><footer><a class="footer-brand" href="/"><img alt="" src="/static/favicon.svg">DarckHub</a><span>{t("Независимая платформа разработки","Independent development platform")}</span><div class="footer-links"><a href="/docs">{t("Документация","Documentation")}</a><a href="/privacy">{t("Приватность","Privacy")}</a><a href="/guidelines">{t("Правила","Guidelines")}</a><a href="/status">{t("Статус","Status")}</a></div></footer></body></html>'''


def form_input(label, name, kind="text", value="", attrs=""):
    return f'<label>{e(label)}<input name="{e(name)}" type="{e(kind)}" value="{e(value)}" {attrs}></label>'


def error_box(message):
    return f'<div class="alert danger" role="alert">{e(message)}</div>' if message else ""


def auth(ctx, mode, error=""):
    is_register = mode == "register"
    is_recover = mode == "recover"
    heading = "Создать аккаунт" if is_register else "Восстановление аккаунта" if is_recover else "Вход в DarckHub"
    fields = form_input("Псевдоним", "username", attrs='required minlength="3" maxlength="32" autocomplete="username" pattern="[a-z0-9][a-z0-9_\\-]{2,31}"')
    if is_recover:
        fields += form_input("Код восстановления", "recovery", "password", attrs='required maxlength="100" autocomplete="off"')
    fields += form_input("Новый пароль" if is_recover else "Пароль", "password", "password", attrs='required maxlength="128" ' + ('minlength="12" autocomplete="new-password"' if mode != 'login' else 'autocomplete="current-password"'))
    if not is_register:
        fields += form_input("Код 2FA или резервный код (если включена)", "factor", "password", attrs='maxlength="43" autocomplete="one-time-code"')
    if mode != "login":
        fields += form_input("Повторите пароль", "confirm", "password", attrs='required minlength="12" maxlength="128" autocomplete="new-password"')
    description = "Без электронной почты и телефона. Используйте отдельный псевдоним." if is_register else "Введите выданный при регистрации резервный код." if is_recover else "Введите псевдоним и пароль."
    return layout(ctx, heading, f'<div class="auth-wrap"><section class="panel auth"><div class="eyebrow">DARCKHUB / IDENTITY</div><h1>{heading}</h1><p class="muted">{description}</p>{error_box(error)}<form class="stack" action="/{mode}" method="post">{csrf(ctx)}{fields}<button type="submit" class="primary">{heading}</button></form><div class="auth-links"><a href="/login">Вход</a><a href="/register">Регистрация</a><a href="/recover">Восстановить</a></div></section></div>')


def recovery(ctx, code, recovered=False):
    return layout(ctx, "Код восстановления", f'<div class="auth-wrap"><section class="panel auth"><div class="eyebrow">IDENTITY / RECOVERY</div><h1>{"Пароль изменён" if recovered else "Аккаунт создан"}</h1><div class="alert warning">Сохраните этот код в надёжном месте. Он показывается только один раз. После использования старый код перестаёт действовать.</div><pre class="recovery-code">{e(code)}</pre><a class="button primary" href="/">Продолжить</a></section></div>')


def repo_card(repo):
    private = repo["visibility"] == "private"
    return f'''<article class="repo-row"><div class="repo-symbol">{icon('branch')}</div><div class="repo-details"><h3><a href="{repo_url(repo)}"><span class="muted">{e(repo['username'])} / </span>{e(repo['name'])}</a></h3><p>{e(repo['description'] or 'Без описания')}</p><span class="tag">{e(repo['language'])}</span>{'<span class="tag warning-text">Скрыт</span>' if repo['hidden'] else ''}</div><div class="repo-meta"><span>{icon('star')} {repo['star_count']}</span><span>{icon('clock')} {date(repo['updated_at'])}</span><span class="tag">{icon('lock' if private else 'globe')} {'Приватный' if private else 'Публичный'}</span></div></article>'''


def explore(ctx, repos, stats, languages, q="", sort="updated", lang="", mine=False, page=1, total=0):
    selected = lambda value, current: ' selected' if value == current else ''
    language_links = "".join(f'<a class="list-link" href="{url("/",lang=x["language"],q=q,sort=sort)}"><span><i class="lang-dot"></i>{e(x["language"])}</span><span class="muted">{x["count"]}</span></a>' for x in languages)
    nav = f'<a class="list-link {"selected" if not mine else ""}" href="/">{icon("home")} Общий обзор</a><a class="list-link" href="/?sort=stars">{icon("star")} Популярные</a><a class="list-link" href="/?sort=updated">{icon("clock")} Недавние</a>'
    if ctx.user:
        nav += f'<a class="list-link {"selected" if mine else ""}" href="/mine">{icon("repo")} Мои репозитории</a>'
    left = panel("Навигация", nav) + panel("Языки", language_links or '<p class="muted">Пока нет проектов.</p>')
    options = '<option value="">Все языки</option>' + "".join(f'<option{selected(x["language"],lang)}>{e(x["language"])}</option>' for x in languages)
    path = "/mine" if mine else "/"
    pagination = f'<div class="pagination"><span class="muted">{total} результатов · страница {page}</span><div>{f"<a class=\"button quiet\" href=\"{url(path,q=q,lang=lang,sort=sort,page=page-1)}\">Назад</a>" if page>1 else ""}{f"<a class=\"button quiet\" href=\"{url(path,q=q,lang=lang,sort=sort,page=page+1)}\">Далее</a>" if page*20<total else ""}</div></div>'
    listing = "".join(repo_card(repo) for repo in repos) or '<div class="empty">'+icon('repo')+'<h3>Нет репозиториев</h3><p>Создайте первый проект или измените фильтры.</p><a class="button primary" href="/new">Новый репозиторий</a></div>'
    center = f'''<section class="panel catalog"><div class="eyebrow">DARCKHUB / EXPLORE</div><div class="heading-row"><div><h1>{'Мои и доступные репозитории' if mine else 'Обзор репозиториев'}</h1><p class="muted">Независимые проекты и технические исследования.</p></div><a class="button primary" href="/new">{icon('plus')} Новый</a></div><form class="filters" action="{path}" method="get"><label class="filter-search">Поиск<input type="search" name="q" value="{e(q)}" placeholder="Имя, автор, описание" maxlength="120"></label><label>Язык<select name="lang">{options}</select></label><label>Сортировка<select name="sort"><option value="updated"{selected('updated',sort)}>По обновлению</option><option value="stars"{selected('stars',sort)}>По звёздам</option><option value="name"{selected('name',sort)}>По имени</option></select></label><button type="submit">Применить</button></form>{listing}{pagination}</section>'''
    right = panel("Состояние платформы", '<div class="stat-grid">'+"".join(f'<div><strong>{count}</strong><span>{label}</span></div>' for count,label in [(stats['repos'],'Публичных репо'),(stats['users'],'Аккаунтов'),(stats['stars'],'Звёзд')])+'</div><p class="muted"><i class="status-dot"></i>Локальная версия · реальные данные</p>')
    right += panel("Исследования", '<span class="tag">Research Workspace</span><p class="muted">Публикации, Wiki, фрагменты кода и личные рабочие материалы.</p><a href="/research">Открыть каталог →</a><br><a href="/research?tab=search">Поиск по Workspace →</a>')
    right += panel("О проекте", '<p>DarckHub — собственное хранилище кода, не связанное с аккаунтами других платформ.</p><a href="/docs">Документация →</a>')
    return layout(ctx, "Репозитории", f'<div class="workspace explore-grid"><aside>{left}</aside>{center}<aside>{right}</aside></div>', "explore")


def new_repo(ctx, error=""):
    return layout(ctx, "Новый репозиторий", f'<div class="auth-wrap wide"><section class="panel auth"><div class="eyebrow">DARCKHUB / NEW PROJECT</div><h1>Создать репозиторий</h1><p class="muted">Будет создан собственный Git-репозиторий с веткой main и README.</p>{error_box(error)}<form class="stack" method="post" action="/new">{csrf(ctx)}{form_input("Имя репозитория", "name", attrs="required maxlength=63 pattern=[a-z0-9][a-z0-9_.\\-]*")}<label>Описание<textarea name="description" maxlength="320" rows="3"></textarea></label><label>Язык<select name="language">'+"".join(f'<option>{lang}</option>' for lang in ['Другой','Rust','Python','Go','JavaScript','TypeScript','C','C++','Java','Markdown','Shell','HTML','CSS','SQL'])+f'</select></label><fieldset><legend>Видимость</legend><label class="choice"><input type="radio" name="visibility" value="public" checked>Публичный — виден в каталоге</label><label class="choice"><input type="radio" name="visibility" value="private">Приватный — владелец и назначенные участники</label></fieldset><button type="submit" class="primary">{icon("plus")} Создать</button></form></section></div>', "repos")


# Только визуальная классификация токенов; HTML никогда не берётся из файла.
TOKEN_PATTERN = re.compile(r"(//.*|\#.*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\b(?:fn|pub|struct|use|impl|let|mut|return|if|else|for|while|match|import|from|def|class|const|var|function|true|false|None|self|async|await)\b|\b(?:0x[0-9a-fA-F]+|[0-9]+)\b)")

def highlight(line, filename):
    if len(line)>512 or not filename or not filename.endswith(('.rs','.py','.js','.ts','.go','.c','.cpp','.java','.sh')):
        return e(line)
    output = []
    start = 0
    for match in TOKEN_PATTERN.finditer(line):
        output.append(e(line[start:match.start()]))
        value = match.group(0)
        kind = 'comment' if value.startswith(('//','#')) else 'string' if value.startswith(('\"',"'")) else 'number' if value[0].isdigit() else 'keyword'
        output.append(f'<span class="syntax-{kind}">{e(value)}</span>')
        start = match.end()
    output.append(e(line[start:]))
    return ''.join(output)


def ref_label(ref):
    return ("Ветка: " if ref.startswith('refs/heads/') else "Тег: ") + ref.split('/',2)[-1]


def ref_options(refs, selected):
    return ''.join(f'<option value="{e(r)}"{" selected" if r==selected else ""}>{e(ref_label(r))}</option>' for r in refs)


def git_secret(ctx, repo, secret):
    path=repo_url(repo)
    return layout(ctx,'Токен Git',f'<div class="auth-wrap wide"><section class="panel auth"><div class="eyebrow">DARCKHUB / GIT ACCESS</div><h1>Токен создан</h1><div class="alert warning">Сохраните его сейчас. Этот токен не показывается повторно. Используйте его вместо пароля Git, не добавляйте в URL или файлы проекта.</div><pre class="recovery-code">{e(secret)}</pre><a class="button primary" href="{url(path,tab="access")}">К Git-доступу</a></section></div>','repos')


def repository(ctx, repo, files, filename, content, history, starred=False, tab="code", error="", *, refs, ref, compare=None, tokens=(), role=None, collab_html="", fork_parent=None, bookmark_html="", file_count=None, files_page=1, file_page_params=None):
    path = repo_url(repo)
    owner = role=='owner'
    writable = can_write_ref(role,ref) and ref.startswith('refs/heads/')
    visibility = 'Приватный' if repo['visibility'] == 'private' else 'Публичный'
    actions = ''
    if ctx.user:
        actions += f'<form method="post" action="{path}/star">{csrf(ctx)}<button type="submit" class="quiet">{icon("star")} {"Убрать звезду" if starred else "Звезда"} · {repo["star_count"]}</button></form>'
    else:
        actions += f'<a class="button quiet" href="/login">{icon("star")} {repo["star_count"]}</a>'
    if writable:
        actions += f'<a class="button primary" href="{url(path+"/edit",ref=ref)}">{icon("plus")} Файл</a>'
    actions += f'<a class="button quiet" href="{url(path,tab="access",ref=ref)}">{icon("branch")} Clone / Push</a>'
    tree = "".join(f'<a class="file-link {"selected" if f==filename else ""}" href="{url(path,file=f,ref=ref,files_page=files_page)}">{icon("file")}<span>{e(f)}</span></a>' for f,_ in files)
    selector=f'<form class="stack ref-selector" action="{path}" method="get"><label>Ветка / тег<select name="ref">{ref_options(refs,ref)}</select></label><button type="submit">Открыть</button></form>'
    from .gitstore import MAX_FILES
    file_count=len(files) if file_count is None else file_count
    left = panel("Файлы репозитория", selector+f'<div class="file-tree">{tree}</div>'+
                 pagination(path,files_page,file_count,MAX_FILES,'files_page',**(file_page_params or {'ref':ref,'tab':tab})))
    if tab in ("issues","merge","members"):
        body=f'<div class="git-section">{collab_html}</div>'
    elif tab == 'commits':
        body = '<h2>История коммитов</h2>'+"".join(f'<div class="commit-row"><a href="{path}/snapshot/{e(h[0])}"><code>{e(h[0][:12])}</code></a><span>{e(h[3])}</span><span class="muted">{e(h[1])} · {date(h[2])}</span></div>' for h in history)
    elif tab=='refs':
        items=''.join(f'<div class="ref-row"><a href="{url(path,ref=r)}">{icon("branch")} {e(ref_label(r))}</a>{"<span class=tag>default</span>" if r=="refs/heads/main" else ""}</div>' for r in refs)
        create=f'<form class="stack git-form" method="post" action="{path}/ref">{csrf(ctx)}<label>Тип<select name="kind"><option value="branch">Ветка</option>{"<option value=tag>Тег</option>" if owner else ""}</select></label>{form_input("Имя", "name", attrs="required maxlength=120")}<label>Источник<select name="source">{ref_options(refs,ref)}</select></label><button type="submit" class="primary">Создать</button></form>' if role in ('owner','contributor') else ''
        body=f'<div class="git-section"><h2>Ветки и теги</h2>{items}{create}</div>'
    elif tab=='compare':
        base,target,stat,patch,truncated=compare
        rows=[]
        for line in patch.splitlines()[:2400]:
            css='diff-add' if line.startswith('+') and not line.startswith('+++') else 'diff-remove' if line.startswith('-') and not line.startswith('---') else 'diff-header' if line.startswith(('@@','diff ','index ','+++','---')) else ''
            rows.append(f'<div class="{css}">{e(line)}</div>')
        body=f'<div class="git-section"><h2>Сравнение веток и тегов</h2><form method="get" action="{path}" class="filters"><input type="hidden" name="tab" value="compare"><label>База<select name="base">{ref_options(refs,base)}</select></label><label>Цель<select name="target">{ref_options(refs,target)}</select></label><button type="submit">Сравнить</button></form>{error_box(error)}<pre class="diff-summary">{e(stat or "Изменений нет" if not error else "")}</pre><div class="diff-view" tabindex="0">{"".join(rows)}</div>{"<p class=muted>Diff сокращён для просмотра.</p>" if truncated or len(patch.splitlines())>2400 else ""}</div>'
    elif tab=='access':
        clone_url=ctx.origin+'/git/'+repo['username']+'/'+repo['name']+'.git'
        rows=''.join(f'<div class="ref-row"><div><strong>{e(t["label"])}</strong><p class="muted">{e(t["scope"])} · до {date(t["expires_at"])}</p></div><form action="{path}/revoke-token" method="post">{csrf(ctx)}<input type="hidden" name="token_id" value="{t["id"]}"><button type="submit" class="danger">Отозвать</button></form></div>' for t in tokens)
        token_form=f'<h2>Токены репозитория</h2>{rows or "<p class=muted>Активных токенов нет.</p>"}<form class="stack git-form" method="post" action="{path}/git-token">{csrf(ctx)}{form_input("Имя токена","label",attrs="required maxlength=60")}<label>Права<select name="scope"><option value="read">Только чтение</option>{"<option value=write>Чтение и запись</option>" if role in ("owner","contributor") else ""}</select></label><button type="submit" class="primary">Создать токен · 30 дней</button></form>' if role else ''
        body=f'<div class="git-section"><h2>Git Smart HTTP</h2><p class="muted">Локальная версия. Для публичного проекта clone и pull доступны без входа; приватное чтение и push требуют токен с соответствующими правами.</p><pre class="clone-command">git clone {e(clone_url)}</pre><p>При запросе Git укажите свой псевдоним и токен вместо пароля. Не сохраняйте токен в URL.</p><p class="muted">Force push и удаление refs запрещены. Лимит запроса 8 МиБ.</p>{token_form}</div>'
    else:
        lines = content.splitlines() if content is not None else []
        code_rows = "".join(f'<div class="code-line"><span class="line-number">{i}</span><span class="code-content">{highlight(line,filename)}</span></div>' for i,line in enumerate(lines[:2000],1))
        if len(lines)>2000:
            code_rows += '<p class="muted">Показаны первые 2000 строк.</p>'
        edit = f'<a class="button quiet" href="{url(path+"/edit",file=filename,ref=ref)}">Редактировать</a>' if writable and filename and not error else ''
        body = f'<div class="filebar"><span>{icon("file")} {e(filename or "Файл")}</span>{edit}</div>{error_box(error)}<div class="code-view" tabindex="0" aria-label="Содержимое файла">{code_rows or "<p class=muted>Файл пуст.</p>"}</div>'
    right = panel("О репозитории", f'<p>{e(repo["description"] or "Без описания")}</p><span class="tag">{e(repo["language"])}</span><div class="info-list"><span>{icon("user")} <a href="/u/{e(repo["username"])}">{e(repo["username"])}</a></span><span>{icon("clock")} {date(repo["updated_at"])}</span><span>{icon("file")} {file_count} файлов</span><span>{icon("branch")} {sum(r.startswith("refs/heads/") for r in refs)} веток · {sum(r.startswith("refs/tags/") for r in refs)} тегов</span></div>')
    if owner and not repo['hidden']:
        right += panel("Разработчику",f'<p class="muted">Личный план приёмки проекта.</p><a class="list-link" href="{path}/developer">{icon("file")} Подготовка релиза</a>')
    if role and not repo['hidden']:
        right += panel("Личные темы",f'<p class="muted">Только для вашего аккаунта.</p><a class="list-link" href="{path}/labels">{icon("repo")} Управлять темами</a>')
    if bookmark_html:
        right += panel('Коллекция',bookmark_html)
    if fork_parent:
        right += panel("Источник форка",f'<a href="{repo_url(fork_parent)}">{e(fork_parent["username"])}/{e(fork_parent["name"])}</a>')
    if ctx.user and repo['visibility']=='public' and not repo['hidden']:
        right += panel("Форк",f'<form class="stack" method="post" action="{path}/fork">{csrf(ctx)}{form_input("Имя форка","name",value=repo["name"],attrs="required maxlength=64")}<button type="submit">{icon("branch")} Создать форк</button></form>')
    right += panel("Активность", "".join(f'<div class="activity"><a href="{path}/snapshot/{e(h[0])}"><code>{e(h[0][:12])}</code></a><span>{e(h[3])}</span><small>{date(h[2])}</small></div>' for h in history[:4]))
    if ctx.user and repo['visibility']=='public' and not owner:
        right += panel("Обратная связь", f'<form class="stack" method="post" action="{path}/report">{csrf(ctx)}<label>Причина жалобы<textarea name="reason" required maxlength="500" rows="3"></textarea></label><button type="submit">Сообщить о проблеме</button></form>')
    right+=panel("Research Workspace",f'<a class="list-link" href="{url("/research",tab="search",repo=repo["id"],scope="accessible" if ctx.user else "public")}">{icon("search")} Материалы репозитория</a><a class="list-link" href="{url(path,tab="wiki")}">{icon("file")} Wiki проекта</a>')
    tabs=''.join(f'<a class="{"selected" if tab==key else ""}" href="{url(path,tab=key,ref=ref)}" {"aria-current=page" if tab==key else ""}>{e(label)}</a>' for key,label in [('code','Код'),('commits','Коммиты'),('refs','Ветки и теги'),('compare','Сравнение'),('wiki','Wiki'),('issues','Issues'),('merge','Merge Requests'),('members','Участники'),('access','Git-доступ')])
    header = f'<section class="repo-heading"><div class="heading-row"><div><div class="eyebrow">DARCKHUB / REPOSITORY</div><h1>{icon("branch")} <a class="muted" href="/u/{e(repo["username"])}">{e(repo["username"])}</a> / {e(repo["name"])} <span class="tag">{visibility}</span></h1><p class="muted">{e(repo["description"])}</p>{"<span class=warning-text>Скрыт из общего каталога</span>" if repo["hidden"] else ""}</div><div class="actions">{actions}</div></div><nav class="repo-tabs" aria-label="Разделы репозитория">{tabs}</nav></section>'
    return layout(ctx, repo['name'], header+f'<div class="workspace repo-grid"><aside>{left}</aside><section class="panel code-panel">{body}</section><aside>{right}</aside></div>', 'repos')


def editor(ctx, repo, head, filename="", content="", error="", ref="refs/heads/main"):
    path = repo_url(repo)
    return layout(ctx, "Редактор", f'<div class="panel editor"><div class="eyebrow">{e(repo["username"])} / {e(repo["name"])} / {e(ref_label(ref))}</div><h1>Создать или изменить файл</h1>{error_box(error)}<form class="stack" action="{path}/edit" method="post">{csrf(ctx)}<input type="hidden" name="head" value="{e(head)}"><input type="hidden" name="ref" value="{e(ref)}">{form_input("Путь файла", "file", value=filename, attrs="required maxlength=240") }<label>Содержимое<textarea name="content" rows="22" class="mono" spellcheck="false" maxlength="131072">{e(content)}</textarea></label>{form_input("Комментарий коммита", "message", attrs="required maxlength=160")}<div class="actions"><button class="primary" type="submit">Сохранить коммит</button><a class="button quiet" href="{url(path,ref=ref)}">Отмена</a></div></form></div>', 'repos')


def profile(ctx, user, repos, follow_button=""):
    owner = ctx.user and ctx.user['id'] == user['id']
    form = f'<form class="stack" method="post" action="/profile">{csrf(ctx)}<label>О себе<textarea name="bio" maxlength="500" rows="4">{e(user["bio"])}</textarea></label><button type="submit" class="primary">Сохранить профиль</button></form><a class="button quiet" href="/mine">Мои репозитории</a><a class="button quiet" href="/community?tab=following">Мои подписки</a>' if owner else follow_button
    form+=f'<a class="button quiet" href="{url("/research",tab="search",author=user["username"],scope="accessible" if ctx.user else "public")}">Материалы автора</a>'
    return layout(ctx, user['username'], f'<div class="workspace profile-grid"><aside>{panel("Профиль", f"<div class=avatar>{e(user['username'][0].upper())}</div><h1>{e(user['username'])}</h1><p>{e(user['bio'])}</p><p class=muted>Регистрация: {date(user['created_at'])}</p>{form}")}</aside><section class="panel"><h1>Репозитории</h1>'+(''.join(repo_card(r) for r in repos) or '<div class="empty">Нет доступных репозиториев.</div>')+'</section></div>')


def admin(ctx, reports, hidden, audit):
    rows = ''.join(f'<article class="admin-row"><h3><a href="{repo_url(r)}">{e(r["username"])} / {e(r["name"])}</a></h3><p>{e(r["reason"])}</p><small class="muted">{date(r["created_at"])} · Жалоба #{r["report_id"]}</small><form class="stack" method="post" action="/admin/report">{csrf(ctx)}<input type="hidden" name="report_id" value="{r["report_id"]}"><label>Решение<input name="reason" required maxlength="500"></label><div class="actions"><button name="action" value="resolve" type="submit">Закрыть жалобу</button><button name="action" value="hide" type="submit" class="danger">Скрыть репозиторий</button></div></form></article>' for r in reports)
    hidden_rows = ''.join(f'<article class="admin-row"><h3>{e(r["username"])} / {e(r["name"])}</h3><form class="stack" method="post" action="/admin/restore">{csrf(ctx)}<input type="hidden" name="repo_id" value="{r["id"]}"><label>Причина восстановления<input name="reason" required maxlength="500"></label><button type="submit">Восстановить видимость</button></form></article>' for r in hidden)
    audit_rows = ''.join(f'<div class="admin-row"><strong>{e(r["username"])} / {e(r["name"])}</strong><p>{e(r["action"])} · {e(r["reason"])}</p><small>{date(r["created_at"])}</small></div>' for r in audit)
    return layout(ctx, "Администрирование", f'<section class="panel admin"><h1>Очередь жалоб</h1><p><a href="/community/moderation">Модерация сообщества →</a> · <a href="/research/moderation">Модерация исследований →</a></p><p class="muted">Решения записываются в журнал. Приватные файлы здесь не отображаются.</p>{rows or "<p>Нет открытых жалоб.</p>"}<h2>Скрытые репозитории</h2>{hidden_rows or "<p>Нет скрытых репозиториев.</p>"}<h2>Последние решения</h2>{audit_rows or "<p>Журнал пуст.</p>"}</section>')


def information(ctx, heading, content, active=""):
    return layout(ctx, heading, f'<article class="panel info-page"><div class="eyebrow">DARCKHUB / INFORMATION</div><h1>{e(heading)}</h1>{content}</article>', active)
