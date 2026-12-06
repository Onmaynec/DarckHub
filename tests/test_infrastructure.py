"""Приёмка beta: реальная сеть, офлайн-восстановление, лимиты и FTS."""
import concurrent.futures
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from darckhub.app import Application
from darckhub.backup import backup, restore, unpack
from darckhub.doctor import diagnose
from darckhub.git_process import bounded_process, FileBody, ProcessLimit
from darckhub.operations import data_lock, Metrics, production_server
from darckhub import search_index
from test_app import Client

PASSWORD='backup-password-fixture-090'


@contextlib.contextmanager
def http_server(app):
    server=production_server(app,0)
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:'+str(server.effective_port)
    finally:
        server.task_dispatcher.shutdown(timeout=10)
        server.close()
        thread.join(timeout=3)


class InfrastructureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.data=self.root/'data'
        self.app=Application(self.data)
        self.alice=Client(self.app)
        self.alice.register('alice')
        self.alice.create_repo('secret','private','Непубличный тест')
        self.alice.create_repo('open','public','Система Straße поиск')
        with self.app.storage.connect() as db:
            self.sid=db.execute("SELECT storage_id FROM repositories WHERE name='secret'").fetchone()[0]

    def test_backup_restore_authentication_and_refs(self):
        # Actual refs + TOTP ciphertext/key; not just a tar roundtrip.
        with self.app.storage.connect() as db:
            uid=db.execute("SELECT id FROM users WHERE username='alice'").fetchone()[0]
            key=db.secret_box.seal('JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
            # Respect the schema and use the TOTP configuration columns.
            db.execute('INSERT INTO account_totp(user_id,secret,last_counter) VALUES(?,?,?)',
                       (uid,key,-1))
        archive=self.root/'copy.dhb'
        backup(self.data,archive,PASSWORD)
        self.assertNotIn(b'JBSWY3DPEHPK3PXP',archive.read_bytes())
        self.assertNotIn(b'SQLite format 3',archive.read_bytes())
        target=self.root/'restored'
        with self.assertRaises(InvalidTag):
            restore(archive,target,'wrong-password-123')
        self.assertFalse(target.exists())
        modified=self.root/'modified.dhb'
        raw=bytearray(archive.read_bytes());raw[64]^=1;modified.write_bytes(raw)
        with self.assertRaises(InvalidTag):
            restore(modified,target,PASSWORD)
        self.assertFalse(target.exists())
        restore(archive,target,PASSWORD)
        self.assertTrue(diagnose(target,deep=True)['ok'])
        restored=Application(target)
        self.assertEqual(restored.git.head(self.sid),self.app.git.head(self.sid))
        client=Client(restored);client.cookie=self.alice.cookie
        self.assertEqual(client.request('/repo/alice/secret')['status'],200)
        self.assertEqual(Client(restored).request('/repo/alice/secret')['status'],404)
        with restored.storage.connect() as db:
            self.assertEqual(db.secret_box.open(db.execute('SELECT secret FROM account_totp').fetchone()[0]),
                             'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
        with self.assertRaises(ValueError):
            restore(archive,target,PASSWORD)
        with self.assertRaises(ValueError):
            backup(self.data,archive,PASSWORD)

    def test_lock_blocks_other_process_and_backup(self):
        archive=self.root/'copy.dhb'
        with data_lock(self.data):
            with self.assertRaises(OSError):
                backup(self.data,archive,PASSWORD)
            result=subprocess.run([sys.executable,'-m','darckhub','--data',str(self.data),'serve','--port','8765'],
                                  capture_output=True,timeout=10)
            self.assertNotEqual(result.returncode,0)
        self.assertFalse(archive.exists())
        backup(self.data,archive,PASSWORD)
        self.assertTrue(archive.exists())

    def test_tar_rejects_escape_symlink_and_duplicate(self):
        for name,kind in [('../escape',tarfile.REGTYPE),('repositories/../../escape',tarfile.REGTYPE),
                          ('repositories/link',tarfile.SYMTYPE),('repositories/x:stream',tarfile.REGTYPE)]:
            payload=io.BytesIO()
            with tarfile.open(fileobj=payload,mode='w') as archive:
                item=tarfile.TarInfo(name);item.type=kind
                archive.addfile(item)
            payload.seek(0)
            with tarfile.open(fileobj=payload,mode='r') as archive:
                with self.assertRaises(ValueError):
                    unpack(archive,self.root/'target')

    def test_bounded_subprocess_and_response(self):
        command=[sys.executable,'-c','import sys; sys.stdout.buffer.write(b"x"*200000)']
        with self.assertRaises(ProcessLimit):
            bounded_process(command,b'',os.environ.copy(),timeout=3,limit=100000)
        with self.assertRaises(ProcessLimit):
            bounded_process([sys.executable,'-c','import time; time.sleep(20)'],b'',os.environ.copy(),timeout=.1,limit=10)
        stream,code=bounded_process(command,b'',os.environ.copy(),timeout=3,limit=200000)
        self.assertEqual(code,0)
        body=FileBody(stream,200000)
        self.assertEqual(sum(map(len,body)),200000)
        self.assertTrue(stream.closed)

    def test_waitress_concurrency_limits_and_private_metrics(self):
        logs=[]
        entered=threading.Event()
        release=threading.Event()
        def delayed(env,start):
            if env.get('PATH_INFO')=='/slow-secret':
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('timeout')
            return self.app(env,start)
        wrapper=Metrics(delayed,log=logs.append)
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with http_server(wrapper) as base:
            def slow():
                try:
                    opener.open(base+'/slow-secret',timeout=10).read()
                except urllib.error.HTTPError as error:
                    self.assertEqual(error.code,404)
            with concurrent.futures.ThreadPoolExecutor(1) as pool:
                task=pool.submit(slow)
                self.assertTrue(entered.wait(5))
                try:
                    with opener.open(base+'/healthz',timeout=3) as res:
                        self.assertEqual(json.load(res),{'process':'ok'})
                    with opener.open(base+'/metrics',timeout=3) as res:
                        self.assertEqual(json.load(res)['active'],1)
                    request=urllib.request.Request(base+'/register',headers={'X-Forwarded-Proto':'https'})
                    with opener.open(request,timeout=3) as res:
                        self.assertNotIn('Secure',res.headers['Set-Cookie'])
                    for headers,expected in [({'Host':'example.invalid'},400),({'X-Big':'a'*17000},431)]:
                        try:
                            with opener.open(urllib.request.Request(base+'/',headers=headers),timeout=5):
                                self.fail('request was accepted')
                        except urllib.error.HTTPError as error:
                            self.assertEqual(error.code,expected)
                    # Announce an oversized body without sending it. Rejection must
                    # occur at the transport, before buffering or entering WSGI.
                    with socket.create_connection(('127.0.0.1',int(base.rsplit(':',1)[1])),timeout=5) as conn:
                        conn.sendall(b'POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 8388609\r\nConnection: close\r\n\r\n')
                        self.assertIn(b' 413 ', conn.recv(4096).split(b'\r\n',1)[0])
                finally:
                    release.set()
                task.result(timeout=10)
            with opener.open(base+'/metrics',timeout=3) as res:
                self.assertGreaterEqual(json.load(res)['completed'],2)
        self.assertTrue(logs)
        for log in logs:
            self.assertEqual(set(json.loads(log)),{'event','status','duration_ms'})
            self.assertNotIn('slow-secret',log)

    def test_index_fallback_literal_acl_and_incremental_update(self):
        guest=Client(self.app)
        self.assertIn('open',guest.request('/?q=STRASSE')['body'])
        self.assertNotIn('secret',guest.request('/?q=Непубличный')['body'])
        self.assertIn('secret',self.alice.request('/mine?q=Непубличный')['body'])
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET description=? WHERE name=?", ('новое "слово"','open'))
        self.assertIn('open',guest.request('/?q=слово')['body'])
        self.assertNotIn('open',guest.request('/?q=STRASSE')['body'])
        from urllib.parse import urlencode
        for query in ('"слово"','нов','%','_','NEAR(abc)','о'):
            url='/?'+urlencode({'q':query})
            before=guest.request(url)['body']
            with patch.dict(os.environ,{'DARCKHUB_DISABLE_FTS':'1'}):
                fallback=Application(self.data)
                self.assertFalse(fallback.storage.fts_enabled)
                self.assertEqual(Client(fallback).request(url)['body'],before)
            self.app=Application(self.data);guest.app=self.app
        with self.app.storage.connect() as db:
            if self.app.storage.fts_enabled:
                self.assertTrue(search_index.possible(db,'слово'))
                self.assertGreater(db.execute('SELECT count(*) FROM dh_fts_repositories').fetchone()[0],0)


if __name__=='__main__':
    unittest.main()
