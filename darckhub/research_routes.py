"""Маршруты домена: ResearchRoutes."""
import json

from . import collaboration as c
from . import research as research, research_views as research_ui
from . import workspace as ws, workspace_views as workspace_ui
from . import research_extras as rx, research_feedback as feedback, research_extra_views as extras_ui
from . import research_search_views as search_ui

from .http_types import Response, HTTPError, first

class ResearchRoutes:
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
