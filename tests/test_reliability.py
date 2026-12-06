"""Регрессии v0.8.1: исправления аудита, только временные данные."""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from darckhub import views
from darckhub.app import Application
from darckhub.doctor import diagnose
from darckhub.gitstore import GitError, MAX_FILES
from darckhub.storage import Storage
from test_app import Client, PASSWORD


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.app=Application(self.root)
        self.alice, self.bob, self.guest=(Client(self.app) for _ in range(3))
        self.alice.register('alice')
        self.bob.register('bob')
        self.path='/repo/alice/sample'
        self.alice.create_repo('sample',description='Пример ПОИСКА Straße')
        with self.app.storage.connect() as db:
            self.rid,self.sid=db.execute("SELECT id,storage_id FROM repositories").fetchone()
        self.git=self.app.git
        self.folder=self.git.folder(self.sid)

    def commit_tree(self, entries):
        blob=self.git.run(self.folder,'hash-object','-w','--stdin',data=b'file content\n').decode().strip()
        raw=b''.join(f'{mode} blob {blob}\t{name}\0'.encode() for mode,name in entries)
        tree=self.git.run(self.folder,'mktree','-z',data=raw).decode().strip()
        previous=self.git.head(self.sid)
        env={'GIT_AUTHOR_NAME':'Alice','GIT_AUTHOR_EMAIL':'alice@example.invalid',
             'GIT_COMMITTER_NAME':'Alice','GIT_COMMITTER_EMAIL':'alice@example.invalid'}
        commit=self.git.run(self.folder,'commit-tree',tree,'-p',previous,'-m','Fixture',extra_env=env).decode().strip()
        self.git.run(self.folder,'update-ref','refs/heads/main',commit,previous)
        return commit

    def test_editor_preserves_mode_and_rejects_special_object(self):
        head=self.commit_tree([('100755','run.sh'),('120000','link')])
        form={'head':head,'file':'run.sh','content':'#!/bin/sh\necho ok\n','message':'Edit'}
        self.assertEqual(self.alice.request(self.path+'/edit','POST',form)['status'],303)
        head=self.git.head(self.sid)
        self.assertEqual(self.git.file_entry(self.sid,head,'run.sh')[0],'100755')
        self.assertEqual(self.git.read_at(self.sid,'run.sh',head),form['content'])
        form.update(head=head,file='link')
        self.assertEqual(self.alice.request(self.path+'/edit','POST',form)['status'],400)
        self.assertEqual(self.git.head(self.sid),head)
        self.assertEqual(self.git.file_entry(self.sid,head,'link')[0],'120000')

    def test_file_page_and_literal_direct_read(self):
        head=self.commit_tree([('100644',f'file-{i:04}.txt') for i in range(MAX_FILES+1)])
        first,total,page=self.git.file_page(self.sid,head,1)
        self.assertEqual((len(first),total,page),(MAX_FILES,MAX_FILES+1,1))
        second,total,page=self.git.file_page(self.sid,head,9999)
        self.assertEqual((len(second),total,page),(1,MAX_FILES+1,2))
        name=second[0][0]
        self.assertEqual(self.git.read_at(self.sid,name,head),'file content\n')
        with self.assertRaises(GitError):
            self.git.read_at(self.sid,'file-*.txt',head)
        result=self.guest.request(self.path+'?file='+name+'&files_page=2')
        self.assertEqual(result['status'],200)
        self.assertIn(f'{MAX_FILES+1} файлов',result['body'])
        self.assertIn('file content',result['body'])
        self.assertIn('files_page=1',result['body'])
        self.assertIn('file content',self.guest.request(self.path+'/snapshot/'+head+'?file='+name+'&files_page=2')['body'])
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET visibility='private'")
        self.assertEqual(self.guest.request(self.path+'?files_page=2')['status'],404)
        self.assertEqual(self.guest.request(self.path+'/snapshot/'+head+'?file='+name)['status'],404)
        # Editing an existing file beyond page one is not an attempt to add a new file.
        self.assertEqual(self.alice.request(self.path+'/edit','POST',{'head':head,'file':name,'content':'edited','message':'Update'})['status'],303)

    def test_schema_refuses_missing_index_trigger_or_table_without_mutation(self):
        for ddl in ('DROP INDEX repo_updated','DROP TRIGGER research_revision_immutable','DROP TABLE stars'):
            with self.subTest(ddl=ddl),tempfile.TemporaryDirectory() as directory:
                storage=Storage(directory)
                with storage.connect() as db:
                    db.execute(ddl)
                file=Path(directory)/'darckhub.sqlite3'
                before=file.read_bytes()
                report=diagnose(directory)
                self.assertFalse(report['ok'])
                self.assertFalse(report['required_schema_ok'])
                self.assertTrue(report['schema_errors'])
                with self.assertRaises(sqlite3.DatabaseError):
                    Storage(directory)
                self.assertEqual(file.read_bytes(),before)

    def test_doctor_checks_head_refs_orphans_and_objects(self):
        self.assertTrue(diagnose(self.root,deep=True)['ok'])
        head=self.folder/'HEAD'
        original=head.read_bytes()
        head.write_text('broken\n',encoding='utf-8')
        self.assertEqual(diagnose(self.root)['missing_or_invalid_repositories'],1)
        head.write_bytes(original)
        invalid=self.folder/'refs'/'heads'/'broken'
        invalid.write_text('1'*40+'\n',encoding='utf-8')
        self.assertFalse(diagnose(self.root)['ok'])
        invalid.unlink()
        orphan=self.app.storage.repo_root/'orphan.git'
        orphan.mkdir()
        self.assertEqual(diagnose(self.root)['orphan_repositories'],1)
        orphan.rmdir()
        blob=self.git.file_entry(self.sid,self.git.head(self.sid),'README.md')[2]
        object_file=self.folder/'objects'/blob[:2]/blob[2:]
        # Git for Windows marks loose objects read-only. Only the disposable fixture is changed.
        object_file.chmod(0o600)
        object_file.unlink()
        self.assertFalse(diagnose(self.root,deep=True)['ok'])

    def test_failed_actions_preserve_budget_and_commit_only_success(self):
        for _ in range(79):
            self.assertEqual(self.alice.request(self.path+'/mr-create','POST',{'source':'invalid'})['status'],400)
        self.assertEqual(self.alice.request(self.path+'/issue-create','POST',{'title':'Valid','body':'body'})['status'],303)
        self.assertEqual(self.alice.request(self.path+'/issue-create','POST',{'title':'Blocked','body':'body'})['status'],429)
        with self.app.storage.connect() as db:
            self.assertEqual(db.execute("SELECT count FROM attempts WHERE subject='collab:1'").fetchone()[0],80)
            self.assertEqual(db.execute('SELECT count(*) FROM issues').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM merge_requests').fetchone()[0],0)
        self.assertEqual(self.bob.request(self.path+'/issue-create','POST',{'title':'Independent','body':'body'})['status'],303)

    def test_known_account_not_locked_by_unrelated_attempts(self):
        now=int(time.time())
        with self.app.storage.connect() as db:
            db.executemany('INSERT OR REPLACE INTO attempts VALUES(?,?,?)',
                [('auth-unregistered:login',80,now),('global-auth',80,now),('login:alice',8,now)])
        self.assertEqual(self.guest.login('unknown')['status'],429)
        self.assertEqual(self.guest.login('alice',PASSWORD)['status'],429)
        self.assertEqual(self.guest.login('bob',PASSWORD)['status'],303)

    def test_bounded_highlighting_and_escape(self):
        line='<script>'+('x'*2000)+'</script>'
        with patch.object(views,'TOKEN_PATTERN') as regex:
            result=views.highlight(line,'example.py')
            regex.finditer.assert_not_called()
        self.assertIn('&lt;script&gt;',result)
        self.assertNotIn('<script>',result)
        self.assertIn('syntax-keyword',views.highlight('def example():','example.py'))

    def test_unicode_public_catalog_and_scope(self):
        self.alice.create_repo('private-other','private',description='Пример ПОИСКА')
        for q in ('поиска','ПОИСКА','STRASSE'):
            result=self.guest.request('/?q='+q)['body']
            self.assertIn('sample',result)
            self.assertNotIn('private-other',result)
        self.assertIn('sample',self.alice.request('/mine?q=поиска')['body'])

    def test_collaboration_lists_and_comment_pages(self):
        now=int(time.time())
        head=self.git.head(self.sid)
        with self.app.storage.connect() as db:
            db.executemany('INSERT INTO issues(repo_id,author_id,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                           [(self.rid,1,f'Task {i:03}','body',now,now) for i in range(101)])
            db.executemany('INSERT INTO merge_requests(repo_id,author_id,source_repo_id,source_ref,target_ref,source_oid,target_oid,title,body,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                           [(self.rid,1,self.rid,'refs/heads/feature','refs/heads/main',head,head,f'MR {i:03}','body',now,now) for i in range(101)])
            for table,field in [('issue_comments','issue_id'),('merge_comments','request_id')]:
                db.executemany(f'INSERT INTO {table}({field},author_id,body,created_at) VALUES (?,?,?,?)',
                               [(1,1,f'Comment {i:03}',now) for i in range(101)])
        for tab,label in (('issues','Task'),('merge','MR')):
            first=self.guest.request(self.path+f'?tab={tab}&state=all')
            self.assertIn(label+' 100',first['body'])
            self.assertNotIn(label+' 000',first['body'])
            second=self.guest.request(self.path+f'?tab={tab}&state=all&page=2')
            self.assertIn(label+' 000',second['body'])
            self.assertNotIn(label+' 100',second['body'])
            self.assertIn('state=all',second['body'])
            detail=self.guest.request(self.path+f'?tab={tab}&item=1&state=all&page=2&comments_page=2')
            self.assertEqual(detail['status'],200)
            self.assertIn('Comment 000',detail['body'])
            self.assertNotIn('Comment 100',detail['body'])
            self.assertIn('comments_page=1',detail['body'])
        with self.app.storage.connect() as db:
            db.execute("UPDATE repositories SET visibility='private'")
        self.assertEqual(self.guest.request(self.path+'?tab=issues&page=2')['status'],404)
