"""Маршруты домена: CommunityRoutes."""

from . import community as community, community_views as community_ui

from .http_types import Response, HTTPError, first, REPO_SELECT

class CommunityRoutes:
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
