"""Проверка API совместной работы и настоящих Git-объектов."""
import base64
import os
import subprocess
import threading
from wsgiref.simple_server import make_server
from darckhub.__main__ import QuietHandler
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from darckhub.app import Application
from darckhub.git_http import handle, check_receive_commands
from test_app import Client


class CollaborationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app); self.bob=Client(self.app); self.guest=Client(self.app)
        self.alice.register('alice'); self.bob.register('bob')
        self.path='/repo/alice/project'

    def tearDown(self):
        self.temp.cleanup()

    def post(self,client,action,form,path=None,status=303):
        res=client.request((path or self.path)+'/'+action,'POST',form)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res

    def repo(self,name='project',user='alice'):
        with self.app.storage.connect() as db:
            return db.execute('SELECT r.* FROM repositories r JOIN users u ON u.id=r.owner_id WHERE u.username=? AND r.name=?',(user,name)).fetchone()

    def member(self,role):
        self.post(self.alice,'member-set',{'username':'bob','role':role})

    def branch(self,client,name):
        self.post(client,'ref',{'kind':'branch','name':name,'source':'refs/heads/main'})
        return 'refs/heads/'+name

    def edit(self,client,ref,name,content,path=None,repo=None):
        sid=(repo if repo is not None else self.repo())['storage_id']
        self.post(client,'edit',{'ref':ref,'head':self.app.git.head(sid,ref),'file':name,'content':content,'message':'Change'},path=path)
        return self.app.git.head(sid,ref)

    def token(self,client,scope):
        res=self.post(client,'git-token',{'label':'Test','scope':scope},status=200)
        return re.search(r'class="recovery-code">(dhg_[A-Za-z0-9_-]+)',res['body']).group(1)

    def auth(self,secret,user='bob',service='git-upload-pack'):
        path='/git/alice/project.git/info/refs'
        env={'REQUEST_METHOD':'GET','QUERY_STRING':'service='+service,'HTTP_AUTHORIZATION':'Basic '+base64.b64encode((user+':'+secret).encode()).decode()}
        with self.app.storage.connect() as db:
            result=handle(self.app.git,db,env,path)
            try:
                return int(result.status.split()[0])
            finally:
                if hasattr(result.body,'close'):
                    result.body.close()

    def mr(self,client,ref,source=None):
        source=source if source is not None else self.repo()
        res=self.post(client,'mr-create',{'source':str(source['id'])+'|'+ref,'target_ref':'refs/heads/main','title':'Review <script>','body':'Review body'})
        return int(res['headers']['Location'].split('item=')[1])

    def mr_row(self,item):
        with self.app.storage.connect() as db:
            return dict(db.execute('SELECT * FROM merge_requests WHERE id=?',(item,)).fetchone())

    def merge(self,item,client=None,status=303,row=None):
        row=row or self.mr_row(item)
        self.post(client or self.alice,'mr-merge',{'item':item,'target_oid':row['target_oid'],'source_oid':row['source_oid']},status=status)

    def test_role_tokens_and_private_access(self):
        self.alice.create_repo('project','private')
        self.assertEqual(self.bob.request(self.path)['status'],404)
        self.member('reader')
        self.assertEqual(self.bob.request(self.path)['status'],200)
        self.assertIn('project',self.bob.request('/mine')['body'])
        self.assertEqual(self.guest.request(self.path+'?tab=issues')['status'],404)
        self.post(self.bob,'git-token',{'label':'x','scope':'write'},status=403)
        read=self.token(self.bob,'read')
        self.assertEqual(self.auth(read),200)
        self.assertEqual(self.auth(read,service='git-receive-pack'),403)
        self.assertEqual(self.bob.request(self.path+'/edit')['status'],403)
        self.member('contributor')
        self.assertEqual(self.auth(read),401)
        write=self.token(self.bob,'write')
        self.assertEqual(self.auth(write,service='git-receive-pack'),200)
        feature=self.branch(self.bob,'feature/new')
        self.edit(self.bob,feature,'feature.txt','example')
        self.assertEqual(self.bob.request(self.path+'/edit')['status'],403)
        self.post(self.bob,'ref',{'kind':'tag','name':'v1','source':feature},status=403)
        self.post(self.bob,'member-remove',{'username':'alice'},status=403)
        def packet(ref):
            data=('0'*40+' '+'1'*40+' '+ref+'\0report-status\n').encode()
            return f'{len(data)+4:04x}'.encode()+data+b'0000'
        check_receive_commands(packet(feature),'contributor')
        for ref in ('refs/heads/main','refs/tags/v1'):
            with self.assertRaises(PermissionError): check_receive_commands(packet(ref),'contributor')
        self.post(self.alice,'member-remove',{'username':'bob'})
        self.assertEqual(self.auth(write),401)
        self.assertEqual(self.bob.request(self.path)['status'],404)
        self.assertNotIn('project',self.bob.request('/mine')['body'])

    def test_contributor_real_smart_http(self):
        self.alice.create_repo('project','private'); self.member('contributor')
        write=self.token(self.bob,'write')
        sid=self.repo()['storage_id']; original=self.app.git.head(sid)
        with make_server('127.0.0.1',0,self.app,handler_class=QuietHandler) as server:
            worker=threading.Thread(target=server.serve_forever,daemon=True); worker.start()
            url=f'http://127.0.0.1:{server.server_port}/git/alice/project.git'
            checkout=Path(self.temp.name)/'checkout'
            env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_GLOBAL':os.devnull,'GIT_CONFIG_NOSYSTEM':'1','NO_PROXY':'127.0.0.1'}
            header=base64.b64encode(('bob:'+write).encode()).decode()
            def git(*args,cwd=None,ok=True):
                result=subprocess.run(['git','-c','credential.helper=','-c','http.proxy=','-c','http.extraHeader=Authorization: Basic '+header,*args],cwd=cwd,env=env,capture_output=True,timeout=25)
                self.assertEqual(result.returncode==0,ok,result.stderr.decode('utf-8','replace')[-1000:])
            try:
                git('clone',url,str(checkout))
                (checkout/'contribution.txt').write_text('Contributor commit')
                git('add','contribution.txt',cwd=checkout)
                git('-c','user.name=Bob','-c','user.email=bob@example.invalid','commit','-m','Contributor commit',cwd=checkout)
                git('push','origin','HEAD:refs/heads/main',cwd=checkout,ok=False)
                git('push','origin','HEAD:refs/heads/feature/bob',cwd=checkout)
                self.assertEqual(self.app.git.head(sid),original)
                self.assertIn('refs/heads/feature/bob',self.app.git.refs(sid))
                self.post(self.alice,'member-remove',{'username':'bob'})
                git('ls-remote',url,ok=False)
            finally:
                server.shutdown();worker.join(timeout=5)

    def test_issue_scope_state_escape_and_migration(self):
        self.alice.create_repo('project'); self.alice.create_repo('other','private')
        response=self.post(self.bob,'issue-create',{'title':'Bug <script>','body':'<img src=x>'})
        location=response['headers']['Location']; item=location.split('item=')[1]
        self.assertIn('Bug &lt;script&gt;',self.guest.request(location)['body'])
        self.post(self.alice,'issue-comment',{'item':item,'body':'<iframe>'})
        self.assertIn('&lt;iframe&gt;',self.guest.request(location)['body'])
        self.post(self.alice,'issue-state',{'item':item,'state':'closed'})
        self.post(self.bob,'issue-comment',{'item':item,'body':'No'},status=409)
        self.post(self.bob,'issue-state',{'item':item,'state':'open'})
        self.post(self.alice,'issue-comment',{'item':item,'body':'No'},path='/repo/alice/other',status=404)
        self.assertEqual(self.bob.request('/repo/alice/other?tab=issues&item='+item)['status'],404)
        self.assertEqual(self.bob.request(self.path+'/issue-create','POST',{'title':'no csrf'},use_csrf=False)['status'],403)
        # Reopening an existing database leaves old Git and collaboration data intact.
        sid=self.repo()['storage_id']; head=self.app.git.head(sid)
        new=Application(Path(self.temp.name))
        self.assertEqual(new.git.head(sid),head)
        self.alice.app=new
        self.assertIn('Bug &lt;script&gt;',self.alice.request(location)['body'])

    def test_mr_stale_refresh_and_merge(self):
        self.alice.create_repo('project','private'); self.member('contributor')
        feature=self.branch(self.bob,'feature')
        self.edit(self.bob,feature,'feature.txt','first')
        item=self.mr(self.bob,feature)
        old=self.mr_row(item)
        self.assertIn('Review &lt;script&gt;',self.alice.request(self.path+'?tab=merge&item='+str(item))['body'])
        self.post(self.bob,'mr-comment',{'item':item,'body':'Please review'})
        self.merge(item,self.bob,status=403)
        latest=self.edit(self.bob,feature,'feature.txt','second')
        self.merge(item,status=409)
        self.post(self.bob,'mr-refresh',{'item':item})
        self.merge(item,status=409,row=old)
        self.merge(item)
        self.assertEqual(self.mr_row(item)['state'],'merged')
        self.assertEqual(self.app.git.head(self.repo()['storage_id']),latest)
        self.merge(item,status=409)

    def test_fork_and_cross_repo_merge(self):
        self.alice.create_repo('project'); self.alice.create_repo('secret','private')
        self.post(self.alice,'fork',{'name':'bad'},path='/repo/alice/secret',status=403)
        original=self.repo(); original_head=self.app.git.head(original['storage_id'])
        self.post(self.bob,'fork',{'name':'my-fork'})
        fork=self.repo('my-fork','bob'); fork_path='/repo/bob/my-fork'
        self.assertEqual(self.app.git.head(fork['storage_id']),original_head)
        self.assertIn('alice/project',self.bob.request(fork_path)['body'])
        self.post(self.bob,'fork',{'name':'my-fork'},status=409)
        head=self.edit(self.bob,'refs/heads/main','independent.txt','Independent change',fork_path,fork)
        self.assertEqual(self.app.git.head(original['storage_id']),original_head)
        item=self.mr(self.bob,'refs/heads/main',fork)
        review=self.alice.request(self.path+'?tab=merge&item='+str(item))
        self.assertIn('Independent change',review['body'])
        self.merge(item)
        self.assertEqual(self.app.git.head(original['storage_id']),head)
        self.assertEqual(self.app.git.read(original['storage_id'],'independent.txt'),'Independent change')

    def test_divergence_and_conflict(self):
        self.alice.create_repo('project')
        feature=self.branch(self.alice,'feature')
        self.edit(self.alice,feature,'feature.txt','feature')
        self.edit(self.alice,'refs/heads/main','main.txt','main')
        item=self.mr(self.alice,feature); self.merge(item)
        sid=self.repo()['storage_id']; git=self.app.git
        self.assertEqual(git.read(sid,'feature.txt'),'feature')
        self.assertEqual(git.read(sid,'main.txt'),'main')
        self.assertEqual(len(git.run(git.folder(sid),'rev-list','--parents','-n','1','HEAD').decode().split()),3)
        conflict=self.branch(self.alice,'conflict')
        self.edit(self.alice,conflict,'main.txt','conflicting changes')
        main=self.edit(self.alice,'refs/heads/main','main.txt','different changes')
        item=self.mr(self.alice,conflict); self.merge(item,status=409)
        self.assertEqual(git.head(sid),main)
        self.assertEqual(self.mr_row(item)['state'],'open')
