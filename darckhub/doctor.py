"""Локальная диагностика хранилища. SQLite открывается в режиме read-only."""
import re
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from . import __version__, research_schema, account_security, discovery, developer, secrets_store
from .gitstore import git_env, GIT_CONFIG
from .git_process import capture
from .git_limits import isolation_mode
from .storage import SCHEMA, schema_errors

REQUIRED = set(re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', SCHEMA)) | research_schema.TABLES | account_security.TABLES | discovery.TABLES | developer.TABLES | {"secret_config", "git_operations_applied"}


def valid_git(folder, deep=False):
    if (folder.is_symlink() or not folder.is_dir() or
            not (folder/'HEAD').is_file() or not (folder/'objects').is_dir()):
        return False
    def run(*args, output=True, data=None):
        return capture(['git',f'--git-dir={folder}',*GIT_CONFIG,*args],data,git_env(),timeout=30 if deep else 5)
    try:
        bare=run('rev-parse','--is-bare-repository')
        head=run('symbolic-ref','HEAD')
        branch=run('rev-parse','--verify','refs/heads/main^{commit}')
        refs=run('for-each-ref','--format=%(objectname) %(refname)')
        if (bare.returncode or bare.stdout.strip()!=b'true' or head.returncode or
                head.stdout.strip()!=b'refs/heads/main' or branch.returncode or
                refs.returncode or refs.stderr or not all(re.fullmatch(rb'[0-9a-f]{40} refs/(?:heads|tags)/.+',r)
                                          for r in refs.stdout.splitlines())):
            return False
        rows=[ref.split(b' ',1) for ref in refs.stdout.splitlines()]
        objects=run('cat-file','--batch-check=%(objectname) %(objecttype)',
                    data=b''.join(oid+b'\n' for oid, _ in rows))
        resolved=objects.stdout.splitlines()
        if objects.returncode or objects.stderr or len(resolved)!=len(rows):
            return False
        for (oid,ref), obj in zip(rows,resolved):
            parts=obj.split()
            if len(parts)!=2 or parts[0]!=oid or parts[1] not in (b'commit',b'tree',b'blob',b'tag'):
                return False
            if ref.startswith(b'refs/heads/') and parts[1]!=b'commit':
                return False
        return not deep or run('fsck','--full','--no-reflogs',output=False).returncode==0
    except (OSError,subprocess.TimeoutExpired):
        return False


def diagnose(data_dir, deep=False):
    root=Path(data_dir).resolve()
    report={'version':__version__,'expected_schema':research_schema.SCHEMA_VERSION,'schema':None,
            'git_isolation':isolation_mode(),'staging_leftovers':len(list(root.glob('.dh-stage-*'))),
            'git_available':False,'database_readable':False,'quick_check':False,
            'foreign_keys_ok':False,'required_tables_ok':False,'repository_root_exists':(root/'repositories').is_dir(),
            'repositories':None,'missing_or_invalid_repositories':None,
            'required_schema_ok':False,'schema_errors':[], 'orphan_repositories':None,'deep':deep, 'secrets_ok':False,'journal_ok':False,'pending_git_operations':None}
    if shutil.which('git'):
        try:
            proc=capture(['git','--version'],None,git_env(),timeout=5)
            report['git_available']=proc.returncode==0
        except (OSError,subprocess.TimeoutExpired):
            pass
    try:
        # mode=ro rejects absent databases without creating files or running schema migrations.
        with closing(sqlite3.connect((root/'darckhub.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            db.execute('BEGIN')
            report['schema']=db.execute('PRAGMA user_version').fetchone()[0]
            report['database_readable']=True
            report['quick_check']=db.execute('PRAGMA quick_check(1)').fetchone()==('ok',)
            report['foreign_keys_ok']=db.execute('PRAGMA foreign_key_check').fetchone() is None
            tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            report['required_tables_ok']=REQUIRED.issubset(tables)
            report['schema_errors']=schema_errors(db)
            report['required_schema_ok']=not report['schema_errors']
            report['secrets_ok']=secrets_store.verify(root,db)
            journal=root/'git-journal.sqlite3'
            if journal.is_file() and not journal.is_symlink():
                try:
                    with closing(sqlite3.connect(journal.as_uri()+'?mode=ro',uri=True,timeout=5)) as sidecar:
                        report['pending_git_operations']=sidecar.execute('SELECT count(*) FROM intents').fetchone()[0]
                        report['journal_ok']=sidecar.execute('PRAGMA quick_check(1)').fetchone()==('ok',)
                except sqlite3.Error:
                    pass
            if 'repositories' in tables:
                count=missing=0
                known=set()
                repo_root=root/'repositories'
                for sid, in db.execute('SELECT storage_id FROM repositories'):
                    count+=1
                    if not isinstance(sid,str) or not re.fullmatch(r'[0-9a-f]{32}',sid):
                        missing+=1
                        continue
                    folder=repo_root/(sid+'.git')
                    known.add(folder.name)
                    if not valid_git(folder,deep):
                        missing+=1
                report['repositories'],report['missing_or_invalid_repositories']=count,missing
                if repo_root.is_dir():
                    report['orphan_repositories']=sum(1 for child in repo_root.iterdir()
                        if child.name.endswith('.git') and child.name not in known)
    except (sqlite3.Error,OSError):
        # Do not expose paths, raw DB errors or user data.
        report['database_readable']=False
    report['ok']=bool(report['git_available'] and report['database_readable'] and report['quick_check'] and
                      report['foreign_keys_ok'] and report['required_tables_ok'] and report['required_schema_ok'] and report['repository_root_exists'] and
                      report['secrets_ok'] and report['journal_ok'] and report['pending_git_operations']==0 and
                      report['schema']==report['expected_schema'] and report['missing_or_invalid_repositories']==0 and report['orphan_repositories']==0)
    return report


def render(report):
    fmt=lambda value:'OK' if value else 'НЕ ПРОЙДЕНО'
    return '\n'.join([
        f"DarckHub {report['version']} · локальная диагностика",
        f"Git: {fmt(report['git_available'])} · {report['git_isolation']}",
        f"Временные Git-каталоги: {report['staging_leftovers']} (проверяйте при остановленном сервере)",
        f"SQLite: {fmt(report['database_readable'])}",
        f"Схема: {report['schema'] if report['schema'] is not None else 'недоступна'} / {report['expected_schema']}",
        f"Проверка структуры SQLite: {fmt(report['quick_check'])}",
        f"Внешние ключи: {fmt(report['foreign_keys_ok'])}",
        f"Обязательные таблицы: {fmt(report['required_tables_ok'])}",
        f"Обязательная схема: {fmt(report['required_schema_ok'])}",
        f"Ключ и секреты TOTP: {fmt(report['secrets_ok'])}",
        f"Журнал Git: {fmt(report['journal_ok'])} · ожидают сверки: {report['pending_git_operations']}",
        f"Каталог Git: {fmt(report['repository_root_exists'])}",
        f"Репозитории: {report['repositories'] if report['repositories'] is not None else 'недоступно'}",
        f"Отсутствующие или некорректные каталоги: {report['missing_or_invalid_repositories'] if report['missing_or_invalid_repositories'] is not None else 'недоступно'}",
        f"Неучтённые Git-каталоги: {report['orphan_repositories'] if report['orphan_repositories'] is not None else 'недоступно'}",
        f"Итог: {fmt(report['ok'])}",
        "Глубокая проверка git fsck." if report['deep'] else "Быстрая проверка Git; используйте --deep для git fsck.",
        "Диагностика не заменяет резервное копирование.",
    ])
