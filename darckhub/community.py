"""Доменная модель сообщества. Все приватные объекты проверяются до чтения."""
import time

from .collaboration import CollaborationError, fail, field, identifier, value
from .security import USERNAME, consume_attempt

CATEGORIES={'development':'Разработка','help':'Помощь','ideas':'Идеи','research':'Исследования'}
ORG_ROLES={'owner':'Владелец','manager':'Менеджер','member':'Участник'}
INVITE_TTL=14*86400
PAGE_SIZE=20


def require(ctx):
    if not ctx.user:
        fail('Войдите в аккаунт','403 Forbidden')
    return ctx.user


def rate(db,uid,kind='community',limit=60):
    if not consume_attempt(db,f'{kind}:{uid}',limit,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')


def user_by_name(db,name):
    if not USERNAME.fullmatch(name):
        fail('Пользователь не найден','404 Not Found')
    user=db.execute('SELECT id,username,bio,created_at FROM users WHERE username=?',(name,)).fetchone()
    if not user: fail('Пользователь не найден','404 Not Found')
    return user


def page_number(query):
    try: return max(1,min(1000,int(value(query,'page','1'))))
    except ValueError: return 1


def follow(db,ctx,name,enabled):
    user=require(ctx); target=user_by_name(db,name)
    if user['id']==target['id']: fail('Нельзя подписаться на себя')
    rate(db,user['id'])
    if enabled=='yes':
        exists=db.execute('SELECT 1 FROM follows WHERE follower_id=? AND followed_id=?',(user['id'],target['id'])).fetchone()
        if not exists and db.execute('SELECT count(*) FROM follows WHERE follower_id=?',(user['id'],)).fetchone()[0]>=500:
            fail('Лимит: 500 подписок','409 Conflict')
        db.execute('INSERT OR IGNORE INTO follows VALUES (?,?,?)',(user['id'],target['id'],int(time.time())))
    elif enabled=='no':
        db.execute('DELETE FROM follows WHERE follower_id=? AND followed_id=?',(user['id'],target['id']))
    else: fail('Некорректное действие')
    return '/u/'+target['username']


def thread(db,raw):
    item=identifier(raw)
    row=db.execute('SELECT t.*,u.username author FROM community_threads t JOIN users u ON u.id=t.author_id WHERE t.id=? AND t.hidden=0',(item,)).fetchone()
    if not row: fail('Обсуждение не найдено','404 Not Found')
    return row


def add_thread(db,ctx,form):
    user=require(ctx); uid=user['id']; rate(db,uid)
    category=value(form,'category')
    if category not in CATEGORIES: fail('Некорректная категория')
    if db.execute('SELECT count(*) FROM community_threads WHERE author_id=?',(uid,)).fetchone()[0]>=500:
        fail('Лимит: 500 обсуждений на аккаунт','409 Conflict')
    now=int(time.time())
    item=db.execute('INSERT INTO community_threads(author_id,category,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                    (uid,category,field(form,'title',120),field(form,'body',6000),now,now)).lastrowid
    return f'/community/thread/{item}'


def thread_action(db,ctx,row,action,form):
    user=require(ctx); uid=user['id']; tid=row['id']; now=int(time.time())
    if action=='comment':
        rate(db,uid)
        if row['state']!='open': fail('Обсуждение закрыто','409 Conflict')
        if db.execute('SELECT count(*) FROM community_comments WHERE thread_id=?',(tid,)).fetchone()[0]>=1000:
            fail('Достигнут лимит комментариев','409 Conflict')
        db.execute('INSERT INTO community_comments(thread_id,author_id,body,created_at) VALUES (?,?,?,?)',(tid,uid,field(form,'body',6000),now))
        db.execute('UPDATE community_threads SET updated_at=? WHERE id=?',(now,tid))
    elif action=='state':
        rate(db,uid)
        if row['author_id']!=uid: fail('Требуются права автора','403 Forbidden')
        state=value(form,'state')
        if state not in ('open','closed'): fail('Некорректный статус')
        db.execute('UPDATE community_threads SET state=?,updated_at=? WHERE id=?',(state,now,tid))
    elif action=='report':
        report(db,ctx,'thread',tid,form)
    elif action=='comment-report':
        cid=identifier(value(form,'comment'))
        if not db.execute('SELECT 1 FROM community_comments WHERE id=? AND thread_id=? AND hidden=0',(cid,tid)).fetchone():
            fail('Комментарий не найден','404 Not Found')
        report(db,ctx,'comment',cid,form)
    else: fail('Страница не найдена','404 Not Found')
    return f'/community/thread/{tid}'


def org_role(db,org,uid):
    if uid is None: return None
    if org['owner_id']==uid: return 'owner'
    if org['hidden']: return None
    row=db.execute('SELECT role FROM org_members WHERE org_id=? AND user_id=?',(org['id'],uid)).fetchone()
    return row['role'] if row else None


def organization(db,ctx,slug):
    org=db.execute('SELECT o.*,u.username owner FROM organizations o JOIN users u ON u.id=o.owner_id WHERE o.slug=?',(slug,)).fetchone()
    role=org_role(db,org,ctx.user['id'] if ctx.user else None) if org else None
    if not org or org['hidden'] or (org['visibility']=='private' and not role):
        fail('Организация не найдена','404 Not Found')
    return org,role


def add_org(db,ctx,form):
    user=require(ctx);uid=user['id'];rate(db,uid)
    slug=value(form,'slug').strip().lower(); visibility=value(form,'visibility')
    if not USERNAME.fullmatch(slug) or visibility not in ('public','private'):
        fail('Проверьте адрес и видимость организации')
    if db.execute('SELECT 1 FROM organizations WHERE slug=?',(slug,)).fetchone(): fail('Адрес уже занят','409 Conflict')
    if db.execute('SELECT count(*) FROM organizations WHERE owner_id=?',(uid,)).fetchone()[0]>=20: fail('Лимит: 20 организаций','409 Conflict')
    db.execute('INSERT INTO organizations(slug,name,description,owner_id,visibility,created_at) VALUES (?,?,?,?,?,?)',
               (slug,field(form,'name',80),field(form,'description',500,False),uid,visibility,int(time.time())))
    return '/community/org/'+slug


def invite_action(db,ctx,form,accept):
    user=require(ctx);uid=user['id'];rate(db,uid);oid=identifier(value(form,'org'))
    now=int(time.time())
    invite=db.execute('''SELECT o.* FROM org_invites i JOIN organizations o ON o.id=i.org_id
        WHERE i.org_id=? AND i.user_id=? AND i.created_at>? AND o.hidden=0''',(oid,uid,now-INVITE_TTL)).fetchone()
    if not invite: fail('Приглашение не найдено','404 Not Found')
    if accept:
        if db.execute('SELECT count(*) FROM org_members WHERE org_id=?',(oid,)).fetchone()[0]>=100:
            fail('Лимит участников достигнут','409 Conflict')
        db.execute("INSERT OR IGNORE INTO org_members(org_id,user_id,role,created_at) VALUES (?,?,'member',?)",(oid,uid,now))
    db.execute('DELETE FROM org_invites WHERE org_id=? AND user_id=?',(oid,uid))
    return '/community/org/'+invite['slug'] if accept else '/community?tab=invites'


def remove_member(db,oid,uid):
    # При выходе/отзыве членства удаляются назначения в командах (FK CASCADE)
    # и связи с витриной собственных проектов, но не сами репозитории.
    db.execute('DELETE FROM org_projects WHERE org_id=? AND repo_id IN (SELECT id FROM repositories WHERE owner_id=?)',(oid,uid))
    db.execute('DELETE FROM org_members WHERE org_id=? AND user_id=?',(oid,uid))


def org_action(db,ctx,org,role,action,form):
    user=require(ctx);uid=user['id'];oid=org['id'];now=int(time.time())
    path='/community/org/'+org['slug']
    manager=role in ('owner','manager')
    if action=='report':
        if org['visibility']!='public': fail('Организация не найдена','404 Not Found')
        report(db,ctx,'org',oid,form)
        return path
    rate(db,uid)
    if action=='leave':
        if role not in ('manager','member'): fail('Нельзя выйти из этой организации','403 Forbidden')
        remove_member(db,oid,uid)
        return '/community?tab=organizations'
    if action in ('invite','cancel-invite','member-role','member-remove'):
        if role!='owner': fail('Требуются права владельца','403 Forbidden')
        target=user_by_name(db,value(form,'username').strip().lower())
        target_id=target['id']
        if target_id==uid: fail('Владелец не может изменить свою роль')
        if action=='invite':
            if org_role(db,org,target_id): fail('Пользователь уже состоит в организации','409 Conflict')
            if db.execute('SELECT count(*) FROM org_invites WHERE org_id=? AND created_at>?',(oid,now-INVITE_TTL)).fetchone()[0]>=100:
                fail('Лимит приглашений достигнут','409 Conflict')
            if db.execute('SELECT count(*) FROM org_invites WHERE user_id=? AND created_at>?',(target_id,now-INVITE_TTL)).fetchone()[0]>=50:
                fail('Не удалось создать приглашение','409 Conflict')
            db.execute('INSERT INTO org_invites VALUES (?,?,?) ON CONFLICT(org_id,user_id) DO UPDATE SET created_at=excluded.created_at',(oid,target_id,now))
        elif action=='cancel-invite':
            db.execute('DELETE FROM org_invites WHERE org_id=? AND user_id=?',(oid,target_id))
        elif action=='member-role':
            new=value(form,'role')
            if new not in ('manager','member'): fail('Неизвестная роль')
            if not db.execute('UPDATE org_members SET role=? WHERE org_id=? AND user_id=?',(new,oid,target_id)).rowcount:
                fail('Участник не найден','404 Not Found')
        else:
            remove_member(db,oid,target_id)
        return path
    if not manager: fail('Требуются права владельца или менеджера','403 Forbidden')
    if action=='team-create':
        name=field(form,'name',64)
        if db.execute('SELECT 1 FROM org_teams WHERE org_id=? AND name=?',(oid,name)).fetchone(): fail('Команда уже существует','409 Conflict')
        if db.execute('SELECT count(*) FROM org_teams WHERE org_id=?',(oid,)).fetchone()[0]>=50: fail('Лимит: 50 команд','409 Conflict')
        db.execute('INSERT INTO org_teams(org_id,name,description,created_at) VALUES (?,?,?,?)',(oid,name,field(form,'description',500,False),now))
    elif action in ('team-add','team-remove','team-delete'):
        team=identifier(value(form,'team'))
        if not db.execute('SELECT 1 FROM org_teams WHERE org_id=? AND id=?',(oid,team)).fetchone():
            fail('Команда не найдена','404 Not Found')
        if action=='team-delete':
            db.execute('DELETE FROM org_teams WHERE org_id=? AND id=?',(oid,team))
        else:
            target=user_by_name(db,value(form,'username').strip().lower())
            if not db.execute('SELECT 1 FROM org_members WHERE org_id=? AND user_id=?',(oid,target['id'])).fetchone():
                fail('Добавить можно только принятого участника организации','404 Not Found')
            if action=='team-add':
                db.execute('INSERT OR IGNORE INTO org_team_members VALUES (?,?,?)',(oid,team,target['id']))
            else:
                db.execute('DELETE FROM org_team_members WHERE org_id=? AND team_id=? AND user_id=?',(oid,team,target['id']))
    elif action=='project-add':
        # Связь с витриной не делегирует никакие права Git.
        repo=identifier(value(form,'repo'))
        if not db.execute("SELECT 1 FROM repositories WHERE id=? AND owner_id=? AND visibility='public' AND hidden=0",(repo,uid)).fetchone():
            fail('Можно добавить только собственный видимый публичный репозиторий','404 Not Found')
        if db.execute('SELECT count(*) FROM org_projects WHERE org_id=?',(oid,)).fetchone()[0]>=100:
            fail('Лимит проектов достигнут','409 Conflict')
        db.execute('INSERT OR IGNORE INTO org_projects VALUES (?,?)',(oid,repo))
    elif action=='project-remove':
        db.execute('DELETE FROM org_projects WHERE org_id=? AND repo_id=?',(oid,identifier(value(form,'repo'))))
    else: fail('Страница не найдена','404 Not Found')
    return path


def moderation_target(db,kind,target,visible=True):
    # ID + тип выбирают фиксированный SQL; организации всегда только публичные.
    where=' AND t.hidden=0' if visible else ''
    if kind=='thread':
        sql='SELECT t.id,t.title label,t.hidden,t.author_id owner,t.body FROM community_threads t WHERE t.id=?'+where
    elif kind=='comment':
        sql="SELECT t.id,'Комментарий #'||t.id label,t.hidden,t.author_id owner,t.body FROM community_comments t JOIN community_threads p ON p.id=t.thread_id WHERE t.id=?"+where+(' AND p.hidden=0' if visible else '')
    elif kind=='org':
        sql="SELECT t.id,t.name label,t.hidden,t.owner_id owner,t.description body FROM organizations t WHERE t.id=? AND t.visibility='public'"+where
    else: return None
    return db.execute(sql,(target,)).fetchone()


def report(db,ctx,kind,target,form):
    user=require(ctx);uid=user['id'];obj=moderation_target(db,kind,target)
    if not obj: fail('Объект не найден','404 Not Found')
    if obj['owner']==uid: fail('Нельзя пожаловаться на собственную запись')
    rate(db,uid,'community-report',5)
    reason=field(form,'reason',500)
    if db.execute('SELECT 1 FROM community_reports WHERE reporter_id=? AND kind=? AND target_id=? AND resolved=0',(uid,kind,target)).fetchone():
        fail('Жалоба уже отправлена','409 Conflict')
    db.execute('INSERT INTO community_reports(reporter_id,kind,target_id,reason,created_at) VALUES (?,?,?,?,?)',(uid,kind,target,reason,int(time.time())))


def moderate(db,ctx,form,restore=False):
    user=require(ctx)
    if not user['admin']: fail('Требуются права администратора','403 Forbidden')
    reason=field(form,'reason',500)
    if restore:
        kind=value(form,'kind');target=identifier(value(form,'target'))
        action='restore'
    else:
        row=db.execute('SELECT * FROM community_reports WHERE id=? AND resolved=0',(identifier(value(form,'report')),)).fetchone()
        if not row: fail('Жалоба не найдена','404 Not Found')
        kind,target=row['kind'],row['target_id'];action=value(form,'action')
        if action not in ('hide','resolve'): fail('Некорректное решение')
    obj=moderation_target(db,kind,target,visible=False)
    if not obj or (restore and not obj['hidden']): fail('Объект не найден','404 Not Found')
    table={'thread':'community_threads','comment':'community_comments','org':'organizations'}[kind]
    if action in ('hide','restore'):
        db.execute(f'UPDATE {table} SET hidden=? WHERE id=?',(int(action=='hide'),target))
    if not restore:
        db.execute('UPDATE community_reports SET resolved=1 WHERE id=?',(row['id'],))
    db.execute('INSERT INTO community_moderation(admin_id,kind,target_id,action,reason,created_at) VALUES (?,?,?,?,?,?)',
               (user['id'],kind,target,action,reason,int(time.time())))
    return '/community/moderation'
