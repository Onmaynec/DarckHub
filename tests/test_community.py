"""Полный цикл сообщества, включая запреты доступа и миграцию v0.3.0."""
import tempfile
import time
import unittest
from pathlib import Path

from darckhub.app import Application
from test_app import Client


class CommunityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app); self.bob=Client(self.app); self.carol=Client(self.app); self.guest=Client(self.app)
        for client,name in ((self.alice,'alice'),(self.bob,'bob'),(self.carol,'carol')):
            self.assertEqual(client.register(name)['status'],200)

    def tearDown(self):
        self.temp.cleanup()

    def post(self,client,path,form,status=303):
        res=client.request(path,'POST',form)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res['headers'].get('Location','')

    def get(self,client,path,status=200):
        res=client.request(path)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res['body']

    def thread(self,client,title='Discussion <script>',category='development'):
        return self.post(client,'/community/thread',{'title':title,'body':'Body <img src=x>','category':category})

    def org(self,client,slug='team-lab',visibility='private'):
        return self.post(client,'/community/org',{'slug':slug,'name':slug+' <b>','description':'Project <img>','visibility':visibility})

    def scalar(self,sql,params=()):
        with self.app.storage.connect() as db:
            row=db.execute(sql,params).fetchone()
            return row[0] if row else None

    def test_discussions_filter_comments_and_state(self):
        path=self.thread(self.alice)
        page=self.get(self.guest,path)
        self.assertIn('Discussion &lt;script&gt;',page)
        self.assertIn('Body &lt;img src=x&gt;',page)
        self.assertNotIn('<script>',page)
        self.assertIn('Discussion &lt;script&gt;',self.get(self.guest,'/community?category=development&q=Discussion'))
        self.assertNotIn('Discussion &lt;script&gt;',self.get(self.guest,'/community?category=help'))
        self.assertNotIn('Discussion &lt;script&gt;',self.get(self.guest,'/community?q=notfound'))
        self.post(self.bob,path+'/comment',{'body':'Reply <iframe>'})
        self.assertIn('Reply &lt;iframe&gt;',self.get(self.guest,path))
        self.post(self.bob,path+'/state',{'state':'closed'},403)
        self.post(self.alice,path+'/state',{'state':'closed'})
        self.post(self.bob,path+'/comment',{'body':'Closed'},409)
        self.post(self.alice,path+'/state',{'state':'open'})
        self.post(self.bob,path+'/comment',{'body':'Reopened'})
        self.post(self.alice,'/community/thread',{'title':'t','body':'x','category':'invalid'},400)
        self.assertEqual(self.bob.request(path+'/comment','POST',{'body':'No CSRF'},use_csrf=False)['status'],403)
        self.get(self.guest,'/community/thread/999999',404)
        self.get(self.guest,path+'/state',404)

    def test_subscriptions_no_private_or_hidden_leak(self):
        self.alice.create_repo('public-code')
        self.alice.create_repo('private-code','private')
        self.alice.create_repo('hidden-code')
        with self.app.storage.connect() as db: db.execute("UPDATE repositories SET hidden=1 WHERE name='hidden-code'")
        self.assertIn('alice',self.get(self.bob,'/community?tab=developers&q=ali'))
        self.assertIn('Подписаться',self.get(self.bob,'/u/alice'))
        self.post(self.bob,'/community/follow',{'username':'alice','enabled':'yes'})
        self.post(self.bob,'/community/follow',{'username':'alice','enabled':'yes'})
        self.assertEqual(self.scalar('SELECT count(*) FROM follows'),1)
        self.assertIn('Отписаться',self.get(self.bob,'/u/alice'))
        feed=self.get(self.bob,'/community?tab=following')
        self.assertIn('public-code',feed)
        self.assertNotIn('private-code',feed);self.assertNotIn('hidden-code',feed)
        self.assertNotIn('public-code',self.get(self.carol,'/community?tab=following'))
        self.assertEqual(self.guest.request('/community?tab=following')['status'],303)
        self.post(self.bob,'/community/follow',{'username':'bob','enabled':'yes'},400)
        self.post(self.bob,'/community/follow',{'username':'nonexistent','enabled':'yes'},404)
        self.post(self.bob,'/community/follow',{'username':'alice','enabled':'no'})
        self.assertEqual(self.scalar('SELECT count(*) FROM follows'),0)

    def test_org_invitation_role_team_and_revocation(self):
        path=self.org(self.alice)
        oid=self.scalar("SELECT id FROM organizations WHERE slug='team-lab'")
        self.get(self.guest,path,404);self.get(self.bob,path,404)
        self.assertNotIn('team-lab',self.get(self.guest,'/community?tab=organizations'))
        self.post(self.alice,path+'/invite',{'username':'bob'})
        self.assertIn('team-lab &lt;b&gt;',self.get(self.bob,'/community?tab=invites'))
        self.assertNotIn('team-lab',self.get(self.carol,'/community?tab=invites'))
        self.post(self.carol,'/community/invite-accept',{'org':oid},404)
        self.get(self.bob,path,404)
        self.post(self.bob,'/community/invite-accept',{'org':oid})
        self.assertIn('Ваша роль: <strong>Участник',self.get(self.bob,path))
        self.post(self.bob,path+'/team-create',{'name':'Forbidden'},403)
        self.post(self.bob,path+'/invite',{'username':'carol'},403)
        self.post(self.alice,path+'/member-role',{'username':'bob','role':'manager'})
        self.post(self.bob,path+'/team-create',{'name':'Research <script>','description':'team desc'})
        team=self.scalar('SELECT id FROM org_teams')
        self.post(self.bob,path+'/team-add',{'team':team,'username':'bob'})
        self.post(self.bob,path+'/team-add',{'team':team,'username':'carol'},404)
        self.assertIn('Research &lt;script&gt;',self.get(self.bob,path))
        self.assertEqual(self.scalar('SELECT count(*) FROM org_team_members'),1)
        other=self.org(self.alice,'other-org')
        self.post(self.alice,other+'/team-create',{'name':'Other'})
        other_team=self.scalar("SELECT id FROM org_teams WHERE name='Other'")
        self.post(self.bob,path+'/team-delete',{'team':other_team},404)
        self.post(self.bob,path+'/member-remove',{'username':'bob'},403)
        self.post(self.alice,path+'/member-remove',{'username':'bob'})
        self.get(self.bob,path,404)
        self.assertEqual(self.scalar('SELECT count(*) FROM org_team_members'),0)
        self.assertNotIn('team-lab',self.get(self.bob,'/community?tab=organizations'))

    def test_org_invites_decline_expire_cancel_leave(self):
        path=self.org(self.alice)
        oid=self.scalar('SELECT id FROM organizations')
        self.post(self.alice,path+'/invite',{'username':'bob'})
        self.post(self.bob,'/community/invite-decline',{'org':oid})
        self.post(self.bob,'/community/invite-accept',{'org':oid},404)
        self.post(self.alice,path+'/invite',{'username':'bob'})
        with self.app.storage.connect() as db: db.execute('UPDATE org_invites SET created_at=?',(int(time.time())-15*86400,))
        self.assertNotIn('team-lab',self.get(self.bob,'/community?tab=invites'))
        self.post(self.bob,'/community/invite-accept',{'org':oid},404)
        self.post(self.alice,path+'/invite',{'username':'bob'})
        self.post(self.alice,path+'/cancel-invite',{'username':'bob'})
        self.post(self.bob,'/community/invite-accept',{'org':oid},404)
        self.post(self.alice,path+'/invite',{'username':'bob'})
        self.post(self.bob,'/community/invite-accept',{'org':oid})
        self.post(self.bob,path+'/leave',{})
        self.get(self.bob,path,404)
        self.post(self.alice,path+'/leave',{},403)

    def test_public_org_repo_showcase_independent_from_git(self):
        path=self.org(self.alice,'public-lab','public')
        self.alice.create_repo('public-code')
        self.alice.create_repo('private-code','private')
        self.bob.create_repo('bob-code')
        public=self.scalar("SELECT id FROM repositories WHERE name='public-code'")
        private=self.scalar("SELECT id FROM repositories WHERE name='private-code'")
        bob=self.scalar("SELECT id FROM repositories WHERE name='bob-code'")
        self.post(self.alice,path+'/project-add',{'repo':public})
        self.post(self.alice,path+'/project-add',{'repo':private},404)
        self.post(self.alice,path+'/project-add',{'repo':bob},404)
        self.assertIn('public-code',self.get(self.guest,path))
        self.assertNotIn('private-code',self.get(self.guest,path))
        self.post(self.alice,path+'/invite',{'username':'bob'})
        self.post(self.bob,'/community/invite-accept',{'org':self.scalar('SELECT id FROM organizations')})
        self.post(self.alice,path+'/team-create',{'name':'Secret Team'})
        self.assertIn('Secret Team',self.get(self.bob,path))
        self.assertNotIn('Secret Team',self.get(self.guest,path))
        self.get(self.bob,'/repo/alice/private-code',404)
        self.get(self.bob,'/repo/alice/public-code/edit',403)
        self.assertEqual(self.scalar('SELECT count(*) FROM repo_members'),0)
        self.post(self.alice,path+'/member-role',{'username':'bob','role':'manager'})
        self.post(self.bob,path+'/project-add',{'repo':bob})
        self.assertIn('bob-code',self.get(self.guest,path))
        self.post(self.bob,path+'/leave',{})
        self.assertNotIn('bob-code',self.get(self.guest,path))
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET hidden=1 WHERE id=?",(public,))
        self.assertNotIn('public-code',self.get(self.guest,path))
        self.post(self.alice,path+'/project-remove',{'repo':public})
        self.assertEqual(self.scalar('SELECT count(*) FROM repositories'),3)

    def test_moderation_scope_hide_restore_and_audit(self):
        path=self.thread(self.alice,'Thread content')
        second=self.thread(self.alice,'Another thread')
        self.post(self.bob,path+'/comment',{'body':'Comment content'})
        cid=self.scalar('SELECT id FROM community_comments')
        self.post(self.carol,second+'/comment-report',{'comment':cid,'reason':'scope'},404)
        self.post(self.carol,path+'/comment-report',{'comment':cid,'reason':'Review <script>'})
        report=self.scalar('SELECT id FROM community_reports')
        self.get(self.bob,'/community/moderation',403)
        self.post(self.bob,'/community/moderation/resolve',{'report':report,'action':'hide','reason':'bad'},403)
        with self.app.storage.connect() as db: db.execute("UPDATE users SET admin=1 WHERE username='carol'")
        self.assertIn('Review &lt;script&gt;',self.get(self.carol,'/community/moderation'))
        self.post(self.carol,'/community/moderation/resolve',{'report':report,'action':'hide','reason':'test review'})
        self.assertNotIn('Comment content',self.get(self.guest,path))
        self.post(self.carol,'/community/moderation/restore',{'kind':'comment','target':cid,'reason':'restored'})
        self.assertIn('Comment content',self.get(self.guest,path))
        self.post(self.bob,path+'/report',{'reason':'test'})
        self.post(self.bob,path+'/report',{'reason':'duplicate'},409)
        self.post(self.carol,'/community/moderation/resolve',{'report':self.scalar("SELECT id FROM community_reports WHERE kind='thread'"),'action':'hide','reason':'checked'})
        self.get(self.guest,path,404)
        self.assertNotIn('Thread content',self.get(self.guest,'/community'))
        private=self.org(self.alice,'private-lab','private')
        self.get(self.carol,private,404)
        self.post(self.carol,private+'/report',{'reason':'bad'},404)
        public=self.org(self.alice,'public-lab','public')
        self.post(self.bob,public+'/report',{'reason':'review'})
        report=self.scalar("SELECT id FROM community_reports WHERE kind='org'")
        self.post(self.carol,'/community/moderation/resolve',{'report':report,'action':'hide','reason':'checked'})
        self.get(self.guest,public,404)
        self.post(self.carol,'/community/moderation/restore',{'kind':'org','target':self.scalar("SELECT id FROM organizations WHERE slug='public-lab'"),'reason':'restored'})
        self.get(self.guest,public)
        self.assertEqual(self.scalar('SELECT count(*) FROM community_moderation'),5)

    def test_migration_from_v03_and_pagination(self):
        self.alice.create_repo('legacy')
        sid=self.scalar('SELECT storage_id FROM repositories')
        original=self.app.git.head(sid)
        self.post(self.alice,'/repo/alice/legacy/issue-create',{'title':'Old issue','body':'legacy issue'})
        # Симуляция действительно старой, неверсионированной базы v0.3.
        with self.app.storage.connect() as db:
            db.execute('PRAGMA foreign_keys=OFF')
            from darckhub import search_index
            search_index.drop_triggers(db)
            for table in search_index.FIELDS:
                db.execute('DROP TABLE IF EXISTS '+search_index.name(table))
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                if (table.startswith(('research_','account_','community_','org_')) or
                    table in ('organizations','follows','personal_repo_topics','developer_release_drafts','secret_config','git_operations_applied')):
                    db.execute(f'DROP TABLE "{table}"')
            db.execute('DROP INDEX account_sessions_user')
            db.execute('PRAGMA user_version=0')
        upgraded=Application(Path(self.temp.name));self.app=upgraded
        self.alice.app=upgraded;self.guest.app=upgraded
        self.assertEqual(upgraded.git.head(sid),original)
        self.assertIn('Old issue',self.get(self.alice,'/repo/alice/legacy?tab=issues'))
        for number in range(21): self.thread(self.alice,'Pagination item '+str(number))
        self.assertIn('Далее',self.get(self.guest,'/community?q=Pagination'))
        self.assertIn('Pagination item 0</a>',self.get(self.guest,'/community?q=Pagination&page=2'))
        self.assertNotIn('Pagination item 20</a>',self.get(self.guest,'/community?q=Pagination&page=2'))
