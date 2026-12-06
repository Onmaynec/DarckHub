import io
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from darckhub.app import Application
from darckhub.gitstore import GitStore, safe_path
from darckhub.security import verify_password

PASSWORD = 'Local-test-password-2026'


class Client:
    def __init__(self, app):
        self.app, self.cookie, self.csrf = app, '', ''

    def request(self, path, method='GET', form=None, host='127.0.0.1:8766', use_csrf=True):
        parsed = urlsplit(path)
        body = urlencode(({**({'csrf': self.csrf} if use_csrf else {}), **(form or {})})).encode() if method == 'POST' else b''
        env = {'REQUEST_METHOD':method,'PATH_INFO':parsed.path,'QUERY_STRING':parsed.query,'HTTP_HOST':host,
               'HTTP_COOKIE':self.cookie,'CONTENT_TYPE':'application/x-www-form-urlencoded','CONTENT_LENGTH':str(len(body)), 'wsgi.input':io.BytesIO(body)}
        response = {}
        def start(status, headers):
            response.update(status=int(status.split()[0]),headers=dict(headers))
        response['body'] = b''.join(self.app(env,start)).decode('utf-8','replace')
        if 'Set-Cookie' in response['headers']:
            self.cookie=response['headers']['Set-Cookie'].split(';')[0]
        csrf = re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"',response['body'])
        if csrf: self.csrf=csrf.group(1)
        return response

    def register(self, username):
        self.request('/register')
        return self.request('/register','POST',{'username':username,'password':PASSWORD,'confirm':PASSWORD})

    def login(self, username, password=PASSWORD):
        self.request('/login')
        return self.request('/login','POST',{'username':username,'password':password})

    def create_repo(self, name, visibility='public', description='Toolkit'):
        self.request('/new')
        return self.request('/new','POST',{'name':name,'description':description,'visibility':visibility,'language':'Rust'})


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app)
        self.bob=Client(self.app)
        self.guest=Client(self.app)

    def tearDown(self):
        self.temp.cleanup()

    def test_auth_and_recovery(self):
        registered=self.alice.register('alice')
        self.assertEqual(registered['status'],200)
        self.assertIn('HttpOnly',registered['headers']['Set-Cookie'])
        self.assertIn('SameSite=Strict',registered['headers']['Set-Cookie'])
        code=re.search(r'class="recovery-code">([^<]+)',registered['body']).group(1)
        with self.app.storage.connect() as db:
            row=db.execute('SELECT * FROM users').fetchone()
            self.assertNotIn(PASSWORD,row['password_hash'])
            self.assertNotEqual(code,row['recovery_hash'])
            self.assertTrue(verify_password(PASSWORD,row['password_hash']))
        self.assertEqual(self.bob.register('alice')['status'],409)
        self.assertEqual(self.bob.login('alice','wrong-password-000')['status'],401)
        before=self.alice.cookie
        self.alice.request('/')
        self.assertEqual(self.alice.request('/logout','POST')['status'],303)
        self.assertNotEqual(before,self.alice.cookie)
        self.assertEqual(self.alice.login('alice')['status'],303)
        self.bob.request('/recover')
        new='new-strong-password'
        self.assertEqual(self.bob.request('/recover','POST',{'username':'alice','recovery':code,'password':new,'confirm':new})['status'],200)
        self.assertEqual(self.alice.request('/mine')['status'],303)
        self.assertEqual(self.alice.login('alice',PASSWORD)['status'],401)
        self.assertEqual(self.alice.login('alice',new)['status'],303)
        self.guest.request('/recover')
        self.assertEqual(self.guest.request('/recover','POST',{'username':'alice','recovery':code,'password':new,'confirm':new})['status'],401)

    def test_private_and_public(self):
        self.assertEqual(self.alice.register('alice')['status'],200)
        self.assertEqual(self.alice.create_repo('public-test',description='<script>alert(1)</script>')['status'],303)
        self.assertEqual(self.alice.create_repo('private-test','private')['status'],303)
        public=self.guest.request('/')['body']
        self.assertIn('public-test',public);self.assertNotIn('private-test',public)
        self.assertIn('&lt;script&gt;',public);self.assertNotIn('<script>',public)
        self.assertIn('private-test',self.alice.request('/mine')['body'])
        self.assertEqual(self.guest.request('/repo/alice/private-test')['status'],404)
        self.assertNotIn('private-test',self.guest.request('/u/alice')['body'])
        self.bob.register('bob')
        self.assertEqual(self.bob.request('/repo/alice/private-test')['status'],404)
        self.assertEqual(self.bob.request('/repo/alice/public-test/edit')['status'],403)
        self.assertEqual(self.bob.request('/repo/alice/public-test')['status'],200)
        self.assertIn('public-test',self.guest.request('/?q=public-test&sort=stars')['body'])
        self.assertNotIn('public-test',self.guest.request('/?q=nomatch')['body'])

    def test_git_is_real_and_conflict_is_safe(self):
        self.alice.register('alice')
        self.assertEqual(self.alice.create_repo('test')['status'],303)
        with self.app.storage.connect() as db:
            sid=db.execute('SELECT storage_id FROM repositories').fetchone()[0]
        repo=self.app.git.folder(sid)
        self.assertEqual(subprocess.check_output(['git',f'--git-dir={repo}','rev-parse','--is-bare-repository']).strip(),b'true')
        path='/repo/alice/test'
        editor=self.alice.request(path+'/edit')['body']
        head=re.search(r'name="head" value="([^\"]+)',editor).group(1)
        payload={'head':head,'file':'src/main.rs','content':'fn main() { /* test */ }\n<script>','message':'Добавлен пример'}
        self.assertEqual(self.alice.request(path+'/edit','POST',payload)['status'],303)
        viewer=self.alice.request(path+'?file=src%2Fmain.rs')['body']
        self.assertIn('syntax-keyword',viewer);self.assertIn('&lt;script&gt;',viewer)
        self.assertEqual(self.app.git.read(sid,'src/main.rs'),payload['content'])
        self.assertEqual(self.alice.request(path+'/edit','POST',payload)['status'],400)
        self.assertEqual(len(self.app.git.history(sid)),2)
        self.assertIn('Добавлен пример',self.alice.request(path+'?tab=commits')['body'])
        payload.update(head=self.app.git.head(sid),file='../evil')
        self.assertEqual(self.alice.request(path+'/edit','POST',payload)['status'],400)
        # Реальный клон из локального bare-репозитория.
        clone=Path(self.temp.name)/'checkout'
        subprocess.run(['git','clone',str(repo),str(clone)],check=True,capture_output=True)
        self.assertEqual((clone/'src/main.rs').read_text(), 'fn main() { /* test */ }\n<script>')

    def test_csrf_permissions_and_reports(self):
        self.alice.register('alice');self.alice.create_repo('test')
        self.bob.register('bob')
        path='/repo/alice/test'
        self.assertEqual(self.bob.request(path+'/star','POST',use_csrf=False)['status'],403)
        self.assertEqual(self.bob.request(path+'/star','POST',{'csrf':'☃'})['status'],403)
        self.bob.request(path)
        self.assertEqual(self.bob.request(path+'/star','POST')['status'],303)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM stars').fetchone()[0],1)
        self.bob.request(path+'/star','POST')
        self.assertEqual(self.bob.request('/admin')['status'],403)
        self.bob.request(path)
        self.assertEqual(self.bob.request(path+'/report','POST',{'reason':'test review'})['status'],200)
        with self.app.storage.connect() as db:
            db.execute("UPDATE users SET admin=1 WHERE username='bob'")
            report_id=db.execute('SELECT id FROM reports').fetchone()[0]
        self.assertIn('test review',self.bob.request('/admin')['body'])
        self.assertEqual(self.bob.request('/admin/report','POST',{'report_id':report_id,'action':'hide','reason':'test decision'})['status'],303)
        self.assertEqual(self.guest.request(path)['status'],404)
        self.assertEqual(self.alice.request(path)['status'],200)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM moderation').fetchone()[0],1)
            repo_id=db.execute('SELECT id FROM repositories').fetchone()[0]
        self.bob.request('/admin')
        self.assertEqual(self.bob.request('/admin/restore','POST',{'repo_id':repo_id,'reason':'verified'})['status'],303)
        self.assertEqual(self.guest.request(path)['status'],200)

    def test_host_security_and_headers(self):
        self.assertEqual(self.guest.request('/',host='evil.example')['status'],400)
        response=self.guest.request('/')
        self.assertIn("script-src 'none'",response['headers']['Content-Security-Policy'])
        self.assertEqual(response['headers']['Cache-Control'],'no-store')
        self.assertEqual(response['headers']['Referrer-Policy'],'same-origin')
        self.assertNotIn('Set-Cookie',response['headers'])
        self.assertEqual(self.guest.request('/static/style.css')['status'],200)
        self.assertEqual(self.guest.request('/static/../app.py')['status'],404)
        self.assertEqual(self.guest.request('/not-a-route')['status'],404)
        self.assertFalse(safe_path('x/.git/config')); self.assertFalse(safe_path('a/../../x'))


if __name__=='__main__': unittest.main()
