"""Совместная работа: scoped issues, MR с закреплёнными SHA, роли и публичные форки."""
import time
import uuid

from .access import role_for
from .gitstore import GitError
from .security import REPONAME, USERNAME, consume_attempt

ACTIONS={'issue-create','issue-comment','issue-state','mr-create','mr-comment','mr-state',
         'mr-refresh','mr-merge','member-set','member-remove','fork'}


class CollaborationError(Exception):
    def __init__(self,status,message):
        self.status=status
        super().__init__(message)


def fail(message,status='400 Bad Request'):
    raise CollaborationError(status,message)


def value(form,key,default=''):
    return form.get(key,[default])[0]


def identifier(raw):
    if not raw.isascii() or not raw.isdigit() or not 1<=len(raw)<=12:
        fail('Некорректный идентификатор','404 Not Found')
    return int(raw)


def field(form,key,limit,required=True):
    text=value(form,key).strip()
    if len(text)>limit or (required and not text):
        fail('Проверьте длину и заполнение полей')
    return text


def lookup(db,repo_id,kind,item):
    table={'issues':'issues','merge':'merge_requests'}[kind]
    row=db.execute(f'SELECT t.*,u.username author FROM {table} t JOIN users u ON u.id=t.author_id WHERE t.repo_id=? AND t.id=?',(repo_id,item)).fetchone()
    if not row:
        fail('Запись не найдена','404 Not Found')
    return row


def source_for(db,target,source_id):
    if source_id==target['id']:
        return target
    if target['visibility']!='public' or target['hidden']:
        return None
    return db.execute('''SELECT r.*,u.username FROM repositories r JOIN users u ON u.id=r.owner_id
        JOIN forks f ON f.repo_id=r.id WHERE r.id=? AND f.parent_repo_id=? AND r.visibility='public' AND r.hidden=0''',
        (source_id,target['id'])).fetchone()


def source_choices(db,git,repo,user,role):
    if not user:
        return []
    sources=[]
    if role in ('owner','contributor'):
        sources.append(repo)
    if repo['visibility']=='public' and not repo['hidden']:
        sources.extend(db.execute('''SELECT r.*,u.username FROM repositories r JOIN users u ON u.id=r.owner_id
            JOIN forks f ON f.repo_id=r.id WHERE f.parent_repo_id=? AND r.owner_id=? AND r.visibility='public' AND r.hidden=0 LIMIT 100''',
            (repo['id'],user['id'])).fetchall())
    return [(f'{s["id"]}|{ref}',f'{s["username"]}/{s["name"]} · {ref.split("/",2)[-1]}')
            for s in sources for ref in git.refs(s['storage_id']) if ref.startswith('refs/heads/')][:400]


def snapshot(git,target,source,target_ref,source_ref):
    if not target_ref.startswith('refs/heads/') or not source_ref.startswith('refs/heads/'):
        fail('Укажите две ветки')
    if source['id']==target['id'] and source_ref==target_ref:
        fail('Нельзя открыть MR из ветки в саму себя')
    try:
        left=git.resolve(target['storage_id'],target_ref)
        right=git.resolve(source['storage_id'],source_ref)
    except GitError as exc:
        fail(str(exc))
    if left==right:
        fail('Ветки пока не отличаются')
    return left,right


def operate(db,git,repo,user,role,action,form):
    """Возвращает параметры перехода после успешной операции."""
    if not user:
        fail('Войдите в аккаунт','403 Forbidden')
    now=int(time.time()); rid=repo['id']; uid=user['id']; owner=role=='owner'
    if not consume_attempt(db,'collab:'+str(uid),80,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')
    if action in ('member-set','member-remove'):
        if not owner:
            fail('Требуются права владельца','403 Forbidden')
        name=value(form,'username').strip().lower()
        if not USERNAME.fullmatch(name):
            fail('Некорректный псевдоним')
        member=db.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
        if not member or member['id']==uid:
            fail('Укажите существующего участника, не владельца')
        member_id=member['id']
        if action=='member-set':
            new=value(form,'role')
            if new not in ('reader','contributor'):
                fail('Неизвестная роль')
            existing=db.execute('SELECT role FROM repo_members WHERE repo_id=? AND user_id=?',(rid,member_id)).fetchone()
            if not existing and db.execute('SELECT count(*) FROM repo_members WHERE repo_id=?',(rid,)).fetchone()[0]>=100:
                fail('Лимит: 100 участников','409 Conflict')
            db.execute('INSERT INTO repo_members(repo_id,user_id,role,created_at) VALUES (?,?,?,?) ON CONFLICT(repo_id,user_id) DO UPDATE SET role=excluded.role',(rid,member_id,new,now))
            if not existing or existing['role']!=new:
                db.execute('DELETE FROM git_tokens WHERE repo_id=? AND user_id=?',(rid,member_id))
        else:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(rid,member_id))
            db.execute('DELETE FROM git_tokens WHERE repo_id=? AND user_id=?',(rid,member_id))
        return {'tab':'members'}
    if action=='fork':
        if repo['visibility']!='public' or repo['hidden']:
            fail('Форк доступен только для видимого публичного проекта','403 Forbidden')
        name=value(form,'name').strip().lower()
        if not REPONAME.fullmatch(name) or name.endswith('.git'):
            fail('Недопустимое имя форка')
        if db.execute('SELECT id FROM repositories WHERE owner_id=? AND name=?',(uid,name)).fetchone():
            fail('Такое имя уже занято','409 Conflict')
        if db.execute('SELECT count(*) FROM repositories WHERE owner_id=?',(uid,)).fetchone()[0]>=100:
            fail('Лимит репозиториев достигнут','409 Conflict')
        sid=uuid.uuid4().hex
        cursor=db.execute('INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)',
                          (uid,name,repo['description'],repo['language'],'public',sid,now,now))
        db.execute('INSERT INTO forks(repo_id,parent_repo_id) VALUES (?,?)',(cursor.lastrowid,rid))
        try: git.fork(repo['storage_id'],sid)
        except GitError as exc: fail(str(exc),'500 Internal Server Error')
        return {'fork_path':f'/repo/{user["username"]}/{name}'}
    if action=='issue-create':
        title=field(form,'title',120); body=field(form,'body',6000,False)
        if db.execute('SELECT count(*) FROM issues WHERE repo_id=?',(rid,)).fetchone()[0]>=5000:
            fail('Лимит задач достигнут','409 Conflict')
        item=db.execute('INSERT INTO issues(repo_id,author_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',(rid,uid,title,body,now,now)).lastrowid
        return {'tab':'issues','item':item}
    if action.startswith('issue-'):
        item=identifier(value(form,'item')); row=lookup(db,rid,'issues',item)
        if action=='issue-comment':
            if row['state']!='open': fail('Задача закрыта','409 Conflict')
            db.execute('INSERT INTO issue_comments(issue_id,author_id,body,created_at) VALUES (?,?,?,?)',(item,uid,field(form,'body',6000),now))
            db.execute('UPDATE issues SET updated_at=? WHERE id=?',(now,item))
        else:
            if not (owner or row['author_id']==uid): fail('Нет права менять статус','403 Forbidden')
            state=value(form,'state')
            if state not in ('open','closed'): fail('Некорректный статус')
            db.execute('UPDATE issues SET state=?,updated_at=? WHERE id=?',(state,now,item))
        return {'tab':'issues','item':item}
    if action=='mr-create':
        raw=value(form,'source'); source_key,sep,source_ref=raw.partition('|')
        if not sep: fail('Укажите исходную ветку')
        source=source_for(db,repo,identifier(source_key))
        if not source or (source['id']==rid and role not in ('owner','contributor')) or (source['id']!=rid and source['owner_id']!=uid):
            fail('Недоступный источник MR','403 Forbidden')
        target_ref=value(form,'target_ref')
        target_oid,source_oid=snapshot(git,repo,source,target_ref,source_ref)
        if db.execute('SELECT count(*) FROM merge_requests WHERE repo_id=?',(rid,)).fetchone()[0]>=2000:
            fail('Лимит MR достигнут','409 Conflict')
        if db.execute("SELECT id FROM merge_requests WHERE repo_id=? AND source_repo_id=? AND source_ref=? AND target_ref=? AND state='open'",(rid,source['id'],source_ref,target_ref)).fetchone():
            fail('Для этой пары веток уже открыт MR','409 Conflict')
        item=db.execute('''INSERT INTO merge_requests(repo_id,author_id,source_repo_id,source_ref,target_ref,source_oid,target_oid,title,body,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''',(rid,uid,source['id'],source_ref,target_ref,source_oid,target_oid,field(form,'title',120),field(form,'body',6000,False),now,now)).lastrowid
        return {'tab':'merge','item':item}
    item=identifier(value(form,'item')); row=lookup(db,rid,'merge',item)
    if action=='mr-comment':
        if row['state']!='open': fail('MR закрыт','409 Conflict')
        db.execute('INSERT INTO merge_comments(request_id,author_id,body,created_at) VALUES (?,?,?,?)',(item,uid,field(form,'body',6000),now))
        db.execute('UPDATE merge_requests SET updated_at=? WHERE id=?',(now,item))
    else:
        if not (owner or uid==row['author_id']): fail('Нет права изменять MR','403 Forbidden')
        if row['state']=='merged': fail('MR уже слит','409 Conflict')
        if action=='mr-state':
            state=value(form,'state')
            if state not in ('open','closed'): fail('Некорректный статус')
            db.execute('UPDATE merge_requests SET state=?,updated_at=? WHERE id=?',(state,now,item))
        elif action in ('mr-refresh','mr-merge'):
            if row['state']!='open': fail('MR закрыт','409 Conflict')
            if action=='mr-merge' and not owner: fail('Сливать изменения может только владелец','403 Forbidden')
            source=source_for(db,repo,row['source_repo_id'])
            if not source: fail('Источник MR больше недоступен','409 Conflict')
            if not owner and source['id']==rid and role!='contributor': fail('Нет права обновлять MR','403 Forbidden')
            if action=='mr-refresh':
                target_oid,source_oid=snapshot(git,repo,source,row['target_ref'],row['source_ref'])
                db.execute('UPDATE merge_requests SET target_oid=?,source_oid=?,updated_at=? WHERE id=?',(target_oid,source_oid,now,item))
            else:
                # POST должен указывать именно SHA, который пользователь видел в форме проверки.
                if value(form,'target_oid')!=row['target_oid'] or value(form,'source_oid')!=row['source_oid']:
                    fail('Снимок MR обновился; проверьте его снова','409 Conflict')
                try:
                    merged=git.merge_request(repo['storage_id'],source['storage_id'],row['target_ref'],row['source_ref'],row['target_oid'],row['source_oid'],user['username'],item)
                except GitError as exc: fail(str(exc),'409 Conflict')
                db.execute("UPDATE merge_requests SET state='merged',merged_oid=?,updated_at=? WHERE id=?",(merged,now,item))
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(now,rid))
    return {'tab':'merge','item':item}


PAGE_SIZE = 100


def list_items(db,repo_id,kind,state,page=1):
    table={'issues':'issues','merge':'merge_requests'}[kind]
    if state not in ('open','closed','merged','all'): state='open'
    if kind=='issues' and state=='merged': state='open'
    clause='' if state=='all' else ' AND t.state=?'
    params=(repo_id,) if state=='all' else (repo_id,state)
    where=' WHERE t.repo_id=?'+clause
    total=db.execute(f'SELECT count(*) FROM {table} t'+where,params).fetchone()[0]
    page=max(1,min(page,(total+PAGE_SIZE-1)//PAGE_SIZE))
    rows=db.execute(f'SELECT t.*,u.username author FROM {table} t JOIN users u ON u.id=t.author_id'+where+
                    ' ORDER BY t.updated_at DESC,t.id DESC LIMIT ? OFFSET ?',(*params,PAGE_SIZE,(page-1)*PAGE_SIZE)).fetchall()
    return rows,state,total,page


def comments(db,kind,item,page=1):
    table,parent=('issue_comments','issue_id') if kind=='issues' else ('merge_comments','request_id')
    total=db.execute(f'SELECT count(*) FROM {table} WHERE {parent}=?',(item,)).fetchone()[0]
    page=max(1,min(page,(total+PAGE_SIZE-1)//PAGE_SIZE))
    rows=db.execute(f'SELECT c.*,u.username author FROM {table} c JOIN users u ON u.id=c.author_id WHERE c.{parent}=? ORDER BY c.id DESC LIMIT ? OFFSET ?',
                    (item,PAGE_SIZE,(page-1)*PAGE_SIZE)).fetchall()[::-1]
    return rows,total,page
