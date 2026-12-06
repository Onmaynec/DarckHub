"""Фронт-контроллер WSGI: транспорт, транзакции и маршрутизация."""
import hmac
import sqlite3
import time
import threading
from urllib.parse import parse_qs

from . import views as v
from . import git_http, collaboration as c
from . import research as research
from . import account_security as sec
from . import discovery, discovery_views as discovery_ui
from .gitstore import GitStore, GitError
from .git_process import FileBody
from .security import (TOKEN, token,
                       password_hash)
from .storage import Storage

from .http_types import Context, Response, HTTPError, first, parse_form, STATIC, LANGUAGES, HOST, REPO_SELECT

from .account_routes import AccountRoutes
from .repository_routes import RepositoryRoutes
from .community_routes import CommunityRoutes
from .research_routes import ResearchRoutes
from .site_routes import SiteRoutes


class Application(AccountRoutes, RepositoryRoutes, CommunityRoutes, ResearchRoutes, SiteRoutes):
    def __init__(self, data_dir, *, require_https=False):
        self.storage = Storage(data_dir)
        self.git = GitStore(self.storage.repo_root)
        self.require_https = require_https
        self.journal = self.storage.journal
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.journal.recover(db, self.git, startup=True)
        self.dummy_hash = password_hash(token())
        self.last_cleanup = -float("inf")
        self.cleanup_lock = threading.Lock()


    def __call__(self, env, start_response):
        ctx = Context()
        path = env.get("PATH_INFO", "/")
        api = path.startswith("/api/") or path=="/api"
        secure = env.get("wsgi.url_scheme") == "https"
        response = None
        try:
            if not HOST.fullmatch(env.get("HTTP_HOST", "")):
                raise HTTPError("400 Bad Request", "Разрешён только локальный адрес")
            if self.require_https and not secure:
                raise HTTPError("403 Forbidden", "Необходим HTTPS")
            method = env.get("REQUEST_METHOD", "GET")
            if method not in ('GET','POST') and not api:
                raise HTTPError("405 Method Not Allowed", "Метод не поддерживается")
            if len(path) > 1024 or len(env.get('QUERY_STRING','')) > 4096:
                raise HTTPError("414 URI Too Long", "Слишком длинный адрес")
            if api:
                with self.storage.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    self.journal.recover(db,self.git)
                    ctx=self.session_context(env,db)
                    response=self.developer_api(ctx,db,method,path,env.get('QUERY_STRING',''))
            elif path.startswith('/git/'):
                with self.storage.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    self.journal.recover(db, self.git)
                    response = git_http.handle(self.git,db,env,path,journal=self.journal)
            elif method == 'GET' and path in ('/static/logo.webp','/static/style.css','/static/favicon.svg'):
                filename = path.rsplit('/',1)[1]
                mime = {'logo.webp':'image/webp','style.css':'text/css; charset=utf-8','favicon.svg':'image/svg+xml'}[filename]
                response = Response((STATIC / filename).read_bytes(), mime=mime)
            else:
                if time.monotonic() - self.last_cleanup > 300:
                    with self.cleanup_lock:
                        if time.monotonic() - self.last_cleanup > 300:
                            self.storage.cleanup()
                            self.last_cleanup = time.monotonic()
                try:
                    query = parse_qs(env.get('QUERY_STRING',''), keep_blank_values=True, max_num_fields=20)
                except ValueError:
                    raise HTTPError("400 Bad Request", "Слишком много параметров")
                form = parse_form(env) if method == 'POST' else {}
                with self.storage.connect() as db:
                    create_session = method == 'GET' and path in ('/login','/register','/recover')
                    # Local prototype: journal reconciliation and permission checks share
                    # the same SQLite write lock, even for Git-linked read views.
                    db.execute('BEGIN IMMEDIATE')
                    self.journal.recover(db, self.git)
                    ctx = self.session_context(env, db, create_session=create_session)
                    ctx.origin = ('https://' if secure else 'http://') + env['HTTP_HOST']
                    if method == 'POST' and env.get('HTTP_ORIGIN') and env['HTTP_ORIGIN'] != ctx.origin:
                        raise HTTPError("403 Forbidden", "Недопустимый источник формы")
                    if method == 'POST' and (not ctx.csrf or not TOKEN.fullmatch(first(form,'csrf')) or not hmac.compare_digest(ctx.csrf, first(form,'csrf'))):
                        raise HTTPError("403 Forbidden", "Сессия формы устарела. Откройте страницу заново.")
                    response = self.route(ctx, db, method, path, query, form)
        except (HTTPError, c.CollaborationError) as exc:
            ctx.new_cookie = ""
            response = self.json_response({"error":exc.status.split(" ",1)[0]},exc.status) if api else Response(v.information(ctx, exc.status.split(' ',1)[0], f'<p>{v.e(getattr(exc,"message",str(exc)))}</p><a href="/">Вернуться на главную</a>'), exc.status)
        except (GitError, sqlite3.Error, OSError):
            if response is not None and isinstance(response.body,FileBody):
                response.body.close()
            ctx.new_cookie = ""
            response = self.json_response({"error":"500"},"500 Internal Server Error") if api else Response(v.information(ctx,"Ошибка", "<p>Операция не выполнена. Проверьте доступность локального хранилища и Git.</p>"), "500 Internal Server Error")
        if isinstance(response, str):
            response = Response(response)
        body = response.body.encode('utf-8') if isinstance(response.body,str) else response.body
        headers = [("Content-Type",response.mime),("Content-Length",str(body.length if isinstance(body,FileBody) else len(body))),
                   ("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),
                   ("Referrer-Policy","same-origin"),("X-Frame-Options","DENY"),
                   ("Content-Security-Policy","default-src 'none'; style-src 'self'; img-src 'self'; script-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
                   ("Permissions-Policy","camera=(), microphone=(), geolocation=()")]
        if ctx.new_cookie:
            headers.append(("Set-Cookie", f"dh_session={ctx.new_cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={ctx.cookie_age}" + ("; Secure" if secure else "")))
        headers.extend(response.headers)
        try:
            start_response(response.status, headers)
        except BaseException:
            if isinstance(body,FileBody):
                body.close()
            raise
        return body if isinstance(body,FileBody) else [body]


    def route(self,ctx,db,method,path,query,form):
        if path in ('/login','/register','/recover'):
            if method=='GET':
                return v.auth(ctx,path[1:])
            return self.authenticate(ctx,db,path,form)
        if path=='/settings/security' or path.startswith('/settings/security/'):
            return self.security_route(ctx,db,method,path,form)
        if path=='/logout' and method=='POST':
            if ctx.user: sec.event(db,ctx.user['id'],'logout')
            self.rotate(ctx,db,None)
            return Response.redirect('/')
        if path=='/' and method=='GET':
            return self.catalog(ctx,db,query)
        if path=='/mine' and method=='GET':
            if not ctx.user: return Response.redirect('/login')
            return discovery_ui.catalog(ctx,discovery.listing(db,ctx.user['id'],query,LANGUAGES,REPO_SELECT))
        if path=='/new':
            if not ctx.user:
                return Response.redirect('/login')
            return v.new_repo(ctx) if method=='GET' else self.create_repo(ctx,db,form)
        if path=='/research' or path.startswith('/research/'):
            return self.research_route(ctx,db,method,path,query,form)
        if path=='/community' or path.startswith('/community/'):
            return self.community_route(ctx,db,method,path,query,form)
        if path.startswith('/repo/'):
            return self.repository_route(ctx,db,method,path.split('/'),query,form)
        return self.site_route(ctx,db,method,path,query,form)
