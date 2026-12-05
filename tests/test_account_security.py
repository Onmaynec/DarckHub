"""Регрессии защиты локального аккаунта и миграции 3 → 4."""
import base64
import re
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from darckhub import account_security as sec, research_schema
from darckhub.app import Application
from darckhub.security import digest, token
from darckhub.storage import Storage
from test_app import Client, PASSWORD
import test_workspace

BASE='/settings/security'


class TotpTests(unittest.TestCase):
    def test_known_vector_window_and_replay(self):
        secret=base64.b32encode(b'12345678901234567890').decode()
        self.assertEqual(sec.totp(secret,1),'287082')
        self.assertEqual(sec.matching_counter(secret,'287082',now=59),1)
        self.assertEqual(sec.matching_counter(secret,'287082',now=60),1)
        self.assertIsNone(sec.matching_counter(secret,'287082',last=1,now=59))
        self.assertIsNone(sec.matching_counter(secret,'287082',now=120))
        self.assertIsNone(sec.matching_counter(secret,'１２３４５６',now=59))


class AccountSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app)
        r=self.alice.register('alice')
        self.recovery=re.search(r'class="recovery-code">([^<]+)',r['body']).group(1)

    def tearDown(self):
        self.temp.cleanup()

    def post(self,client,action,form=None,status=303,**kwargs):
        r=client.request(BASE+'/'+action,'POST',form or {},**kwargs)
        self.assertEqual(r['status'],status)
        return r['body']

    def enable(self):
        body=self.post(self.alice,'setup',{'password':PASSWORD},200)
        secret=re.search(r'class="recovery-code">([A-Z2-7]+)',body).group(1)
        code=sec.totp(secret,int(time.time())//30)
        body=self.post(self.alice,'enable',{'factor':code},200)
        codes=re.findall(r'<li><code>([A-Za-z0-9_-]{43})</code></li>',body)
        self.assertEqual(len(codes),8)
        return secret,codes

    def login(self,client,code='',password=PASSWORD):
        client.request('/login')
        return client.request('/login','POST',{'username':'alice','password':password,'factor':code})

    def test_login_replay_backup_and_no_secret_in_overview(self):
        other=Client(self.app);self.assertEqual(other.login('alice')['status'],303)
        secret,codes=self.enable()
        self.assertEqual(other.request('/mine')['status'],303)
        page=self.alice.request(BASE)['body']
        self.assertNotIn(secret,page)
        self.assertNotIn(codes[0],page)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM account_backup_codes').fetchone()[0],8)
            self.assertFalse(db.execute('SELECT 1 FROM account_backup_codes WHERE code_hash=?',(codes[0],)).fetchone())
            counter=db.execute('SELECT last_counter FROM account_totp').fetchone()[0]
        self.assertEqual(self.login(other)['status'],401)
        self.assertEqual(self.login(other,sec.totp(secret,counter))['status'],401)
        self.assertEqual(self.login(other,codes[0])['status'],303)
        self.assertEqual(self.login(Client(self.app),codes[0])['status'],401)
        self.assertIn('Осталось резервных кодов: <strong>7</strong>',self.alice.request(BASE)['body'])

    def test_session_and_git_token_scope_and_revocation(self):
        bob=Client(self.app);bob.register('bob');bob.create_repo('bobrepo')
        b=bob.request('/repo/bob/bobrepo?tab=access')
        bob.request('/repo/bob/bobrepo/git-token','POST',{'label':'Bob token','scope':'write'})
        self.alice.create_repo('alfa')
        self.alice.request('/repo/alice/alfa?tab=access')
        self.alice.request('/repo/alice/alfa/git-token','POST',{'label':'Alice token','scope':'write'})
        second=Client(self.app);second.login('alice')
        with self.app.storage.connect() as db:
            bob_id=db.execute("SELECT id FROM users WHERE username='bob'").fetchone()[0]
            alice_token=db.execute("SELECT id FROM git_tokens WHERE label='Alice token'").fetchone()[0]
            bob_token=db.execute("SELECT id FROM git_tokens WHERE label='Bob token'").fetchone()[0]
            bob_session=db.execute('SELECT token_hash FROM sessions WHERE user_id=?',(bob_id,)).fetchone()[0]
        page=self.alice.request(BASE)['body']
        self.assertIn('Alice token',page); self.assertNotIn('Bob token',page)
        self.post(self.alice,'session',{'id':bob_session},404)
        self.post(self.alice,'token',{'id':str(bob_token)},404)
        self.post(self.alice,'token',{'id':str(alice_token)},403,use_csrf=False)
        self.post(self.alice,'token',{'id':str(alice_token)})
        self.post(self.alice,'sessions')
        self.assertEqual(second.request('/mine')['status'],303)
        self.assertEqual(bob.request('/mine')['status'],200)
        self.assertEqual(self.alice.request(BASE)['status'],200)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT label FROM git_tokens').fetchone()[0],'Bob token')
        self.assertEqual(Client(self.app).request(BASE)['headers']['Location'],'/login')

    def test_recovery_and_password_change_keep_second_factor(self):
        _,codes=self.enable()
        other=Client(self.app)
        other.request('/recover')
        new='another-strong-password'
        payload={'username':'alice','password':new,'confirm':new,'recovery':self.recovery}
        self.assertEqual(other.request('/recover','POST',payload)['status'],401)
        payload['factor']=codes[0]
        r=other.request('/recover','POST',payload)
        self.assertEqual(r['status'],200)
        self.assertEqual(self.alice.request('/mine')['status'],303)
        self.assertEqual(self.login(Client(self.app),codes[1],PASSWORD)['status'],401)
        self.assertEqual(self.login(Client(self.app),password=new)['status'],401)
        other.request(BASE)
        form={'password':new,'new_password':PASSWORD,'confirm':PASSWORD,'factor':codes[1]}
        self.post(other,'password',form)
        self.assertEqual(self.login(Client(self.app),codes[2],new)['status'],401)
        self.assertEqual(self.login(Client(self.app),codes[2])['status'],303)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM account_totp').fetchone()[0],1)

    def test_setup_bound_to_session_expiry_and_disable(self):
        other=Client(self.app);other.login('alice');other.request(BASE)
        body=self.post(self.alice,'setup',{'password':PASSWORD},200)
        secret=re.search(r'class="recovery-code">([A-Z2-7]+)',body).group(1)
        code=sec.totp(secret,int(time.time())//30)
        self.post(other,'enable',{'factor':code},400)
        with self.app.storage.connect() as db:
            db.execute('UPDATE account_totp_pending SET expires_at=0')
        self.post(self.alice,'enable',{'factor':code},400)
        _,codes=self.enable()
        self.post(self.alice,'disable',{'password':PASSWORD,'factor':'invalid'},401)
        self.post(self.alice,'disable',{'password':PASSWORD,'factor':codes[0]})
        with self.app.storage.connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM account_totp').fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM account_backup_codes').fetchone())
        self.assertEqual(self.login(Client(self.app))['status'],303)

    def test_backup_rotation_recovery_rotation_and_rate_limit(self):
        _,codes=self.enable()
        new=self.post(self.alice,'backup',{'password':PASSWORD,'factor':codes[0]},200)
        newcodes=re.findall(r'<li><code>([A-Za-z0-9_-]{43})</code></li>',new)
        self.assertEqual(len(newcodes),8)
        self.assertEqual(self.login(Client(self.app),codes[1])['status'],401)
        self.post(self.alice,'recovery',{'password':PASSWORD,'factor':newcodes[0]},200)
        with self.app.storage.connect() as db:
            self.assertNotEqual(db.execute('SELECT recovery_hash FROM users').fetchone()[0],digest(self.recovery))
        for _ in range(8):
            self.post(self.alice,'disable',{'password':PASSWORD,'factor':'bad'},401)
        self.post(self.alice,'disable',{'password':PASSWORD,'factor':newcodes[1]},429)

    def test_parallel_backup_code_consumption(self):
        _,codes=self.enable()
        first,second=Client(self.app),Client(self.app)
        first.request('/login');second.request('/login')
        def use(c):
            return c.request('/login','POST',{'username':'alice','password':PASSWORD,'factor':codes[0]})['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(use,[first,second])),[303,401])


class AccountMigrationTests(unittest.TestCase):
    def test_v3_migration_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'v3'
            sid,head=test_workspace.WorkspaceMigrationTests().v1(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                db.executescript(research_schema.MIGRATION_2+'\n'+research_schema.MIGRATION_3+'\nPRAGMA user_version=3;')
                before=db.execute('SELECT * FROM users').fetchall()
            with patch.object(sec,'MIGRATION_4',sec.MIGRATION_4+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],3)
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='account_totp'").fetchone())
                self.assertEqual(db.execute('SELECT * FROM users').fetchall(),before)
            app=Application(root)
            self.assertEqual(app.git.head(sid),head)
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM users')],before)
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            Application(root)
