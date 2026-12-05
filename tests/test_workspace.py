import json
import sqlite3
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from darckhub import markdown, research_schema
from darckhub.app import Application
from darckhub.gitstore import GitStore
from darckhub.security import password_hash,digest
from darckhub.storage import Storage,SCHEMA
from test_app import Client

NOW=1767268800


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app);self.bob=Client(self.app);self.carol=Client(self.app);self.guest=Client(self.app)
        for client,name in ((self.alice,'alice'),(self.bob,'bob'),(self.carol,'carol')):
            self.assertEqual(client.register(name)['status'],200)
        with self.app.storage.connect() as db:
            self.a,self.b,self.c=[db.execute('SELECT id FROM users WHERE username=?',(n,)).fetchone()[0] for n in ('alice','bob','carol')]

    def tearDown(self):
        self.temp.cleanup()

    def request(self,client,path,status=200,method='GET',form=None,**kwargs):
        res=client.request(path,method,form,**kwargs)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res

    def get(self,client,path,status=200):
        return self.request(client,path,status)['body']

    def post(self,client,path,form,status=303):
        res=self.request(client,path,status,'POST',form)
        return res['headers'].get('Location','')

    def repo(self,name,visibility='public'):
        self.assertEqual(self.alice.create_repo(name,visibility)['status'],303)
        with self.app.storage.connect() as db:
            return dict(db.execute('SELECT * FROM repositories WHERE name=?',(name,)).fetchone())

    def member(self,repo,role,client_id=None):
        with self.app.storage.connect() as db:
            db.execute('INSERT OR REPLACE INTO repo_members VALUES (?,?,?,?)',(repo['id'],client_id or self.b,role,NOW))

    def wiki(self,repo,client=None,**changes):
        form={'slug':'guide','title':'Guide <script>','body':'# Method\n\nOld text <script>','parent_id':''}
        form.update(changes)
        return self.post(client or self.alice,'/repo/alice/'+repo['name']+'/wiki/new',form)

    def snippet(self,client=None,**changes):
        form=self.snippet_values(**changes)
        return self.post(client or self.alice,'/research/snippet/new',form)

    def snippet_values(self,**changes):
        form={'title':'Snippet <script>','description':'Safe sample','language':'c','code':'\nint main() { return 42; }\n<script>\n',
              'tags':'C, Test, c','scope':'public','repo_id':''}
        form.update(changes)
        return form

    def note(self,client=None,**changes):
        form={'title':'Personal lab','body':'# Hypothesis\n- [ ] Test\n- [x] Done\n<script>','tags':'Lab, Test','folder_id':''}
        form.update(changes)
        return self.post(client or self.alice,'/research/note/new',form)

    def item(self,path):
        return int(path.rsplit('/',1)[1])

    def bookmark(self,client,kind,item,enabled='yes',status=303):
        return self.post(client,'/research/collection',{'kind':kind,'item':item,'enabled':enabled},status)

    def test_wiki_tree_search_revision_download_and_git_unchanged(self):
        repo=self.repo('docs')
        sid=repo['storage_id'];head=self.app.git.head(sid)
        base='/repo/alice/docs';index=base+'?tab=wiki'
        self.assertIn('Wiki',self.get(self.guest,base))
        self.assertIn('0 результатов',self.get(self.guest,index))
        self.assertIn(head,self.get(self.guest,index))
        path=self.wiki(repo)
        with self.app.storage.connect() as db:
            parent=db.execute('SELECT id FROM research_wiki_pages WHERE repo_id=?',(repo['id'],)).fetchone()[0]
        child=self.wiki(repo,slug='child',title='Nested child',body='## SQLite\nДанные',parent_id=parent)
        html=self.get(self.guest,index)
        self.assertIn('Guide &lt;script&gt;',html);self.assertIn('Nested child',html)
        self.assertIn('<ul class="wiki-tree">',html)
        self.assertIn('1 результатов',self.get(self.guest,base+'/wiki?q=SQLITE'))
        self.assertIn('0 результатов',self.get(self.guest,base+'/wiki?q=missing'))
        page=self.get(self.guest,path)
        self.assertIn('<h2>Method</h2>',page);self.assertIn('Old text &lt;script&gt;',page)
        self.assertNotIn('<script>',page)
        self.post(self.alice,path+'/edit',{'revision':1,'title':'Guide v2','body':'New <img>'})
        self.post(self.alice,path+'/edit',{'revision':1,'title':'Stale','body':'bad'},409)
        self.assertIn('Guide v2',self.get(self.guest,path))
        self.assertIn('Old text',self.get(self.guest,path+'/revision/1'))
        self.assertIn('r1 · Guide &lt;script&gt;',self.get(self.guest,path+'/history'))
        diff=self.get(self.guest,path+'/compare?from=1&to=2')
        self.assertIn('Old text &lt;script&gt;',diff);self.assertIn('New &lt;img&gt;',diff)
        self.assertIn('diff-add',diff)
        download=self.request(self.guest,path+'/revision/1/download')
        self.assertEqual(download['body'],'# Method\n\nOld text <script>')
        self.assertEqual(download['headers']['Content-Type'],'text/plain; charset=utf-8')
        self.assertIn('attachment;',download['headers']['Content-Disposition'])
        self.get(self.guest,path+'/revision/999',404)
        self.get(self.guest,path+'/revision/1/unknown',404)
        self.assertIn('Nested child',self.get(self.guest,child))
        self.assertEqual(self.app.git.head(sid),head)
        self.assertIn(base+'/snapshot/'+head,self.get(self.guest,base+'?tab=commits'))
        self.assertIn('README.md',self.get(self.guest,base+'/snapshot/'+head))
        self.assertIn('Новый репозиторий',self.get(self.guest,base+'/snapshot/'+head+'?file=README.md'))
        self.get(self.guest,base+'/snapshot/'+head[:7],404)
        self.get(self.guest,base+'/snapshot/'+head+'?file=absent',404)
        self.post(self.alice,base+'/wiki/new',{'slug':'guide','title':'duplicate','body':'x'},409)
        self.post(self.alice,base+'/wiki/new',{'slug':'../x','title':'bad','body':'x'},400)
        self.request(self.alice,path+'/edit',403,'POST',{'revision':2,'title':'CSRF','body':'x'},use_csrf=False)

    def test_wiki_roles_revocation_and_cross_repo_parent(self):
        repo=self.repo('closed','private');other=self.repo('other');sid=repo['storage_id'];head=self.app.git.head(sid)
        base='/repo/alice/closed';path=self.wiki(repo)
        with self.app.storage.connect() as db:
            page_id=db.execute('SELECT id FROM research_wiki_pages WHERE repo_id=?',(repo['id'],)).fetchone()[0]
        self.post(self.alice,'/repo/alice/other/wiki/new',{'slug':'cross','title':'bad','body':'x','parent_id':page_id},404)
        targets=(base+'?tab=wiki',path,path+'/history',path+'/revision/1',path+'/revision/1/download',
                 path+'/compare?from=1&to=1',base+'/snapshot/'+head)
        for target in targets: self.get(self.guest,target,404);self.get(self.bob,target,404)
        self.member(repo,'reader')
        for target in targets: self.get(self.bob,target)
        self.get(self.bob,path+'/edit',403)
        self.post(self.bob,path+'/edit',{'revision':1,'title':'Bad','body':'x'},403)
        self.post(self.bob,base+'/wiki/new',{'slug':'new-page','title':'Bad','body':'x'},403)
        self.member(repo,'contributor')
        self.post(self.bob,path+'/edit',{'revision':1,'title':'Contributor edit','body':'Documentation'})
        self.assertIn('Contributor edit',self.get(self.alice,path))
        self.assertEqual(self.app.git.head(sid),head)
        self.bookmark(self.bob,'wiki',page_id)
        self.assertIn('Contributor edit',self.get(self.bob,'/research?tab=bookmarks'))
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(repo['id'],self.b))
        for target in targets:self.get(self.bob,target,404)
        self.assertNotIn('Contributor edit',self.get(self.bob,'/research?tab=bookmarks'))
        # Public repo, hidden by moderation: only owner still has access.
        open_path=self.wiki(other,slug='doc',title='Hidden document')
        self.member(other,'contributor')
        self.get(self.guest,open_path)
        with self.app.storage.connect() as db:
            db.execute('UPDATE repositories SET hidden=1 WHERE id=?',(other['id'],))
        for client in (self.guest,self.bob,self.carol):
            self.get(client,open_path,404);self.get(client,open_path+'/history',404)
        self.get(self.alice,open_path)

    def test_git_snapshot_reachable_only(self):
        repo=self.repo('snapshot');sid=repo['storage_id'];head=self.app.git.head(sid)
        base='/repo/alice/snapshot/snapshot/'
        branch=self.app.git.create_ref(sid,'branch','temporary','refs/heads/main')
        self.app.git.commit_file(sid,'alice','hidden.txt','unreachable object','Temporary commit',expected_head=head,ref=branch)
        unreachable=self.app.git.head(sid,branch)
        self.get(self.guest,base+unreachable+'?file=hidden.txt')
        self.app.git.run(self.app.git.folder(sid),'update-ref','-d',branch)
        self.get(self.guest,base+unreachable,404)
        self.app.git.commit_file(sid,'alice','README.md','new content','Change',expected_head=head)
        self.assertIn('Новый репозиторий',self.get(self.guest,base+head+'?file=README.md'))
        self.assertNotIn('new content',self.get(self.guest,base+head+'?file=README.md'))

    def test_wiki_parallel_save(self):
        repo=self.repo('parallel');path=self.wiki(repo)
        def edit(name):
            client=Client(self.app);client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
            return client.request(path+'/edit','POST',{'revision':1,'title':name,'body':name})['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(edit,('First','Second'))),[303,409])
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_wiki_revisions').fetchone()[0],2)

    def test_snippets_lifecycle_raw_history_and_filter(self):
        path=self.snippet()
        self.assertIn('1 результатов',self.get(self.guest,'/research?tab=snippets&language=c&tag=TEST'))
        html=self.get(self.guest,path)
        self.assertIn('line-number',html);self.assertIn('syntax-keyword',html);self.assertIn('&lt;script&gt;',html)
        self.assertNotIn('<script>',html)
        raw=self.request(self.guest,path+'/revision/1/raw')
        self.assertEqual(raw['body'],self.snippet_values()['code'])
        self.assertEqual(raw['headers']['Content-Type'],'text/plain; charset=utf-8')
        self.assertEqual(raw['headers']['X-Content-Type-Options'],'nosniff')
        self.assertIn("script-src 'none'",raw['headers']['Content-Security-Policy'])
        self.assertNotIn('Content-Disposition',raw['headers'])
        download=self.request(self.guest,path+'/revision/1/download')
        self.assertIn('attachment;',download['headers']['Content-Disposition'])
        self.assertEqual(download['body'],raw['body'])
        self.post(self.bob,path+'/edit',self.snippet_values(revision=1),404)
        self.post(self.alice,path+'/edit',self.snippet_values(revision=1,title='Updated',code='return 43;',tags='updated'))
        self.post(self.alice,path+'/edit',self.snippet_values(revision=1),409)
        self.assertIn('Updated',self.get(self.guest,path))
        self.assertIn('Snippet &lt;script&gt;',self.get(self.guest,path+'/revision/1'))
        self.assertIn('1 результатов',self.get(self.guest,'/research?tab=snippets&tag=updated'))
        self.assertIn('0 результатов',self.get(self.guest,'/research?tab=snippets&tag=test'))
        self.assertIn('r1 · Snippet',self.get(self.guest,path+'/history'))
        diff=self.get(self.guest,path+'/compare?from=1&to=2')
        self.assertIn('return 43;',diff);self.assertIn('test',diff);self.assertIn('updated',diff)
        self.get(self.guest,path+'/revision/99/raw',404)
        with self.app.storage.connect() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE research_snippet_revisions SET code='changed'")

    def test_snippet_acl_and_no_transclusion(self):
        repo=self.repo('snippet-private','private')
        self.member(repo,'contributor')
        path=self.snippet(self.bob,scope='repository',repo_id=repo['id'],title='Closed snippet secret',code='Private code secret')
        personal=self.snippet(scope='personal',title='Personal snippet secret')
        for suffix in ('','/history','/revision/1','/revision/1/raw','/revision/1/download','/compare?from=1&to=1'):
            self.get(self.guest,path+suffix,404);self.get(self.carol,path+suffix,404)
            self.get(self.bob,path+suffix)
            self.get(self.bob,personal+suffix,404)
        self.assertIn('0 результатов',self.get(self.guest,'/research?tab=snippets'))
        self.assertIn('Closed snippet secret',self.get(self.bob,'/research?tab=snippets&scope=accessible'))
        self.assertNotIn('Closed snippet secret',self.get(self.bob,'/research?tab=snippets'))
        self.assertIn('Personal snippet secret',self.get(self.alice,'/research?tab=snippets&scope=mine'))
        open_repo=self.repo('links')
        page=self.wiki(open_repo,body='[Образец]('+path+')')
        self.assertIn('href="'+path+'"',self.get(self.guest,page))
        self.assertNotIn('Private code secret',self.get(self.guest,page))
        self.assertNotIn('Closed snippet secret',self.get(self.guest,page))
        # Ссылка из публичной статьи также не подгружает содержимое.
        draft=self.post(self.alice,'/research/new',{'title':'Linking','kind':'article','category':'development','scope':'public','repo_id':''})
        work='/research/work/'+draft.rsplit('/',1)[1]
        self.post(self.alice,draft+'/save',{'version':1,'base_revision':0,'title':'Linking','kind':'article','category':'development','body':'[Образец]('+path+')'})
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        self.assertIn('href="'+path+'"',self.get(self.guest,work))
        self.assertNotIn('Private code secret',self.get(self.guest,work))
        self.member(repo,'reader')
        self.get(self.bob,path)
        self.post(self.bob,path+'/edit',self.snippet_values(revision=1),404)
        self.post(self.bob,'/research/snippet/new',self.snippet_values(scope='repository',repo_id=repo['id']),403)
        self.bookmark(self.bob,'snippet',self.item(path))
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(repo['id'],self.b))
        self.get(self.bob,path,404)
        self.get(self.bob,path+'/revision/1/raw',404)
        self.assertNotIn('Closed snippet secret',self.get(self.bob,'/research?tab=bookmarks'))

    def test_snippet_validation_and_csrf(self):
        for changes,status in (({'language':'unknown'},400),({'code':''},400),({'code':'x'*4097},413),
                               ({'code':'null\x00'},400),({'tags':'x'*33},400),
                               ({'scope':'personal','repo_id':123},400),({'scope':'bad'},400)):
            self.post(self.alice,'/research/snippet/new',self.snippet_values(**changes),status)
        self.request(self.alice,'/research/snippet/new',403,'POST',self.snippet_values(),use_csrf=False)
        self.get(self.guest,'/research?tab=snippets&scope=mine',403)

    def test_notes_folders_tags_archive_and_exports(self):
        self.post(self.alice,'/research/note/folder',{'name':'Лаборатория'})
        self.post(self.alice,'/research/note/folder',{'name':'ЛАБОРАТОРИЯ'},409)
        self.post(self.bob,'/research/note/folder',{'name':'Чужая папка'})
        with self.app.storage.connect() as db:
            folder=db.execute('SELECT id FROM research_note_folders WHERE owner_id=?',(self.a,)).fetchone()[0]
            other=db.execute('SELECT id FROM research_note_folders WHERE owner_id=?',(self.b,)).fetchone()[0]
        path=self.note(folder_id=folder)
        body=self.get(self.alice,path)
        self.assertIn('Лаборатория',body);self.assertIn('md-checklist',body);self.assertIn('Не выполнено',body);self.assertIn('Выполнено',body)
        self.assertIn('&lt;script&gt;',body)
        self.assertIn('1 результатов',self.get(self.alice,'/research?tab=notes&tag=LAB&folder='+str(folder)))
        self.assertIn('1 результатов',self.get(self.alice,'/research?tab=notes&q=hypothesis'))
        self.assertIn('0 результатов',self.get(self.bob,'/research?tab=notes&q=hypothesis'))
        self.get(self.bob,'/research?tab=notes&folder='+str(folder),404)
        self.post(self.alice,'/research/note/new',{'title':'Bad','folder_id':other,'body':'x'},404)
        self.assertNotIn('Лаборатория',self.get(self.bob,'/research?tab=notes'))
        for suffix in ('','/download','/export','/edit'):
            self.get(self.guest,path+suffix,404);self.get(self.bob,path+suffix,404)
        self.post(self.bob,path+'/edit',{'version':1,'title':'Bad','body':'x'},404)
        self.post(self.alice,path+'/edit',{'version':1,'title':'Updated note','body':'New private text','folder_id':'','tags':'Updated'})
        self.post(self.alice,path+'/edit',{'version':1,'title':'Stale','body':'x'},409)
        self.assertIn('1 результатов',self.get(self.alice,'/research?tab=notes&folder=none&tag=updated'))
        data=json.loads(self.request(self.alice,path+'/export')['body'])
        self.assertEqual(data['body'],'New private text');self.assertEqual(data['tags'],['updated'])
        self.assertEqual(data['version'],2);self.assertIsNone(data['folder'])
        self.assertEqual(self.request(self.alice,path+'/download')['body'],'New private text')
        self.post(self.alice,path+'/archive',{'version':2,'confirm':'yes'})
        self.assertIn('0 результатов',self.get(self.alice,'/research?tab=notes'))
        self.assertIn('Updated note',self.get(self.alice,'/research?tab=notes&archive=1'))
        self.get(self.alice,path+'/edit',409)
        self.post(self.alice,path+'/restore',{'version':2,'confirm':'yes'},409)
        self.post(self.alice,path+'/restore',{'version':3,'confirm':'yes'})
        self.assertIn('Updated note',self.get(self.alice,'/research?tab=notes'))
        self.assertNotIn('Updated note',self.get(self.guest,'/research'))
        self.assertNotIn('Updated note',self.get(self.guest,'/u/alice'))

    def test_parallel_snippet_and_note_saves(self):
        snippet=self.snippet()
        note=self.note()
        def issue(path,payload):
            def save(title):
                client=Client(self.app);client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
                return client.request(path+'/edit','POST',{**payload,'title':title})['status']
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(save,('Parallel A','Parallel B'))),[303,409])
        issue(snippet,self.snippet_values(revision=1))
        issue(note,{'version':1,'body':'Private text','tags':'lab','folder_id':''})
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_snippet_revisions').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT version FROM research_notes').fetchone()[0],2)

    def test_wiki_depth_limit_and_snippet_hidden_scope(self):
        repo=self.repo('depth')
        parent=''
        for n in range(8):
            self.wiki(repo,slug='level-'+str(n),title='Level '+str(n),parent_id=parent)
            with self.app.storage.connect() as db:
                parent=db.execute('SELECT id FROM research_wiki_pages WHERE repo_id=? AND slug=?',(repo['id'],'level-'+str(n))).fetchone()[0]
        self.post(self.alice,'/repo/alice/depth/wiki/new',{'slug':'too-deep','title':'Too deep','body':'x','parent_id':parent},400)
        self.member(repo,'contributor')
        snippet=self.snippet(self.bob,scope='repository',repo_id=repo['id'],title='Hidden snippet')
        self.assertIn('Hidden snippet',self.get(self.guest,'/research?tab=snippets'))
        with self.app.storage.connect() as db:
            db.execute('UPDATE repositories SET hidden=1 WHERE id=?',(repo['id'],))
        for client in (self.guest,self.bob,self.carol):
            self.get(client,snippet,404);self.get(client,snippet+'/revision/1/raw',404)
        self.assertNotIn('Hidden snippet',self.get(self.alice,'/research?tab=snippets'))
        self.assertIn('Hidden snippet',self.get(self.alice,'/research?tab=snippets&scope=accessible'))
        self.get(self.alice,snippet)

    def test_collection_four_types_and_revoked_counts(self):
        repo=self.repo('private-collection','private')
        self.member(repo,'contributor')
        wiki=self.wiki(repo,title='Closed wiki')
        snippet=self.snippet(self.bob,scope='repository',repo_id=repo['id'],title='Closed snippet')
        draft=self.post(self.alice,'/research/new',{'title':'Closed paper','scope':'repository','repo_id':repo['id'],'kind':'report','category':'development'})
        pub='/research/work/'+draft.rsplit('/',1)[1]
        self.post(self.alice,draft+'/save',{'version':1,'base_revision':0,'title':'Closed paper','kind':'report','category':'development','body':'Text'})
        self.post(self.alice,pub+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        with self.app.storage.connect() as db:
            wiki_id=db.execute('SELECT id FROM research_wiki_pages WHERE repo_id=?',(repo['id'],)).fetchone()[0]
        targets=(('repo',repo['id']),('wiki',wiki_id),('snippet',self.item(snippet)),('publication',self.item(pub)))
        for kind,item in targets:
            self.bookmark(self.bob,kind,item)
            self.bookmark(self.bob,kind,item)
            self.bookmark(self.carol,kind,item,status=404)
        html=self.get(self.bob,'/research?tab=bookmarks')
        self.assertIn('4 результатов',html)
        for text in ('private-collection','Closed wiki','Closed snippet','Closed paper'):self.assertIn(text,html)
        self.assertIn(wiki,html)
        self.assertIn('1 результатов',self.get(self.bob,'/research?tab=bookmarks&kind=wiki'))
        self.assertIn('3 результатов',self.get(self.bob,'/research?tab=bookmarks&q=Closed'))
        self.assertIn('0 результатов',self.get(self.carol,'/research?tab=bookmarks'))
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(repo['id'],self.b))
        html=self.get(self.bob,'/research?tab=bookmarks')
        self.assertIn('0 результатов',html)
        for text in ('private-collection','Closed wiki','Closed snippet','Closed paper'): self.assertNotIn(text,html)
        for kind,item in targets: self.bookmark(self.bob,kind,item,enabled='no')
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_bookmarks').fetchone()[0],0)


class WorkspaceMigrationTests(unittest.TestCase):
    def v1(self,root):
        root.mkdir()
        repos=root/'repositories';repos.mkdir()
        sid=uuid.uuid4().hex;git=GitStore(repos);git.init(sid,'legacy','alice')
        with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
            db.executescript(SCHEMA+research_schema.SCHEMA+'\nPRAGMA user_version=1;')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES (?,?,?,?)',('alice',password_hash('local-password-123'),digest('recovery'),NOW))
            db.execute("INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) VALUES(1,'legacy','Old','C','private',?,?,?)",(sid,NOW,NOW))
            db.execute("INSERT INTO research_note_folders(owner_id,name) VALUES(1,'Lab')")
            db.execute("INSERT INTO research_notes(owner_id,folder_id,title,body,created_at,updated_at) VALUES(1,1,'Retained note','Text',?,?)",(NOW,NOW))
            db.execute("INSERT INTO research_publications(author_id,scope,created_at,updated_at) VALUES(1,'personal',?,?)",(NOW,NOW))
            db.execute("INSERT INTO research_drafts(publication_id,title,abstract,category,kind,body,updated_at) VALUES(1,'Retained draft','','development','article','Draft text',?)",(NOW,))
            db.execute("INSERT INTO research_publications(author_id,scope,created_at,updated_at) VALUES(1,'public',?,?)",(NOW,NOW))
            db.execute("INSERT INTO research_revisions(publication_id,revision,title,abstract,category,kind,body,created_at) VALUES(2,1,'Retained publication','Abstract','development','report','Published text',?)",(NOW,))
            db.execute("INSERT INTO research_revision_tags VALUES(2,1,'retained')")
            db.execute("UPDATE research_publications SET state='published',published_revision=1 WHERE id=2")
            db.execute("INSERT INTO research_wiki_pages(repo_id,slug,created_by,created_at) VALUES(1,'guide',1,?)",(NOW,))
            db.execute("INSERT INTO research_wiki_revisions VALUES(1,1,1,'Old wiki','Page',?)",(NOW,))
            db.execute("UPDATE research_wiki_pages SET head_revision=1")
            db.execute("INSERT INTO research_snippets(author_id,scope,created_at,updated_at) VALUES(1,'personal',?,?)",(NOW,NOW))
            db.execute("INSERT INTO research_snippet_revisions VALUES(1,1,'Old snippet','','c','return 0;',?)",(NOW,))
            db.execute("UPDATE research_snippets SET head_revision=1")
            db.execute("INSERT INTO research_bookmarks(owner_id,snippet_id,created_at) VALUES(1,1,?)",(NOW,))
        return sid,git.head(sid)

    def test_v1_migration_preserves_data_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'v1';sid,head=self.v1(root)
            with patch.object(research_schema,'MIGRATION_2',research_schema.MIGRATION_2+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],1)
                self.assertNotIn('version',[x[1] for x in db.execute('PRAGMA table_info(research_notes)')])
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='research_note_tags'").fetchone())
            app=Application(root)
            self.assertEqual(app.git.head(sid),head)
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertEqual(tuple(db.execute('SELECT title,body,version FROM research_notes').fetchone()),('Retained note','Text',1))
                self.assertEqual(db.execute('SELECT title FROM research_drafts').fetchone()[0],'Retained draft')
                self.assertEqual(tuple(db.execute('SELECT title,body FROM research_revisions WHERE publication_id=2').fetchone()),('Retained publication','Published text'))
                self.assertEqual(db.execute('SELECT tag FROM research_revision_tags WHERE publication_id=2').fetchone()[0],'retained')
                self.assertEqual(db.execute('SELECT published_revision FROM research_publications WHERE id=2').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT title FROM research_wiki_revisions').fetchone()[0],'Old wiki')
                self.assertEqual(db.execute('SELECT code FROM research_snippet_revisions').fetchone()[0],'return 0;')
                self.assertEqual(db.execute('SELECT count(*) FROM research_bookmarks').fetchone()[0],1)
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE research_wiki_revisions SET body='Bad'")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO research_snippet_revision_tags VALUES(1,99,'bad')")
            Application(root)
            with app.storage.connect() as db:
                db.execute('DROP TRIGGER research_snippet_revision_immutable')
            with self.assertRaises(sqlite3.DatabaseError):Storage(root)


class LocalMarkdownTests(unittest.TestCase):
    def test_allowlisted_local_links_and_checklists(self):
        good=['/research/work/1','/research/snippet/1/revision/2','/repo/alice/docs/wiki/guide',
              '/repo/alice/docs/snapshot/'+'1'*40]
        bad=['//evil.example','/repo/alice/docs/../private','/research/note/1','/research/collection','/research/snippet/1?x=y',
             '/repo/alice/docs/%2e%2e','/repo/alice/docs/wiki/guide#frag','/repo/alice/docs/wiki/guide\\x']
        for target in good:
            self.assertTrue(markdown.internal_url(target),target)
            self.assertIn('href="'+target+'"',markdown.render('[link]('+target+')'))
        for target in bad:
            self.assertFalse(markdown.internal_url(target),target)
            self.assertNotIn('href=',markdown.render('[link]('+target+')'))
        self.assertIn('md-checklist',markdown.render('- [x] done\n- [ ] todo'))
        self.assertNotIn('<input',markdown.render('- [x] done'))
