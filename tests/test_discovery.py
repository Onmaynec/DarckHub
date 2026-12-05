"""Личный каталог: границы доступа, фильтры, язык, миграция."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from darckhub import discovery, research_schema
from darckhub.app import Application
from darckhub.storage import Storage
from test_app import Client
import test_workspace


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Application(Path(self.temp.name))
        self.alice, self.bob, self.guest = (Client(self.app) for _ in range(3))
        self.alice.register('alice')
        self.bob.register('bob')
        self.assertEqual(self.alice.create_repo('manual', 'private', 'Исследование документации')['status'], 303)
        self.assertEqual(self.alice.create_repo('sample', 'public', 'Public documentation')['status'], 303)
        self.assertEqual(self.bob.create_repo('bob-docs', 'private', 'Personal docs')['status'], 303)
        self.path = '/repo/alice/manual'
        self.public = '/repo/alice/sample'

    def tearDown(self):
        self.temp.cleanup()

    def labels(self, client, path, topics, status=303, **kwargs):
        result = client.request(path+'/labels', 'POST', {'topics': topics, 'ui': 'en'}, **kwargs)
        self.assertEqual(result['status'], status)
        return result

    def mine(self, client, **params):
        result = client.request('/mine?'+urlencode(params))
        self.assertEqual(result['status'], 200)
        return result['body']

    def grant(self, role='reader'):
        result = self.alice.request(self.path+'/member-set', 'POST', {'username':'bob','role':role})
        self.assertEqual(result['status'], 303)

    def test_isolation_across_accounts_and_public_pages(self):
        self.labels(self.alice,self.path,'Документы, docs, DOCS, test-kit')
        self.labels(self.alice,self.public,'private-classification')
        self.assertIn('private-classification',self.mine(self.alice))
        self.assertIn('документы', self.mine(self.alice))
        self.assertNotIn('private-classification',self.mine(self.bob))
        self.assertNotIn('sample',self.mine(self.bob))
        for client in (self.guest,self.bob,self.alice):
            self.assertNotIn('private-classification',client.request('/')['body'])
            self.assertNotIn('private-classification',client.request(self.public)['body'])
        self.assertEqual(self.guest.request('/mine')['headers']['Location'],'/login')
        self.assertEqual(self.bob.request(self.public+'/labels')['status'],404)
        self.labels(self.bob,self.public,'attempt',404)
        self.assertEqual(self.bob.request(self.path+'/labels')['status'],404)
        self.grant()
        self.labels(self.bob,self.path,'bob-only')
        self.assertIn('bob-only',self.mine(self.bob))
        self.assertNotIn('docs, test-kit, документы',self.bob.request(self.path+'/labels')['body'])
        self.assertNotIn('bob-only',self.mine(self.alice))
        self.assertIn('manual', self.mine(self.bob, role='reader', visibility='private', topic='bob-only'))
        self.assertNotIn('manual', self.mine(self.bob, role='owner', topic='bob-only'))
        self.assertEqual(self.alice.request(self.path+'/member-remove','POST',{'username':'bob'})['status'],303)
        self.assertNotIn('bob-only',self.mine(self.bob))
        self.assertNotIn('manual',self.mine(self.bob, q='bob-only'))
        self.assertEqual(self.bob.request(self.path+'/labels')['status'],404)
        self.labels(self.bob,self.path,'unauthorized',404)

    def test_unicode_filters_and_literal_query(self):
        self.labels(self.alice,self.path,'Документы, docs')
        body=self.mine(self.alice, q='ИССЛЕДОВАНИЕ DOCS',topic='ДОКУМЕНТЫ',visibility='private',role='owner',lang='Rust',ui='en')
        self.assertIn('manual',body)
        self.assertNotIn('href="/repo/alice/sample"',body)
        self.assertIn('1 results · page 1',body)
        self.assertIn('<html lang="en">',body)
        self.assertIn('My repositories',body)
        self.assertIn('Edit personal topics',body)
        self.assertIn('value="private" selected',body)
        self.assertIn('value="owner" selected',body)
        for kwargs in ({'q':'%'},{'topic':'bad <topic>'},{'q':"x' OR 1=1"},{'visibility':'public','topic':'docs'},{'role':'reader','topic':'docs'}):
            self.assertNotIn('href="/repo/alice/manual"',self.mine(self.alice,**kwargs))
        self.assertIn('<html lang="ru">',self.mine(self.alice,ui='other'))

    def test_invalid_input_csrf_and_clear(self):
        self.labels(self.alice,self.path,'initial-topic')
        for topic in ('<script>','x'*25,','.join(str(i) for i in range(9)),'name with space','_start'):
            self.labels(self.alice,self.path,topic,400)
            self.assertIn('initial-topic',self.mine(self.alice))
        self.labels(self.alice,self.path,'replacement',403,use_csrf=False)
        self.assertNotIn('replacement',self.mine(self.alice))
        response=self.labels(self.alice,self.path,'')
        self.assertIn('ui=en',response['headers']['Location'])
        self.assertIn('Topics saved.',self.alice.request(response['headers']['Location'])['body'])
        self.assertNotIn('initial-topic',self.mine(self.alice))

    def test_moderation_hides_results_and_facets(self):
        self.labels(self.alice,self.public,'hidden-topic')
        self.assertIn('hidden-topic',self.mine(self.alice))
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET hidden=1 WHERE name='sample'")
        body=self.mine(self.alice)
        self.assertNotIn('hidden-topic',body)
        self.assertNotIn('href="/repo/alice/sample"',body)
        self.assertEqual(self.alice.request(self.public+'/labels')['status'],404)
        self.labels(self.alice,self.public,'new-label',404)
        self.assertEqual(self.alice.request(self.public)['status'],200) # owner still has ordinary review access
        self.assertEqual(self.guest.request(self.public)['status'],404)
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET hidden=0 WHERE name='sample'")
        self.assertIn('hidden-topic',self.mine(self.alice))

    def test_pagination_sort_and_filter_links(self):
        # No Git I/O is needed to exercise listing and metadata order.
        with self.app.storage.connect() as db:
            uid=db.execute("SELECT id FROM users WHERE username='alice'").fetchone()[0]
            for i in range(22):
                rid=db.execute("""INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at)
                    VALUES (?,?,?,'C','private',?,?,?)""",(uid,f'alpha-{i:02d}','batch',f'fixture-{i}',i,i)).lastrowid
                db.execute("INSERT INTO personal_repo_topics VALUES (?,?,'batch')",(uid,rid))
        body=self.mine(self.alice,topic='batch',q='batch',sort='name',ui='en')
        self.assertIn('alpha-00',body)
        self.assertIn('alpha-19',body)
        self.assertNotIn('alpha-20',body)
        self.assertIn('22 results · page 1',body)
        self.assertIn('topic=batch&amp;ui=en&amp;page=2',body)
        body=self.mine(self.alice,topic='batch',q='batch',sort='name',ui='en',page=2)
        self.assertIn('alpha-20',body)
        self.assertNotIn('alpha-19',body)
        self.assertIn('22 results · page 2',body)
        self.assertIn('22 results · page 2',self.mine(self.alice,topic='batch',ui='en',page=999))
        self.assertIn('0 results · page 1',self.mine(self.alice,topic='missing',ui='en',page=999))

    def test_restart_preserves_topics_without_git_changes(self):
        with self.app.storage.connect() as db:
            row=db.execute("SELECT storage_id,updated_at FROM repositories WHERE name='manual'").fetchone()
            original=tuple(row)
        head=self.app.git.head(original[0])
        self.labels(self.alice,self.path,'review')
        self.alice.app=Application(Path(self.temp.name))
        self.assertIn('review',self.mine(self.alice))
        self.assertEqual(self.alice.app.git.head(original[0]),head)
        with self.alice.app.storage.connect() as db:
            self.assertEqual(tuple(db.execute("SELECT storage_id,updated_at FROM repositories WHERE name='manual'").fetchone()),original)


class DiscoveryMigrationTests(unittest.TestCase):
    def test_v4_upgrade_and_rollback(self):
        from darckhub.account_security import MIGRATION_4
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'v4'
            sid,head=test_workspace.WorkspaceMigrationTests().v1(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                db.executescript(research_schema.MIGRATION_2+'\n'+research_schema.MIGRATION_3+'\n'+MIGRATION_4+'\nPRAGMA user_version=4;')
                before=db.execute('SELECT * FROM users').fetchall()
            with patch.object(discovery,'MIGRATION_5',discovery.MIGRATION_5+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):
                    Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],4)
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='personal_repo_topics'").fetchone())
                self.assertEqual(db.execute('SELECT * FROM users').fetchall(),before)
            app=Application(root)
            self.assertEqual(app.git.head(sid),head)
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM users')],before)
                self.assertEqual(db.execute('SELECT count(*) FROM personal_repo_topics').fetchone()[0],0)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            # Missing required table is not quietly re-created.
            with app.storage.connect() as db:
                db.execute('DROP TABLE personal_repo_topics')
            with self.assertRaises(sqlite3.DatabaseError):
                Storage(root)
