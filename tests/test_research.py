"""Research stages 01–02: ACL, каталог, сохранность v0.4.0, миграция и схема."""
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from darckhub import research_schema
from darckhub.app import Application
from darckhub.gitstore import GitStore
from darckhub.security import password_hash, digest
from darckhub.storage import Storage, SCHEMA
from test_app import Client

NOW=1767268800  # 01.01.2026 UTC, для воспроизводимых фильтров


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=Application(Path(self.temp.name))
        self.alice=Client(self.app); self.bob=Client(self.app); self.carol=Client(self.app); self.guest=Client(self.app)
        for client,name in ((self.alice,'alice'),(self.bob,'bob'),(self.carol,'carol')):
            self.assertEqual(client.register(name)['status'],200)
        with self.app.storage.connect() as db:
            self.a,self.b,self.c=[db.execute('SELECT id FROM users WHERE username=?',(n,)).fetchone()[0] for n in ('alice','bob','carol')]

    def tearDown(self):
        self.temp.cleanup()

    def get(self,client,path,status=200):
        res=client.request(path)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res['body']

    def post(self,client,path,form,status=303):
        res=client.request(path,'POST',form)
        self.assertEqual(res['status'],status,res['body'][:1500])
        return res.get('headers',{}).get('Location','')

    def make_draft(self,client=None,**overrides):
        form={'title':'Draft secret <script>','abstract':'Secret abstract','kind':'article',
              'category':'development','scope':'public','repo_id':''}
        form.update(overrides)
        return self.post(client or self.alice,'/research/new',form)

    def publish_fixture(self,title,scope='public',repo_id=None,author=None,state='published',hidden=0,kind='article',category='development',when=NOW):
        # Фикстура для изолированных тестов каталога и области доступа.
        with self.app.storage.connect() as db:
            item=db.execute('INSERT INTO research_publications(author_id,scope,repo_id,hidden,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                            (author or self.a,scope,repo_id,hidden,when,when)).lastrowid
            db.execute('INSERT INTO research_revisions(publication_id,revision,title,abstract,category,kind,body,created_at) VALUES (?,?,?,?,?,?,?,?)',
                       (item,1,title,'Public summary',category,kind,'Body <script>alert(1)</script>',when))
            db.execute('UPDATE research_publications SET state=?,published_revision=1 WHERE id=?',(state,item))
            db.execute('INSERT INTO research_revision_tags VALUES (?,?,?)',(item,1,'Тег <b>'))
        return item

    def repo(self,name,visibility='public'):
        self.assertEqual(self.alice.create_repo(name,visibility)['status'],303)
        with self.app.storage.connect() as db:
            return db.execute('SELECT id FROM repositories WHERE name=?',(name,)).fetchone()[0]

    def test_research_hub_empty_and_new_draft(self):
        html=self.get(self.guest,'/research')
        self.assertIn('Каталог исследований',html);self.assertIn('0 результатов',html)
        self.assertNotIn('Мои заметки',html)
        for tab in ('accessible','mine','drafts','bookmarks','notes'):
            self.assertEqual(self.guest.request('/research?tab='+tab)['status'],303)
        path=self.make_draft()
        body=self.get(self.alice,path)
        self.assertIn('Draft secret &lt;script&gt;',body)
        self.assertIn('Версия черновика: 1',body)
        self.assertNotIn('<script>',body)
        self.get(self.bob,path,404);self.get(self.guest,path,404)
        item=path.rsplit('/',1)[1]
        self.get(self.guest,'/research/work/'+item,404)
        self.assertIn('Draft secret &lt;script&gt;',self.get(self.alice,'/research?tab=drafts'))
        for client in (self.guest,self.bob,self.alice):
            self.assertNotIn('Draft secret', self.get(client,'/research?q=Draft'))
        self.assertIn('0 результатов',self.get(self.bob,'/research?tab=drafts'))
        self.assertNotIn('Draft secret',self.get(self.guest,'/u/alice'))
        self.assertEqual(self.alice.request('/research/new','POST',{'title':'CSRF'},use_csrf=False)['status'],403)
        self.post(self.alice,'/research/new',{'title':'X','kind':'bad','category':'development','scope':'public'},400)
        self.post(self.alice,'/research/new',{'title':'x'*121,'kind':'article','category':'development','scope':'personal'},400)
        self.get(self.alice,'/research?tab=unknown',404)

    def test_catalog_published_snapshot_filters_dates_and_escape(self):
        pub=self.publish_fixture('Исследование SQLite <b>',kind='experiment',category='data')
        self.publish_fixture('Другой отчёт',kind='report',category='engineering',when=NOW+86400)
        self.publish_fixture('Личная работа',scope='personal')
        self.publish_fixture('Скрытая работа',hidden=1)
        self.publish_fixture('Архив работы',state='archived')
        with self.app.storage.connect() as db:
            db.execute('INSERT INTO research_drafts(publication_id,base_revision,title,abstract,category,kind,body,updated_at) VALUES (?,?,?,?,?,?,?,?)',
                       (pub,1,'НЕОПУБЛИКОВАННЫЙ НОВЫЙ ЗАГОЛОВОК','draft summary','ai','guide','draft body',NOW+123))
            db.execute('INSERT INTO research_draft_tags VALUES (?,?)',(pub,'draft-secret-tag'))
        for client in (self.alice,self.bob,self.guest):
            html=self.get(client,'/research')
            self.assertIn('2 результатов',html);self.assertIn('Исследование SQLite &lt;b&gt;',html)
            self.assertNotIn('Личная работа',html);self.assertNotIn('Скрытая работа',html)
            self.assertNotIn('Архив работы',html);self.assertNotIn('НЕОПУБЛИКОВАННЫЙ',html)
            self.assertNotIn('draft-secret-tag',html)
        html=self.get(self.guest,'/research?q=ИССЛЕДОВАНИЕ&category=data&kind=experiment&author=alice')
        self.assertIn('1 результатов',html);self.assertIn('Исследование SQLite',html)
        self.assertNotIn('Другой отчёт',html)
        html=self.get(self.guest,'/research?from=2026-01-01&to=2026-01-01')
        self.assertIn('1 результатов',html);self.assertNotIn('Другой отчёт',html)
        self.get(self.guest,'/research?from=2026-02-31',400)
        self.get(self.guest,'/research?from=2026-01-02&to=2026-01-01',400)
        detail=self.get(self.guest,f'/research/work/{pub}')
        self.assertIn('Body &lt;script&gt;alert(1)&lt;/script&gt;',detail)
        self.assertIn('Тег &lt;b&gt;',detail);self.assertNotIn('draft-secret-tag',detail)
        self.assertNotIn('draft body',detail);self.assertNotIn('<script>',detail)
        self.get(self.bob,f'/research/draft/{pub}',404)
        self.assertIn('НЕОПУБЛИКОВАННЫЙ',self.get(self.alice,f'/research/draft/{pub}'))

    def test_repo_acl_live_revocation_and_create_permissions(self):
        private=self.repo('secret-repo','private');public=self.repo('public-repo')
        private_pub=self.publish_fixture('Closed research',scope='repository',repo_id=private)
        public_pub=self.publish_fixture('Open research',scope='repository',repo_id=public)
        private_draft=self.make_draft(scope='repository',repo_id=str(private),title='Private draft')
        self.get(self.bob,private_draft,404)
        self.get(self.bob,f'/research/work/{private_pub}',404)
        self.assertIn('Open research',self.get(self.guest,'/research'))
        self.assertNotIn('Closed research',self.get(self.guest,'/research'))
        self.assertNotIn('secret-repo',self.get(self.bob,'/research/new'))
        payload={'title':'Bob work','abstract':'x','kind':'article','category':'data','scope':'repository','repo_id':private}
        self.post(self.bob,'/research/new',payload,404)
        with self.app.storage.connect() as db:
            db.execute('INSERT INTO repo_members VALUES (?,?,?,?)',(private,self.b,'reader',NOW))
        self.assertIn('Closed research',self.get(self.bob,'/research?tab=accessible'))
        self.assertNotIn('Closed research',self.get(self.bob,'/research'))
        self.assertIn('secret-repo',self.get(self.bob,f'/research/work/{private_pub}'))
        self.post(self.bob,'/research/new',payload,404)
        self.post(self.bob,'/research/bookmark',{'item':private_pub,'enabled':'yes'})
        self.assertIn('Closed research',self.get(self.bob,'/research?tab=bookmarks'))
        self.assertNotIn('Closed research',self.get(self.carol,'/research?tab=bookmarks'))
        with self.app.storage.connect() as db:
            db.execute("UPDATE repo_members SET role='contributor' WHERE repo_id=? AND user_id=?",(private,self.b))
        path=self.post(self.bob,'/research/new',payload)
        self.assertIn('Bob work',self.get(self.bob,path))
        self.get(self.alice,path,404)  # даже владелец проекта не читает чужой черновик
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(private,self.b))
            db.execute('UPDATE repositories SET hidden=1 WHERE id=?',(public,))
            db.execute('UPDATE users SET admin=1 WHERE id=?',(self.c,))
        for route in (path,f'/research/work/{private_pub}',f'/research/work/{public_pub}'):
            self.get(self.bob,route,404)
        self.get(self.carol,f'/research/work/{private_pub}',404)  # админ не получает спецдоступ
        self.assertIn('0 результатов',self.get(self.bob,'/research?tab=bookmarks'))
        self.assertIn('0 результатов',self.get(self.bob,'/research?tab=accessible'))
        self.assertNotIn('Open research',self.get(self.alice,'/research'))
        self.assertIn('Open research',self.get(self.alice,'/research?tab=accessible'))
        self.post(self.bob,'/research/bookmark',{'item':private_pub,'enabled':'no'})

    def test_personal_archive_notes_and_bookmarks_scope(self):
        personal=self.publish_fixture('Personal findings',scope='personal')
        archived=self.publish_fixture('Archived findings',state='archived')
        public=self.publish_fixture('Public findings',author=self.b)
        self.assertIn('Personal findings',self.get(self.alice,'/research?tab=mine'))
        self.assertIn('Archived findings',self.get(self.alice,'/research?tab=mine'))
        self.get(self.bob,f'/research/work/{personal}',404);self.get(self.bob,f'/research/work/{archived}',404)
        self.get(self.alice,f'/research/work/{archived}')
        self.post(self.bob,'/research/bookmark',{'item':personal,'enabled':'yes'},404)
        self.post(self.alice,'/research/bookmark',{'item':public,'enabled':'yes'})
        self.post(self.alice,'/research/bookmark',{'item':public,'enabled':'yes'})
        self.assertIn('1 результатов',self.get(self.alice,'/research?tab=bookmarks'))
        self.assertIn('0 результатов',self.get(self.bob,'/research?tab=bookmarks'))
        with self.app.storage.connect() as db:
            folder=db.execute("INSERT INTO research_note_folders(owner_id,name) VALUES (?,?)",(self.a,'Личное')).lastrowid
            note=db.execute('INSERT INTO research_notes(owner_id,folder_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                            (self.a,folder,'Личная заметка <b>','Secret text <script>',NOW,NOW)).lastrowid
        self.assertIn('Личная заметка &lt;b&gt;',self.get(self.alice,'/research?tab=notes&q=ЛИЧНАЯ'))
        self.assertNotIn('Личная заметка',self.get(self.bob,'/research?tab=notes'))
        self.assertIn('Secret text &lt;script&gt;',self.get(self.alice,f'/research/note/{note}'))
        self.get(self.bob,f'/research/note/{note}',404);self.get(self.guest,f'/research/note/{note}',404)

    def test_pagination_filters_before_count(self):
        for i in range(22):
            self.publish_fixture(f'Visible item {i:02}',when=NOW+i)
        for i in range(25):
            self.publish_fixture(f'Hidden item {i:02}',scope='personal',author=self.a,when=NOW+100+i)
        html=self.get(self.guest,'/research')
        self.assertIn('22 результатов',html);self.assertIn('Далее',html)
        self.assertIn('Visible item 21',html);self.assertNotIn('Visible item 00',html)
        self.assertNotIn('Hidden item',html)
        second=self.get(self.guest,'/research?page=2')
        self.assertIn('Visible item 00',second);self.assertNotIn('Visible item 21',second)
        self.assertIn('22 результатов',second)
        self.assertIn('Visible item 00',self.get(self.guest,'/research?sort=oldest'))
        self.assertIn('0 результатов',self.get(self.guest,'/research?q=Hidden'))

    def test_schema_constraints_and_immutable_revision(self):
        first=self.publish_fixture('One')
        second=self.publish_fixture('Two')
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE research_revisions SET title='changed' WHERE publication_id=?",(first,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE research_publications SET scope='repository' WHERE id=?",(first,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE research_publications SET published_revision=999 WHERE id=?",(first,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO research_bookmarks(owner_id,created_at) VALUES (?,?)',(self.a,NOW))
            folder=db.execute('INSERT INTO research_note_folders(owner_id,name) VALUES (?,?)',(self.a,'Private')).lastrowid
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO research_notes(owner_id,folder_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',(self.b,folder,'Bad','x',NOW,NOW))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO research_comments(publication_id,revision,author_id,body,created_at) VALUES (?,?,?,?,?)',(first,99,self.b,'bad',NOW))
            comment=db.execute('INSERT INTO research_comments(publication_id,revision,author_id,body,created_at) VALUES (?,1,?,?,?)',(first,self.b,'ok',NOW)).lastrowid
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('INSERT INTO research_reports(reporter_id,publication_id,comment_id,reason,created_at) VALUES (?,?,?,?,?)',(self.b,second,comment,'scope',NOW))


    def editor_payload(self,version=1,base=0,**changes):
        data={'version':version,'base_revision':base,'title':'Technical report',
              'abstract':'Test abstract','kind':'report','category':'engineering',
              'body':'# Method\n\nOld text <script>\n\n```c\nreturn 1;\n```',
              'tags':'SQLite, C, sqlite','license':'CC BY 4.0'}
        data.update(changes)
        return data

    def test_publication_full_lifecycle_and_preview(self):
        path=self.make_draft(title='Initial draft');item=int(path.rsplit('/',1)[1])
        work=f'/research/work/{item}'
        payload=self.editor_payload()
        preview=self.alice.request(path+'/preview','POST',payload)
        self.assertEqual(preview['status'],200)
        self.assertIn('Предпросмотр несохранённых изменений',preview['body'])
        from darckhub import markdown
        self.assertIn(markdown.render(payload['body']),preview['body'])
        self.assertNotIn('Опубликовать ревизию',preview['body'])
        self.assertIn('Initial draft',self.get(self.alice,path))
        self.get(self.guest,work,404)
        self.post(self.alice,path+'/save',payload)
        self.assertIn('Версия черновика: 2',self.get(self.alice,path))
        self.post(self.alice,path+'/save',payload,409)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0},400)
        self.post(self.alice,work+'/publish',{'version':1,'base_revision':0,'confirm':'yes'},409)
        self.get(self.guest,work,404)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        public=self.get(self.guest,work)
        self.assertIn('Technical report',public)
        self.assertIn(markdown.render(payload['body']),public)
        self.assertIn('Old text &lt;script&gt;',public)
        self.assertIn('CC BY 4.0',public)
        self.assertIn('<span class="tag">sqlite</span>',public)
        self.assertNotIn('<script>',public)
        self.assertIn('Technical report',self.get(self.guest,'/research'))
        self.get(self.alice,path,404)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'},409)
        download=self.guest.request(work+'/revision/1/download')
        self.assertEqual(download['status'],200)
        self.assertEqual(download['body'],payload['body'])
        self.assertEqual(download['headers']['Content-Type'],'text/plain; charset=utf-8')
        self.assertEqual(download['headers']['Content-Disposition'],f'attachment; filename="research-{item}-r1.md"')
        self.assertEqual(download['headers']['X-Content-Type-Options'],'nosniff')
        self.assertIn("script-src 'none'",download['headers']['Content-Security-Policy'])
        self.post(self.alice,work+'/edit',{'revision':1})
        copy=self.get(self.alice,path)
        self.assertIn('CC BY 4.0',copy)
        self.assertIn('c, sqlite',copy)
        self.post(self.alice,work+'/edit',{'revision':1},409)
        self.post(self.alice,path+'/save',self.editor_payload(base=1,title='Updated report',body='New text <img>',tags='new'))
        self.assertNotIn('Updated report',self.get(self.guest,work))
        self.assertNotIn('Updated report',self.get(self.guest,work+'/history'))
        self.get(self.guest,work+'/revision/2',404)
        self.get(self.bob,path,404)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'},409)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':1,'confirm':'yes'})
        self.assertIn('Updated report',self.get(self.guest,work))
        old=self.get(self.guest,work+'/revision/1')
        self.assertIn('Technical report',old)
        self.assertIn('sqlite',old)
        self.assertNotIn('<span class="tag">new</span>',old)
        self.assertIn('r1 · Technical report',self.get(self.guest,work+'/history'))
        diff=self.get(self.guest,work+'/compare?from=1&to=2')
        self.assertIn('Old text &lt;script&gt;',diff)
        self.assertIn('New text &lt;img&gt;',diff)
        self.assertIn('diff-add',diff)
        self.assertNotIn('<script>',diff)
        self.post(self.alice,work+'/archive',{'revision':1,'confirm':'yes'},409)
        self.post(self.alice,work+'/archive',{'revision':2,'confirm':'yes'})
        for suffix in ('','/history','/revision/1','/revision/2/download','/compare?from=1&to=2'):
            self.get(self.guest,work+suffix,404)
            self.get(self.bob,work+suffix,404)
            self.get(self.alice,work+suffix)
        self.assertNotIn('Updated report',self.get(self.guest,'/research'))
        self.post(self.alice,work+'/restore',{'revision':2,'confirm':'yes'})
        self.assertIn('Updated report',self.get(self.guest,work))
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_revisions WHERE publication_id=?',(item,)).fetchone()[0],2)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())

    def test_publication_acl_mutations_and_revoke(self):
        repo=self.repo('research-private','private')
        with self.app.storage.connect() as db:
            db.execute('INSERT INTO repo_members VALUES (?,?,?,?)',(repo,self.b,'contributor',NOW))
        path=self.make_draft(self.bob,scope='repository',repo_id=repo,title='Private publication')
        item=int(path.rsplit('/',1)[1]);work=f'/research/work/{item}'
        self.post(self.alice,path+'/save',self.editor_payload(),404)
        self.post(self.bob,path+'/save',self.editor_payload(title='Private publication'))
        self.post(self.bob,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        self.assertIn('Private publication',self.get(self.alice,work))
        for suffix in ('','/history','/revision/1','/revision/1/download','/compare?from=1&to=1'):
            self.get(self.guest,work+suffix,404)
            self.get(self.carol,work+suffix,404)
        self.post(self.alice,work+'/edit',{'revision':1},404)
        self.post(self.bob,work+'/edit',{'revision':1})
        with self.app.storage.connect() as db:
            db.execute("UPDATE repo_members SET role='reader' WHERE repo_id=? AND user_id=?",(repo,self.b))
        self.get(self.bob,path)
        self.post(self.bob,path+'/save',self.editor_payload(base=1),404)
        self.post(self.bob,work+'/publish',{'version':1,'base_revision':1,'confirm':'yes'},404)
        self.post(self.bob,work+'/archive',{'revision':1,'confirm':'yes'},404)
        with self.app.storage.connect() as db:
            db.execute('DELETE FROM repo_members WHERE repo_id=? AND user_id=?',(repo,self.b))
            db.execute('UPDATE users SET admin=1 WHERE id=?',(self.c,))
        for suffix in ('','/history','/revision/1','/revision/1/download','/compare?from=1&to=1'):
            self.get(self.bob,work+suffix,404)
            self.get(self.carol,work+suffix,404)
        self.get(self.bob,path,404)

    def test_publication_validation_csrf_and_rollback(self):
        path=self.make_draft(scope='personal');item=int(path.rsplit('/',1)[1])
        work=f'/research/work/{item}'
        for changes in ({'title':''},{'kind':'bad'},{'license':'X'*121},{'tags':'z'*33},{'tags':','.join('tag'+str(n) for n in range(13))},{'body':'x\x00y'}):
            self.post(self.alice,path+'/save',self.editor_payload(**changes),400)
        for body in ('😀'*4096+'\n'+('😀'*4096+'\n')*3,'x'*4097,'\n'*4096):
            self.post(self.alice,path+'/save',self.editor_payload(body=body),413)
        self.assertEqual(self.alice.request(path+'/save','POST',self.editor_payload(),use_csrf=False)['status'],403)
        self.post(self.alice,work+'/publish',{'version':1,'base_revision':0,'confirm':'yes'},400)
        # Клиент не может изменить область/репозиторий через редактор.
        self.post(self.alice,path+'/save',self.editor_payload(scope='public',repo_id=999))
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'},303)
        self.get(self.guest,work,404)
        self.post(self.alice,work+'/edit',{'revision':1})
        self.post(self.alice,path+'/save',self.editor_payload(base=1,body='New version'))
        # Ошибка после вставки снимка должна откатить все таблицы, включая теги.
        with self.app.storage.connect() as db:
            db.execute("""CREATE TRIGGER test_fail_publish BEFORE UPDATE OF published_revision ON research_publications
                BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':1,'confirm':'yes'},500)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT published_revision FROM research_publications WHERE id=?',(item,)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM research_revisions WHERE publication_id=?',(item,)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT version FROM research_drafts WHERE publication_id=?',(item,)).fetchone()[0],2)
            db.execute('DROP TRIGGER test_fail_publish')
            db.execute('UPDATE research_publications SET hidden=1 WHERE id=?',(item,))
        for suffix in ('','/history','/revision/1/download','/compare?from=1&to=1'):
            self.get(self.alice,work+suffix,404)
        self.get(self.alice,path,404)
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':1,'confirm':'yes'},404)

    def test_parallel_saves_only_one_wins(self):
        from concurrent.futures import ThreadPoolExecutor
        path=self.make_draft()
        def save(title):
            client=Client(self.app)
            client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
            return client.request(path+'/save','POST',self.editor_payload(title=title))['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(save,('Parallel A','Parallel B')))
        self.assertEqual(sorted(result),[303,409])
        self.assertIn('Версия черновика: 2',self.get(self.alice,path))

    def test_parallel_publications_only_one_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        path=self.make_draft()
        item=int(path.rsplit('/',1)[1])
        work=f'/research/work/{item}'
        self.post(self.alice,path+'/save',self.editor_payload())
        def publish(_):
            client=Client(self.app)
            client.cookie,client.csrf=self.alice.cookie,self.alice.csrf
            return client.request(work+'/publish','POST',{'version':2,'base_revision':0,'confirm':'yes'})['status']
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(publish,range(2)))
        self.assertEqual(sorted(result),[303,409])
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM research_revisions WHERE publication_id=?',(item,)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM research_drafts WHERE publication_id=?',(item,)).fetchone()[0],0)

    def test_diff_limits_and_revision_ids(self):
        path=self.make_draft()
        work='/research/work/'+path.rsplit('/',1)[1]
        self.post(self.alice,path+'/save',self.editor_payload(body='x\n'*1001))
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':0,'confirm':'yes'})
        self.post(self.alice,work+'/edit',{'revision':1})
        self.post(self.alice,path+'/save',self.editor_payload(base=1,body='y\n'*1001))
        self.post(self.alice,work+'/publish',{'version':2,'base_revision':1,'confirm':'yes'})
        self.assertIn('Большой материал',self.get(self.guest,work+'/compare?from=1&to=2'))
        self.get(self.guest,work+'/revision/999',404)
        self.get(self.guest,work+'/compare?from=1&to=999',404)
        self.get(self.guest,work+'/revision/1/download/invalid',404)
        self.get(self.guest,work+'/revision/-1',404)
        self.get(self.guest,work+'/compare?from=foo&to=1',404)


class ResearchMigrationTests(unittest.TestCase):
    def legacy(self,root):
        """Схема v0.4.0 без Research, реальные Git-объекты и метаданные."""
        root.mkdir()
        repos=root/'repositories';repos.mkdir()
        git=GitStore(repos);sid=uuid.uuid4().hex
        git.init(sid,'legacy','alice')
        original=git.head(sid)
        git.commit_file(sid,'alice','doc.txt','Retained history','Legacy commit',expected_head=original)
        with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db, db:
            db.executescript(SCHEMA)
            db.execute('PRAGMA foreign_keys=ON')
            for n in ('alice','bob'):
                db.execute('INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES (?,?,?,?)',
                           (n,password_hash('local-password-123'),digest('recovery-'+n),NOW))
            db.execute("INSERT INTO repositories(owner_id,name,description,language,visibility,storage_id,created_at,updated_at) VALUES (1,'legacy','Old','Python','private',?,?,?)",(sid,NOW,NOW))
            db.execute('INSERT INTO repo_members VALUES (1,2,?,?)',('reader',NOW))
            db.execute('INSERT INTO issues(repo_id,author_id,title,body,created_at,updated_at) VALUES (1,2,?,?,?,?)',('Old issue','Body',NOW,NOW))
            db.execute("INSERT INTO organizations(slug,name,description,owner_id,visibility,created_at) VALUES ('old-lab','Old lab','Old',1,'private',?)",(NOW,))
            db.execute('INSERT INTO org_members VALUES (1,2,?,?)',('member',NOW))
            db.execute('INSERT INTO follows VALUES (2,1,?)',(NOW,))
        return sid,git.head(sid)

    def snapshot(self,path):
        with closing(sqlite3.connect(path/'darckhub.sqlite3')) as db, db:
            tables=[x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'research_%' AND name NOT LIKE 'account_%' AND name NOT LIKE 'dh_fts_%' AND name<>'personal_repo_topics' AND name NOT IN ('developer_release_drafts','secret_config','git_operations_applied') ORDER BY name")]
            return {name:db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for name in tables}

    def test_real_v04_migration_restart_restore(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'legacy';sid,head=self.legacy(root)
            before=self.snapshot(root)
            backup=Path(d)/'backup';shutil.copytree(root,backup)
            app=Application(root)
            self.assertEqual(self.snapshot(root),before)
            self.assertEqual(app.git.head(sid),head);self.assertEqual(len(app.git.history(sid)),2)
            self.assertEqual(app.git.read(sid,'doc.txt'),'Retained history')
            with app.storage.connect() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue(research_schema.TABLES.issubset(tables))
                self.assertEqual(db.execute('SELECT count(*) FROM personal_repo_topics').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM developer_release_drafts').fetchone()[0],0)
            Application(root)
            self.assertEqual(self.snapshot(root),before)
            restored=Path(d)/'restored';shutil.copytree(backup,restored)
            self.assertEqual(self.snapshot(restored),before)
            restored_app=Application(restored)
            self.assertEqual(restored_app.git.head(sid),head)
            self.assertEqual(self.snapshot(restored),before)

    def test_failed_migration_rolls_back_and_future_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'legacy';self.legacy(root)
            before=self.snapshot(root)
            with patch.object(research_schema,'SCHEMA',research_schema.SCHEMA+'\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.DatabaseError): Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db, db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'research_%'").fetchone()[0],0)
                db.execute('PRAGMA user_version=999')
            with self.assertRaises(sqlite3.DatabaseError): Storage(root)
            self.assertEqual(self.snapshot(root),before)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db, db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],999)

    def test_incomplete_migrated_schema_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'legacy';self.legacy(root)
            Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db, db:
                db.execute('DROP TRIGGER research_revision_immutable')
            with self.assertRaises(sqlite3.DatabaseError): Storage(root)
            with closing(sqlite3.connect(root/'darckhub.sqlite3')) as db, db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],research_schema.SCHEMA_VERSION)
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='research_revision_immutable'").fetchone())
