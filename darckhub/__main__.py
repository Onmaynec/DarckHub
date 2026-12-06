"""Локальный запуск и управление администратором."""
import argparse
import json
import getpass
import sys
import tarfile
import os
import shutil
import ssl
import sqlite3
from pathlib import Path
from wsgiref.simple_server import make_server, WSGIRequestHandler

from . import __version__
from .app import Application
from .storage import Storage
from .operations import data_lock, Metrics, production_server


class QuietHandler(WSGIRequestHandler):
    # Не записываем URL, Cookie, IP или параметры форм в журналы.
    def get_environ(self):
        env=super().get_environ()
        if isinstance(self.connection,ssl.SSLSocket):
            env["HTTPS"]="on"
        return env

    def log_message(self, format, *args):
        pass


def main():
    parser=argparse.ArgumentParser(description='DarckHub — локальная версия')
    parser.add_argument('--data',default=os.environ.get('DARCKHUB_DATA','data'),type=Path)
    parser.add_argument('--version',action='version',version=__version__)
    sub=parser.add_subparsers(dest='command',required=True)
    serve=sub.add_parser('serve',help='Запустить локальный сервер')
    serve.add_argument('--threads',type=int,default=4,help='HTTP-воркеры (2–8)')
    serve.add_argument('--port',type=int,default=8766)
    serve.add_argument('--tls-cert',type=Path,help='PEM-сертификат HTTPS для localhost')
    serve.add_argument('--tls-key',type=Path,help='Закрытый PEM-ключ HTTPS')
    doctor=sub.add_parser('doctor',help='Проверить структуру локального хранилища без изменений')
    doctor.add_argument('--json',action='store_true',help='Вывести JSON-отчёт')
    doctor.add_argument('--deep',action='store_true',help='Проверить все Git-объекты через fsck')
    admin=sub.add_parser('set-admin',help='Назначить или снять администратора')
    admin.add_argument('username');admin.add_argument('--revoke',action='store_true')
    for command in ('backup','restore'):
        cmd=sub.add_parser(command,help='Создать зашифрованную офлайн-копию' if command=='backup' else 'Восстановить в новый каталог')
        cmd.add_argument('archive',type=Path)
    args=parser.parse_args()
    if args.command in ('backup','restore'):
        from .backup import backup, restore
        from cryptography.exceptions import InvalidTag
        os.umask(0o077)
        if not sys.stdin.isatty():
            parser.error('Введите пароль интерактивно в терминале.')
        password=getpass.getpass('Пароль копии: ')
        if args.command=='backup' and password!=getpass.getpass('Повторите пароль: '):
            parser.error('Пароли не совпадают.')
        try:
            if args.command=='backup':
                backup(args.data,args.archive,password)
            else:
                restore(args.archive,args.data,password)
        except (ValueError,OSError,InvalidTag,sqlite3.Error,tarfile.TarError):
            parser.error('Операция не выполнена: проверьте пароль, остановку сервера, doctor и путь.')
        print('Операция успешно завершена; копия проверена.')
        return
    if args.command=='doctor':
        from .doctor import diagnose,render
        report=diagnose(args.data,deep=args.deep)
        print(json.dumps(report,ensure_ascii=False,indent=2) if args.json else render(report))
        raise SystemExit(0 if report['ok'] else 1)
    os.umask(0o077)
    if args.command=='set-admin':
        try:
            with data_lock(args.data):
                store=Storage(args.data)
                with store.connect() as db:
                    updated=db.execute('UPDATE users SET admin=? WHERE username=?',(int(not args.revoke),args.username.lower())).rowcount
        except (OSError,sqlite3.Error):
            parser.error('Хранилище занято или недоступно; остановите сервер.')
        if not updated:
            parser.error('Аккаунт не найден. Сначала зарегистрируйтесь.')
        print('Права администратора обновлены.')
        return
    if not shutil.which('git'):
        parser.error('Git не найден в PATH. Установите Git.')
    if not 2<=args.threads<=8:
        parser.error('Число воркеров должно быть от 2 до 8.')
    if not 1<=args.port<=65535:
        parser.error('Порт должен быть от 1 до 65535.')
    if bool(args.tls_cert)!=bool(args.tls_key):
        parser.error('Укажите оба параметра --tls-cert и --tls-key.')
    tls=None
    if args.tls_cert:
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version=ssl.TLSVersion.TLSv1_2
        try:
            tls.load_cert_chain(args.tls_cert,args.tls_key)
        except (ssl.SSLError,OSError):
            parser.error('Не удалось загрузить TLS-сертификат и ключ.')
    try:
        with data_lock(args.data):
            app=Application(args.data,require_https=bool(tls))
            scheme='https' if tls else 'http'
            print(f'DarckHub {__version__}: {scheme}://127.0.0.1:{args.port}',flush=True)
            if tls:
                print('Локальный HTTPS-сервер разработки.',flush=True)
                with make_server('127.0.0.1',args.port,app,handler_class=QuietHandler) as server:
                    server.socket=tls.wrap_socket(server.socket,server_side=True)
                    server.serve_forever()
            else:
                print('Waitress · локальная эксплуатационная beta; публичный доступ запрещён.',flush=True)
                server=production_server(Metrics(app,log=lambda line: print(line,flush=True)),args.port,args.threads)
                try:
                    server.run()
                finally:
                    # Do not release the directory lock while worker threads are operating.
                    server.task_dispatcher.shutdown(timeout=60)
                    server.close()
    except KeyboardInterrupt:
        print('Сервер остановлен.')
    except (sqlite3.Error,OSError):
        parser.error('Хранилище или порт недоступны. Остановите другой экземпляр, выполните doctor.')


if __name__=='__main__':
    main()
