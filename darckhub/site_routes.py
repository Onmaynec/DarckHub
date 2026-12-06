"""Маршруты домена: SiteRoutes."""
import time

from . import __version__, views as v, search_index
from . import community as community, community_views as community_ui

from .http_types import Response, HTTPError, first, LANGUAGES, REPO_SELECT

class SiteRoutes:
    def catalog(self,ctx,db,query,mine=False):
        q = first(query,'q')[:120].strip()
        language = first(query,'lang')[:50]
        if language not in LANGUAGES:
            language = ''
        sort = first(query,'sort','updated')
        orders = {'updated':'r.updated_at DESC, r.id DESC','stars':'star_count DESC, r.id DESC','name':'r.name ASC, r.id ASC'}
        if sort not in orders:
            sort='updated'
        try:
            page=max(1,min(1000,int(first(query,'page','1'))))
        except ValueError:
            page=1
        scope = '(r.owner_id=? OR (r.hidden=0 AND EXISTS (SELECT 1 FROM repo_members m WHERE m.repo_id=r.id AND m.user_id=?)))' if mine else "r.visibility='public' AND r.hidden=0"
        scope_params = [ctx.user['id']]*2 if mine else []
        where=scope+" AND (instr(dh_casefold(r.name),?)>0 OR instr(dh_casefold(u.username),?)>0 OR instr(dh_casefold(r.description),?)>0)"
        candidate,candidate_args=search_index.repo_candidate(db,q)
        where+=candidate
        params=scope_params+[q.casefold()]*3+candidate_args
        if language:
            where+=' AND r.language=?'
            params.append(language)
        repos=db.execute(REPO_SELECT+' WHERE '+where+' ORDER BY '+orders[sort]+' LIMIT 20 OFFSET ?',params+[(page-1)*20]).fetchall()
        total=db.execute('SELECT count(*) FROM repositories r JOIN users u ON u.id=r.owner_id WHERE '+where,params).fetchone()[0]
        languages=db.execute('SELECT r.language,count(*) count FROM repositories r WHERE '+scope+' GROUP BY r.language ORDER BY count DESC,language',scope_params).fetchall()
        stats={'repos':db.execute("SELECT count(*) FROM repositories WHERE visibility='public' AND hidden=0").fetchone()[0],
               'users':db.execute('SELECT count(*) FROM users').fetchone()[0],
               'stars':db.execute("SELECT count(*) FROM stars s JOIN repositories r ON r.id=s.repo_id WHERE r.visibility='public' AND r.hidden=0").fetchone()[0]}
        return v.explore(ctx,repos,stats,languages,q,sort,language,mine,page,total)


    def site_route(self,ctx,db,method,path,query,form):
        if path.startswith('/u/') and method=='GET':
            user=db.execute('SELECT * FROM users WHERE username=?',(path[3:],)).fetchone()
            if not user:
                raise HTTPError('404 Not Found','Профиль не найден')
            own=ctx.user and ctx.user['id']==user['id']
            repos=db.execute(REPO_SELECT+" WHERE r.owner_id=?"+('' if own else " AND r.visibility='public' AND r.hidden=0")+' ORDER BY r.updated_at DESC LIMIT 100',(user['id'],)).fetchall()
            subscribed=bool(ctx.user and db.execute('SELECT 1 FROM follows WHERE follower_id=? AND followed_id=?',(ctx.user['id'],user['id'])).fetchone())
            return v.profile(ctx,user,repos,community_ui.follow_button(ctx,user,subscribed))
        if path=='/profile' and method=='POST':
            self.require_user(ctx)
            bio=first(form,'bio').strip()
            if len(bio)>500:
                raise HTTPError('400 Bad Request','Описание слишком длинное')
            db.execute('UPDATE users SET bio=? WHERE id=?',(bio,ctx.user['id']))
            return Response.redirect('/u/'+ctx.user['username'])
        if path in ('/admin','/admin/report','/admin/restore'):
            if not ctx.user or not ctx.user['admin']:
                raise HTTPError('403 Forbidden','Требуются права администратора')
            if path=='/admin' and method=='GET':
                reports=db.execute("SELECT p.id report_id,p.reason,p.created_at,r.name,u.username FROM reports p JOIN repositories r ON r.id=p.repo_id JOIN users u ON u.id=r.owner_id WHERE p.resolved=0 AND r.visibility='public' ORDER BY p.created_at DESC").fetchall()
                hidden=db.execute(REPO_SELECT+" WHERE r.visibility='public' AND r.hidden=1 ORDER BY r.updated_at DESC").fetchall()
                audit=db.execute("SELECT m.action,m.reason,m.created_at,r.name,u.username FROM moderation m JOIN repositories r ON r.id=m.repo_id JOIN users u ON u.id=r.owner_id ORDER BY m.id DESC LIMIT 50").fetchall()
                return v.admin(ctx,reports,hidden,audit)
            if path=='/admin/restore' and method=='POST':
                repo=db.execute("SELECT id FROM repositories WHERE id=? AND visibility='public' AND hidden=1",(first(form,'repo_id'),)).fetchone()
                reason=first(form,'reason').strip()
                if not repo or not 1<=len(reason)<=500:
                    raise HTTPError('400 Bad Request','Некорректное решение')
                db.execute('UPDATE repositories SET hidden=0 WHERE id=?',(repo['id'],))
                db.execute('INSERT INTO moderation(admin_id,repo_id,action,reason,created_at) VALUES (?,?,?,?,?)',(ctx.user['id'],repo['id'],'restore',reason,int(time.time())))
                return Response.redirect('/admin')
            if path=='/admin/report' and method=='POST':
                report=db.execute("SELECT p.*,r.visibility FROM reports p JOIN repositories r ON r.id=p.repo_id WHERE p.id=? AND p.resolved=0",(first(form,'report_id'),)).fetchone()
                action=first(form,'action'); reason=first(form,'reason').strip()
                if not report or report['visibility']!='public' or action not in ('hide','resolve') or not 1<=len(reason)<=500:
                    raise HTTPError('400 Bad Request','Некорректное решение')
                if action=='hide':
                    db.execute('UPDATE repositories SET hidden=1 WHERE id=?',(report['repo_id'],))
                db.execute('UPDATE reports SET resolved=1 WHERE id=?',(report['id'],))
                db.execute('INSERT INTO moderation(admin_id,repo_id,action,reason,created_at) VALUES (?,?,?,?,?)',(ctx.user['id'],report['repo_id'],action,reason,int(time.time())))
                return Response.redirect('/admin')
        if method=='GET':
            pages={
                '/docs':('Документация','<h2>Начало работы</h2><ol><li>Создайте аккаунт и сохраните резервный код.</li><li>Создайте публичный либо приватный репозиторий.</li><li>Через редактор добавляйте текстовые файлы и коммиты.</li></ol><h2>Community v0.4.0</h2><p>Ветки, теги и сравнение доступны в репозитории. Clone, push и pull выполняются через локальный Smart HTTP; приватное чтение и запись требуют токен с нужными правами. Владелец может предоставить роль читателя или участника; слияние в основную ветку выполняет владелец. Issues, Merge Requests и публичные форки доступны в локальной версии.</p><h2>Сообщество</h2><p>Открывайте общие обсуждения, подписывайтесь на разработчиков и создавайте организации с командами. Приглашения подтверждает получатель. Членство в организации не даёт прав Git; приватные проекты не попадают в ленту.</p><h2>Research Workspace</h2><p>В <a href="/research">каталоге исследований</a> доступны черновики, публикации, ревизии и обсуждения. Wiki находится в репозиториях, Snippets и заметки — в Research Workspace. <a href="/research?tab=search">Общий поиск</a> учитывает текущие права; личные материалы включаются только в доступной области. Паспорт эксперимента, источники и Git-артефакты входят в опубликованную ревизию. Экспорт и история не обходят права доступа.</p><h2>Privacy &amp; Security</h2><p>В <a href="/settings/security">центре безопасности</a> доступны 2FA, резервные коды, смена пароля, отзыв сессий и Git-токенов. При включённой 2FA восстановление пароля также требует одноразовый либо резервный код 2FA.</p><h2>Discovery</h2><p>В разделе <a href="/mine">Мои репозитории</a> доступны личные темы, Unicode-поиск, фильтры по роли и видимости и RU/EN для новых экранов. Темы видны только вашему аккаунту.</p><h2>Developer Ecosystem</h2><p>На странице собственного видимого репозитория откройте «Подготовка релиза». Черновик привязывается к коммиту main; проверка документации и личные отметки не публикуют релиз. JSON проекта доступен только владельцу в текущей веб-сессии.</p>',''),
                '/privacy':('Приватность','<p>Сервис не требует email или телефон, не использует внешние шрифты или аналитику. Пароли хешируются scrypt; сессии и резервные коды хранятся в виде хешей. Секрет TOTP шифруется отдельным ключом хранилища; резервная копия базы и ключ должны быть защищены. Центр безопасности показывает ваши активные сессии, токены и последние действия защиты.</p><p>Приватное хранилище контролируется владельцем сервера; это не сквозное шифрование. Псевдоним не гарантирует анонимность. Git-коммиты содержат имя автора и время.</p><p>Списки подписок доступны только владельцам; состав организаций доступен их участникам. Приватные организации не отображаются в публичном каталоге. Личные темы проектов доступны только аккаунту, создавшему их, пока у него есть доступ. Этот релиз предназначен только для локальных испытаний.</p>',''),
                '/guidelines':('Правила площадки','<p>DarckHub поддерживает техническое творчество и добросовестные исследования. Тематика проекта сама по себе не является причиной ограничения доступа.</p><p>Запрещены атаки на пользователей, публикация украденных личных данных, эксплуатация людей и заведомо незаконная деятельность. Жалобы рассматриваются индивидуально, решения фиксируются с причиной.</p>',''),
                '/status':('Статус',f'<p><i class="status-dot"></i>Локальный процесс работает.</p><p>Версия: v{__version__} Infrastructure &amp; Beta. Локальная версия; без публичного развёртывания. Здесь нет внешнего мониторинга.</p>','')}
            if path in pages:
                return v.information(ctx,*pages[path])
        raise HTTPError('404 Not Found','Страница не найдена')
