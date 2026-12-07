"""Pack bombs, staging, resource limits and a concurrent real Git workload."""
import base64
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from darckhub import gitstore
from darckhub.app import Application
from darckhub.git_limits import ProcessPolicy
from darckhub.git_pack import inspect_pack, PackLimit, MAX_OBJECT
from darckhub.git_process import bounded_process, ProcessLimit, capture
from darckhub.gitstore import GitStore, QuotaError, git_env
from darckhub.operations import production_server
from test_app import Client


def packed(*objects):
    data=b'PACK'+struct.pack('>II',2,len(objects))+b''.join(objects)
    return data+hashlib.sha1(data,usedforsecurity=False).digest()


def object_header(kind,size):
    values=[(kind<<4)|(size&15)]
    size >>= 4
    while size:
        values[-1] |= 128
        values.append(size&127)
        size >>= 7
    return bytes(values)


def delta_size(size):
    result=[]
    while size>=128:
        result.append((size&127)|128)
        size >>= 7
    return bytes(result+[size])


class PackTests(unittest.TestCase):
    def test_expansion_checksum_and_delta(self):
        blob=b'abcdef'*10000
        good=packed(object_header(3,len(blob))+zlib.compress(blob))
        inspect_pack(good)
        inspect_pack(packed())
        inspect_pack(b'')
        for bad in (good[:-1],good[:-1]+bytes([good[-1]^1]),
                    packed(object_header(3,10)+zlib.compress(blob)),
                    packed(object_header(3,len(blob))+zlib.compress(blob)+b'junk')):
            with self.assertRaises(ValueError):
                inspect_pack(bad)
        bomb=b'x'*(MAX_OBJECT+1)
        with self.assertRaises(PackLimit):
            inspect_pack(packed(object_header(3,len(bomb))+zlib.compress(bomb)))
        delta=delta_size(1)+delta_size(MAX_OBJECT+1)
        with self.assertRaises(PackLimit):
            inspect_pack(packed(object_header(7,len(delta))+b'a'*20+zlib.compress(delta)))
        medium=b'x'*(MAX_OBJECT//2)
        item=object_header(3,len(medium))+zlib.compress(medium)
        with self.assertRaises(PackLimit):
            inspect_pack(packed(*([item]*9)))


class ResourceTests(unittest.TestCase):
    def test_memory_and_cpu(self):
        policy=ProcessPolicy(memory=128*1024*1024,job_memory=256*1024*1024,cpu_seconds=1,job_cpu_seconds=2)
        for script in ('x=bytearray(384*1024*1024);print("allocated")','while True: pass'):
            stream,code=bounded_process([sys.executable,'-c',script],None,git_env(),timeout=8,limit=1024,policy=policy)
            with stream:
                self.assertNotEqual(code,0)
                self.assertNotIn(b'allocated',stream.read())

    @unittest.skipUnless(os.name=='posix','RLIMIT_FSIZE is POSIX-specific')
    def test_file_size_and_invalid_cgroup(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'large'
            policy=ProcessPolicy(file_bytes=1024)
            stream,code=bounded_process([sys.executable,'-c','import sys;f=open(sys.argv[1],"wb");f.write(b"x"*4096);f.close()',str(path)],
                                        None,git_env(),timeout=5,limit=1024,policy=policy)
            stream.close()
            self.assertNotEqual(code,0)
            self.assertLessEqual(path.stat().st_size,1024)
            with patch.dict(os.environ,{'DARCKHUB_GIT_CGROUP':temp}):
                with self.assertRaises(OSError):
                    capture(['git','--version'],None,git_env())

    def test_output_limits_and_descendant_timeout(self):
        for stream in ('stdout','stderr'):
            with self.assertRaises(ProcessLimit):
                bounded_process([sys.executable,'-c',f'import sys;sys.{stream}.write("x"*300000)'],
                                None,git_env(),timeout=5,limit=1024)
        with tempfile.TemporaryDirectory() as temp:
            mark=Path(temp)/'escaped'
            child='import time,sys;from pathlib import Path;time.sleep(2);Path(sys.argv[1]).touch()'
            parent='import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",sys.argv[1],sys.argv[2]]);time.sleep(10)'
            with self.assertRaises(ProcessLimit):
                bounded_process([sys.executable,'-c',parent,child,str(mark)],None,git_env(),timeout=0.6,limit=1024)
            time.sleep(2.2)
            self.assertFalse(mark.exists())
        self.assertEqual(capture(['git','--version'],None,git_env()).returncode,0)


class StagingTests(unittest.TestCase):
    def test_editor_and_refs_reject_without_objects_or_refs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'repositories';root.mkdir()
            git=GitStore(root);sid='a'*32;git.init(sid,'test','alice')
            old=git.head(sid)
            folder=git.folder(sid)
            def snapshot():
                return {p.relative_to(folder).as_posix():p.read_bytes() for p in folder.rglob('*') if p.is_file()}
            before=snapshot()
            with patch.object(gitstore,'MAX_REPO_BYTES',git.size(sid)+1):
                with self.assertRaises(QuotaError):
                    git.commit_file(sid,'alice','file.txt','content','edit',expected_head=old)
                with self.assertRaises(QuotaError):
                    git.create_ref(sid,'tag','v1','refs/heads/main')
            self.assertEqual(snapshot(),before)
            self.assertEqual(git.head(sid),old)
            self.assertEqual(list(Path(temp).glob('.dh-stage-*')),[])
            with patch.object(gitstore,'MAX_REFS',1):
                with self.assertRaises(QuotaError):
                    git.create_ref(sid,'branch','other','refs/heads/main')
            self.assertEqual(snapshot(),before)

    def test_real_git_concurrent_push_and_pack_bomb(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);app=Application(root/'data')
            client=Client(app);client.register('alice');client.create_repo('stress')
            path='/repo/alice/stress'
            from test_git_core import GitCoreTests
            secret=GitCoreTests.token(self,client,path,'write')
            with app.storage.connect() as db:
                sid=db.execute('SELECT storage_id FROM repositories').fetchone()[0]
            folder=app.git.folder(sid)
            old=app.git.head(sid)
            with closing(production_server(app,0)) as server:
                worker=threading.Thread(target=server.run,daemon=True);worker.start()
                url=f'http://127.0.0.1:{server.effective_port}/git/alice/stress.git'
                auth=base64.b64encode(('alice:'+secret).encode()).decode()
                env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_CONFIG_GLOBAL':os.devnull,'GIT_CONFIG_NOSYSTEM':'1','NO_PROXY':'127.0.0.1'}
                def git(*args,cwd=None,ok=True):
                    result=subprocess.run(['git','-c','credential.helper=','-c','http.proxy=',
                                           '-c','http.extraHeader=Authorization: Basic '+auth,*args],
                                          cwd=cwd,env=env,capture_output=True,timeout=60)
                    self.assertEqual(result.returncode==0,ok,result.stderr.decode('utf-8','replace')[-1000:])
                    return result
                try:
                    a=root/'bomb';git('clone',url,str(a))
                    (a/'bomb').write_bytes(b'x'*(MAX_OBJECT+1))
                    git('add','bomb',cwd=a)
                    git('-c','user.name=Alice','-c','user.email=a@example.invalid','commit','-m','bomb',cwd=a)
                    before={p.relative_to(folder).as_posix():p.read_bytes() for p in folder.rglob('*') if p.is_file()}
                    denied=git('push','origin','main',cwd=a,ok=False)
                    self.assertIn(b'413',denied.stderr)
                    self.assertEqual(app.git.head(sid),old)
                    self.assertEqual({p.relative_to(folder).as_posix():p.read_bytes() for p in folder.rglob('*') if p.is_file()},before)
                    # Valid pack but insufficient persistent quota; reject without object residue.
                    git('reset','--hard','HEAD~1',cwd=a)
                    (a/'small').write_bytes(os.urandom(16384))
                    git('add','small',cwd=a)
                    git('-c','user.name=Alice','-c','user.email=a@example.invalid','commit','-m','small',cwd=a)
                    with patch.object(gitstore,'MAX_REPO_BYTES',app.git.size(sid)+2048):
                        self.assertIn(b'413',git('push','origin','main',cwd=a,ok=False).stderr)
                    self.assertEqual({p.relative_to(folder).as_posix():p.read_bytes() for p in folder.rglob('*') if p.is_file()},before)
                    # Four workers, two related versions each: pushes include real deltas.
                    def push(index):
                        local=root/f'client-{index}'
                        git('clone',url,str(local))
                        content=os.urandom(256*1024)
                        for version in range(2):
                            (local/'data.bin').write_bytes(content+str(version).encode())
                            git('add','data.bin',cwd=local)
                            git('-c','user.name=Alice','-c','user.email=a@example.invalid','commit','-m',f'version {version}',cwd=local)
                            git('push','origin',f'HEAD:refs/heads/load-{index}',cwd=local)
                        return git('rev-parse','HEAD',cwd=local).stdout.strip().decode()
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        heads=list(pool.map(push,range(4)))
                    for index,head in enumerate(heads):
                        self.assertEqual(app.git.head(sid,f'refs/heads/load-{index}'),head)
                    # Multiple accepted refs are published together, including no-pack refs.
                    git('push','origin','HEAD:refs/heads/extra','HEAD:refs/tags/v-test',cwd=root/'client-0')
                    self.assertEqual(app.git.head(sid,'refs/heads/extra'),heads[0])
                    self.assertEqual(app.git.head(sid,'refs/tags/v-test'),heads[0])
                    self.assertEqual(app.git.head(sid),old)
                    self.assertEqual(list((root/'data').glob('.dh-stage-*')),[])
                    self.assertEqual(app.git.run(folder,'fsck','--full','--no-reflogs'),b'')
                    with app.storage.connect() as db:
                        self.assertEqual(db.execute('SELECT count(*) FROM repositories').fetchone()[0],1)
                    from darckhub.doctor import diagnose
                    self.assertEqual(diagnose(root/'data')['pending_git_operations'],0)
                finally:
                    server.task_dispatcher.shutdown();server.close();worker.join(timeout=5)
