"""Регрессии v0.8.2: настоящие refs, сбои SQLite, миграция ключа и ACL."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from darckhub import account_security as sec, secrets_store, git_http
from darckhub.access import can_view, role_for, repository_read_sql
from darckhub.app import Application
from darckhub.doctor import diagnose
from darckhub.gitstore import GitError, git_env
from darckhub.security import digest, issue_session, MAX_SESSIONS, ANONYMOUS_SECONDS
from darckhub.storage import Storage, execute_schema, migrations, SCHEMA
from test_app import Client, PASSWORD


class ArchitectureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = Application(self.root)
        self.alice, self.bob = Client(self.app), Client(self.app)
        self.alice.register('alice')
        self.bob.register('bob')
        self.alice.create_repo('project', 'private')
        self.path = '/repo/alice/project'
        with self.app.storage.connect() as db:
            self.rid, self.sid = db.execute('SELECT id,storage_id FROM repositories').fetchone()

    def restart(self):
        self.app = Application(self.root)
        self.alice.app = self.bob.app = self.app
        self.assertEqual(diagnose(self.root)['pending_git_operations'], 0)

    def form(self, ref='refs/heads/main'):
        return dict(ref=ref, head=self.app.git.head(self.sid,ref), file='a.txt',
                    content='content', message='Update')

    def test_create_recovery_restores_metadata_after_rollback(self):
        with patch.object(self.app.journal,'applied',side_effect=sqlite3.DatabaseError('crash')):
            self.assertEqual(self.alice.create_repo('recovered','private')['status'],500)
        with self.app.storage.connect() as db:
            self.assertIsNone(db.execute("SELECT id FROM repositories WHERE name='recovered'").fetchone())
        self.assertEqual(diagnose(self.root)['pending_git_operations'],1)
        self.restart()
        with self.app.storage.connect() as db:
            repo=db.execute("SELECT * FROM repositories WHERE name='recovered'").fetchone()
            self.assertEqual(repo['visibility'],'private')
            sid=repo['storage_id']
        self.assertIn('recovered',self.app.git.read(sid,'README.md'))
        self.assertEqual(self.bob.request('/repo/alice/recovered')['status'],404)
        self.restart()
        self.assertTrue(diagnose(self.root,deep=True)['ok'])

    def test_edit_process_crash_after_ref_before_sql_commit(self):
        previous=self.app.git.head(self.sid)
        with self.app.storage.connect() as db:
            db.execute('UPDATE repositories SET updated_at=1')
        # An actual abrupt process exit, not an ordinary caught exception.
        code = """
import os, sys
sys.path.insert(0,'tests')
from darckhub.app import Application
from test_app import Client
a=Application(sys.argv[1]); c=Client(a)
c.cookie,c.csrf=sys.argv[2:4]
a.journal.applied=lambda *args: os._exit(73)
c.request('/repo/alice/project/edit','POST',{'head':sys.argv[4],'file':'a.txt','content':'crash-safe','message':'Crash fixture'})
raise SystemExit(99)
"""
        result=subprocess.run([sys.executable,'-c',code,str(self.root),self.alice.cookie,self.alice.csrf,previous],
                              capture_output=True,timeout=60)
        self.assertEqual(result.returncode,73,result.stderr.decode('utf-8','replace'))
        new=self.app.git.head(self.sid)
        self.assertNotEqual(new,previous)
        self.assertEqual(diagnose(self.root)['pending_git_operations'],1)
        self.restart()
        self.assertEqual(self.app.git.head(self.sid),new)
        self.assertEqual(self.app.git.read(self.sid,'a.txt'),'crash-safe')
        with self.app.storage.connect() as db:
            self.assertGreater(db.execute('SELECT updated_at FROM repositories').fetchone()[0],1)
        self.restart()
        self.assertEqual(len(self.app.git.history(self.sid)),2)

    def test_intent_without_ref_update_is_not_replayed(self):
        previous=self.app.git.head(self.sid)
        original=self.app.git.run
        def fail(folder,*args,**kwargs):
            if args[0]=='update-ref':
                raise GitError('before CAS')
            return original(folder,*args,**kwargs)
        with patch.object(self.app.git,'run',side_effect=fail):
            self.assertEqual(self.alice.request(self.path+'/edit','POST',self.form())['status'],400)
        self.assertEqual(diagnose(self.root)['pending_git_operations'],1)
        self.restart()
        self.assertEqual(self.app.git.head(self.sid),previous)
        self.assertEqual(len(self.app.git.history(self.sid)),1)

    def test_mr_and_fork_recovery_no_duplicate(self):
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET visibility='public'")
        self.bob.request(self.path)
        with patch.object(self.app.journal,'applied',side_effect=sqlite3.DatabaseError('crash')):
            self.assertEqual(self.bob.request(self.path+'/fork','POST',{'name':'forked'})['status'],500)
        self.restart()
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT parent_repo_id FROM forks').fetchone()[0],self.rid)
        form={'kind':'branch','name':'feature','source':'refs/heads/main'}
        self.assertEqual(self.alice.request(self.path+'/ref','POST',form)['status'],303)
        self.assertEqual(self.alice.request(self.path+'/edit','POST',self.form('refs/heads/feature'))['status'],303)
        mr=self.alice.request(self.path+'/mr-create','POST',{'source':str(self.rid)+'|refs/heads/feature',
            'target_ref':'refs/heads/main','title':'Merge','body':'Review'})
        self.assertEqual(mr['status'],303)
        with self.app.storage.connect() as db:
            row=db.execute('SELECT * FROM merge_requests').fetchone()
        payload={'item':row['id'],'target_oid':row['target_oid'],'source_oid':row['source_oid']}
        with patch.object(self.app.journal,'applied',side_effect=sqlite3.DatabaseError('crash')):
            self.assertEqual(self.alice.request(self.path+'/mr-merge','POST',payload)['status'],500)
        self.assertEqual(self.app.git.head(self.sid),row['source_oid'])
        self.restart()
        with self.app.storage.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT state,merged_oid FROM merge_requests').fetchone()),
                             ('merged',row['source_oid']))
            self.assertEqual(db.execute('SELECT count(*) FROM forks').fetchone()[0],1)
        self.restart()

    def test_sql_committed_but_cleanup_failed_is_idempotent(self):
        with patch.object(self.app.journal,'remove',side_effect=sqlite3.OperationalError('cleanup')):
            self.assertEqual(self.alice.request(self.path+'/edit','POST',self.form())['status'],303)
        self.assertEqual(diagnose(self.root)['pending_git_operations'],1)
        new=self.app.git.head(self.sid)
        self.restart()
        self.assertEqual(self.app.git.head(self.sid),new)
        self.assertEqual(len(self.app.git.history(self.sid)),2)

    def test_ambiguous_ref_refuses_start_without_rewriting_history(self):
        old=self.app.git.head(self.sid)
        with self.app.storage.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            repo=db.execute('SELECT * FROM repositories').fetchone()
            self.app.journal.prepare_refs(db,repo,[('refs/heads/main',old,'a'*40)])
        changed=self.app.git.commit_file(self.sid,'alice','other.txt','new','Outside application',expected_head=old)
        with self.assertRaises(sqlite3.DatabaseError):
            Application(self.root)
        self.assertEqual(self.app.git.head(self.sid),changed)
        self.assertFalse(diagnose(self.root)['ok'])

    def test_acl_revocation_before_write_lock(self):
        self.alice.request(self.path+'/member-set','POST',{'username':'bob','role':'contributor'})
        self.alice.request(self.path+'/ref','POST',{'kind':'branch','name':'feature','source':'refs/heads/main'})
        payload=self.form('refs/heads/feature')
        self.bob.request(self.path+'/edit?ref=refs/heads/feature')
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.app.storage.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                result=pool.submit(self.bob.request,self.path+'/edit','POST',payload)
                time.sleep(0.1)
                db.execute('DELETE FROM repo_members')
            self.assertEqual(result.result(timeout=30)['status'],404)
        self.assertEqual(self.app.git.head(self.sid,'refs/heads/feature'),payload['head'])
        # Revoked sessions cannot mutate any domain, even if a request is queued.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.app.storage.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                result=pool.submit(self.alice.request,'/profile','POST',{'bio':'stale'})
                time.sleep(0.1)
                db.execute('DELETE FROM sessions WHERE token_hash=?',(digest(self.alice.cookie.split('=',1)[1]),))
            self.assertEqual(result.result(timeout=30)['status'],403)

    def test_acl_sql_matches_role_matrix(self):
        with self.app.storage.connect() as db:
            bob=db.execute("SELECT id FROM users WHERE username='bob'").fetchone()[0]
            alice=db.execute("SELECT id FROM users WHERE username='alice'").fetchone()[0]
            for visibility in ('public','private'):
                for hidden in (0,1):
                    for role in (None,'reader','contributor'):
                        db.execute('UPDATE repositories SET visibility=?,hidden=?',(visibility,hidden))
                        db.execute('DELETE FROM repo_members')
                        if role:
                            db.execute('INSERT INTO repo_members VALUES(?,?,?,?)',(self.rid,bob,role,1))
                        repo=db.execute('SELECT * FROM repositories').fetchone()
                        for uid in (None,alice,bob):
                            clause,params=repository_read_sql(uid)
                            selected=bool(db.execute('SELECT 1 FROM repositories r WHERE '+clause,params).fetchone())
                            self.assertEqual(selected,can_view(repo,role_for(db,repo,uid)))

    def test_timed_out_push_requires_stopped_restart(self):
        old=self.app.git.head(self.sid)
        with self.app.storage.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            repo=db.execute('SELECT * FROM repositories').fetchone()
            key=self.app.journal.prepare_refs(db,repo,[('refs/heads/main',old,'a'*40)])
            self.app.journal.mark_uncertain(key)
        self.assertEqual(self.alice.request(self.path)['status'],500)
        self.assertEqual(diagnose(self.root)['pending_git_operations'],1)
        self.restart()
        self.assertEqual(self.app.git.head(self.sid),old)

    def test_push_intent_partial_update_recovery(self):
        # Recovery observes each command independently. A rejected ref is not replayed.
        old=self.app.git.head(self.sid)
        with self.app.storage.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            repo=db.execute('SELECT * FROM repositories').fetchone()
            self.app.journal.prepare_refs(db,repo,[('refs/heads/accepted','0'*40,old),('refs/heads/rejected','0'*40,old)])
        self.app.git.create_ref(self.sid,'branch','accepted','refs/heads/main')
        self.restart()
        self.assertIn('refs/heads/accepted',self.app.git.refs(self.sid))
        self.assertNotIn('refs/heads/rejected',self.app.git.refs(self.sid))
        # Git protocol rejects duplicate mutation of one ref.
        raw=('0'*40+' '+old+' refs/heads/x').encode()
        packet=f'{len(raw)+4:04x}'.encode()+raw
        with self.assertRaises(ValueError):
            git_http.check_receive_commands(packet+packet+b'0000')


class SecurityHardeningTests(unittest.TestCase):
    def test_schema6_migration_preserves_totp_and_fails_closed_on_missing_key(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            secret=sec.new_secret()
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db,db:
                execute_schema(db,SCHEMA)
                for v in range(1,7): execute_schema(db,migrations()[v])
                db.execute('PRAGMA user_version=6')
                db.execute("INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES('alice','hash','recovery',1)")
                db.execute('INSERT INTO account_totp VALUES(1,?,42)',(secret,))
                db.execute("INSERT INTO sessions VALUES('session',1,'csrf',9999999999)")
                db.execute("INSERT INTO account_totp_pending VALUES('session',1,?,9999999999)",(secret,))
            with patch.object(secrets_store,'MIGRATION_7',secrets_store.MIGRATION_7+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError):Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],6)
                self.assertEqual(db.execute('SELECT secret FROM account_totp').fetchone()[0],secret)
            app=Application(root)
            with app.storage.connect() as db:
                encrypted=db.execute('SELECT secret,last_counter FROM account_totp').fetchone()
                pending=db.execute('SELECT secret FROM account_totp_pending').fetchone()[0]
                self.assertNotIn(secret,encrypted[0])
                self.assertEqual(encrypted[1],42)
                self.assertEqual(db.secret_box.open(encrypted[0]),secret)
                self.assertEqual(db.secret_box.open(pending),secret)
                self.assertTrue(sec.verify_factor(db,1,sec.totp(secret,int(time.time())//30)))
            self.assertTrue(diagnose(root)['ok'])
            key=root/'secrets.key'; saved=key.read_bytes(); key.unlink()
            with self.assertRaises(sqlite3.DatabaseError):Application(root)
            self.assertFalse(key.exists())
            self.assertFalse(diagnose(root)['secrets_ok'])
            key.write_bytes(Fernet.generate_key())
            if os.name=='posix': key.chmod(0o600)
            with self.assertRaises(sqlite3.DatabaseError):Application(root)
            key.write_bytes(saved)
            Application(root)

    def test_encrypted_setup_https_and_origin_policy(self):
        with tempfile.TemporaryDirectory() as d:
            app=Application(d,require_https=True)
            plain=Client(app)
            self.assertEqual(plain.request('/login')['status'],403)
            def https(env,start):
                env['wsgi.url_scheme']='https'
                if env['REQUEST_METHOD']=='POST': env['HTTP_ORIGIN']='https://'+env['HTTP_HOST']
                return app(env,start)
            user=Client(https)
            res=user.register('alice')
            self.assertEqual(res['status'],200)
            self.assertIn('; Secure',res['headers']['Set-Cookie'])
            self.assertEqual(res['headers']['Referrer-Policy'],'same-origin')
            setup=user.request('/settings/security/setup','POST',{'password':PASSWORD})
            self.assertEqual(setup['status'],200)
            with app.storage.connect() as db:
                ciphertext=db.execute('SELECT secret FROM account_totp_pending').fetchone()[0]
                secret=db.secret_box.open(ciphertext)
                self.assertIn(secret,setup['body'])
                self.assertNotIn(secret,ciphertext)
            def forged(env,start):
                env.update({'wsgi.url_scheme':'http','HTTP_X_FORWARDED_PROTO':'https'})
                return app(env,start)
            self.assertEqual(Client(forged).request('/login')['status'],403)
            def cross_origin(env,start):
                env.update({'wsgi.url_scheme':'https','HTTP_ORIGIN':'https://evil.invalid'})
                return app(env,start)
            user.app=cross_origin
            self.assertEqual(user.request('/profile','POST',{'bio':'forged'})['status'],403)

    def test_session_limit_and_environment_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            app=Application(d)
            user=Client(app); user.register('alice')
            with app.storage.connect() as db:
                uid=db.execute('SELECT id FROM users').fetchone()[0]
                for _ in range(MAX_SESSIONS+3): issue_session(db,uid)
                self.assertEqual(db.execute('SELECT count(*) FROM sessions WHERE user_id=?',(uid,)).fetchone()[0],MAX_SESSIONS)
                anonymous,_=issue_session(db,None)
                expiry=db.execute('SELECT expires_at FROM sessions WHERE token_hash=?',(digest(anonymous),)).fetchone()[0]
                self.assertLessEqual(expiry-int(time.time()),ANONYMOUS_SECONDS)
            with patch.dict(os.environ,{'GH_TOKEN':'test-secret','DARCKHUB_SECRET_KEY_FILE':'secret-path'}):
                env=git_env()
                self.assertNotIn('GH_TOKEN',env)
                self.assertNotIn('DARCKHUB_SECRET_KEY_FILE',env)
                self.assertIn('PATH',env)

    def test_missing_journal_is_not_silently_recreated(self):
        with tempfile.TemporaryDirectory() as d:
            Application(d)
            journal=Path(d)/'git-journal.sqlite3'
            journal.unlink()
            with self.assertRaises(sqlite3.DatabaseError):Application(d)
            self.assertFalse(journal.exists())
            self.assertFalse(diagnose(d)['journal_ok'])
