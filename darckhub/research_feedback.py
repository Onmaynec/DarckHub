"""Обсуждения и добровольные рецензии конкретных опубликованных ревизий."""
import time

from . import research as r
from . import research_extras as x
from .collaboration import fail, identifier, value
from .security import consume_attempt

COMMENTS_LIMIT=200
REVIEWS_LIMIT=100
PAGE_SIZE=20


def state(db,row):
    item=db.execute('SELECT closed,version FROM research_discussions WHERE publication_id=? AND revision=?',
                    (row['id'],x.revision_of(row))).fetchone()
    return dict(item) if item else {'closed':0,'version':0}


def public_target(db,row):
    # Архив не является публичным. Привязанная работа публична только
    # пока её репозиторий открыт и не скрыт.
    return db.execute('SELECT 1 FROM research_publications p LEFT JOIN repositories r ON r.id=p.repo_id'
                      " WHERE p.id=? AND p.state='published' AND p.hidden=0 AND "+r.public_sql(),(row['id'],)).fetchone() is not None


def rate(db,ctx,kind,limit):
    if not consume_attempt(db,f'research-{kind}:{r.require(ctx)}',limit,600):
        fail('Слишком много действий, повторите позже','429 Too Many Requests')


def require_published(row):
    if row['state']!='published':
        fail('Обсуждение архивной работы доступно только для чтения','409 Conflict')


def add_feedback(db,ctx,row,action,form):
    user=r.require(ctx)
    require_published(row)
    if state(db,row)['closed']:
        fail('Обсуждение этой ревизии закрыто','409 Conflict')
    item,rev=row['id'],x.revision_of(row)
    stamp=int(time.time())
    if action=='comment':
        body=x.long(form,'body',6000,True)
        count=db.execute('SELECT count(*) FROM research_comments WHERE publication_id=? AND revision=?',(item,rev)).fetchone()[0]
        if count>=COMMENTS_LIMIT: fail('Лимит комментариев ревизии','409 Conflict')
        rate(db,ctx,'comment',20)
        db.execute('INSERT INTO research_comments(publication_id,revision,author_id,body,created_at) VALUES (?,?,?,?,?)',
                   (item,rev,user,body,stamp))
    elif action=='review':
        if user==row['author_id']: fail('Автор не рецензирует свою работу','403 Forbidden')
        observations=x.long(form,'observations',6000,True)
        limitations=x.long(form,'limitations',6000)
        recommendation=x.long(form,'recommendation',6000,True)
        if db.execute('SELECT 1 FROM research_reviews WHERE publication_id=? AND revision=? AND author_id=?',(item,rev,user)).fetchone():
            fail('Вы уже оставили рецензию на эту ревизию','409 Conflict')
        count=db.execute('SELECT count(*) FROM research_reviews WHERE publication_id=? AND revision=?',(item,rev)).fetchone()[0]
        if count>=REVIEWS_LIMIT: fail('Лимит рецензий ревизии','409 Conflict')
        rate(db,ctx,'review',10)
        db.execute('INSERT INTO research_reviews(publication_id,revision,author_id,observations,limitations,recommendation,created_at) VALUES (?,?,?,?,?,?,?)',
                   (item,rev,user,observations,limitations,recommendation,stamp))
    else:
        fail('Неизвестное действие','404 Not Found')


def change_discussion(db,ctx,row,form):
    require_published(row)
    r.require_edit(db,ctx,row)
    flag=value(form,'closed')
    if flag not in ('0','1'):
        fail('Некорректное состояние')
    old=state(db,row)
    if r.expected(form,'version',True)!=old['version'] or int(flag)==old['closed']:
        fail('Состояние обсуждения изменилось','409 Conflict')
    rate(db,ctx,'discussion',30)
    # BEGIN IMMEDIATE защищает от TOCTOU и обеспечивает CAS версию.
    db.execute('''INSERT INTO research_discussions(publication_id,revision,closed,version,updated_at)
        VALUES (?,?,?,1,?) ON CONFLICT(publication_id,revision) DO UPDATE SET
        closed=excluded.closed,version=research_discussions.version+1,updated_at=excluded.updated_at''',
        (row['id'],x.revision_of(row),int(flag),int(time.time())))


def listing(db,row,query):
    item,rev=row['id'],x.revision_of(row)
    data={}
    for key,table,extra in (('comments','research_comments',' AND t.hidden=0'),('reviews','research_reviews','')):
        where=' WHERE t.publication_id=? AND t.revision=?'+extra
        count=db.execute('SELECT count(*) FROM '+table+' t'+where,(item,rev)).fetchone()[0]
        page=r.page_number(value(query,key+'_page','1'))
        rows=db.execute('SELECT t.*,u.username author FROM '+table+' t JOIN users u ON u.id=t.author_id'+where+
                        ' ORDER BY t.id DESC LIMIT ? OFFSET ?',(item,rev,PAGE_SIZE,(page-1)*PAGE_SIZE)).fetchall()
        data[key]=(rows,count,page)
    return data


def already_reviewed(db,ctx,row):
    return bool(ctx.user and db.execute('SELECT 1 FROM research_reviews WHERE publication_id=? AND revision=? AND author_id=?',
                                       (row['id'],x.revision_of(row),r.uid(ctx))).fetchone())


def report(db,ctx,row,form):
    user=r.require(ctx)
    if not public_target(db,row) or row['state']!='published':
        fail('Материал не найден','404 Not Found')
    reason=x.long(form,'reason',500,True)
    raw=value(form,'comment_id')
    item,rev=row['id'],x.revision_of(row)
    comment=None
    if raw:
        comment=identifier(raw)
        if not db.execute('SELECT 1 FROM research_comments WHERE id=? AND publication_id=? AND revision=? AND hidden=0',
                          (comment,item,rev)).fetchone():
            fail('Комментарий не найден','404 Not Found')
    rate(db,ctx,'report',5)
    # Нельзя дублировать открытые жалобы на один объект от одного автора.
    db.execute('''INSERT OR IGNORE INTO research_reports(reporter_id,publication_id,comment_id,reason,created_at,reported_revision)
        VALUES (?,?,?,?,?,?)''',(user,item,comment,reason,int(time.time()),rev))


# Отдельные маршруты модерации никогда не используют привилегии для чтения
# приватных или архивных работ. Скрытые публичные объекты видны только здесь.
def require_admin(ctx):
    user=r.require(ctx)
    if not ctx.user['admin']: fail('Требуются права администратора','403 Forbidden')
    return user


MOD_BASE=""" FROM research_publications p
 JOIN users u ON u.id=p.author_id
 LEFT JOIN repositories r ON r.id=p.repo_id """
MOD_SCOPE="p.state='published' AND "+r.public_sql()
MOD_PAGE=30


def queue(db,ctx,query):
    require_admin(ctx)
    tab=value(query,'tab','reports')
    if tab not in ('reports','hidden','audit'): tab='reports'
    page=r.page_number(value(query,'page','1'))
    offset=(page-1)*MOD_PAGE
    if tab=='reports':
        source=MOD_BASE+""" JOIN research_reports t ON t.publication_id=p.id
         LEFT JOIN research_comments c ON c.publication_id=p.id AND c.id=t.comment_id
         JOIN research_revisions v ON v.publication_id=p.id
            AND v.revision=COALESCE(t.reported_revision,c.revision,p.published_revision)
         JOIN users reporter ON reporter.id=t.reporter_id
         WHERE t.resolved=0 AND p.hidden=0 AND (t.comment_id IS NULL OR c.hidden=0) AND """+MOD_SCOPE
        fields="""t.id report_id,p.id publication_id,v.revision,v.title,u.username author,t.comment_id,
                  c.body comment_body,reporter.username reporter,t.reason,t.created_at"""
        total=db.execute('SELECT count(*)'+source).fetchone()[0]
        rows=db.execute('SELECT '+fields+source+' ORDER BY t.id DESC LIMIT ? OFFSET ?',(MOD_PAGE,offset)).fetchall()
    elif tab=='hidden':
        # Скрытые комментарии возвращаются отдельно только после восстановления
        # самой публикации; скрытие статьи не снимает флаги её комментариев.
        pub=("SELECT p.id publication_id,NULL comment_id,v.revision,v.title,u.username author,NULL comment_body,p.updated_at stamp"+
             MOD_BASE+" JOIN research_revisions v ON v.publication_id=p.id AND v.revision=p.published_revision WHERE p.hidden=1 AND "+MOD_SCOPE)
        comment=("SELECT p.id publication_id,c.id comment_id,v.revision,v.title,u.username author,c.body comment_body,c.created_at stamp"+
                 MOD_BASE+" JOIN research_comments c ON c.publication_id=p.id JOIN research_revisions v ON v.publication_id=p.id AND v.revision=c.revision"
                 " WHERE p.hidden=0 AND c.hidden=1 AND "+MOD_SCOPE)
        source=' FROM ('+pub+' UNION ALL '+comment+')'
        total=db.execute('SELECT count(*)'+source).fetchone()[0]
        rows=db.execute('SELECT *'+source+' ORDER BY stamp DESC,publication_id DESC,comment_id DESC LIMIT ? OFFSET ?',(MOD_PAGE,offset)).fetchall()
    else:
        source=MOD_BASE+""" JOIN research_moderation m ON m.publication_id=p.id
         JOIN users adm ON adm.id=m.admin_id
         JOIN research_revisions v ON v.publication_id=p.id AND v.revision=p.published_revision
         WHERE """+MOD_SCOPE
        fields='m.action,m.reason,m.created_at,m.comment_id,p.id publication_id,v.title,adm.username moderator'
        total=db.execute('SELECT count(*)'+source).fetchone()[0]
        rows=db.execute('SELECT '+fields+source+' ORDER BY m.id DESC LIMIT ? OFFSET ?',(MOD_PAGE,offset)).fetchall()
    return tab,rows,total,page


def moderation_target(db,item,comment=None):
    row=db.execute('SELECT p.id,p.hidden,p.published_revision'+MOD_BASE+' WHERE p.id=? AND '+MOD_SCOPE,(item,)).fetchone()
    if not row:
        fail('Публичный материал не найден','404 Not Found')
    if comment is not None:
        c=db.execute('SELECT id,hidden,revision FROM research_comments WHERE id=? AND publication_id=?',(comment,item)).fetchone()
        if not c or row['hidden']:
            fail('Комментарий не найден','404 Not Found')
        return row,c
    return row,None


def moderate(db,ctx,action,form):
    admin=require_admin(ctx)
    reason=x.long(form,'reason',500,True)
    if action in ('hide','resolve'):
        report_id=identifier(value(form,'report_id'))
        report=db.execute('SELECT * FROM research_reports WHERE id=? AND resolved=0',(report_id,)).fetchone()
        if not report: fail('Жалоба не найдена','404 Not Found')
        item,comment=report['publication_id'],report['comment_id']
        pub,c=moderation_target(db,item,comment)
        if pub['hidden'] or (c and c['hidden']): fail('Жалоба уже недоступна','409 Conflict')
        if action=='hide':
            if c:
                db.execute('UPDATE research_comments SET hidden=1 WHERE id=? AND publication_id=?',(comment,item))
                db.execute('UPDATE research_reports SET resolved=1 WHERE publication_id=? AND comment_id=? AND resolved=0',(item,comment))
            else:
                db.execute('UPDATE research_publications SET hidden=1 WHERE id=?',(item,))
                db.execute('UPDATE research_reports SET resolved=1 WHERE publication_id=? AND resolved=0',(item,))
        else:
            db.execute('UPDATE research_reports SET resolved=1 WHERE id=?',(report_id,))
    elif action=='restore':
        item=identifier(value(form,'publication_id'))
        raw=value(form,'comment_id');comment=identifier(raw) if raw else None
        pub,c=moderation_target(db,item,comment)
        if c:
            if not c['hidden']: fail('Комментарий не скрыт','409 Conflict')
            db.execute('UPDATE research_comments SET hidden=0 WHERE id=? AND publication_id=?',(comment,item))
        else:
            if not pub['hidden']: fail('Материал не скрыт','409 Conflict')
            db.execute('UPDATE research_publications SET hidden=0 WHERE id=?',(item,))
    else:
        fail('Неизвестное действие','404 Not Found')
    rate(db,ctx,'moderation',60)
    db.execute('INSERT INTO research_moderation(admin_id,publication_id,comment_id,action,reason,created_at) VALUES (?,?,?,?,?,?)',
               (admin,item,comment,action,reason,int(time.time())))
