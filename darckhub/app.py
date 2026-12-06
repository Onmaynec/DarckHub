"""Локальное приложение WSGI. Никаких внешних сервисов и JavaScript."""
import hmac
import json
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from . import __version__, views as v
from . import git_http, collaboration as c, collab_views as cv
from . import community as community, community_views as community_ui
from . import research as research, research_views as research_ui
from . import workspace as ws, workspace_views as workspace_ui
from . import research_extras as rx, research_feedback as feedback, research_extra_views as extras_ui
from . import research_search_views as search_ui
from . import account_security as sec, account_views as security_ui
from . import discovery, discovery_views as discovery_ui
from . import developer, developer_views as developer_ui
from .access import role_for, can_view, can_write_ref, can_issue_token
from .gitstore import GitStore, GitError
from .security import (TOKEN, USERNAME, REPONAME, SESSION_SECONDS, digest, token,
                       password_hash, verify_password, valid_password, issue_session, consume_attempt)
from .storage import Storage

STATIC = Path(__file__).parent / "static"
LANGUAGES = {'Другой','Rust','Python','Go','JavaScript','TypeScript','C','C++','Java','Markdown','Shell','HTML','CSS','SQL'}
MAX_BODY = 600 * 1024
REPO_SELECT = """SELECT r.*, u.username, (SELECT count(*) FROM stars s WHERE s.repo_id=r.id) AS star_count
FROM repositories r JOIN users u ON u.id=r.owner_id"""
HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?\Z", re.I)


class HTTPError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


@dataclass
class Context:
    user: object = None
    session: str = ""
    csrf: str = ""
    new_cookie: str = ""
    origin: str = "http://127.0.0.1:8766"


@dataclass
class Response:
    body: str | bytes = ""
    status: str = "200 OK"
    headers: tuple = ()
    mime: str = "text/html; charset=utf-8"

    @classmethod
    def redirect(cls, location):
        return cls(status="303 See Other", headers=(("Location", location),))


def first(params, key, default=""):
    return params.get(key, [default])[0]


def parse_form(env):
    if env.get("CONTENT_TYPE", "").split(';')[0] != "application/x-www-form-urlencoded":
        raise HTTPError("415 Unsupported Media Type", "Неподдерживаемый тип формы")
    try:
        length = int(env.get("CONTENT_LENGTH") or "0")
    except ValueError:
        raise HTTPError("400 Bad Request", "Некорректная длина запроса")
    if not 0 <= length <= MAX_BODY:
        raise HTTPError("413 Payload Too Large", "Слишком большой запрос")
    try:
        return parse_qs(env["wsgi.input"].read(length).decode("utf-8"), keep_blank_values=True, max_num_fields=20)
    except (UnicodeError, ValueError):
        raise HTTPError("400 Bad Request", "Некорректная форма")


class Application:
    def __init__(self, data_dir):
        self.storage = Storage(data_dir)
        self.git = GitStore(self.storage.repo_root)
        self.dummy_hash = password_hash(token())
        self.last_cleanup = 0

    def session_context(self, env, db, create_session=False):
        cookies = SimpleCookie()
        try:
            cookies.load(env.get("HTTP_COOKIE", ""))
        except CookieError:
            pass
        secret = cookies["dh_session"].value if "dh_session" in cookies else ""
        if TOKEN.fullmatch(secret):
            row = db.execute("SELECT user_id,csrf FROM sessions WHERE token_hash=? AND expires_at>?",
                             (digest(secret), int(time.time()))).fetchone()
            if row:
                user = db.execute("SELECT * FROM users WHERE id=?", (row['user_id'],)).fetchone() if row['user_id'] else None
                return Context(user, secret, row['csrf'])
        if create_session:
            secret, csrf = issue_session(db, None)
            return Context(None, secret, csrf, secret)
        return Context()

    def rotate(self, ctx, db, user_id):
        if ctx.session:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(ctx.session),))
        secret, csrf = issue_session(db, user_id)
        ctx.user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
        ctx.session, ctx.csrf, ctx.new_cookie = secret, csrf, secret

    def __call__(self, env, start_response):
        ctx = Context()
        path = env.get("PATH_INFO", "/")
        api = path.startswith("/api/") or path=="/api"
        try:
            if not HOST.fullmatch(env.get("HTTP_HOST", "")):
                raise HTTPError("400 Bad Request", "Разрешён только локальный адрес")
            method = env.get("REQUEST_METHOD", "GET")
            if method not in ('GET','POST') and not api:
                raise HTTPError("405 Method Not Allowed", "Метод не поддерживается")
            if len(path) > 1024 or len(env.get('QUERY_STRING','')) > 4096:
                raise HTTPError("414 URI Too Long", "Слишком длинный адрес")
            if api:
                with self.storage.connect() as db:
                    db.execute('BEGIN')
                    ctx=self.session_context(env,db)
                    response=self.developer_api(ctx,db,method,path,env.get('QUERY_STRING',''))
            elif path.startswith('/git/'):
                with self.storage.connect() as db:
                    response = git_http.handle(self.git,db,env,path)
            elif method == 'GET' and path in ('/static/logo.webp','/static/style.css','/static/favicon.svg'):
                filename = path.rsplit('/',1)[1]
                mime = {'logo.webp':'image/webp','style.css':'text/css; charset=utf-8','favicon.svg':'image/svg+xml'}[filename]
                response = Response((STATIC / filename).read_bytes(), mime=mime)
            else:
                if time.time() - self.last_cleanup > 300:
                    self.storage.cleanup()
                    self.last_cleanup = time.time()
                try:
                    query = parse_qs(env.get('QUERY_STRING',''), keep_blank_values=True, max_num_fields=20)
                except ValueError:
                    raise HTTPError("400 Bad Request", "Слишком много параметров")
                form = parse_form(env) if method == 'POST' else {}
                with self.storage.connect() as db:
                    ctx = self.session_context(env, db, create_session=method == 'GET' and path in ('/login','/register','/recover'))
                    ctx.origin = 'http://' + env['HTTP_HOST']
                    if method == 'POST' and (not ctx.csrf or not TOKEN.fullmatch(first(form,'csrf')) or not hmac.compare_digest(ctx.csrf, first(form,'csrf'))):
                        raise HTTPError("403 Forbidden", "Сессия формы устарела. Откройте страницу заново.")
                    response = self.route(ctx, db, method, path, query, form)
        except (HTTPError, c.CollaborationError) as exc:
            response = self.json_response({"error":exc.status.split(" ",1)[0]},exc.status) if api else Response(v.information(ctx, exc.status.split(' ',1)[0], f'<p>{v.e(getattr(exc,"message",str(exc)))}</p><a href="/">Вернуться на главную</a>'), exc.status)
        except (GitError, sqlite3.Error, OSError):
            response = self.json_response({"error":"500"},"500 Internal Server Error") if api else Response(v.information(ctx,"Ошибка", "<p>Операция не выполнена. Проверьте доступность локального хранилища и Git.</p>"), "500 Internal Server Error")
        if isinstance(response, str):
            response = Response(response)
        body = response.body.encode('utf-8') if isinstance(response.body,str) else response.body
        headers = [("Content-Type",response.mime),("Content-Length",str(len(body))),
                   ("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),
                   ("Referrer-Policy","no-referrer"),("X-Frame-Options","DENY"),
                   ("Content-Security-Policy","default-src 'none'; style-src 'self'; img-src 'self'; script-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
                   ("Permissions-Policy","camera=(), microphone=(), geolocation=()")]
        if ctx.new_cookie:
            headers.append(("Set-Cookie", f"dh_session={ctx.new_cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}"))
        headers.extend(response.headers)
        start_response(response.status, headers)
        return [body]

    def require_user(self, ctx):
        if not ctx.user:
            raise HTTPError("403 Forbidden", "Войдите в аккаунт для этого действия")
        return ctx.user

    def repo(self, ctx, db, username, name):
        repo = db.execute(REPO_SELECT+" WHERE u.username=? AND r.name=?", (username,name)).fetchone()
        if not repo or not can_view(repo,role_for(db,repo,ctx.user['id'] if ctx.user else None)):
            raise HTTPError("404 Not Found", "Репозиторий не найден")
        return repo

    def authenticate(self, ctx, db, path, form):
        mode = path[1:]
        name = first(form,"username").strip().lower()
        password = first(form,"password")
        if not USERNAME.fullmatch(name) or not valid_password(password):
            return Response(v.auth(ctx,mode,"Проверьте псевдоним (3–32 символа) и пароль (12–128 символов)."), "400 Bad Request")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM users WHERE username=?",(name,)).fetchone()
        # Unknown accounts and registrations share bounded, separate budgets.
        # They must not lock valid logins for other accounts.
        subject = mode+":"+name if row and mode != 'register' else 'auth-unregistered:'+mode
        limit = 8 if row and mode != 'register' else 80
        if not consume_attempt(db,subject,limit,600):
            return Response(v.auth(ctx,mode,"Слишком много попыток. Повторите позже."), "429 Too Many Requests")
        if mode != 'login' and password != first(form,'confirm'):
            return Response(v.auth(ctx,mode,"Пароли не совпадают."), "400 Bad Request")
        if mode == 'login':
            verified = verify_password(password,row['password_hash'] if row else self.dummy_hash)
            if not row or not verified:
                return Response(v.auth(ctx,mode,"Неверный псевдоним или пароль."), "401 Unauthorized")
            if not sec.verify_factor(db,row['id'],first(form,'factor')):
                return Response(v.auth(ctx,mode,"Неверный или уже использованный код 2FA."), "401 Unauthorized")
            self.rotate(ctx,db,row['id'])
            sec.event(db,row['id'],'login')
            db.execute("DELETE FROM attempts WHERE subject=?", (subject,))
            return Response.redirect('/')
        recovery = token()
        if mode == 'register':
            if row:
                return Response(v.auth(ctx,mode,"Этот псевдоним уже занят."), "409 Conflict")
            cursor = db.execute("INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES (?,?,?,?)",
                                (name,password_hash(password),digest(recovery),int(time.time())))
            self.rotate(ctx,db,cursor.lastrowid)
        else:
            old = first(form,"recovery")
            if not row or not TOKEN.fullmatch(old) or not hmac.compare_digest(row['recovery_hash'],digest(old)):
                return Response(v.auth(ctx,mode,"Псевдоним или резервный код неверны."), "401 Unauthorized")
            if not sec.verify_factor(db,row['id'],first(form,'factor')):
                return Response(v.auth(ctx,mode,"Неверный или уже использованный код 2FA."), "401 Unauthorized")
            db.execute("UPDATE users SET password_hash=?, recovery_hash=? WHERE id=?",(password_hash(password),digest(recovery),row['id']))
            sec.revoke_credentials(db,row['id'])
            self.rotate(ctx,db,row['id'])
            sec.event(db,row['id'],'recovery')
        return Response(v.recovery(ctx,recovery,mode=='recover'))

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
        params=scope_params+[q.casefold()]*3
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

    def create_repo(self,ctx,db,form):
        name=first(form,'name').strip().lower()
        description=first(form,'description').strip()
        language=first(form,'language','Другой')
        visibility=first(form,'visibility','public')
        if not REPONAME.fullmatch(name) or name.endswith('.git') or len(description)>320 or language not in LANGUAGES or visibility not in ('public','private'):
            return Response(v.new_repo(ctx,"Проверьте имя, описание и параметры репозитория."),"400 Bad Request")
        if db.execute('SELECT id FROM repositories WHERE owner_id=? AND name=?',(ctx.user['id'],name)).fetchone():
            return Response(v.new_repo(ctx,"Репозиторий с таким именем уже существует."),"409 Conflict")
        if db.execute('SELECT count(*) FROM repositories WHERE owner_id=?',(ctx.user['id'],)).fetchone()[0]>=100:
            return Response(v.new_repo(ctx,"Достигнут лимит локальной версии: 100 репозиториев."),"409 Conflict")
        storage_id=uuid.uuid4().hex
        now=int(time.time())
        try:
            db.execute("INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",(ctx.user['id'],name,description,language,visibility,storage_id,now,now))
            self.git.init(storage_id,name,ctx.user['username'])
        except GitError:
            db.execute('DELETE FROM repositories WHERE storage_id=?',(storage_id,))
            return Response(v.new_repo(ctx,"Git не смог создать репозиторий."),"500 Internal Server Error")
        return Response.redirect(f'/repo/{ctx.user["username"]}/{name}')

    def repository_workspace(self,ctx,db,method,parts,query,form):
        db.execute('BEGIN IMMEDIATE' if method=='POST' else 'BEGIN')
        repo=self.repo(ctx,db,parts[2],parts[3])
        base=v.repo_url(repo)
        feature=parts[4] if len(parts)>4 else 'wiki'
        rest=parts[5:]
        if feature=='snapshot':
            if method!='GET' or len(rest)!=1:
                raise HTTPError('404 Not Found','Снимок не найден')
            try:
                sha=self.git.reachable_commit(repo['storage_id'],rest[0])
                files,total,page=self.git.file_page(repo['storage_id'],sha,v.page_number(first(query,'files_page','1')))
                filename=first(query,'file') if 'file' in query else None
                content=self.git.read_at(repo['storage_id'],filename,sha) if filename is not None else ''
            except GitError:
                raise HTTPError('404 Not Found','Снимок или текстовый файл не найден')
            return workspace_ui.snapshot(ctx,repo,sha,files,filename,content,total,page)
        if not rest and method=='GET':
            try:
                sha=self.git.head(repo['storage_id'])
            except GitError:
                sha=None
            return workspace_ui.wiki_index(ctx,db,repo,query,sha)
        if rest==['new']:
            ws.repository_edit(db,ctx,repo)
            if method=='GET':
                return workspace_ui.wiki_editor(ctx,db,repo)
            slug=ws.wiki_create(db,ctx,repo,form)
            return Response.redirect(base+'/wiki/'+slug)
        if rest:
            slug=rest[0]
            trailing=rest[1:]
            path=base+'/wiki/'+slug
            if trailing==['edit']:
                ws.repository_edit(db,ctx,repo)
                if method=='GET':
                    return workspace_ui.wiki_editor(ctx,db,repo,ws.wiki_detail(db,repo,slug))
                ws.wiki_save(db,ctx,repo,slug,form)
                return Response.redirect(path)
            if method=='GET':
                if not trailing:
                    return workspace_ui.wiki_page(ctx,db,repo,ws.wiki_detail(db,repo,slug))
                if trailing==['history']:
                    body=workspace_ui.revision_history(path,*ws.wiki_history(db,repo,slug))
                    return workspace_ui.wiki_shell(ctx,db,repo,body,'История Wiki')
                if trailing==['compare']:
                    a=ws.wiki_detail(db,repo,slug,c.identifier(first(query,'from')))
                    b=ws.wiki_detail(db,repo,slug,c.identifier(first(query,'to')))
                    body=workspace_ui.revision_compare(path,a,b,'body',[('title','Название')])
                    return workspace_ui.wiki_shell(ctx,db,repo,body,'Сравнение Wiki')
                if len(trailing) in (2,3) and trailing[0]=='revision':
                    row=ws.wiki_detail(db,repo,slug,c.identifier(trailing[1]))
                    if len(trailing)==2:
                        return workspace_ui.wiki_page(ctx,db,repo,row)
                    if trailing[2]=='download':
                        return self.text_download(row['body'],f'wiki-{row["id"]}-r{row["revision"]}.md')
        raise HTTPError('404 Not Found','Страница не найдена')

    @staticmethod
    def json_response(payload,status="200 OK",headers=()):
        return Response(json.dumps(payload,ensure_ascii=False,separators=(',',':')),status,headers,"application/json; charset=utf-8")

    def developer_api(self,ctx,db,method,path,query_string):
        if method!='GET':
            return self.json_response({'error':'405'},'405 Method Not Allowed',(('Allow','GET'),))
        if not ctx.user:
            return self.json_response({'error':'401'},'401 Unauthorized')
        parts=path.split('/')
        if len(parts)!=6 or parts[1:4]!=['api','v1','project']:
            return self.json_response({'error':'404'},'404 Not Found')
        if query_string:
            return self.json_response({'error':'400'},'400 Bad Request')
        repo=db.execute(REPO_SELECT+' WHERE u.username=? AND r.name=?',(parts[4],parts[5])).fetchone()
        if not developer.permitted(repo,ctx.user['id']):
            return self.json_response({'error':'404'},'404 Not Found')
        current=developer.inspect(self.git,repo)
        return self.json_response(developer.manifest(repo,developer.draft_for(db,repo['id']),current))

    def developer_route(self,ctx,db,method,parts,query,form):
        if not ctx.user:
            return Response.redirect('/login')
        db.execute('BEGIN IMMEDIATE' if method=='POST' else 'BEGIN')
        repo=self.repo(ctx,db,parts[2],parts[3])
        if not developer.permitted(repo,ctx.user['id']):
            raise HTTPError('404 Not Found','Репозиторий не найден')
        current=developer.inspect(self.git,repo)
        draft=developer.draft_for(db,repo['id'])
        if method=='GET':
            return developer_ui.page(ctx,repo,draft,current,saved=first(query,'saved')=='1')
        if not consume_attempt(db,'developer:'+str(ctx.user['id']),60,600):
            return Response(developer_ui.page(ctx,repo,draft,current,error='Повторите позже.'),'429 Too Many Requests')
        try:
            developer.save(db,repo,draft,current,form)
        except developer.PlanError as exc:
            return Response(developer_ui.page(ctx,repo,draft,current,error=exc.message),exc.status)
        return Response.redirect(v.repo_url(repo)+'/developer?saved=1')

    def personal_topics(self,ctx,db,method,parts,query,form):
        if not ctx.user:
            return Response.redirect('/login')
        db.execute('BEGIN IMMEDIATE' if method=='POST' else 'BEGIN')
        repo=self.repo(ctx,db,parts[2],parts[3])
        uid=ctx.user['id']
        if not discovery.permitted(db,repo,uid):
            raise HTTPError('404 Not Found','Репозиторий не найден')
        ui=discovery.locale(form if method=='POST' else query)
        topics=discovery.topics_for(db,repo['id'],uid)
        if method=='GET':
            return discovery_ui.edit(ctx,repo,topics,ui,saved=first(query,'saved')=='1')
        try:
            updated=discovery.parse_topics(first(form,'topics'))
        except ValueError:
            return Response(discovery_ui.edit(ctx,repo,topics,ui,error=True),'400 Bad Request')
        if not consume_attempt(db,'personal-topics:'+str(uid),60,600):
            raise HTTPError('429 Too Many Requests','Повторите позже')
        discovery.replace_topics(db,repo['id'],uid,updated)
        return Response.redirect(v.repo_url(repo)+'/labels?'+urlencode({'ui':ui,'saved':'1'}))

    def repository_route(self,ctx,db,method,parts,query,form):
        if len(parts)==5 and parts[4]=='developer':
            return self.developer_route(ctx,db,method,parts,query,form)
        if len(parts)==5 and parts[4]=='labels':
            return self.personal_topics(ctx,db,method,parts,query,form)
        if len(parts)>=4 and ((len(parts)>4 and parts[4] in ('wiki','snapshot')) or
                (len(parts)==4 and method=='GET' and first(query,'tab')=='wiki')):
            return self.repository_workspace(ctx,db,method,parts,query,form)
        if len(parts) not in (4,5):
            raise HTTPError("404 Not Found","Страница не найдена")
        repo=self.repo(ctx,db,parts[2],parts[3])
        path=v.repo_url(repo)
        action=parts[4] if len(parts)==5 else ''
        role=role_for(db,repo,ctx.user['id'] if ctx.user else None)
        owner=role=='owner'
        sid=repo['storage_id']
        ref=first(form,'ref','refs/heads/main') if method=='POST' else first(query,'ref','refs/heads/main')
        if action in c.ACTIONS and method=='POST':
            result=c.operate(db,self.git,repo,ctx.user,role,action,form)
            return Response.redirect(result['fork_path'] if 'fork_path' in result else path+'?'+urlencode(result))
        if action in ('ref','git-token','revoke-token') and method=='POST':
            if not role:
                raise HTTPError('403 Forbidden','Нет доступа к Git')
            if action=='ref':
                if not owner and not (first(form,'kind')=='branch' and can_write_ref(role,'refs/heads/'+first(form,'name'))):
                    raise HTTPError('403 Forbidden','Недостаточно прав для создания ref')
                try:
                    if len(self.git.refs(sid))>=200:
                        raise GitError('Достигнут лимит refs для веб-интерфейса')
                    new_ref=self.git.create_ref(sid,first(form,'kind'),first(form,'name'),first(form,'source'))
                except GitError as exc:
                    return Response(v.information(ctx,'Не удалось создать ref',f'<p>{v.e(exc)}</p><a href="{v.url(path,tab="refs")}">К веткам и тегам</a>'),'400 Bad Request')
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(int(time.time()),repo['id']))
                return Response.redirect(path+'?'+urlencode({'ref':new_ref,'tab':'refs'}))
            if action=='revoke-token':
                db.execute('DELETE FROM git_tokens WHERE id=? AND repo_id=? AND user_id=?',(first(form,'token_id'),repo['id'],ctx.user['id']))
                return Response.redirect(path+'?tab=access')
            label=first(form,'label').strip(); scope=first(form,'scope')
            now=int(time.time())
            if not 1<=len(label)<=60 or scope not in ('read','write'):
                raise HTTPError('400 Bad Request','Проверьте имя и права токена')
            if not can_issue_token(role,scope):
                raise HTTPError('403 Forbidden','Недостаточно прав для токена')
            if db.execute('SELECT count(*) FROM git_tokens WHERE repo_id=? AND user_id=? AND expires_at>?',(repo['id'],ctx.user['id'],now)).fetchone()[0]>=10:
                raise HTTPError('409 Conflict','Лимит: 10 активных токенов на пользователя и репозиторий')
            secret=git_http.PREFIX+token()
            db.execute('INSERT INTO git_tokens(token_hash,repo_id,user_id,label,scope,created_at,expires_at) VALUES (?,?,?,?,?,?,?)',
                       (digest(secret),repo['id'],ctx.user['id'],label,scope,now,now+git_http.TTL))
            return v.git_secret(ctx,repo,secret)
        if action=='edit':
            if role not in ("owner","contributor"):
                raise HTTPError("403 Forbidden","Недостаточно прав для редактирования")
            if not ref.startswith('refs/heads/') or ref not in self.git.refs(sid):
                raise HTTPError('404 Not Found','Ветка не найдена или недоступна для записи')
            if not can_write_ref(role,ref):
                raise HTTPError('403 Forbidden','Ветка защищена от изменений участниками')
            if method=='GET':
                filename=first(query,'file')
                head=self.git.head(sid,ref)
                content=self.git.read_at(sid,filename,head) if filename else ''
                return v.editor(ctx,repo,head,filename,content,ref=ref)
            filename=first(form,'file')
            content=first(form,'content')
            try:
                head=self.git.head(sid,ref)
                _,total,_=self.git.file_page(sid,head)
                if total>=200 and not self.git.file_entry(sid,head,filename):
                    raise GitError("Достигнут лимит веб-редактора: 200 файлов")
                if not consume_attempt(db,"commit:"+str(ctx.user['id']),60,600):
                    raise GitError("Слишком много коммитов. Повторите позже.")
                self.git.commit_file(sid,ctx.user['username'],filename,content,first(form,'message'),expected_head=first(form,'head'),ref=ref)
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(int(time.time()),repo['id']))
            except GitError as exc:
                return Response(v.editor(ctx,repo,first(form,'head'),filename,content,str(exc),ref=ref),"400 Bad Request")
            return Response.redirect(path+'?'+urlencode({'file':filename,'ref':ref}))
        if action in ('star','report') and method=='POST':
            self.require_user(ctx)
            if action=='star':
                if db.execute('DELETE FROM stars WHERE user_id=? AND repo_id=?',(ctx.user['id'],repo['id'])).rowcount==0:
                    db.execute('INSERT INTO stars VALUES (?,?)',(ctx.user['id'],repo['id']))
            else:
                reason=first(form,'reason').strip()
                if owner or repo['visibility']!='public' or not 1<=len(reason)<=500:
                    raise HTTPError('400 Bad Request','Некорректная жалоба')
                if not consume_attempt(db,'report:'+str(ctx.user['id']),5,600):
                    return Response(v.information(ctx,'Слишком много жалоб','<p>Повторите позже.</p>'),'429 Too Many Requests')
                db.execute('INSERT INTO reports(reporter_id,repo_id,reason,created_at) VALUES (?,?,?,?)',(ctx.user['id'],repo['id'],reason,int(time.time())))
                return v.information(ctx,'Жалоба отправлена',f'<p>Жалоба передана на рассмотрение.</p><a href="{path}">Вернуться к репозиторию</a>')
            return Response.redirect(path)
        if action or method!='GET':
            raise HTTPError('404 Not Found','Страница не найдена')
        refs=self.git.refs(sid)
        if ref not in refs:
            raise HTTPError('404 Not Found','Ветка или тег не найдены')
        try:
            head=self.git.resolve(sid,ref)
        except GitError:
            raise HTTPError('400 Bad Request','Выбранный тег не указывает на коммит')
        files,total_files,files_page=self.git.file_page(sid,head,v.page_number(first(query,"files_page","1")))
        filename=first(query,'file','README.md' if any(f=='README.md' for f,_ in files) else (files[0][0] if files else ''))
        tab=first(query,'tab','code')
        if tab not in ('code','commits','refs','compare','access','issues','merge','members'):
            tab='code'
        error=''; content=None; compare=None; tokens=[]
        if tab=='code' and filename:
            try:
                content=self.git.read_at(sid,filename,head)
            except GitError as exc:
                error=str(exc)
        if tab=='compare':
            base=first(query,'base','refs/heads/main')
            target=first(query,'target',next((x for x in refs if x!=base),base))
            try:
                stat,patch,truncated=self.git.compare(sid,base,target)
                compare=(base,target,stat,patch,truncated)
            except GitError as exc:
                error=str(exc)
                compare=(base,target,'','',False)
        if tab=='access' and role:
            tokens=db.execute('SELECT id,label,scope,expires_at FROM git_tokens WHERE repo_id=? AND user_id=? AND expires_at>? ORDER BY id DESC',(repo['id'],ctx.user['id'],int(time.time()))).fetchall()
        starred=bool(ctx.user and db.execute('SELECT 1 FROM stars WHERE user_id=? AND repo_id=?',(ctx.user['id'],repo['id'])).fetchone())
        collab_html=cv.render(ctx,db,self.git,repo,role,tab,query,refs) if tab in ('issues','merge','members') else ''
        fork_parent=db.execute("SELECT r.name,u.username FROM forks f JOIN repositories r ON r.id=f.parent_repo_id JOIN users u ON u.id=r.owner_id WHERE f.repo_id=? AND r.visibility='public' AND r.hidden=0",(repo['id'],)).fetchone()
        return v.repository(ctx,repo,files,filename,content,self.git.history(sid,ref),starred,tab,error,refs=refs,ref=ref,compare=compare,tokens=tokens,role=role,collab_html=collab_html,fork_parent=fork_parent,bookmark_html=workspace_ui.bookmark_button(ctx,db,"repo",repo["id"]),file_count=total_files,files_page=files_page,file_page_params={**{k:first(query,k) for k in ("item","state","page","comments_page","base","target","file") if k in query},"ref":ref,"tab":tab})

    def community_route(self,ctx,db,method,path,query,form):
        if path=='/community' and method=='GET':
            tab=first(query,'tab','threads')
            if tab=='developers': return community_ui.developers(ctx,db,query)
            if tab=='organizations': return community_ui.org_list(ctx,db,query)
            if tab=='following':
                if not ctx.user: return Response.redirect('/login')
                return community_ui.following(ctx,db,query,REPO_SELECT)
            if tab=='invites':
                if not ctx.user: return Response.redirect('/login')
                return community_ui.invites(ctx,db)
            return community_ui.discussion_list(ctx,db,query)
        if path in ('/community/thread','/community/org','/community/follow','/community/invite-accept','/community/invite-decline') and method=='POST':
            if path.endswith('/thread'): destination=community.add_thread(db,ctx,form)
            elif path.endswith('/org'): destination=community.add_org(db,ctx,form)
            elif path.endswith('/follow'): destination=community.follow(db,ctx,first(form,'username'),first(form,'enabled'))
            else: destination=community.invite_action(db,ctx,form,path.endswith('-accept'))
            return Response.redirect(destination)
        if path=='/community/moderation' and method=='GET':
            return community_ui.moderation(ctx,db)
        if path in ('/community/moderation/resolve','/community/moderation/restore') and method=='POST':
            return Response.redirect(community.moderate(db,ctx,form,path.endswith('/restore')))
        parts=path.split('/')
        if len(parts) in (4,5) and parts[2]=='thread':
            item=community.thread(db,parts[3])
            if len(parts)==4 and method=='GET':
                return community_ui.discussion_detail(ctx,db,item,query)
            if len(parts)==5 and method=='POST':
                return Response.redirect(community.thread_action(db,ctx,item,parts[4],form))
        if len(parts) in (4,5) and parts[2]=='org':
            org,role=community.organization(db,ctx,parts[3])
            if len(parts)==4 and method=='GET':
                return community_ui.org_detail(ctx,db,org,role,REPO_SELECT)
            if len(parts)==5 and method=='POST':
                return Response.redirect(community.org_action(db,ctx,org,role,parts[4],form))
        raise HTTPError('404 Not Found','Страница не найдена')

    @staticmethod
    def text_download(body,filename,mime='text/plain; charset=utf-8'):
        return Response(body,mime=mime,headers=(('Content-Disposition',f'attachment; filename="{filename}"'),))

    def snippet_route(self,ctx,db,method,parts,query,form):
        if parts==['','research','snippet','new']:
            if method=='GET':
                return workspace_ui.snippet_editor(ctx,db) if ctx.user else Response.redirect('/login')
            item=ws.snippet_create(db,ctx,form)
            return Response.redirect(f'/research/snippet/{item}')
        if len(parts)<4: raise HTTPError('404 Not Found','Фрагмент не найден')
        item=c.identifier(parts[3]);path=f'/research/snippet/{item}'
        trailing=parts[4:]
        if trailing==['edit']:
            if method=='GET':
                row=ws.snippet_detail(db,ctx,item)
                research.require_edit(db,ctx,row)
                return workspace_ui.snippet_editor(ctx,db,row)
            ws.snippet_save(db,ctx,item,form)
            return Response.redirect(path)
        if method=='GET':
            if not trailing:
                return workspace_ui.snippet_page(ctx,db,ws.snippet_detail(db,ctx,item))
            if trailing==['history']:
                body=workspace_ui.revision_history(path,*ws.snippet_history(db,ctx,item))
                return research_ui.shell(ctx,'snippets',body,'История фрагмента')
            if trailing==['compare']:
                a=ws.snippet_detail(db,ctx,item,c.identifier(first(query,'from')))
                b=ws.snippet_detail(db,ctx,item,c.identifier(first(query,'to')))
                tags=(ws.snippet_tags(db,item,a['revision']),ws.snippet_tags(db,item,b['revision']))
                body=workspace_ui.revision_compare(path,a,b,'code',[('title','Название'),('description','Описание'),('language','Язык')],tags)
                return research_ui.shell(ctx,'snippets',body,'Сравнение фрагмента')
            if len(trailing) in (2,3) and trailing[0]=='revision':
                revision=c.identifier(trailing[1]);row=ws.snippet_detail(db,ctx,item,revision)
                if len(trailing)==2: return workspace_ui.snippet_page(ctx,db,row)
                if trailing[2]=='raw': return Response(row['code'],mime='text/plain; charset=utf-8')
                if trailing[2]=='download':
                    return self.text_download(row['code'],f'snippet-{item}-r{revision}.txt')
        raise HTTPError('404 Not Found','Страница не найдена')

    def note_route(self,ctx,db,method,parts,form):
        if len(parts)==4 and parts[3]=='new':
            if method=='GET':
                return workspace_ui.note_editor(ctx,db) if ctx.user else Response.redirect('/login')
            item=ws.note_create(db,ctx,form)
            return Response.redirect(f'/research/note/{item}')
        if len(parts)==4 and parts[3]=='folder' and method=='POST':
            ws.folder_create(db,ctx,form)
            return Response.redirect('/research?tab=notes')
        if len(parts)<4: raise HTTPError('404 Not Found','Заметка не найдена')
        item=c.identifier(parts[3]);path=f'/research/note/{item}'
        trailing=parts[4:]
        row=ws.note_detail(db,ctx,item)
        if trailing==['edit']:
            if method=='GET':
                if row['archived']: raise HTTPError('409 Conflict','Сначала восстановите заметку из архива')
                return workspace_ui.note_editor(ctx,db,row)
            ws.note_save(db,ctx,item,form)
            return Response.redirect(path)
        if method=='POST' and trailing in (['archive'],['restore']):
            ws.note_archive(db,ctx,item,form,1 if trailing==['archive'] else 0)
            return Response.redirect(path)
        if method=='GET':
            if not trailing: return workspace_ui.note_page(ctx,db,row)
            if trailing==['download']: return self.text_download(row['body'],f'note-{item}.md')
            if trailing==['export']:
                payload={key:row[key] for key in ('id','title','folder','body','archived','version','created_at','updated_at')}
                payload['tags']=ws.note_tags(db,item)
                return self.text_download(json.dumps(payload,ensure_ascii=False,indent=2),f'note-{item}.json','application/json; charset=utf-8')
        raise HTTPError('404 Not Found','Страница не найдена')

    def research_route(self,ctx,db,method,path,query,form):
        # Проверки ACL, CAS и чтение/изменения образуют целостный снимок.
        db.execute('BEGIN IMMEDIATE' if method=='POST' else 'BEGIN')
        if path=='/research/moderation' and method=='GET':
            return extras_ui.moderation(ctx,db,query)
        if path in ('/research/moderation/hide','/research/moderation/resolve','/research/moderation/restore') and method=='POST':
            action=path.rsplit('/',1)[1]
            feedback.moderate(db,ctx,action,form)
            return Response.redirect('/research/moderation?tab='+('hidden' if action=='hide' else 'audit'))
        if path=='/research' and method=='GET':
            tab=first(query,'tab','catalog')
            if tab not in research_ui.TABS:
                raise HTTPError('404 Not Found','Раздел не найден')
            if tab not in ('catalog','search','snippets') and not ctx.user:
                return Response.redirect('/login')
            if tab=='search':
                return search_ui.page(ctx,db,query)
            if tab=='notes':
                return workspace_ui.personal_notes(ctx,db,query)
            if tab=='snippets':
                return workspace_ui.snippet_listing(ctx,db,query)
            if tab=='bookmarks':
                return workspace_ui.collection(ctx,db,query)
            return research_ui.library(ctx,db,tab,query)
        if path=='/research/new':
            if method=='GET':
                if not ctx.user: return Response.redirect('/login')
                return research_ui.create_form(ctx,db)
            item=research.create_draft(db,ctx,form)
            return Response.redirect(f'/research/draft/{item}')
        if path=='/research/bookmark' and method=='POST':
            item=c.identifier(first(form,'item'))
            ws.set_bookmark(db,ctx,'publication',item,first(form,'enabled'))
            return Response.redirect('/research?tab=bookmarks')
        if path=='/research/collection' and method=='POST':
            ws.set_bookmark(db,ctx,first(form,'kind'),c.identifier(first(form,'item')),first(form,'enabled'))
            return Response.redirect('/research?tab=bookmarks')
        parts=path.split('/')
        if len(parts)>=3 and parts[2]=='snippet':
            return self.snippet_route(ctx,db,method,parts,query,form)
        if len(parts)>=3 and parts[2]=='note':
            return self.note_route(ctx,db,method,parts,form)
        if len(parts)>=5 and parts[2] in ('work','draft'):
            item=c.identifier(parts[3])
            action=parts[4]
            if parts[2]=='draft' and action=='metadata':
                if len(parts)==5 and method=='GET':
                    return extras_ui.draft_metadata(ctx,db,self.git,research.draft_detail(db,ctx,item))
                if len(parts)==6 and method=='POST':
                    rx.update_metadata(db,ctx,self.git,item,parts[5],form)
                    return Response.redirect(f'/research/draft/{item}/metadata')
            if parts[2]=='draft' and len(parts)==5 and method=='POST' and action in ('save','preview'):
                preview=research.edit_draft(db,ctx,item,form,save=action=='save')
                if action=='preview':
                    return research_ui.editor(ctx,db,*preview)
                return Response.redirect(f'/research/draft/{item}')
            if parts[2]=='work':
                if len(parts)==5 and method=='POST':
                    if action=='edit':
                        research.start_revision(db,ctx,item,form)
                        return Response.redirect(f'/research/draft/{item}')
                    if action=='publish':
                        research.publish(db,ctx,item,form,self.git)
                        return Response.redirect(f'/research/work/{item}')
                    if action in ('archive','restore'):
                        research.change_state(db,ctx,item,form,action)
                        return Response.redirect(f'/research/work/{item}')
                if method=='GET':
                    if len(parts)==5 and action=='history':
                        return research_ui.history(ctx,*research.history(db,ctx,item))
                    if len(parts)==5 and action=='compare':
                        left=research.revision_detail(db,ctx,item,c.identifier(first(query,'from')))
                        right=research.revision_detail(db,ctx,item,c.identifier(first(query,'to')))
                        return research_ui.compare(ctx,db,left,right,git=self.git)
                if len(parts) in (6,7) and action=='revision':
                    revision=c.identifier(parts[5])
                    row=research.revision_detail(db,ctx,item,revision)
                    if method=='GET':
                        if len(parts)==6:
                            return research_ui.detail(ctx,db,row,git=self.git)
                        if parts[6]=='download':
                            return self.text_download(row['body'],f'research-{item}-r{revision}.md')
                        if parts[6]=='export':
                            data=json.dumps(rx.manifest(db,ctx,self.git,row),ensure_ascii=False,indent=2)
                            return self.text_download(data,f'research-{item}-r{revision}.json','application/json; charset=utf-8')
                        if parts[6]=='discussion':
                            return extras_ui.discussion(ctx,db,row,query)
                    elif len(parts)==7 and method=='POST':
                        feedback_action=parts[6]
                        if feedback_action in ('comment','review'):
                            feedback.add_feedback(db,ctx,row,feedback_action,form)
                        elif feedback_action=='discussion':
                            feedback.change_discussion(db,ctx,row,form)
                        elif feedback_action=='report':
                            feedback.report(db,ctx,row,form)
                        else:
                            raise HTTPError('404 Not Found','Страница не найдена')
                        return Response.redirect(f'/research/work/{item}/revision/{revision}/discussion')
        if len(parts)==4 and method=='GET':
            item=c.identifier(parts[3])
            if parts[2]=='work':
                return research_ui.detail(ctx,db,research.published_detail(db,ctx,item),git=self.git)
            if parts[2]=='draft':
                return research_ui.detail(ctx,db,research.draft_detail(db,ctx,item),draft=True)
        raise HTTPError('404 Not Found','Страница не найдена')

    def security_route(self,ctx,db,method,path,form):
        if not ctx.user:
            return Response.redirect('/login') if method=='GET' else Response(
                v.information(ctx,'Доступ запрещён','<p>Войдите в аккаунт.</p>'),'403 Forbidden')
        uid=ctx.user['id']
        if path=='/settings/security' and method=='GET':
            return security_ui.overview(ctx,sec.overview(db,uid))
        action=path.removeprefix('/settings/security/')
        if method!='POST' or action not in {'setup','enable','disable','backup','password','recovery','session','sessions','token','tokens'}:
            raise HTTPError('404 Not Found','Страница не найдена')
        db.execute('BEGIN IMMEDIATE')
        current=digest(ctx.session)
        if not db.execute('SELECT 1 FROM sessions WHERE token_hash=? AND user_id=? AND expires_at>?',
                          (current,uid,int(time.time()))).fetchone():
            raise HTTPError('403 Forbidden','Сессия устарела')
        def reject(message,status='400 Bad Request'):
            return Response(security_ui.overview(ctx,sec.overview(db,uid),message),status)
        def rotate_all():
            sec.revoke_credentials(db,uid)
            self.rotate(ctx,db,uid)
        if action in ('session','sessions','token','tokens'):
            if action=='session':
                identifier=first(form,'id')
                if identifier==current or db.execute('DELETE FROM sessions WHERE token_hash=? AND user_id=?',
                                                       (identifier,uid)).rowcount!=1:
                    return reject('Сессия не найдена.','404 Not Found')
                sec.event(db,uid,'session-revoked')
            elif action=='sessions':
                db.execute('DELETE FROM sessions WHERE user_id=? AND token_hash<>?',(uid,current))
                sec.event(db,uid,'sessions-revoked')
            elif action=='token':
                if db.execute('DELETE FROM git_tokens WHERE id=? AND user_id=?',(first(form,'id'),uid)).rowcount!=1:
                    return reject('Токен не найден.','404 Not Found')
                sec.event(db,uid,'token-revoked')
            else:
                db.execute('DELETE FROM git_tokens WHERE user_id=?',(uid,))
                sec.event(db,uid,'tokens-revoked')
            return Response.redirect('/settings/security')
        # Лимит общий для всех чувствительных операций данного аккаунта.
        subject='account-security:'+str(uid)
        if not consume_attempt(db,subject,8,600):
            return reject('Слишком много попыток. Повторите позже.','429 Too Many Requests')
        enabled=sec.factor_enabled(db,uid)
        if action=='enable':
            pending=db.execute('SELECT secret FROM account_totp_pending WHERE session_hash=? AND user_id=? AND expires_at>?',
                               (current,uid,int(time.time()))).fetchone()
            if enabled or not pending:
                return reject('Настройка 2FA устарела. Начните заново.')
            counter=sec.matching_counter(pending['secret'],first(form,'factor').strip())
            if counter is None:
                return Response(security_ui.setup(ctx,pending['secret'],'Неверный код.'),'400 Bad Request')
            db.execute('INSERT INTO account_totp(user_id,secret,last_counter) VALUES(?,?,?)',(uid,pending['secret'],counter))
            codes=sec.renew_codes(db,uid)
            rotate_all()
            sec.event(db,uid,'totp-enabled')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,codes,'Резервные коды 2FA')
        password=first(form,'password')
        account=db.execute('SELECT password_hash FROM users WHERE id=?',(uid,)).fetchone()
        if not account or not valid_password(password) or not verify_password(password,account['password_hash']):
            return reject('Текущий пароль неверен.','401 Unauthorized')
        if action=='setup':
            if enabled:
                return reject('2FA уже включена.')
            secret=sec.new_secret()
            db.execute('INSERT OR REPLACE INTO account_totp_pending(session_hash,user_id,secret,expires_at) VALUES(?,?,?,?)',
                       (current,uid,secret,int(time.time())+600))
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.setup(ctx,secret)
        if action in ('disable','backup') and not enabled:
            return reject('2FA не включена.')
        if action=='password':
            new=first(form,'new_password')
            if not valid_password(new) or new!=first(form,'confirm') or new==password:
                return reject('Новый пароль должен отличаться от текущего, содержать 12–128 символов и совпадать с подтверждением.')
        if not sec.verify_factor(db,uid,first(form,'factor')):
            return reject('Неверный или уже использованный код 2FA.','401 Unauthorized')
        if action=='disable':
            db.execute('DELETE FROM account_totp WHERE user_id=?',(uid,))
            db.execute('DELETE FROM account_backup_codes WHERE user_id=?',(uid,))
            rotate_all()
            sec.event(db,uid,'totp-disabled')
        elif action=='backup':
            codes=sec.renew_codes(db,uid)
            rotate_all()
            sec.event(db,uid,'backup-renewed')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,codes,'Резервные коды 2FA')
        elif action=='password':
            db.execute('UPDATE users SET password_hash=? WHERE id=?',(password_hash(new),uid))
            rotate_all()
            sec.event(db,uid,'password')
        elif action=='recovery':
            recovery=token()
            db.execute('UPDATE users SET recovery_hash=? WHERE id=?',(digest(recovery),uid))
            rotate_all()
            sec.event(db,uid,'recovery-renewed')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,[recovery],'Новый код восстановления')
        db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
        return Response.redirect('/settings/security')

    def route(self,ctx,db,method,path,query,form):
        if path in ('/login','/register','/recover'):
            if method=='GET':
                return v.auth(ctx,path[1:])
            return self.authenticate(ctx,db,path,form)
        if path=='/settings/security' or path.startswith('/settings/security/'):
            return self.security_route(ctx,db,method,path,form)
        if path=='/logout' and method=='POST':
            self.rotate(ctx,db,None)
            return Response.redirect('/')
        if path=='/' and method=='GET':
            return self.catalog(ctx,db,query)
        if path=='/mine' and method=='GET':
            if not ctx.user: return Response.redirect('/login')
            db.execute('BEGIN')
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
                '/privacy':('Приватность','<p>Сервис не требует email или телефон, не использует внешние шрифты или аналитику. Пароли хешируются scrypt; сессии и резервные коды хранятся в виде хешей. Секрет TOTP хранится в локальной базе и требует защиты резервной копии. Центр безопасности показывает ваши активные сессии, токены и последние действия защиты.</p><p>Приватное хранилище контролируется владельцем сервера; это не сквозное шифрование. Псевдоним не гарантирует анонимность. Git-коммиты содержат имя автора и время.</p><p>Списки подписок доступны только владельцам; состав организаций доступен их участникам. Приватные организации не отображаются в публичном каталоге. Личные темы проектов доступны только аккаунту, создавшему их, пока у него есть доступ. Этот релиз предназначен только для локальных испытаний.</p>',''),
                '/guidelines':('Правила площадки','<p>DarckHub поддерживает техническое творчество и добросовестные исследования. Тематика проекта сама по себе не является причиной ограничения доступа.</p><p>Запрещены атаки на пользователей, публикация украденных личных данных, эксплуатация людей и заведомо незаконная деятельность. Жалобы рассматриваются индивидуально, решения фиксируются с причиной.</p>',''),
                '/status':('Статус',f'<p><i class="status-dot"></i>Локальный процесс работает.</p><p>Версия: v{__version__} Reliability &amp; Bugfix. Локальная версия; без публичного развёртывания. Здесь нет внешнего мониторинга.</p>','')}
            if path in pages:
                return v.information(ctx,*pages[path])
        raise HTTPError('404 Not Found','Страница не найдена')
