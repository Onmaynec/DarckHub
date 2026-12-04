"""Проверка настоящего HTTP-сервера с клиентом без JavaScript."""
import http.cookiejar
import re
import tempfile
import threading
import unittest
import urllib.request
from urllib.parse import urlencode
from wsgiref.simple_server import make_server

from darckhub.app import Application
from darckhub.__main__ import QuietHandler


class HTTPTests(unittest.TestCase):
    def test_http_workflow(self):
        with tempfile.TemporaryDirectory() as root:
            with make_server('127.0.0.1',0,Application(root),handler_class=QuietHandler) as server:
                worker=threading.Thread(target=server.serve_forever,daemon=True)
                worker.start()
                base=f'http://127.0.0.1:{server.server_port}'
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
                try:
                    def get(path):
                        with opener.open(base+path,timeout=10) as r: return r.read().decode()
                    def post(path, page, fields):
                        csrf=re.search(r'name="csrf" value="([^\"]+)"',page).group(1)
                        with opener.open(base+path,urlencode({'csrf':csrf,**fields}).encode(),timeout=10) as r: return r.read().decode()
                    self.assertIn('Обзор репозиториев',get('/'))
                    self.assertIn('Аккаунт создан',post('/register',get('/register'),{'username':'http-user','password':'Strong-HTTP-test-2026','confirm':'Strong-HTTP-test-2026'}))
                    result=post('/new',get('/new'),{'name':'http-project','description':'Сетевой тест','language':'Rust','visibility':'public'})
                    self.assertIn('README.md',result)
                    self.assertIn('http-project',get('/?q=http-project'))
                    self.assertIn('http-project',get('/u/http-user'))
                    self.assertIn('--crimson:#c9233d',get('/static/style.css'))
                    with opener.open(base+'/static/logo.webp',timeout=10) as r:
                        self.assertEqual(r.headers.get_content_type(),'image/webp')
                        self.assertTrue(r.read()[:4]==b'RIFF')
                finally:
                    server.shutdown();worker.join(timeout=5)
