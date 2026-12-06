"""Маршруты домена: RepositoryRoutes."""
import json
import time
from urllib.parse import urlencode

from . import views as v
from . import git_http, collaboration as c, collab_views as cv
from . import research as research
from . import workspace as ws, workspace_views as workspace_ui
from . import account_security as sec
from . import discovery, discovery_views as discovery_ui
from . import developer, developer_views as developer_ui
from .access import role_for, can_write_ref, can_issue_token, can_contribute, can_manage
from . import repository_service
from .gitstore import GitError
from .security import (REPONAME, digest, token,
                       consume_attempt)

from .http_types import Response, HTTPError, first, LANGUAGES

class RepositoryRoutes:
    def repo(self, ctx, db, username, name):
        repo = repository_service.visible_repository(db, username, name, ctx.user['id'] if ctx.user else None)
        if not repo:
            raise HTTPError("404 Not Found", "Репозиторий не найден")
        return repo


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
        try:
            repository_service.create(db,self.git,self.journal,ctx.user,name,description,language,visibility)
        except GitError:
            raise HTTPError("500 Internal Server Error","Git не смог создать репозиторий.")
        return Response.redirect(f'/repo/{ctx.user["username"]}/{name}')


    def repository_workspace(self,ctx,db,method,parts,query,form):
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
        repo=repository_service.find_repository(db,parts[4],parts[5])
        if not developer.permitted(repo,ctx.user['id']):
            return self.json_response({'error':'404'},'404 Not Found')
        current=developer.inspect(self.git,repo)
        return self.json_response(developer.manifest(repo,developer.draft_for(db,repo['id']),current))


    def developer_route(self,ctx,db,method,parts,query,form):
        if not ctx.user:
            return Response.redirect('/login')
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
        owner=can_manage(role)
        sid=repo['storage_id']
        ref=first(form,'ref','refs/heads/main') if method=='POST' else first(query,'ref','refs/heads/main')
        if action in c.ACTIONS and method=='POST':
            result=c.operate(db,self.git,repo,ctx.user,role,action,form,journal=self.journal)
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
                    prepare,finish=self.journal.ref_callback(db,repo)
                    new_ref=self.git.create_ref(sid,first(form,'kind'),first(form,'name'),first(form,'source'),before_ref=prepare)
                except GitError as exc:
                    return Response(v.information(ctx,'Не удалось создать ref',f'<p>{v.e(exc)}</p><a href="{v.url(path,tab="refs")}">К веткам и тегам</a>'),'400 Bad Request')
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(int(time.time()),repo['id']))
                finish()
                return Response.redirect(path+'?'+urlencode({'ref':new_ref,'tab':'refs'}))
            if action=='revoke-token':
                if db.execute('DELETE FROM git_tokens WHERE id=? AND repo_id=? AND user_id=?',(first(form,'token_id'),repo['id'],ctx.user['id'])).rowcount:
                    sec.event(db,ctx.user['id'],'token-revoked')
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
            sec.event(db,ctx.user['id'],'token-issued')
            return v.git_secret(ctx,repo,secret)
        if action=='edit':
            if not can_contribute(role):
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
                prepare,finish=self.journal.ref_callback(db,repo)
                self.git.commit_file(sid,ctx.user['username'],filename,content,first(form,'message'),expected_head=first(form,'head'),ref=ref,before_ref=prepare)
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(int(time.time()),repo['id']))
                finish()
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
