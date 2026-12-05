"""Матрица доступа, текущие ревизии, фильтры, навигация и восстановление."""
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from darckhub import __version__, research_schema
from darckhub.app import Application, Context
from darckhub import research_search as search
from test_app import Client

NOW=1767268800


class ResearchSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'original'
        self.app=Application(self.root)
        self.alice=Client(self.app);self.bob=Client(self.app);self.admin=Client(self.app);self.guest=Client(self.app)
        for client,name in ((self.alice,'alice'),(self.bob,'bob'),(self.admin,'operator')):
            self.assertEqual(client.register(name)['status'],200)
        with self.app.storage.connect() as db:
            self.a,self.b,self.c=[db.execute('SELECT id FROM users WHERE username=?',(n,)).fetchone()[0] for n in ('alice','bob','operator')]
            db.execute('UPDATE users SET admin=1 WHERE id=?',(self.c,))

    def get(self,client,path,status=200):
        result=client.request(path)
        self.assertEqual(result['status'],status,result['body'][:1700])
        return result['body']

    def post(self,client,path,fields,status=303,**kwargs):
        result=client.request(path,'POST',fields,**kwargs)
        self.assertEqual(result['status'],status,result['body'][:1700])
        return result['headers'].get('Location','')

    def repo(self,name,visibility='public'):
        self.assertEqual(self.alice.create_repo(name,visibility)['status'],303)
        with self.app.storage.connect() as db:
            return dict(db.execute('SELECT * FROM repositories WHERE name=?',(name,)).fetchone())

    def member(self,repo,role='reader'):
        with self.app.storage.connect() as db:
            db.execute('INSERT OR REPLACE INTO repo_members VALUES (?,?,?,?)',(repo['id'],self.b,role,NOW))

    def material(self,title,body='needle',scope='public',repo_id='',client=None,publish=True,tags='lab, query'):
        client=client or self.alice
        form={'title':title,'abstract':'','category':'data','kind':'experiment','scope':scope,'repo_id':repo_id}
        draft=self.post(client,'/research/new',form)
        work='/research/work/'+draft.rsplit('/',1)[1]
        self.post(client,draft+'/save',{'version':1,'base_revision':0,'title':title,'abstract':'','category':'data','kind':'experiment','body':body,'tags':tags,'license':''})
        if publish: self.post(client,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        return draft,work

    def snippet(self,title,scope='public',repo_id='',client=None,code='needle',tags='lab, query',language='c'):
        return self.post(client or self.alice,'/research/snippet/new',
            {'title':title,'description':'','scope':scope,'repo_id':repo_id,'code':code,'tags':tags,'language':language})

    def wiki(self,repo,title,slug='guide',body='needle',client=None):
        return self.post(client or self.alice,'/repo/alice/'+repo['name']+'/wiki/new',
                         {'slug':slug,'title':title,'body':body,'parent_id':''})

    def note(self,title,body='needle',client=None):
        return self.post(client or self.alice,'/research/note/new',{'title':title,'body':body,'tags':'lab, query','folder_id':''})

    def query(self,client,expected=None,status=200,**opts):
        html=self.get(client,'/research?'+urlencode({'tab':'search',**opts}),status)
        if expected is not None:
            self.assertIn(f'{expected} результатов',html)
            self.assertEqual(len(re.findall(r'class="search-result research-card"',html)),min(expected,20) if int(opts.get('page',1))==1 else min(20,max(0,expected-20*(int(opts['page'])-1))))
        return html

    def test_scope_and_membership_matrix(self):
        pub=self.repo('open-lab');priv=self.repo('closed-lab','private')
        _,public=self.material('Open paper')
        wiki=self.wiki(pub,'Open documentation')
        snip=self.snippet('Open sample')
        _,closed=self.material('Closed paper',scope='repository',repo_id=priv['id'])
        cw=self.wiki(priv,'Closed documentation')
        cs=self.snippet('Closed sample','repository',priv['id'])
        _,personal=self.material('Personal paper',scope='personal')
        ps=self.snippet('Personal sample','personal')
        note=self.note('Personal notebook')
        other=self.note('Other notebook',client=self.bob)
        targets=(closed,cw,cs,personal,ps,note,other)
        for client in (self.guest,self.alice,self.bob,self.admin):
            out=self.query(client,3,q='needle')
            for path in (public,wiki,snip):self.assertIn('href="'+path+'"',out)
            for path in targets:self.assertNotIn('href="'+path+'"',out)
        self.query(self.guest,status=403,scope='accessible',q='needle')
        for client,count in ((self.alice,9),(self.bob,4),(self.admin,3)):
            self.query(client,count,scope='accessible',q='needle')
        self.member(priv)
        result=self.query(self.bob,7,scope='accessible',q='needle')
        for path in (closed,cw,cs,other):self.assertIn('href="'+path+'"',result)
        for path in (personal,ps,note):self.assertNotIn('href="'+path+'"',result)
        for path in (closed,cw,cs):self.get(self.bob,path)
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(priv['id'],self.b))
        result=self.query(self.bob,4,scope='accessible',q='needle')
        for path in (closed,cw,cs):
            self.assertNotIn('href="'+path+'"',result);self.get(self.bob,path,404)
        self.query(self.admin,0,scope='accessible',repo=priv['id'])
        self.query(self.guest,0,repo=priv['id'])
        self.query(self.bob,0,scope='accessible',repo=999999)
        self.query(self.alice,3,scope='accessible',repo=priv['id'])

    def test_current_revisions_archives_and_drafts(self):
        rp=self.repo('versioned')
        draft,work=self.material('Publication',body='historicalmarker')
        wiki=self.wiki(rp,'Wiki page',body='historicalmarker')
        snippet=self.snippet('Snippet',code='historicalmarker')
        note=self.note('Note',body='historicalmarker')
        self.material('Unpublished',body='unpublishedmarker',publish=False)
        self.query(self.alice,4,q='historicalmarker',scope='accessible')
        self.query(self.alice,0,q='unpublishedmarker',scope='accessible')
        self.post(self.alice,work+'/edit',{'revision':1})
        self.post(self.alice,draft+'/save',{'version':1,'base_revision':1,'title':'Publication','abstract':'','kind':'experiment','category':'data','body':'newmarker','tags':'updated','license':''})
        self.query(self.guest,0,q='newmarker')
        self.query(self.guest,3,q='historicalmarker')
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':1,'confirm':'yes'})
        self.post(self.alice,wiki+'/edit',{'revision':1,'title':'Wiki page','body':'newmarker'})
        self.post(self.alice,snippet+'/edit',{'revision':1,'title':'Snippet','description':'','language':'c','code':'newmarker','tags':'updated'})
        self.query(self.guest,0,q='historicalmarker')
        self.query(self.guest,3,q='newmarker')
        self.query(self.guest,2,tag='updated')
        self.get(self.guest,work+'/revision/1')
        self.get(self.guest,wiki+'/revision/1')
        self.get(self.guest,snippet+'/revision/1')
        self.post(self.alice,work+'/archive',{'revision':2,'confirm':'yes'})
        self.post(self.alice,note+'/archive',{'version':1,'confirm':'yes'})
        self.query(self.alice,0,q='historicalmarker',scope='accessible')
        self.query(self.alice,2,q='newmarker',scope='accessible')
        self.get(self.guest,work+'/revision/1/export',404)
        self.post(self.alice,work+'/restore',{'revision':2,'confirm':'yes'})
        self.query(self.guest,3,q='newmarker')

    def test_combined_filters_unicode_literal_and_long_queries(self):
        rp=self.repo('filter-repo')
        self.material('Измерение <script>',body='ТЕСТ SQLite %_ß',tags='ЛАБ, метка')
        self.snippet('C-фрагмент',code='Тест SQLite',tags='лаб, code')
        self.snippet('Python-фрагмент',code='тест SQLite',tags='лаб',language='python')
        self.wiki(rp,'Документация',body='Тест SQLite')
        self.query(self.guest,4,q='тЕсТ')
        self.query(self.guest,3,tag='ЛаБ')
        self.query(self.guest,1,q='SQLite',tag='ЛАБ',kind='publication',author='ALICE',material='experiment',category='data')
        self.query(self.guest,1,kind='snippet',language='c',tag='лаб')
        self.query(self.guest,1,q='SS')
        self.query(self.guest,1,q='%_')
        self.query(self.guest,0,q="' OR 1=1 --")
        self.query(self.guest,0,kind='wiki',tag='лаб')
        self.query(self.guest,0,kind='publication',language='c')
        self.query(self.guest,1,repo=rp['id'])
        self.query(self.guest,4,**{'from':'2020-01-01','to':'2099-12-31'})
        self.query(self.guest,0,**{'from':'2000-01-01','to':'2000-01-01'})
        for opts in ({'q':'x'*121},{'tag':'x'*33},{'q':'x\nx'},{'kind':'wrong'},{'sort':'bad'},{'from':'bad'},{'from':'2026-01-02','to':'2026-01-01'}):
            self.query(self.guest,status=400,**opts)
        result=self.query(self.guest,1,q='<script>')
        self.assertIn('Измерение &lt;script&gt;',result)
        self.assertNotIn('<script>',result)
        self.assertIn('1 результатов',self.get(self.guest,'/research?tag='+urlencode({'tag':'ЛАБ'}).split('=')[1]))
        self.assertIn('1 результатов',self.get(self.guest,'/research?tab=snippets&language=c&q=SQLite'))
        self.get(self.guest,'/research?q='+'z'*121,400)
        self.get(self.guest,'/research?tab=snippets&q='+'z'*121,400)

    def test_pagination_deterministic_order_and_counts(self):
        for i in range(25):
            self.snippet(f'Indexed {i:02d}',code='pagination marker')
        self.snippet('Private excluded','personal',code='pagination marker')
        first=self.query(self.guest,25,q='pagination marker',sort='title',page=1)
        second=self.query(self.guest,25,q='pagination marker',sort='title',page=2)
        self.assertIn('Indexed 00',first);self.assertIn('Indexed 19',first)
        self.assertNotIn('Indexed 20',first);self.assertNotIn('Indexed 19',second)
        self.assertIn('Indexed 20',second);self.assertIn('Indexed 24',second)
        self.assertNotIn('Private excluded',first+second)
        self.assertIn('sort=title',first);self.assertIn('page=2',first)
        self.query(self.guest,25,q='pagination marker',sort='title',page=3)
        self.query(self.alice,26,q='pagination marker',scope='accessible')

    def test_hidden_and_admin_do_not_expand_scope(self):
        repo=self.repo('hidden-repo')
        wiki=self.wiki(repo,'Hidden repo page')
        _,work=self.material('Hidden repo research',scope='repository',repo_id=repo['id'])
        snip=self.snippet('Hidden repo sample','repository',repo['id'])
        _,moderated=self.material('Moderated article')
        modsnip=self.snippet('Moderated snippet')
        self.member(repo,'contributor')
        self.query(self.guest,5,q='needle')
        with self.app.storage.connect() as db:
            db.execute('UPDATE repositories SET hidden=1 WHERE id=?',(repo['id'],))
            db.execute('UPDATE research_publications SET hidden=1 WHERE id=?',(int(moderated.rsplit('/',1)[1]),))
            db.execute('UPDATE research_snippets SET hidden=1 WHERE id=?',(int(modsnip.rsplit('/',1)[1]),))
        for client,scope in ((self.guest,'public'),(self.bob,'accessible'),(self.admin,'accessible')):
            self.query(client,0,q='needle',scope=scope)
            for target in (wiki,work,snip,moderated,modsnip):self.get(client,target,404)
        self.query(self.alice,3,q='needle',scope='accessible')
        self.query(self.alice,0,q='needle',scope='public')

    def test_context_links_and_no_javascript(self):
        repo=self.repo('navigation')
        wiki=self.wiki(repo,'Navigation page')
        _,work=self.material('Navigation paper',scope='repository',repo_id=repo['id'])
        self.snippet('Navigation sample')
        profile=self.get(self.guest,'/u/alice')
        self.assertIn('Материалы автора',profile);self.assertIn('author=alice',profile)
        for path in ('/repo/alice/navigation',wiki):
            html=self.get(self.guest,path)
            self.assertIn('Материалы репозитория',html)
            self.assertIn(f'repo={repo["id"]}',html)
        thread=self.post(self.alice,'/community/thread',{'title':'Navigation thread','category':'research','body':'Test'})
        self.assertIn('Исследования автора',self.get(self.guest,thread))
        result=self.query(self.guest,2,repo=repo['id'])
        for path in (wiki,work): self.assertIn('href="'+path+'"',result)
        self.assertIn('aria-label="Разделы Research Workspace"',result)
        self.assertIn('aria-current=page',result)
        self.assertIn('class="search-workspace-form"',result)
        self.assertNotIn('<script',result)
        self.assertIn('href="/static/style.css"',result)

    def test_stopped_backup_restore_and_version(self):
        repo=self.repo('restore-lab')
        head=self.app.git.head(repo['storage_id'])
        readme=self.app.git.read_at(repo['storage_id'],'README.md',head)
        _,work=self.material('Restored publication',scope='repository',repo_id=repo['id'])
        wiki=self.wiki(repo,'Restored Wiki')
        note=self.note('Restored note')
        self.post(self.bob,work+'/revision/1/review',{'observations':'Verified locally','limitations':'One sample','recommendation':'Repeat'})
        self.post(self.alice,'/research/collection',{'kind':'wiki','item':1,'enabled':'yes'})
        self.query(self.alice,3,q='needle',scope='accessible')
        # Нет открытых соединений, рабочая копия не изменяется.
        copy=Path(self.temp.name)/'backup';shutil.copytree(self.root,copy)
        restored=Application(copy)
        self.assertEqual(restored.git.head(repo['storage_id']),head)
        self.assertEqual(restored.git.read_at(repo['storage_id'],'README.md',head),readme)
        with restored.storage.connect() as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
            user=db.execute('SELECT * FROM users WHERE username=?',('alice',)).fetchone()
            rows,total,_,_,_=search.listing(db,Context(user=user),{'scope':['accessible'],'q':['needle']})
            self.assertEqual(total,3)
            self.assertEqual({row['kind'] for row in rows},{'wiki','publication','note'})
        copy_alice=Client(restored);copy_alice.cookie=self.alice.cookie
        self.assertIn('Verified locally',self.get(copy_alice,work+'/revision/1/discussion'))
        self.assertIn('Restored Wiki',self.get(copy_alice,'/research?tab=bookmarks'))
        self.assertIn('Restored note',self.get(copy_alice,note))
        self.assertIn('Restored Wiki',self.get(copy_alice,wiki))
        self.assertEqual(Path('VERSION').read_text().strip(),__version__)
        self.assertIn(__version__,self.get(copy_alice,'/status'))
