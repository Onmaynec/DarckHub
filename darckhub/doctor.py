"""Локальная диагностика хранилища. SQLite открывается в режиме read-only."""
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from . import __version__, research_schema, account_security, discovery, developer
from .gitstore import git_env
from .storage import SCHEMA

REQUIRED = set(re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', SCHEMA)) | research_schema.TABLES | account_security.TABLES | discovery.TABLES | developer.TABLES


def diagnose(data_dir):
    root=Path(data_dir).resolve()
    report={'version':__version__,'expected_schema':research_schema.SCHEMA_VERSION,'schema':None,
            'git_available':False,'database_readable':False,'quick_check':False,
            'foreign_keys_ok':False,'required_tables_ok':False,'repository_root_exists':(root/'repositories').is_dir(),
            'repositories':None,'missing_or_invalid_repositories':None}
    if shutil.which('git'):
        try:
            proc=subprocess.run(['git','--version'],capture_output=True,timeout=5,env=git_env())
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
            if 'repositories' in tables:
                count=missing=0
                repo_root=root/'repositories'
                for sid, in db.execute('SELECT storage_id FROM repositories'):
                    count+=1
                    if not isinstance(sid,str) or not re.fullmatch(r'[0-9a-f]{32}',sid):
                        missing+=1
                        continue
                    folder=repo_root/(sid+'.git')
                    if not folder.is_dir() or not (folder/'HEAD').is_file() or not (folder/'objects').is_dir():
                        missing+=1
                report['repositories'],report['missing_or_invalid_repositories']=count,missing
    except (sqlite3.Error,OSError):
        # Do not expose paths, raw DB errors or user data.
        report['database_readable']=False
    report['ok']=bool(report['git_available'] and report['database_readable'] and report['quick_check'] and
                      report['foreign_keys_ok'] and report['required_tables_ok'] and report['repository_root_exists'] and
                      report['schema']==report['expected_schema'] and report['missing_or_invalid_repositories']==0)
    return report


def render(report):
    fmt=lambda value:'OK' if value else 'НЕ ПРОЙДЕНО'
    return '\n'.join([
        f"DarckHub {report['version']} · локальная диагностика",
        f"Git: {fmt(report['git_available'])}",
        f"SQLite: {fmt(report['database_readable'])}",
        f"Схема: {report['schema'] if report['schema'] is not None else 'недоступна'} / {report['expected_schema']}",
        f"Проверка структуры SQLite: {fmt(report['quick_check'])}",
        f"Внешние ключи: {fmt(report['foreign_keys_ok'])}",
        f"Обязательные таблицы: {fmt(report['required_tables_ok'])}",
        f"Каталог Git: {fmt(report['repository_root_exists'])}",
        f"Репозитории: {report['repositories'] if report['repositories'] is not None else 'недоступно'}",
        f"Отсутствующие или некорректные каталоги: {report['missing_or_invalid_repositories'] if report['missing_or_invalid_repositories'] is not None else 'недоступно'}",
        f"Итог: {fmt(report['ok'])}",
        "Только диагностика структуры; не проверяет все Git-объекты и не заменяет резервное копирование.",
    ])
