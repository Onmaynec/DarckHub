"""HTML для совместной работы. Все пользовательские данные экранируются."""
from . import collaboration as c, views as v
from .gitstore import GitError

STATES={'open':'Открыто','closed':'Закрыто','merged':'Слито'}
ROLES={'owner':'Владелец','contributor':'Участник','reader':'Читатель',None:'Гость'}


def hidden(name,value):
    return f'<input type="hidden" name="{v.e(name)}" value="{v.e(value)}">'


def form(ctx,path,action,content,label,fields=None,primary=False):
    return (f'<form class="stack" method="post" action="{path}/{action}">{v.csrf(ctx)}'
            +''.join(hidden(k,val) for k,val in (fields or {}).items())+content
            +f'<button type="submit" class="{"primary" if primary else "quiet"}">{v.e(label)}</button></form>')


def textarea(label='Описание',required=False):
    return f'<label>{label}<textarea name="body" rows="5" maxlength="6000" {"required" if required else ""}></textarea></label>'


def badge(state):
    return f'<span class="tag collab-status {state}">{STATES[state]}</span>'


def render(ctx,db,git,repo,role,tab,query,refs):
    path=v.repo_url(repo)
    if tab=='members':
        return members(ctx,db,repo,role,path)
    raw=c.value(query,'item')
    ref=c.value(query,'ref','refs/heads/main')
    if raw:
        return detail(ctx,db,git,repo,role,tab,path,c.lookup(db,repo['id'],tab,c.identifier(raw)),query)
    items,state,total,page=c.list_items(db,repo['id'],tab,c.value(query,'state','open'),v.page_number(c.value(query,'page','1')))
    title='Issues · Задачи' if tab=='issues' else 'Merge Requests'
    statuses=['open','closed']+(['merged'] if tab=='merge' else [])+['all']
    filters=''.join(f'<a class="button {"primary" if state==s else "quiet"}" href="{v.url(path,tab=tab,state=s,ref=ref)}">{STATES.get(s,"Все")}</a>' for s in statuses)
    rows=''.join(f'<article class="discussion-row"><div><a href="{v.url(path,tab=tab,item=r["id"],state=state,page=page,ref=ref)}"><strong>{v.e(r["title"])}</strong></a><p class="muted">#{r["id"]} · {v.e(r["author"])} · {v.date(r["updated_at"])}</p></div>{badge(r["state"])}</article>' for r in items)
    body=f'<h2>{title}</h2><nav class="actions collab-filters">{filters}</nav>{rows or "<p class=empty>Пока нет записей.</p>"}'
    body+=v.pagination(path,page,total,c.PAGE_SIZE,tab=tab,state=state,ref=ref)
    if not ctx.user:
        return body+'<p><a href="/login">Войдите</a>, чтобы участвовать в обсуждении.</p>'
    fields=v.form_input('Заголовок','title',attrs='required maxlength=120')+textarea()
    if tab=='issues':
        return body+'<div class="collab-form"><h2>Новая задача</h2>'+form(ctx,path,'issue-create',fields,'Создать задачу',primary=True)+'</div>'
    sources=c.source_choices(db,git,repo,ctx.user,role)
    if not sources:
        return body+'<p class="muted">Для MR нужен доступ участника или собственный публичный форк этого проекта.</p>'
    options=''.join(f'<option value="{v.e(key)}">{v.e(label)}</option>' for key,label in sources)
    targets=v.ref_options([r for r in refs if r.startswith('refs/heads/')],'refs/heads/main')
    fields=f'<label>Исходная ветка<select name="source">{options}</select></label><label>Целевая ветка<select name="target_ref">{targets}</select></label>'+fields
    return body+'<div class="collab-form"><h2>Новый Merge Request</h2>'+form(ctx,path,'mr-create',fields,'Открыть MR',primary=True)+'</div>'


def detail(ctx,db,git,repo,role,tab,path,row,query):
    item=row['id']; state=row['state']; owner=role=='owner'
    author=bool(ctx.user and ctx.user['id']==row['author_id'])
    prefix='issue' if tab=='issues' else 'mr'
    list_state=c.value(query,'state','open'); list_page=v.page_number(c.value(query,'page','1')); ref=c.value(query,'ref','refs/heads/main')
    body=f'<a href="{v.url(path,tab=tab,state=list_state,page=list_page,ref=ref)}">← К списку</a><div class="heading-row discussion-heading"><h2>#{item} · {v.e(row["title"])}</h2>{badge(state)}</div><p class="muted">{v.e(row["author"])} · {v.date(row["created_at"])}</p><p class="discussion-text">{v.e(row["body"])}</p>'
    if tab=='merge':
        source=c.source_for(db,repo,row['source_repo_id'])
        if source:
            body+=f'<div class="review-meta"><p><a href="{v.repo_url(source)}">{v.e(source["username"])}/{v.e(source["name"])}</a> · {v.e(v.ref_label(row["source_ref"]))} → {v.e(v.ref_label(row["target_ref"]))}</p><p>Источник <code>{v.e(row["source_oid"])}</code></p><p>Цель <code>{v.e(row["target_oid"])}</code></p></div>'
            try:
                stat,patch,truncated=git.request_diff(repo['storage_id'],source['storage_id'],row['target_oid'],row['source_oid'])
                lines=patch.splitlines()
                rendered=''.join(f'<div class="{"diff-add" if line.startswith("+") else "diff-remove" if line.startswith("-") else ""}">{v.e(line)}</div>' for line in lines[:2400])
                body+=f'<pre class="diff-summary">{v.e(stat or "Нет изменений")}</pre><div class="diff-view" tabindex="0">{rendered}</div>'
                if truncated or len(lines)>2400: body+='<p class="warning-text">Diff сокращён. Проверьте полный снимок в Git перед слиянием.</p>'
                if state=='open' and (git.resolve(repo['storage_id'],row['target_ref'])!=row['target_oid'] or git.resolve(source['storage_id'],row['source_ref'])!=row['source_oid']):
                    body+='<p class="warning-text">Ветки изменились. Обновите снимок перед слиянием.</p>'
            except GitError:
                body+='<p class="warning-text">Diff недоступен. Проверьте ветки в Git.</p>'
            else:
                if state=='open' and owner:
                    body+=form(ctx,path,'mr-merge','<p class="muted">Слияние только проверенного снимка. При конфликте целевая ветка не изменится.</p>','Слить изменения',{'item':item,'target_oid':row['target_oid'],'source_oid':row['source_oid']},True)
            if state=='open' and (owner or author):
                body+=form(ctx,path,'mr-refresh','','Обновить снимок',{'item':item})
        else: body+='<p class="warning-text">Источник MR недоступен.</p>'
        if row['merged_oid']:
            body+=f'<p>Коммит слияния: <code>{v.e(row["merged_oid"])}</code></p>'
    if state!='merged' and (owner or author):
        body+=form(ctx,path,prefix+'-state','','Закрыть' if state=='open' else 'Открыть снова',{'item':item,'state':'closed' if state=='open' else 'open'})
    body+='<div class="collab-form"><h2>Обсуждение</h2>'
    comments,total,page=c.comments(db,tab,item,v.page_number(c.value(query,"comments_page","1")))
    for comment in comments:
        body+=f'<article class="discussion-comment"><p class="muted">{v.e(comment["author"])} · {v.date(comment["created_at"])}</p><p class="discussion-text">{v.e(comment["body"])}</p></article>'
    body+=v.pagination(path,page,total,c.PAGE_SIZE,'comments_page',tab=tab,item=item,state=list_state,ref=ref,**{'page':list_page})
    if ctx.user and state=='open':
        body+=form(ctx,path,prefix+'-comment',textarea('Комментарий',True),'Добавить комментарий',{'item':item},True)
    return body+'</div>'


def members(ctx,db,repo,role,path):
    body=f'<h2>Участники и доступ</h2><p>Ваша роль: <strong>{ROLES[role]}</strong></p><div class="review-meta"><p><strong>Владелец</strong> — управление доступом, слияние, запись во все ветки и теги.</p><p><strong>Участник</strong> — запись в отдельные ветки, создание MR; main и теги защищены.</p><p><strong>Читатель</strong> — чтение, задачи и обсуждения, Git-токен только для чтения.</p></div>'
    if role!='owner': return body
    for member in db.execute('SELECT u.username,m.role FROM repo_members m JOIN users u ON u.id=m.user_id WHERE m.repo_id=? ORDER BY u.username',(repo['id'],)):
        body+=f'<div class="discussion-row"><div><strong>{v.e(member["username"])}</strong><p class="muted">{ROLES[member["role"]]}</p></div>'+form(ctx,path,'member-remove','','Удалить доступ',{'username':member['username']})+'</div>'
    fields=v.form_input('Псевдоним участника','username',attrs='required maxlength=32')+'<label>Роль<select name="role"><option value="reader">Читатель</option><option value="contributor">Участник</option></select></label>'
    return body+'<div class="collab-form"><h2>Добавить участника / изменить роль</h2><p class="muted">При изменении роли или удалении доступа старые токены отзываются.</p>'+form(ctx,path,'member-set',fields,'Сохранить доступ',primary=True)+'</div>'
