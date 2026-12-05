"""Серверные представления сообщества: без JavaScript и внешних ресурсов."""
import time

from . import community as c, views as v
from .collab_views import form, textarea, badge

TABS={'threads':'Обсуждения','developers':'Разработчики','organizations':'Организации',
      'following':'Подписки','invites':'Приглашения'}


def shell(ctx,tab,body,title='Сообщество'):
    tabs=''.join(f'<a class="list-link {"selected" if key==tab else ""}" href="{v.url("/community",tab=key)}">{label}</a>'
                 for key,label in TABS.items() if ctx.user or key not in ('following','invites'))
    if ctx.user and ctx.user['admin']:
        tabs+='<a class="list-link" href="/community/moderation">Модерация обсуждений</a>'
    side=v.panel('Сообщество',tabs)+v.panel('Приватность','<p class="muted">Участие добровольное. Списки подписок видны только их владельцам. Состав организаций доступен только их участникам. Приватные проекты не попадают в общую ленту.</p>')
    return v.layout(ctx,title,f'<div class="workspace community-grid"><aside>{side}</aside><section class="panel community-panel"><div class="eyebrow">DARCKHUB / COMMUNITY</div>{body}</section></div>','community')


def pagination(path,tab,page,total,**params):
    links=''
    if page>1: links+=f'<a class="button quiet" href="{v.url(path,tab=tab,page=page-1,**params)}">Назад</a>'
    if page*c.PAGE_SIZE<total: links+=f'<a class="button quiet" href="{v.url(path,tab=tab,page=page+1,**params)}">Далее</a>'
    return f'<div class="pagination"><span class="muted">{total} результатов · страница {page}</span><div>{links}</div></div>'


def search(tab,q,extra=''):
    return f'<form class="filters" method="get" action="/community"><input type="hidden" name="tab" value="{tab}">{v.form_input("Поиск","q",kind="search",value=q,attrs="maxlength=120")}{extra}<button type="submit">Найти</button></form>'


def author(name):
    return f'<a href="/u/{v.e(name)}">{v.e(name)}</a>'


def report_form(ctx,path,action='report',fields=None):
    if not ctx.user: return ''
    return '<details class="report-form"><summary>Сообщить о проблеме</summary>'+form(ctx,path,action,v.form_input('Причина','reason',attrs='required maxlength=500'),'Отправить жалобу',fields)+'</details>'


def discussion_list(ctx,db,query):
    page=c.page_number(query);q=c.value(query,'q')[:120].strip();category=c.value(query,'category')
    if category not in c.CATEGORIES: category=''
    clauses='t.hidden=0 AND (instr(lower(t.title),lower(?))>0 OR instr(lower(t.body),lower(?))>0)'
    params=[q,q]
    if category:
        clauses+=' AND t.category=?';params.append(category)
    total=db.execute('SELECT count(*) FROM community_threads t WHERE '+clauses,params).fetchone()[0]
    rows=db.execute('''SELECT t.*,u.username author,(SELECT count(*) FROM community_comments m WHERE m.thread_id=t.id AND m.hidden=0) comments
        FROM community_threads t JOIN users u ON u.id=t.author_id WHERE '''+clauses+' ORDER BY t.updated_at DESC,t.id DESC LIMIT ? OFFSET ?',params+[c.PAGE_SIZE,(page-1)*c.PAGE_SIZE]).fetchall()
    options='<option value="">Все категории</option>'+''.join(f'<option value="{key}"{" selected" if key==category else ""}>{label}</option>' for key,label in c.CATEGORIES.items())
    body='<h1>Обсуждения</h1><p class="muted">Общие вопросы разработки, идеи и обмен опытом.</p>'+search('threads',q,'<label>Категория<select name="category">'+options+'</select></label>')
    for row in rows:
        body+=f'<article class="discussion-row"><div><h3><a href="/community/thread/{row["id"]}">{v.e(row["title"])}</a></h3><p class="muted">{author(row["author"])} · {v.date(row["updated_at"])} · {row["comments"]} комментариев</p><span class="tag">{c.CATEGORIES[row["category"]]}</span></div>{badge(row["state"])}</article>'
    if not rows: body+='<div class="empty">Нет подходящих обсуждений.</div>'
    body+=pagination('/community','threads',page,total,q=q,category=category)
    if ctx.user:
        choices=''.join(f'<option value="{key}">{label}</option>' for key,label in c.CATEGORIES.items())
        fields=v.form_input('Заголовок','title',attrs='required maxlength=120')+f'<label>Категория<select name="category">{choices}</select></label>'+textarea('Сообщение',True)
        body+='<div class="collab-form"><h2>Новое обсуждение</h2>'+form(ctx,'/community','thread',fields,'Создать обсуждение',primary=True)+'</div>'
    else: body+='<p><a href="/login">Войдите</a>, чтобы начать обсуждение.</p>'
    return shell(ctx,'threads',body)


def discussion_detail(ctx,db,thread,query):
    path=f'/community/thread/{thread["id"]}';uid=ctx.user['id'] if ctx.user else None
    body=f'<a href="/community">← Все обсуждения</a><div class="heading-row discussion-heading"><h1>{v.e(thread["title"])}</h1>{badge(thread["state"])}</div><span class="tag">{c.CATEGORIES[thread["category"]]}</span><p class="muted">{author(thread["author"])} · {v.date(thread["created_at"])}</p><p class="discussion-text">{v.e(thread["body"])}</p>'
    body+=f'<div class="actions"><a class="button quiet" href="{v.url("/research",tab="search",author=thread["author"])}">Исследования автора</a><a class="button quiet" href="/research?tab=search">Поиск по Workspace</a></div>'
    if uid==thread['author_id']:
        body+=form(ctx,path,'state','','Закрыть обсуждение' if thread['state']=='open' else 'Открыть снова',{'state':'closed' if thread['state']=='open' else 'open'})
    else: body+=report_form(ctx,path)
    page=c.page_number(query);total=db.execute('SELECT count(*) FROM community_comments WHERE thread_id=? AND hidden=0',(thread['id'],)).fetchone()[0]
    comments=db.execute('''SELECT m.*,u.username author FROM community_comments m JOIN users u ON u.id=m.author_id
        WHERE m.thread_id=? AND m.hidden=0 ORDER BY m.id LIMIT ? OFFSET ?''',(thread['id'],c.PAGE_SIZE,(page-1)*c.PAGE_SIZE)).fetchall()
    body+='<div class="collab-form"><h2>Комментарии</h2>'
    for comment in comments:
        body+=f'<article class="discussion-comment"><p class="muted">{author(comment["author"])} · {v.date(comment["created_at"])}</p><p class="discussion-text">{v.e(comment["body"])}</p>'
        if uid!=comment['author_id']: body+=report_form(ctx,path,'comment-report',{'comment':comment['id']})
        body+='</article>'
    if not comments: body+='<p class="muted">Комментариев пока нет.</p>'
    body+=pagination(path,'threads',page,total)
    if ctx.user and thread['state']=='open':
        body+=form(ctx,path,'comment',textarea('Комментарий',True),'Добавить комментарий',primary=True)
    return shell(ctx,'threads',body+'</div>',thread['title'])


def follow_button(ctx,user,following):
    if not ctx.user or ctx.user['id']==user['id']: return ''
    return form(ctx,'/community','follow','','Отписаться' if following else 'Подписаться',{'username':user['username'],'enabled':'no' if following else 'yes'},not following)


def developer_card(ctx,user):
    return f'<article class="discussion-row"><div class="developer-info"><span class="avatar mini-avatar">{v.e(user["username"][0].upper())}</span><div><h3>{author(user["username"])}</h3><p class="discussion-text muted">{v.e(user["bio"] or "Без описания")}</p></div></div>{follow_button(ctx,user,user["following"])}</article>'


def developers(ctx,db,query):
    q=c.value(query,'q')[:120].strip();page=c.page_number(query);uid=ctx.user['id'] if ctx.user else None
    total=db.execute('SELECT count(*) FROM users WHERE instr(lower(username),lower(?))>0',(q,)).fetchone()[0]
    rows=db.execute('''SELECT u.id,u.username,u.bio,EXISTS(SELECT 1 FROM follows f WHERE f.follower_id=? AND f.followed_id=u.id) following
        FROM users u WHERE instr(lower(u.username),lower(?))>0 ORDER BY u.username LIMIT ? OFFSET ?''',(uid,q,c.PAGE_SIZE,(page-1)*c.PAGE_SIZE)).fetchall()
    body='<h1>Разработчики</h1><p class="muted">Каталог аккаунтов по псевдонимам. Контактные данные не запрашиваются.</p>'+search('developers',q)
    body+=''.join(developer_card(ctx,u) for u in rows) or '<p class="empty">Пользователи не найдены.</p>'
    return shell(ctx,'developers',body+pagination('/community','developers',page,total,q=q))


def following(ctx,db,query,repo_select):
    uid=c.require(ctx)['id'];page=c.page_number(query)
    total=db.execute('SELECT count(*) FROM follows WHERE follower_id=?',(uid,)).fetchone()[0]
    rows=db.execute('''SELECT u.id,u.username,u.bio,1 following FROM follows f JOIN users u ON u.id=f.followed_id
        WHERE f.follower_id=? ORDER BY f.created_at DESC,u.id DESC LIMIT ? OFFSET ?''',(uid,c.PAGE_SIZE,(page-1)*c.PAGE_SIZE)).fetchall()
    projects=db.execute(repo_select+''' JOIN follows f ON f.followed_id=r.owner_id
        WHERE f.follower_id=? AND r.visibility='public' AND r.hidden=0 ORDER BY r.updated_at DESC,r.id DESC LIMIT 20''',(uid,)).fetchall()
    body='<h1>Подписки</h1><p class="muted">Этот список доступен только вам.</p><h2>Разработчики</h2>'+(''.join(developer_card(ctx,u) for u in rows) or '<p class="empty">Пока нет подписок. <a href="/community?tab=developers">Найти разработчиков</a></p>')
    body+=pagination('/community','following',page,total)
    body+='<div class="collab-form"><h2>Лента публичных проектов</h2><p class="muted">До 20 последних обновлённых видимых проектов ваших подписок.</p>'+(''.join(v.repo_card(r) for r in projects) or '<p class="empty">Нет публичных проектов.</p>')+'</div>'
    return shell(ctx,'following',body)


def org_list(ctx,db,query):
    uid=ctx.user['id'] if ctx.user else None;q=c.value(query,'q')[:120].strip();page=c.page_number(query)
    scope="o.hidden=0 AND (o.visibility='public' OR o.owner_id=? OR EXISTS(SELECT 1 FROM org_members m WHERE m.org_id=o.id AND m.user_id=?)) AND (instr(lower(o.slug),lower(?))>0 OR instr(lower(o.name),lower(?))>0)"
    args=(uid,uid,q,q)
    total=db.execute('SELECT count(*) FROM organizations o WHERE '+scope,args).fetchone()[0]
    rows=db.execute('SELECT o.* FROM organizations o WHERE '+scope+' ORDER BY o.name,o.id LIMIT ? OFFSET ?',args+(c.PAGE_SIZE,(page-1)*c.PAGE_SIZE)).fetchall()
    body='<h1>Организации</h1><p class="muted">Публичные организации и ваши приватные пространства с командами.</p>'+search('organizations',q)
    for org in rows:
        body+=f'<article class="discussion-row"><div><h3><a href="/community/org/{v.e(org["slug"])}">{v.e(org["name"])}</a></h3><p class="muted">{v.e(org["slug"])}</p><p class="discussion-text">{v.e(org["description"])}</p></div><span class="tag">{"Приватная" if org["visibility"]=="private" else "Публичная"}</span></article>'
    if not rows: body+='<div class="empty">Нет доступных организаций.</div>'
    body+=pagination('/community','organizations',page,total,q=q)
    if ctx.user:
        fields=v.form_input('Адрес (латиница)','slug',attrs='required minlength=3 maxlength=32')+v.form_input('Название','name',attrs='required maxlength=80')+'<label>Описание<textarea name="description" rows="3" maxlength="500"></textarea></label><label>Видимость<select name="visibility"><option value="public">Публичная</option><option value="private">Приватная</option></select></label>'
        body+='<div class="collab-form"><h2>Создать организацию</h2>'+form(ctx,'/community','org',fields,'Создать организацию',primary=True)+'</div>'
    return shell(ctx,'organizations',body)


def description_field():
    return '<label>Описание<textarea name="description" rows="3" maxlength="500"></textarea></label>'


def org_detail(ctx,db,org,role,repo_select):
    oid=org['id'];path='/community/org/'+org['slug'];manager=role in ('owner','manager')
    body=f'<a href="/community?tab=organizations">← Организации</a><div class="heading-row discussion-heading"><h1>{v.e(org["name"])}</h1><span class="tag">{"Приватная" if org["visibility"]=="private" else "Публичная"}</span></div><p class="muted">{v.e(org["slug"])} · владелец {author(org["owner"])}</p><p class="discussion-text">{v.e(org["description"])}</p>'
    if role: body+=f'<p>Ваша роль: <strong>{c.ORG_ROLES[role]}</strong></p>'
    if org['visibility']=='public' and role!='owner': body+=report_form(ctx,path)
    projects=db.execute(repo_select+" JOIN org_projects p ON p.repo_id=r.id WHERE p.org_id=? AND r.visibility='public' AND r.hidden=0 ORDER BY r.updated_at DESC,r.id DESC LIMIT 100",(oid,)).fetchall()
    body+='<div class="collab-form"><h2>Проекты организации</h2><p class="muted">Витрина публичных проектов. Членство не даёт прав Git.</p>'
    for repo in projects:
        body+=v.repo_card(repo)
        if manager: body+=form(ctx,path,'project-remove','','Убрать из витрины',{'repo':repo['id']})
    if not projects: body+='<p class="muted">Проекты пока не добавлены.</p>'
    if manager:
        own=db.execute("SELECT id,name FROM repositories WHERE owner_id=? AND visibility='public' AND hidden=0 AND id NOT IN(SELECT repo_id FROM org_projects WHERE org_id=?) ORDER BY name LIMIT 100",(ctx.user['id'],oid)).fetchall()
        if own:
            choices=''.join(f'<option value="{r["id"]}">{v.e(r["name"])}</option>' for r in own)
            body+=form(ctx,path,'project-add',f'<label>Ваш публичный проект<select name="repo">{choices}</select></label>','Добавить проект')
    body+='</div>'
    if not role: return shell(ctx,'organizations',body,org['name'])
    members=db.execute('SELECT u.id,u.username,m.role FROM org_members m JOIN users u ON u.id=m.user_id WHERE m.org_id=? ORDER BY u.username',(oid,)).fetchall()
    body+='<div class="collab-form"><h2>Участники</h2><p class="muted">Состав виден только членам организации. Владелец управляет всеми командами.</p>'
    body+=f'<div class="discussion-row">{author(org["owner"])}<span class="tag">Владелец</span></div>'
    for member in members:
        body+=f'<div class="discussion-row"><div>{author(member["username"])}<p class="muted">{c.ORG_ROLES[member["role"]]}</p></div>'
        if role=='owner':
            next_role='manager' if member['role']=='member' else 'member'
            body+='<div class="actions">'+form(ctx,path,'member-role','','Назначить: '+c.ORG_ROLES[next_role],{'username':member['username'],'role':next_role})+form(ctx,path,'member-remove','','Удалить участника',{'username':member['username']})+'</div>'
        body+='</div>'
    if role=='owner':
        body+=form(ctx,path,'invite',v.form_input('Псевдоним','username',attrs='required maxlength=32'),'Пригласить участника',primary=True)
        invites=db.execute('''SELECT u.username,i.created_at FROM org_invites i JOIN users u ON u.id=i.user_id
            WHERE i.org_id=? AND i.created_at>? ORDER BY i.created_at DESC''',(oid,int(time.time())-c.INVITE_TTL)).fetchall()
        if invites:
            body+='<h3>Ожидающие приглашения</h3>'
            for invite in invites: body+=f'<div class="discussion-row">{author(invite["username"])}'+form(ctx,path,'cancel-invite','','Отменить',{'username':invite['username']})+'</div>'
    body+='</div><div class="collab-form"><h2>Команды</h2><p class="muted">Команды объединяют принятых участников. Репозиторные права назначаются отдельно.</p>'
    teams=db.execute('SELECT * FROM org_teams WHERE org_id=? ORDER BY name,id',(oid,)).fetchall()
    for team in teams:
        body+=f'<article class="discussion-comment"><h3>{v.e(team["name"])}</h3><p class="discussion-text">{v.e(team["description"])}</p>'
        team_members=db.execute('SELECT u.id,u.username FROM org_team_members m JOIN users u ON u.id=m.user_id WHERE m.org_id=? AND m.team_id=? ORDER BY u.username',(oid,team['id'])).fetchall()
        selected={m['id'] for m in team_members}
        for member in team_members:
            body+=f'<div class="discussion-row">{author(member["username"])}'+(form(ctx,path,'team-remove','','Убрать',{'team':team['id'],'username':member['username']}) if manager else '')+'</div>'
        if not team_members: body+='<p class="muted">Команда пуста.</p>'
        if manager:
            options=''.join(f'<option value="{v.e(m["username"])}">{v.e(m["username"])}</option>' for m in members if m['id'] not in selected)
            if options: body+=form(ctx,path,'team-add',f'<label>Участник<select name="username">{options}</select></label>','Добавить в команду',{'team':team['id']})
            # Удаление команды требует отдельного явного действия, не удаляет аккаунты или репозитории.
            body+=form(ctx,path,'team-delete','','Удалить команду',{'team':team['id']})
        body+='</article>'
    if manager:
        fields=v.form_input('Название команды','name',attrs='required maxlength=64')+description_field()
        body+=form(ctx,path,'team-create',fields,'Создать команду',primary=True)
    if role!='owner': body+=form(ctx,path,'leave','','Выйти из организации')
    return shell(ctx,'organizations',body+'</div>',org['name'])


def invites(ctx,db):
    uid=c.require(ctx)['id']
    rows=db.execute('''SELECT o.*,u.username owner,i.created_at invited_at FROM org_invites i JOIN organizations o ON o.id=i.org_id
        JOIN users u ON u.id=o.owner_id WHERE i.user_id=? AND i.created_at>? AND o.hidden=0 ORDER BY i.created_at DESC LIMIT 50''',(uid,int(time.time())-c.INVITE_TTL)).fetchall()
    body='<h1>Приглашения</h1><p class="muted">Вы сами решаете, вступать ли в организацию. Приглашения действуют 14 дней.</p>'
    for org in rows:
        body+=f'<article class="discussion-comment"><h3>{v.e(org["name"])}</h3><p>От {author(org["owner"])} · {v.date(org["invited_at"])}</p><div class="actions">'+form(ctx,'/community','invite-accept','','Принять',{'org':org['id']},True)+form(ctx,'/community','invite-decline','','Отклонить',{'org':org['id']})+'</div></article>'
    return shell(ctx,'invites',body if rows else body+'<p class="empty">Нет приглашений.</p>')


def moderation(ctx,db):
    if not ctx.user or not ctx.user['admin']: c.fail('Требуются права администратора','403 Forbidden')
    body='<h1>Модерация сообщества</h1><p class="muted"><a href="/admin">← Модерация репозиториев</a></p><h2>Открытые жалобы</h2>'
    reports=db.execute('SELECT * FROM community_reports WHERE resolved=0 ORDER BY id LIMIT 100').fetchall()
    for r in reports:
        obj=c.moderation_target(db,r['kind'],r['target_id'],False)
        if not obj: continue
        fields=v.form_input('Причина решения','reason',attrs='required maxlength=500')+'<label>Действие<select name="action"><option value="resolve">Отклонить жалобу</option><option value="hide">Скрыть запись</option></select></label>'
        body+=f'<article class="discussion-comment"><h3>{v.e(obj["label"])}</h3><p class="discussion-text">{v.e(obj["body"])}</p><p>Жалоба: {v.e(r["reason"])}</p>'+form(ctx,'/community/moderation','resolve',fields,'Сохранить решение',{'report':r['id']})+'</article>'
    if not reports: body+='<p class="muted">Нет открытых жалоб.</p>'
    body+='<h2>Скрытые записи</h2>'
    for kind,sql in [('thread','SELECT id,title label FROM community_threads WHERE hidden=1 ORDER BY id DESC LIMIT 100'),('comment',"SELECT id,'Комментарий #'||id label FROM community_comments WHERE hidden=1 ORDER BY id DESC LIMIT 100"),('org',"SELECT id,name label FROM organizations WHERE hidden=1 AND visibility='public' ORDER BY id DESC LIMIT 100")]:
        for row in db.execute(sql):
            body+=f'<article class="discussion-comment"><h3>{v.e(row["label"])}</h3>'+form(ctx,'/community/moderation','restore',v.form_input('Причина восстановления','reason',attrs='required maxlength=500'),'Восстановить',{'kind':kind,'target':row['id']})+'</article>'
    body+='<h2>Журнал решений</h2>'
    for row in db.execute('SELECT m.*,u.username FROM community_moderation m JOIN users u ON u.id=m.admin_id ORDER BY m.id DESC LIMIT 50'):
        body+=f'<div class="discussion-row"><div><strong>{v.e(row["action"])} · {v.e(row["kind"])} #{row["target_id"]}</strong><p class="discussion-text">{v.e(row["reason"])}</p><p class="muted">{author(row["username"])} · {v.date(row["created_at"])}</p></div></div>'
    return shell(ctx,'moderation',body)
