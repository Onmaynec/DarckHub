"""Git Core: старые данные, права, refs и настоящий клиент Smart HTTP."""
import base64
import os
import re
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode
from contextlib import closing

from darckhub.app import Application
from darckhub.git_http import check_receive_commands, request_body, MAX_REQUEST
import io
from darckhub.operations import production_server
from test_app import Client


class GitCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=Application(self.root/'data')
        self.alice=Client(self.app); self.bob=Client(self.app); self.guest=Client(self.app)
        self.alice.register('alice'); self.bob.register('bob')

    def tearDown(self): self.temp.cleanup()

    def test_refs_compare_and_editor(self):
        self.alice.create_repo('project')
        path='/repo/alice/project'
        self.alice.request(path+'?tab=refs')
        self.assertEqual(self.bob.request(path+'/ref','POST',{'kind':'branch','name':'feature','source':'refs/heads/main'})['status'],403)
        self.assertEqual(self.alice.request(path+'/ref','POST',{'kind':'branch','name':'feature/test-1','source':'refs/heads/main'})['status'],303)
        self.assertEqual(self.alice.request(path+'/ref','POST',{'kind':'branch','name':'../bad','source':'refs/heads/main'})['status'],400)
        self.assertEqual(self.alice.request(path+'/ref','POST',{'kind':'branch','name':'bad-source','source':'HEAD~1'})['status'],400)
        branch='refs/heads/feature/test-1'
        editor=self.alice.request(path+'/edit?'+urlencode({'ref':branch}))['body']
        head=re.search(r'name="head" value="([^\"]+)',editor).group(1)
        self.assertEqual(self.alice.request(path+'/edit','POST',{'head':head,'ref':branch,'file':'feature.txt','content':'New feature <script>','message':'Feature'})['status'],303)
        self.assertNotIn('feature.txt',self.guest.request(path)['body'])
        feature=self.guest.request(path+'?'+urlencode({'ref':branch,'file':'feature.txt'}))['body']
        self.assertIn('New feature &lt;script&gt;',feature)
        diff=self.guest.request(path+'?'+urlencode({'tab':'compare','base':'refs/heads/main','target':branch}))['body']
        self.assertIn('diff-add',diff);self.assertIn('New feature &lt;script&gt;',diff)
        self.assertEqual(self.alice.request(path+'/ref','POST',{'kind':'tag','name':'v0.1.0','source':branch})['status'],303)
        self.assertIn('Тег: v0.1.0',self.guest.request(path+'?tab=refs')['body'])
        self.assertEqual(self.alice.request(path+'/edit?ref=refs/tags/v0.1.0')['status'],404)
        self.assertEqual(self.guest.request(path+'?ref=HEAD~1')['status'],404)

    def test_upgrade_preserves_data(self):
        self.alice.create_repo('legacy','private')
        with self.app.storage.connect() as db:
            repo=db.execute('SELECT * FROM repositories WHERE name=?',('legacy',)).fetchone()
            db.execute('PRAGMA foreign_keys=OFF')
            core={'users','sessions','repositories','stars','reports','moderation','attempts'}
            from darckhub import search_index
            search_index.drop_triggers(db)
            for table in search_index.FIELDS:
                db.execute('DROP TABLE IF EXISTS '+search_index.name(table))
            for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                if table not in core:
                    db.execute(f'DROP TABLE "{table}"')
            db.execute('DROP INDEX account_sessions_user')
            db.execute('PRAGMA user_version=0')  # фактическая схема v0.1.0
        original=self.app.git.head(repo['storage_id'])
        upgraded=Application(self.root/'data')
        self.assertEqual(upgraded.git.head(repo['storage_id']),original)
        self.alice.app=upgraded
        self.assertIn('legacy',self.alice.request('/mine')['body'])
        with upgraded.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM git_tokens').fetchone()[0],0)

    def token(self, client, path, scope):
        client.request(path+'?tab=access')
        result=client.request(path+'/git-token','POST',{'label':'Test client','scope':scope})
        self.assertEqual(result['status'],200,result['body'][:500])
        secret=re.search(r'class="recovery-code">(dhg_[A-Za-z0-9_-]+)',result['body']).group(1)
        return secret

    def test_receive_validation_and_recovery(self):
        def packet(ref,old='0'*40,new='1'*40):
            value=f'{old} {new} {ref}'.encode()+b'\0report-status\n'
            return f'{len(value)+4:04x}'.encode()+value+b'0000'
        check_receive_commands(packet('refs/heads/feature/one'))
        for invalid in [packet('refs/replace/'+'2'*40),packet('refs/tags/v1',old='2'*40),packet('refs/heads/main',new='0'*40)]:
            with self.assertRaises(PermissionError): check_receive_commands(invalid)
        for invalid in [b'zzzz',b'0010abc',b'0000']:
            with self.assertRaises(ValueError): check_receive_commands(invalid)
        with self.assertRaises(OverflowError): request_body({'CONTENT_LENGTH':str(MAX_REQUEST+1),'wsgi.input':io.BytesIO()})
        with self.assertRaises(ValueError): request_body({'CONTENT_LENGTH':'3','HTTP_CONTENT_ENCODING':'gzip','wsgi.input':io.BytesIO(b'bad')})
        recover_user=Client(self.app)
        reg=recover_user.register('recovery-user')
        recovery=re.search(r'class="recovery-code">([^<]+)',reg['body']).group(1)
        recover_user.create_repo('recover-test','private')
        self.token(recover_user,'/repo/recovery-user/recover-test','write')
        guest=Client(self.app);guest.request('/recover')
        new='new-recovery-password-2026'
        self.assertEqual(guest.request('/recover','POST',{'username':'recovery-user','recovery':recovery,'password':new,'confirm':new})['status'],200)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM git_tokens').fetchone()[0],0)

    def test_smart_http_real_git(self):
        self.alice.create_repo('public');self.alice.create_repo('private','private')
        public='/repo/alice/public';private='/repo/alice/private'
        write=self.token(self.alice,public,'write')
        read=self.token(self.alice,private,'read')
        self.assertEqual(self.bob.request(public+'/git-token','POST',{'label':'forged','scope':'write'})['status'],403)
        self.assertNotIn(write,self.alice.request(public+'?tab=access')['body'])
        with self.app.storage.connect() as db:
            self.assertNotIn(write,str(db.execute('SELECT token_hash FROM git_tokens').fetchall()))
        with closing(production_server(self.app,0)) as server:
            worker=threading.Thread(target=server.run,daemon=True);worker.start()
            origin=f'http://127.0.0.1:{server.effective_port}'
            env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_GLOBAL':os.devnull,'GIT_CONFIG_NOSYSTEM':'1','NO_PROXY':'127.0.0.1'}
            def git(*args,cwd=None,secret=None,ok=True):
                cmd=['git','-c','credential.helper=','-c','http.proxy=']
                if secret:
                    header=base64.b64encode(('alice:'+secret).encode()).decode()
                    cmd+=['-c','http.extraHeader=Authorization: Basic '+header]
                result=subprocess.run(cmd+list(args),cwd=cwd,env=env,capture_output=True,timeout=25)
                if ok: self.assertEqual(result.returncode,0,result.stderr.decode('utf-8','replace')[-1000:])
                else: self.assertNotEqual(result.returncode,0)
                return result
            try:
                url=origin+'/git/alice/public.git'; private_url=origin+'/git/alice/private.git'
                a=self.root/'checkout';b=self.root/'second';p=self.root/'private-read'
                git('clone',url,str(a));git('clone',url,str(b))
                git('ls-remote',private_url,ok=False)
                git('ls-remote',private_url,secret=write,ok=False)  # токен другого репозитория
                git('clone',private_url,str(p),secret=read)
                (a/'network.txt').write_text('Smart HTTP test\n')
                git('add','network.txt',cwd=a);git('-c','user.name=Alice','-c','user.email=alice@example.invalid','commit','-m','Network commit',cwd=a)
                git('push','origin','main',cwd=a,ok=False)
                git('push','origin','main',cwd=a,secret=write)
                git('pull','--ff-only','origin','main',cwd=b)
                self.assertEqual((b/'network.txt').read_text(),'Smart HTTP test\n')
                self.assertIn('network.txt',self.guest.request(public)['body'])
                git('tag','v0.2.0',cwd=a);git('push','origin','v0.2.0',cwd=a,secret=write)
                self.assertIn('v0.2.0',self.guest.request(public+'?tab=refs')['body'])
                git('push','origin',':refs/tags/v0.2.0',cwd=a,secret=write,ok=False)
                git('push','origin','HEAD:refs/replace/'+'1'*40,cwd=a,secret=write,ok=False)
                git('push','origin','HEAD~1:refs/heads/main','--force',cwd=a,secret=write,ok=False)
                (p/'private.txt').write_text('Private\n');git('add','private.txt',cwd=p)
                git('-c','user.name=Alice','-c','user.email=alice@example.invalid','commit','-m','Private test',cwd=p)
                git('push','origin','main',cwd=p,secret=read,ok=False)
                with self.app.storage.connect() as db:
                    tid=db.execute('SELECT id FROM git_tokens WHERE scope=?',('read',)).fetchone()[0]
                self.alice.request(private+'?tab=access')
                self.assertEqual(self.alice.request(private+'/revoke-token','POST',{'token_id':tid})['status'],303)
                git('ls-remote',private_url,secret=read,ok=False)
                # Smart HTTP не публикует dumb HTTP или произвольные файлы каталога.
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(url+'/objects/info/packs',timeout=5)
                self.assertEqual(err.exception.code,404)
            finally:
                server.task_dispatcher.shutdown();server.close();worker.join(timeout=5)
