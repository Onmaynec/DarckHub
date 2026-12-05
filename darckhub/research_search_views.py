"""Общий экран поиска и контекстные переходы Research Workspace."""
from . import research as r, research_search as search, research_views as rv, views as v, workspace as w

ICONS={'publication':'file','wiki':'repo','snippet':'code','note':'lock'}


def result_path(row):
    if row['kind']=='wiki':
        return v.repo_url({'username':row['repo_owner'],'name':row['repo_name']})+'/wiki/'+row['slug']
    return '/research/'+{'publication':'work','snippet':'snippet','note':'note'}[row['kind']]+'/'+str(row['item'])


def result_tags(db,row):
    kind=row['kind'];item=row['item'];rev=row['revision']
    if kind=='publication': return r.tags_for(db,item,rev)
    if kind=='snippet': return w.snippet_tags(db,item,rev)
    if kind=='note': return w.note_tags(db,item)
    return []


def card(ctx,db,row,opts):
    kind=row['kind'];path=result_path(row)
    chips=f'<span class="tag">{v.e(search.KINDS[kind])}</span><span class="tag">{v.e(r.SCOPES[row["scope"]])}</span>'
    if row['material']:
        chips+=f'<span class="tag">{v.e(r.KINDS[row["material"]])}</span>'
    if row['language']:
        chips+=f'<span class="tag">{v.e(w.LANGUAGES[row["language"]])}</span>'
    links=f'<a href="/u/{v.e(row["author"])}">{v.e(row["author"])}</a>'
    if row['repo_id']:
        repo=v.repo_url({'username':row['repo_owner'],'name':row['repo_name']})
        links+=f'<a href="{repo}">{v.e(row["repo_owner"]+"/"+row["repo_name"])}</a>'
    tags=''.join(f'<a class="tag search-tag" href="{v.url("/research",tab="search",scope=opts["scope"],tag=tag)}">{v.e(tag)}</a>' for tag in result_tags(db,row))
    summary=f'<p class="discussion-text">{v.e(row["summary"])}</p>' if row['summary'] else ''
    version=('v' if kind=='note' else 'r')+str(row['revision'])
    return (f'<article class="search-result research-card"><div class="search-result-icon">{v.icon(ICONS[kind])}</div>'
            f'<div class="search-result-content"><div class="research-tags">{chips}</div><h3><a href="{path}">{v.e(row["title"])}</a></h3>'
            f'{summary}<div class="research-card-meta">{links}<span>{version} · {v.date(row["stamp"])}</span></div>'
            f'<div class="research-tags">{tags}</div></div></article>')


def page(ctx,db,query):
    rows,total,page_number,opts,counts=search.listing(db,ctx,query)
    kinds=search.KINDS if ctx.user else {k:t for k,t in search.KINDS.items() if k!='note'}
    scopes={'public':'Публичные материалы'}
    if ctx.user: scopes['accessible']='Все доступные мне, включая мои заметки'
    def select(label,key,values,empty=None):
        return f'<label>{label}<select name="{key}">{rv.options(values,opts[key],empty)}</select></label>'
    body=('<div class="research-hero"><div class="eyebrow">DISCOVERY / LOCAL SEARCH</div><h1>Поиск по Workspace</h1>'
          '<p class="muted">Публикации, Wiki, фрагменты кода и ваши заметки. Поиск по текущим версиям, тексту и тегам.</p></div>')
    body+='<form class="search-workspace-form" method="get" action="/research"><input type="hidden" name="tab" value="search">'
    body+=f'<label class="search-main-label" for="workspace-query">Запрос</label><div class="search-input-row">{v.icon("search")}<input id="workspace-query" type="search" name="q" value="{v.e(opts["q"])}" maxlength="120" placeholder="Например, SQLite или название проекта"><button class="primary" type="submit">Найти</button></div>'
    body+='<div class="search-filter-grid">'+select('Область поиска','scope',scopes)+select('Раздел','kind',kinds,'Все разделы')+select('Сортировка','sort',search.SORTS)+'</div>'
    expanded=' open' if any(opts[key] for key in ('author','tag','repo','material','category','language','from','to')) else ''
    body+=f'<details class="search-advanced"{expanded}><summary>Дополнительные фильтры</summary><div class="search-filter-grid">'
    body+=v.form_input('Автор / псевдоним','author',value=opts['author'],attrs='maxlength=32')+v.form_input('Тег (точно)','tag',value=opts['tag'],attrs='maxlength=32')
    body+=select('Тип публикации','material',r.KINDS,'Любой')+select('Категория публикации','category',r.CATEGORIES,'Любая')+select('Язык фрагмента','language',w.LANGUAGES,'Любой')
    body+=v.form_input('ID репозитория','repo',value=opts['repo'],attrs='inputmode=numeric maxlength=20')
    body+=v.form_input('Дата с','from',kind='date',value=opts['from'])+v.form_input('Дата по','to',kind='date',value=opts['to'])+'</div>'
    body+='<p class="muted">Фильтры пересекаются: например, язык применяется только к Snippets, тег — к материалам с тегами, ID репозитория — к связанным материалам.</p></details>'
    body+='<div class="actions"><button type="submit">Применить фильтры</button><a class="button quiet" href="/research?tab=search">Сбросить</a></div></form>'
    body+=f'<div class="search-result-heading"><h2>Результаты</h2><span class="tag">{total} результатов</span></div>'
    # Только фактические группы текущей выдачи; никаких подсказок о скрытых объектах.
    if counts:
        body+='<div class="search-facets">'+''.join(f'<span class="tag">{v.e(kinds.get(kind,search.KINDS[kind]))} · {count}</span>' for kind,count in counts.items())+'</div>'
    if rows:
        body+='<div class="research-card-list search-results">'+''.join(card(ctx,db,row,opts) for row in rows)+'</div>'
    else:
        body+='<div class="empty search-empty">'+v.icon("search")+'<h3>Ничего не найдено</h3><p>Попробуйте другой запрос, диапазон дат или доступные фильтры.</p></div>'
    return rv.shell(ctx,'search',body+rv.pagination('search',page_number,total,opts),count=total)
