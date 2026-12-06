"""Приёмка личного кабинета, JSON API и диагностики, без публикации кода."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from darckhub import developer, discovery, research_schema
from darckhub.account_security import MIGRATION_4
from darckhub.app import Application
from darckhub.doctor import diagnose
from darckhub.storage import Storage
from test_app import Client
import test_workspace


class DeveloperTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=Application(self.root)
        self.alice,self.bob,self.guest=(Client(self.app) for _ in range(3))
        self.alice.register('alice')
        self.bob.register('bob')
        self.assertEqual(self.alice.create_repo('sample','private','project')['status'],303)
        self.assertEqual(self.alice.create_repo('open-docs','public','project')['status'],303)
        self.path='/repo/alice/sample'
        self.api='/api/v1/project/alice/sample'
        with self.app.storage.connect() as db:
            self.sid=db.execute("SELECT storage_id FROM repositories WHERE name='sample'").fetchone()[0]

    def tearDown(self):
        self.temp.cleanup()

    def manifest(self,client=None,path=None,status=200):
        result=(client or self.alice).request(path or self.api)
        self.assertEqual(result['status'],status)
        self.assertEqual(result['headers']['Content-Type'],'application/json; charset=utf-8')
        self.assertEqual(result['headers']['Cache-Control'],'no-store')
        self.assertEqual(result['headers']['X-Content-Type-Options'],'nosniff')
        self.assertNotIn('Access-Control-Allow-Origin',result['headers'])
        self.assertNotIn('Set-Cookie',result['headers'])
        return json.loads(result['body'])

    def save(self,client=None,status=303,**changes):
        form={'revision':'0','head':self.app.git.head(self.sid),'label':'v1.2.3','notes':'Private notes <script>','operation':'save','check_review':'1'}
        form.update(changes)
        result=(client or self.alice).request(self.path+'/developer','POST',form)
        self.assertEqual(result['status'],status)
        return result

    def add_file(self,name,content='Example'):
        head=self.app.git.head(self.sid)
        self.app.git.commit_file(self.sid,'alice',name,content,'Documentation update',expected_head=head)

    def test_owner_only_on_public_private_hidden_and_api(self):
        self.save(notes='author-only-notes')
        self.assertIn('author-only-notes',self.alice.request(self.path+'/developer')['body'])
        self.assertEqual(self.manifest(self.guest,status=401),{'error':'401'})
        self.assertEqual(self.guest.request(self.path+'/developer')['headers']['Location'],'/login')
        for role in ('reader','contributor'):
            self.assertEqual(self.alice.request(self.path+'/member-set','POST',{'username':'bob','role':role})['status'],303)
            self.assertEqual(self.bob.request(self.path)['status'],200)
            self.assertEqual(self.bob.request(self.path+'/developer')['status'],404)
            self.assertEqual(self.manifest(self.bob,status=404),{'error':'404'})
            self.save(client=self.bob,status=404)
        public='/api/v1/project/alice/open-docs'
        self.assertEqual(self.manifest(self.bob,public,status=404),{'error':'404'})
        self.assertEqual(self.bob.request('/repo/alice/open-docs/developer')['status'],404)
        self.assertNotIn('Подготовка релиза',self.bob.request('/repo/alice/open-docs')['body'])
        with self.app.storage.connect() as db:
            db.execute("UPDATE users SET admin=1 WHERE username='bob'")
        self.assertEqual(self.manifest(self.bob,public,status=404),{'error':'404'})
        self.assertEqual(self.manifest(self.bob,'/api/v1/project/alice/missing',status=404),{'error':'404'})
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET hidden=1 WHERE name='sample'")
        self.assertEqual(self.manifest(status=404),{'error':'404'})
        self.assertEqual(self.alice.request(self.path+'/developer')['status'],404)
        self.save(status=404)

    def test_manifest_allowlist_and_http_contract(self):
        self.save(notes='private-text-should-not-leak')
        payload=self.manifest()
        self.assertEqual(set(payload),{'schema','project','main_commit','documents','draft','checklist','local_only'})
        self.assertEqual(set(payload['project']),{'owner','name','language','visibility'})
        self.assertEqual(set(payload['draft']),{'label','revision','commit'})
        self.assertNotIn('private-text-should-not-leak',json.dumps(payload))
        self.assertEqual(payload['schema'],'darckhub.project-readiness.v1')
        self.assertTrue(payload['local_only'])
        self.assertEqual(self.manifest(path=self.api+'?q=x',status=400),{'error':'400'})
        self.assertEqual(self.manifest(path='/api/v1/projects',status=404),{'error':'404'})
        self.assertEqual(self.manifest(path='/api/v2/project/alice/sample',status=404),{'error':'404'})
        for method in ('POST','PUT','DELETE','HEAD'):
            result=self.alice.request(self.api,method)
            self.assertEqual(result['status'],405)
            self.assertEqual(result['headers']['Allow'],'GET')
            self.assertEqual(json.loads(result['body']),{'error':'405'})
        result=self.alice.request(self.api,host='example.test')
        self.assertEqual(result['status'],400)
        self.assertEqual(json.loads(result['body']),{'error':'400'})
        self.assertEqual(self.alice.request('/logout','POST')['status'],303)
        self.assertEqual(self.manifest(status=401),{'error':'401'})

    def test_draft_completion_documents_and_no_git_changes(self):
        self.add_file('LICENSE.md')
        self.add_file('CHANGELOG.md')
        refs=self.app.git.refs(self.sid)
        head=self.app.git.head(self.sid)
        self.assertEqual(self.manifest()['documents'],{'readme':True,'license':True,'changelog':True})
        self.assertEqual(self.manifest()['checklist']['state'],'not_started')
        self.save(check_tests='1',check_docs='1',check_license='1')
        data=self.manifest()
        self.assertEqual(data['checklist'],{'state':'checklist_complete','completed':4,'total':4})
        self.assertEqual(data['draft']['commit'],head)
        self.assertEqual(data['draft']['revision'],1)
        page=self.alice.request(self.path+'/developer')['body']
        self.assertIn('&lt;script&gt;',page)
        self.assertNotIn('<script>',page)
        self.assertIn('Чек-лист заполнен',page)
        self.assertEqual(self.app.git.refs(self.sid),refs)
        self.assertEqual(self.app.git.head(self.sid),head)
        self.alice.app=Application(self.root)
        self.assertEqual(self.manifest()['draft']['revision'],1)
        self.assertNotIn('Private notes',self.alice.request(self.path)['body'])

    def test_head_change_stale_review_and_deliberate_refresh(self):
        head=self.app.git.head(self.sid)
        self.save(check_tests='1',notes='keep notes')
        self.add_file('docs/LICENSE.md')
        actual=self.app.git.head(self.sid)
        self.assertNotEqual(actual,head)
        m=self.manifest()
        self.assertFalse(m['documents']['license'])
        self.assertEqual(m['checklist']['state'],'stale')
        self.assertEqual(m['draft']['commit'],head)
        self.assertIn('Обновить ревизию и сбросить отметки',self.alice.request(self.path+'/developer')['body'])
        self.save(status=409,revision='1',head=head)
        self.save(status=409,revision='1')
        self.save(operation='refresh',revision='1')
        m=self.manifest()
        self.assertEqual(m['draft']['revision'],2)
        self.assertEqual(m['draft']['commit'],actual)
        self.assertEqual(m['checklist']['completed'],0)
        self.assertIn('keep notes',self.alice.request(self.path+'/developer')['body'])
        self.save(status=409,operation='refresh',revision='2')

    def test_invalid_inputs_csrf_and_stale_revision(self):
        for changes in ({'label':'../test'},{'label':'01.2.3'},{'label':'a'*33},{'notes':'x'*2001},
                        {'notes':'bad\x00'},{'head':'not-sha'},{'revision':'-1'},{'operation':'publish'},
                        {'check_review':'yes'}):
            self.save(status=400,**changes)
            self.assertIsNone(self.manifest()['draft'])
        form={'revision':'0','head':self.app.git.head(self.sid),'operation':'save','label':'v1.2.3'}
        result=self.alice.request(self.path+'/developer','POST',form,use_csrf=False)
        self.assertEqual(result['status'],403)
        self.save()
        self.save(status=409,notes='stale writer')
        self.save(revision='1',notes='updated')
        self.assertEqual(self.manifest()['draft']['revision'],2)
        self.assertIn('updated',self.alice.request(self.path+'/developer')['body'])

    def test_parallel_saves_only_one_wins(self):
        head=self.app.git.head(self.sid)
        def save(note):
            client=Client(self.app)
            client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
            form={'revision':'0','head':head,'operation':'save','label':'1.2.3-rc.1','notes':note}
            return client.request(self.path+'/developer','POST',form)['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(save,('one','two'))),[303,409])
        self.assertEqual(self.manifest()['draft']['revision'],1)


class DoctorTests(unittest.TestCase):
    def test_readonly_and_missing_repository(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'data'
            self.assertFalse(diagnose(root)['ok'])
            self.assertFalse(root.exists())
            app=Application(root); alice=Client(app);alice.register('alice');alice.create_repo('demo')
            db_file=root/'darckhub.sqlite3'
            before=hashlib.sha256(db_file.read_bytes()).hexdigest()
            report=diagnose(root)
            self.assertTrue(report['ok'])
            self.assertEqual(report['repositories'],1)
            self.assertEqual(hashlib.sha256(db_file.read_bytes()).hexdigest(),before)
            result=subprocess.run([sys.executable,'-m','darckhub','--data',str(root),'doctor','--json'],capture_output=True,encoding='utf-8',env={**os.environ,'PYTHONUTF8':'1'})
            self.assertEqual(result.returncode,0)
            self.assertTrue(json.loads(result.stdout)['ok'])
            self.assertEqual(hashlib.sha256(db_file.read_bytes()).hexdigest(),before)
            with app.storage.connect() as db:
                sid=db.execute('SELECT storage_id FROM repositories').fetchone()[0]
            folder=app.git.folder(sid)
            folder.rename(folder.with_name('offline.git'))
            report=diagnose(root)
            self.assertFalse(report['ok'])
            self.assertEqual(report['missing_or_invalid_repositories'],1)
            result=subprocess.run([sys.executable,'-m','darckhub','--data',str(root),'doctor','--json'],capture_output=True,encoding='utf-8',env={**os.environ,'PYTHONUTF8':'1'})
            self.assertEqual(result.returncode,1)
            self.assertFalse(json.loads(result.stdout)['ok'])

    def test_old_schema_and_integrity_checks_do_not_migrate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            app=Application(root)
            with app.storage.connect() as db:
                db.execute('DROP TABLE developer_release_drafts')
                db.execute('PRAGMA user_version=5')
            file=root/'darckhub.sqlite3'
            before=file.read_bytes()
            report=diagnose(root)
            self.assertFalse(report['ok'])
            self.assertEqual(report['schema'],5)
            self.assertTrue(report['quick_check'])
            self.assertFalse(report['required_tables_ok'])
            self.assertEqual(file.read_bytes(),before)
            file.write_bytes(b'Not a database')
            self.assertFalse(diagnose(root)['ok'])


class DeveloperMigrationTests(unittest.TestCase):
    def test_v5_upgrade_rollback_and_preserve_existing(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'v5'
            sid,head=test_workspace.WorkspaceMigrationTests().v1(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                db.executescript(research_schema.MIGRATION_2+'\n'+research_schema.MIGRATION_3+'\n'+MIGRATION_4+'\n'+discovery.MIGRATION_5+'\nPRAGMA user_version=5;')
                repo=db.execute('SELECT id,owner_id FROM repositories').fetchone()
                db.execute('INSERT INTO personal_repo_topics VALUES (?,?,?)',(repo[1],repo[0],'docs'))
                old=db.execute('SELECT * FROM personal_repo_topics').fetchall()
            with patch.object(developer,'MIGRATION_6',developer.MIGRATION_6+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],5)
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='developer_release_drafts'").fetchone())
                self.assertEqual(db.execute('SELECT * FROM personal_repo_topics').fetchall(),old)
            app=Application(root)
            self.assertEqual(app.git.head(sid),head)
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],7)
                self.assertEqual(db.execute('SELECT count(*) FROM developer_release_drafts').fetchone()[0],0)
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM personal_repo_topics')],old)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            with app.storage.connect() as db:
                db.execute('DROP TABLE developer_release_drafts')
            with self.assertRaises(sqlite3.DatabaseError):Storage(root)
