import hashlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from darckhub import research_schema
from darckhub.app import Application
from darckhub.storage import Storage
from test_app import Client
import test_workspace as workspace_tests

NOW=1767268800


class ReproducibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app);self.bob=Client(self.app);self.carol=Client(self.app);self.guest=Client(self.app)
        for client,name in ((self.alice,'alice'),(self.bob,'bob'),(self.carol,'carol')):
            self.assertEqual(client.register(name)['status'],200)
        with self.app.storage.connect() as db:
            self.a,self.b,self.c=[db.execute('SELECT id FROM users WHERE username=?',(n,)).fetchone()[0] for n in ('alice','bob','carol')]
            db.execute('UPDATE users SET admin=1 WHERE id=?',(self.c,))

    def tearDown(self):
        self.temp.cleanup()

    def request(self,client,path,status=200,method='GET',form=None,**kwargs):
        res=client.request(path,method,form,**kwargs)
        self.assertEqual(res['status'],status,res['body'][:1700])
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

    def member(self,repo,role,who=None):
        with self.app.storage.connect() as db:
            db.execute('INSERT OR REPLACE INTO repo_members VALUES (?,?,?,?)',(repo['id'],who or self.b,role,NOW))

    def draft(self,client=None,**changes):
        client=client or self.alice
        form={'title':'Reproducible test','kind':'experiment','category':'data','scope':'public','repo_id':''}
        form.update(changes)
        path=self.post(client,'/research/new',form)
        return path,'/research/work/'+path.rsplit('/',1)[1]

    def save(self,client,path,version=1,base=0,**changes):
        form={'version':version,'base_revision':base,'title':'Reproducible test','kind':'experiment','category':'data',
              'body':'# Method\nReproduce locally.','tags':'sqlite, test','license':'CC BY 4.0','abstract':'Local experiment'}
        form.update(changes)
        return self.post(client,path+'/save',form)

    def publish(self,client,path,version=2,base=0,status=303):
        return self.post(client,path+'/publish',{'version':version,'base_revision':base,'confirm':'yes'},status)

    def meta(self,client,path,action,version,base=0,status=303,**fields):
        return self.post(client,path+'/metadata/'+action,{'version':version,'base_revision':base,**fields},status)

    def manifest(self,client,work,revision=1):
        res=self.request(client,work+f'/revision/{revision}/export')
        self.assertEqual(res['headers']['Content-Type'],'application/json; charset=utf-8')
        self.assertIn('attachment;',res['headers']['Content-Disposition'])
        self.assertEqual(res['headers']['X-Content-Type-Options'],'nosniff')
        return json.loads(res['body'])

    def item(self,path):
        return int(path.rsplit('/',1)[1])

    def published(self,client=None,**changes):
        client=client or self.alice
        draft,work=self.draft(client,**changes)
        self.save(client,draft,title=changes.get('title','Reproducible test'))
        self.publish(client,work)
        return draft,work

    def test_metadata_snapshot_export_and_sha(self):
        repo=self.repo('example')
        sid=repo['storage_id'];oid=self.app.git.head(sid)
        code=self.app.git.read_at(sid,'README.md',oid)
        sha=hashlib.sha256(code.encode()).hexdigest()
        draft,work=self.draft()
        self.save(self.alice,draft)
        meta=draft+'/metadata'
        self.assertIn('Паспорт эксперимента',self.get(self.alice,meta))
        self.get(self.bob,meta,404);self.get(self.guest,meta,404)
        self.meta(self.alice,draft,'experiment',2,question='Как работает SQLite?',hypothesis='Гипотеза <script>',method='1. Запустить локальный тест',environment='Python 3',expected_result='42',observed_result='42',limitations='Один пример',results='| Показываем | Число |\n| --- | --- |\n| Example | 42 |')
        self.meta(self.alice,draft,'source-add',3,title='Reference <b>',author='Example authors',url='https://example.org/doc',accessed_on='2026-12-05',license='CC BY')
        self.meta(self.alice,draft,'git-add',4,repo_id=repo['id'],commit_oid=oid,file_path='README.md')
        meta_html=self.get(self.alice,meta)
        self.assertIn('Reference &lt;b&gt;',meta_html);self.assertIn(sha,meta_html)
        self.assertIn('Версия черновика: 5',meta_html)
        # Изменение метаданных инвалидирует старые формы текста/публикации.
        self.publish(self.alice,work,version=2,status=409)
        self.get(self.guest,work,404)
        self.publish(self.alice,work,version=5)
        html=self.get(self.guest,work)
        self.assertIn('Гипотеза &lt;script&gt;',html)
        self.assertNotIn('<script>',html);self.assertIn('<table>',html)
        self.assertIn('Reference &lt;b&gt;',html);self.assertIn(sha,html)
        link=f'/repo/alice/example/snapshot/{oid}?file=README.md'
        self.assertIn(link,html)
        self.assertIn('Новый репозиторий',self.get(self.guest,link))
        data=self.manifest(self.guest,work)
        self.assertEqual(data['experiment']['observed_result'],'42')
        self.assertEqual(data['sources'][0]['title'],'Reference <b>')
        self.assertEqual(data['git_artifacts'][0]['sha256'],sha)
        self.assertEqual(data['body_sha256'],hashlib.sha256(data['body'].encode()).hexdigest())
        self.assertEqual(self.app.git.head(sid),oid)
        self.post(self.alice,work+'/edit',{'revision':1})
        copy=self.get(self.alice,meta)
        self.assertIn('Reference &lt;b&gt;',copy)
        self.assertIn(sha,copy)
        with self.app.storage.connect() as db:
            source_id=db.execute('SELECT id FROM research_draft_sources WHERE publication_id=?',(self.item(work),)).fetchone()[0]
        self.meta(self.alice,draft,'experiment',1,base=1,question='Новое измерение',observed_result='43')
        self.meta(self.alice,draft,'source-remove',2,base=1,item=source_id)
        self.assertEqual(self.manifest(self.guest,work)['experiment']['observed_result'],'42')
        self.publish(self.alice,work,version=3,base=1)
        self.assertEqual(self.manifest(self.guest,work,2)['experiment']['observed_result'],'43')
        self.assertEqual(self.manifest(self.guest,work,2)['sources'],[])
        self.assertEqual(self.manifest(self.guest,work,1),data)
        diff=self.get(self.guest,work+'/compare?from=1&to=2')
        self.assertIn('Наблюдаемый результат',diff);self.assertIn('Reference &lt;b&gt;',diff)
        with self.app.storage.connect() as db:
            for table,field in (('research_experiments','hypothesis'),('research_sources','title'),('research_git_links','file_path')):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(f"UPDATE {table} SET {field}='bad'")

    def test_metadata_validation_and_cross_draft(self):
        draft,work=self.draft()
        other,_=self.draft(self.bob,title='Other')
        self.meta(self.bob,other,'source-add',1,title='Bob source')
        with self.app.storage.connect() as db:
            source_id=db.execute('SELECT id FROM research_draft_sources').fetchone()[0]
        self.meta(self.alice,draft,'source-remove',1,item=source_id,status=404)
        self.meta(self.bob,draft,'experiment',1,status=404,question='Bad')
        self.meta(self.alice,draft,'experiment',1,status=400,question='x'*4001)
        self.meta(self.alice,draft,'experiment',1,status=400,question='bad\x00')
        self.meta(self.alice,draft,'source-add',1,status=400,title='Bad',url='javascript:alert(1)')
        self.meta(self.alice,draft,'source-add',1,status=400,title='Bad',url='https://user@host.example')
        self.meta(self.alice,draft,'source-add',1,status=400,title='Bad',accessed_on='2026-02-31')
        repo=self.repo('git-check')
        oid=self.app.git.head(repo['storage_id'])
        self.meta(self.alice,draft,'git-add',1,status=400,repo_id=repo['id'],commit_oid=oid[:8])
        self.meta(self.alice,draft,'git-add',1,status=400,repo_id=repo['id'],commit_oid=oid,file_path='../x')
        self.meta(self.alice,draft,'git-add',1,status=404,repo_id=repo['id'],commit_oid=oid,file_path='not-found.txt')
        self.request(self.alice,draft+'/metadata/source-add',403,'POST',{'version':1,'base_revision':0,'title':'Bad'},use_csrf=False)
        self.meta(self.alice,draft,'source-add',1,title='Good')
        self.meta(self.alice,draft,'source-add',1,status=409,title='Stale')
        self.assertIn('Версия черновика: 2',self.get(self.alice,draft+'/metadata'))

    def test_git_audience_and_revocation(self):
        public=self.repo('formerly-public')
        private=self.repo('private-artifact','private')
        self.member(private,'reader')
        oid=self.app.git.head(private['storage_id'])
        public_oid=self.app.git.head(public['storage_id'])
        draft,work=self.draft()
        self.meta(self.alice,draft,'git-add',1,repo_id=private['id'],commit_oid=oid,status=404)
        self.assertNotIn('private-artifact',self.get(self.alice,draft+'/metadata'))
        self.save(self.alice,draft)
        self.meta(self.alice,draft,'git-add',2,repo_id=public['id'],commit_oid=public_oid)
        self.publish(self.alice,work,version=3)
        self.assertIn('formerly-public',self.get(self.guest,work))
        with self.app.storage.connect() as db:
            db.execute('UPDATE repositories SET visibility=\'private\' WHERE id=?',(public['id'],))
        for client in (self.guest,self.bob,self.alice,self.carol):
            html=self.get(client,work)
            self.assertNotIn(public_oid,html)
            self.assertNotIn('formerly-public',html)
            self.assertEqual(self.manifest(client,work)['git_artifacts'],[])
        self.post(self.alice,work+'/edit',{'revision':1})
        self.assertIn('Недоступная связь',self.get(self.alice,draft+'/metadata'))
        self.publish(self.alice,work,version=1,base=1,status=409)
        with self.app.storage.connect() as db:
            link_id=db.execute('SELECT id FROM research_draft_git_links WHERE publication_id=?',(self.item(work),)).fetchone()[0]
        self.meta(self.alice,draft,'git-remove',1,base=1,item=link_id)
        self.publish(self.alice,work,version=2,base=1)
        # Личная работа может ссылаться на доступный закрытый репозиторий,
        # но отозванное право скрывает ссылку даже от автора работы.
        personal,personal_work=self.draft(self.bob,scope='personal')
        self.save(self.bob,personal)
        self.meta(self.bob,personal,'git-add',2,repo_id=private['id'],commit_oid=oid,file_path='README.md')
        self.publish(self.bob,personal_work,version=3)
        self.assertEqual(len(self.manifest(self.bob,personal_work)['git_artifacts']),1)
        self.get(self.guest,personal_work+'/revision/1/export',404)
        self.get(self.carol,personal_work+'/revision/1/export',404)
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(private['id'],self.b))
        self.assertEqual(self.manifest(self.bob,personal_work)['git_artifacts'],[])
        self.assertNotIn(oid,self.get(self.bob,personal_work))
        # Репозиторный материал может сослаться на свой приватный проект,
        # но не на чужой приватный проект с иным составом читателей.
        bound,bound_work=self.draft(scope='repository',repo_id=private['id'])
        self.save(self.alice,bound)
        self.meta(self.alice,bound,'git-add',2,repo_id=public['id'],commit_oid=public_oid,status=404)
        self.meta(self.alice,bound,'git-add',2,repo_id=private['id'],commit_oid=oid)
        self.publish(self.alice,bound_work,version=3)
        self.assertEqual(len(self.manifest(self.alice,bound_work)['git_artifacts']),1)
        self.get(self.guest,bound_work,404)

    def test_git_artifact_unreachable_and_failed_publication_rollback(self):
        repo=self.repo('artifacts')
        sid=repo['storage_id'];head=self.app.git.head(sid)
        branch=self.app.git.create_ref(sid,'branch','temporary','refs/heads/main')
        self.app.git.commit_file(sid,'alice','results.txt','42','Temporary results',expected_head=head,ref=branch)
        oid=self.app.git.head(sid,branch)
        draft,work=self.draft()
        self.save(self.alice,draft)
        self.meta(self.alice,draft,'git-add',2,repo_id=repo['id'],commit_oid=oid,file_path='results.txt')
        self.app.git.run(self.app.git.folder(sid),'update-ref','-d',branch)
        self.publish(self.alice,work,version=3,status=409)
        self.get(self.guest,work,404)
        self.assertIn('Недоступная связь',self.get(self.alice,draft+'/metadata'))
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_revisions').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM research_draft_git_links').fetchone()[0],1)

    def test_parallel_metadata_and_text_save(self):
        draft,work=self.draft()
        def issue(action):
            client=Client(self.app);client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
            if action=='source':
                path=draft+'/metadata/source-add'
                fields={'version':1,'base_revision':0,'title':'Source'}
            else:
                path=draft+'/save'
                fields={'version':1,'base_revision':0,'title':'Text change','kind':'experiment','category':'data','body':'Text'}
            return client.request(path,'POST',fields)['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(issue,('source','text'))),[303,409])
        self.assertIn('Версия черновика: 2',self.get(self.alice,draft))

    def test_comments_reviews_revision_isolation_and_closure(self):
        draft,work=self.published()
        v1=work+'/revision/1'
        disc=v1+'/discussion'
        self.assertIn('Комментарии · 0',self.get(self.guest,disc))
        self.post(self.bob,v1+'/comment',{'body':'**Result** <script>'})
        self.post(self.bob,v1+'/review',{'observations':'Observation','limitations':'Limited','recommendation':'Reproduce locally'})
        self.post(self.bob,v1+'/review',{'observations':'Duplicate','recommendation':'bad'},409)
        self.post(self.alice,v1+'/review',{'observations':'Self-review','recommendation':'bad'},403)
        self.post(self.bob,v1+'/discussion',{'version':0,'closed':1},404)
        html=self.get(self.guest,disc)
        self.assertIn('<strong>Result</strong> &lt;script&gt;',html)
        self.assertIn('Observation',html);self.assertIn('Технические рецензии · 1',html)
        self.post(self.alice,v1+'/discussion',{'version':0,'closed':1})
        self.post(self.bob,v1+'/comment',{'body':'Closed'},409)
        self.post(self.carol,v1+'/review',{'observations':'Closed','recommendation':'Closed'},409)
        self.assertIn('Закрыто',self.get(self.guest,disc))
        self.post(self.alice,v1+'/discussion',{'version':0,'closed':0},409)
        self.post(self.alice,v1+'/discussion',{'version':1,'closed':0})
        self.post(self.bob,v1+'/comment',{'body':'Reopened'})
        self.post(self.alice,work+'/edit',{'revision':1})
        self.publish(self.alice,work,version=1,base=1)
        v2=work+'/revision/2'
        html=self.get(self.guest,v2+'/discussion')
        self.assertIn('Комментарии · 0',html);self.assertIn('Технические рецензии · 0',html)
        self.assertNotIn('Observation',html)
        self.assertIn('Observation',self.get(self.guest,disc))
        self.post(self.bob,v2+'/review',{'observations':'New review','recommendation':'Check again'})
        with self.app.storage.connect() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE research_reviews SET observations='tampered'")
        self.post(self.alice,work+'/archive',{'revision':2,'confirm':'yes'})
        self.get(self.guest,disc,404);self.get(self.bob,disc,404)
        self.assertIn('Observation',self.get(self.alice,disc))
        self.post(self.alice,v2+'/comment',{'body':'Archived'},409)
        self.get(self.guest,v2+'/export',404)

    def test_private_feedback_and_revocation(self):
        repo=self.repo('private-feedback','private')
        self.member(repo,'contributor')
        draft,work=self.published(scope='repository',repo_id=repo['id'])
        v1=work+'/revision/1'
        self.post(self.bob,v1+'/comment',{'body':'Private comment secret'})
        self.post(self.bob,v1+'/review',{'observations':'Private review secret','recommendation':'Private result'})
        self.assertIn('Private comment secret',self.get(self.alice,v1+'/discussion'))
        self.post(self.bob,v1+'/report',{'reason':'Private report'},404)
        self.get(self.guest,v1+'/discussion',404)
        self.get(self.carol,v1+'/discussion',404)
        self.assertNotIn('Private comment secret',self.get(self.carol,'/research/moderation'))
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(repo['id'],self.b))
        self.get(self.bob,v1+'/discussion',404)
        self.post(self.bob,v1+'/comment',{'body':'After revoke'},404)
        self.get(self.bob,v1+'/export',404)

    def test_moderation_public_comment_article_and_audit(self):
        draft,work=self.published(title='Moderated work')
        v1=work+'/revision/1'
        self.post(self.bob,v1+'/comment',{'body':'Comment under review'})
        with self.app.storage.connect() as db:
            comment_id=db.execute('SELECT id FROM research_comments').fetchone()[0]
        self.post(self.alice,v1+'/report',{'comment_id':comment_id,'reason':'Check comment'})
        self.post(self.alice,v1+'/report',{'comment_id':comment_id,'reason':'Duplicate'})
        self.get(self.bob,'/research/moderation',403)
        self.assertIn('Check comment',self.get(self.carol,'/research/moderation'))
        with self.app.storage.connect() as db:
            report_id=db.execute('SELECT id FROM research_reports').fetchone()[0]
            self.assertEqual(db.execute('SELECT count(*) FROM research_reports').fetchone()[0],1)
        self.post(self.bob,'/research/moderation/hide',{'report_id':report_id,'reason':'Not admin'},403)
        self.post(self.carol,'/research/moderation/hide',{'report_id':report_id,'reason':'Confirmed violation'})
        self.assertNotIn('Comment under review',self.get(self.guest,v1+'/discussion'))
        self.assertIn('Комментарии · 0',self.get(self.guest,v1+'/discussion'))
        self.assertIn('Comment under review',self.get(self.carol,'/research/moderation?tab=hidden'))
        self.post(self.carol,'/research/moderation/restore',{'publication_id':self.item(work),'comment_id':comment_id,'reason':'Restored after review'})
        self.assertIn('Comment under review',self.get(self.guest,v1+'/discussion'))
        self.post(self.bob,v1+'/report',{'reason':'Check publication'})
        with self.app.storage.connect() as db:
            report_id=db.execute('SELECT id FROM research_reports WHERE resolved=0').fetchone()[0]
        self.post(self.carol,'/research/moderation/hide',{'report_id':report_id,'reason':'Publication violation'})
        for suffix in ('','/history','/revision/1','/revision/1/discussion','/revision/1/download','/revision/1/export'):
            for client in (self.guest,self.bob,self.alice,self.carol):
                self.get(client,work+suffix,404)
        self.assertIn('Moderated work',self.get(self.carol,'/research/moderation?tab=hidden'))
        self.assertNotIn('Moderated work',self.get(self.guest,'/research'))
        self.post(self.carol,'/research/moderation/restore',{'publication_id':self.item(work),'reason':'Publication restored'})
        self.assertIn('Moderated work',self.get(self.guest,work))
        audit=self.get(self.carol,'/research/moderation?tab=audit')
        for reason in ('Publication restored','Publication violation','Restored after review','Confirmed violation'):
            self.assertIn(reason,audit)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_revisions').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM research_moderation').fetchone()[0],4)

    def test_report_revision_mismatch_and_queue_visibility(self):
        draft,work=self.published()
        v1=work+'/revision/1'
        self.post(self.bob,v1+'/comment',{'body':'First comment'})
        with self.app.storage.connect() as db:
            comment_id=db.execute('SELECT id FROM research_comments').fetchone()[0]
        self.post(self.alice,work+'/edit',{'revision':1})
        self.publish(self.alice,work,version=1,base=1)
        v2=work+'/revision/2'
        self.post(self.bob,v2+'/report',{'comment_id':comment_id,'reason':'Wrong revision'},404)
        _,other=self.published(title='Other article')
        self.post(self.bob,other+'/revision/1/report',{'comment_id':comment_id,'reason':'Wrong article'},404)
        self.post(self.bob,v1+'/report',{'reason':'Old version report'})
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT reported_revision FROM research_reports').fetchone()[0],1)
            report_id=db.execute('SELECT id FROM research_reports').fetchone()[0]
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO research_reports(reporter_id,publication_id,comment_id,reason,created_at,reported_revision) VALUES (?,?,?,?,?,?)',
                           (self.a,self.item(work),comment_id,'Wrong',NOW,2))
        self.assertIn('r1 · Жалоба',self.get(self.carol,'/research/moderation'))
        self.post(self.carol,'/research/moderation/resolve',{'report_id':report_id,'reason':'Not a violation'})
        self.assertIn('Not a violation',self.get(self.carol,'/research/moderation?tab=audit'))
        self.get(self.guest,work)
        # Публикация через открытый репозиторий перестала быть публичной —
        # жалоба исчезает, а прямое решение по её ID запрещено.
        repo=self.repo('queue-repo')
        _,bound=self.published(scope='repository',repo_id=repo['id'],title='Queue target')
        self.post(self.bob,bound+'/revision/1/report',{'reason':'Queue private transition'})
        with self.app.storage.connect() as db:
            report_id=db.execute('SELECT id FROM research_reports WHERE resolved=0').fetchone()[0]
            db.execute('UPDATE repositories SET visibility=\'private\' WHERE id=?',(repo['id'],))
        html=self.get(self.carol,'/research/moderation')
        self.assertNotIn('Queue private transition',html);self.assertNotIn('Queue target',html)
        self.post(self.carol,'/research/moderation/hide',{'report_id':report_id,'reason':'Not accessible'},404)

    def test_feedback_validation_and_rate_limits(self):
        _,work=self.published()
        v1=work+'/revision/1'
        self.post(self.bob,v1+'/comment',{'body':''},400)
        self.post(self.bob,v1+'/comment',{'body':'x'*6001},400)
        self.post(self.bob,v1+'/review',{'observations':'x','recommendation':''},400)
        self.request(self.bob,v1+'/comment',403,'POST',{'body':'CSRF'},use_csrf=False)
        self.request(self.bob,v1+'/report',403,'POST',{'reason':'CSRF'},use_csrf=False)
        for n in range(20):
            self.post(self.bob,v1+'/comment',{'body':'Comment '+str(n)})
        self.post(self.bob,v1+'/comment',{'body':'Rate limit'},429)
        self.post(self.alice,v1+'/comment',{'body':'Another user'})
        first=self.get(self.guest,v1+'/discussion')
        second=self.get(self.guest,v1+'/discussion?comments_page=2')
        self.assertIn('Комментарии · 21',first)
        self.assertIn('Comment 0',second)
        self.assertNotIn('Comment 19',second)


class ReproducibilityMigrationTests(unittest.TestCase):
    def test_v2_additive_migration_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'v2'
            sid,head=workspace_tests.WorkspaceMigrationTests().v1(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                db.execute('PRAGMA foreign_keys=ON')
                db.executescript(research_schema.MIGRATION_2+'\nPRAGMA user_version=2;')
                db.execute("INSERT INTO research_sources(publication_id,revision,title,author,url) VALUES(2,1,'Retained source','Legacy','https://example.org')")
                db.execute("INSERT INTO research_git_links(publication_id,revision,repo_id,commit_oid,file_path) VALUES(2,1,1,?,?)",(head,'README.md'))
                comment=db.execute("INSERT INTO research_comments(publication_id,revision,author_id,body,created_at) VALUES(2,1,1,'Retained comment',?)",(NOW,)).lastrowid
                db.execute("INSERT INTO research_reports(reporter_id,publication_id,comment_id,reason,created_at) VALUES(1,2,?,'Retained report',?)",(comment,NOW))
                db.execute("INSERT INTO research_reviews(publication_id,revision,author_id,observations,recommendation,created_at) VALUES(2,1,1,'Retained review','Legacy',?)",(NOW,))
            with patch.object(research_schema,'MIGRATION_3',research_schema.MIGRATION_3+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2)
                self.assertNotIn('sha256',[x[1] for x in db.execute('PRAGMA table_info(research_git_links)')])
                self.assertNotIn('reported_revision',[x[1] for x in db.execute('PRAGMA table_info(research_reports)')])
            app=Application(root)
            self.assertEqual(app.git.head(sid),head)
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertEqual(db.execute('SELECT title FROM research_sources').fetchone()[0],'Retained source')
                self.assertEqual(tuple(db.execute('SELECT commit_oid,sha256 FROM research_git_links').fetchone()),(head,''))
                self.assertEqual(db.execute('SELECT body FROM research_comments').fetchone()[0],'Retained comment')
                self.assertEqual(tuple(db.execute('SELECT reason,reported_revision FROM research_reports').fetchone()),('Retained report',1))
                self.assertEqual(db.execute('SELECT observations FROM research_reviews').fetchone()[0],'Retained review')
                self.assertEqual(db.execute('SELECT title FROM research_notes').fetchone()[0],'Retained note')
                self.assertEqual(db.execute('SELECT title FROM research_revisions WHERE publication_id=2').fetchone()[0],'Retained publication')
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            Application(root)
            with app.storage.connect() as db:
                db.execute('DROP TRIGGER research_review_immutable')
            with self.assertRaises(sqlite3.DatabaseError):Storage(root)
