"""Локальный запуск и управление администратором."""
import argparse
import os
import shutil
from pathlib import Path
from wsgiref.simple_server import make_server, WSGIRequestHandler

from . import __version__
from .app import Application
from .storage import Storage


class QuietHandler(WSGIRequestHandler):
    # Не записываем URL, Cookie, IP или параметры форм в журналы.
    def log_message(self, format, *args):
        pass


def main():
    parser=argparse.ArgumentParser(description='DarckHub — локальная версия')
    parser.add_argument('--data',default=os.environ.get('DARCKHUB_DATA','data'),type=Path)
    parser.add_argument('--version',action='version',version=__version__)
    sub=parser.add_subparsers(dest='command',required=True)
    serve=sub.add_parser('serve',help='Запустить локальный сервер')
    serve.add_argument('--port',type=int,default=8766)
    admin=sub.add_parser('set-admin',help='Назначить или снять администратора')
    admin.add_argument('username');admin.add_argument('--revoke',action='store_true')
    args=parser.parse_args()
    if args.command=='set-admin':
        store=Storage(args.data)
        with store.connect() as db:
            updated=db.execute('UPDATE users SET admin=? WHERE username=?',(int(not args.revoke),args.username.lower())).rowcount
        if not updated:
            parser.error('Аккаунт не найден. Сначала зарегистрируйтесь.')
        print('Права администратора обновлены.')
        return
    if not shutil.which('git'):
        parser.error('Git не найден в PATH. Установите Git.')
    if not 1<=args.port<=65535:
        parser.error('Порт должен быть от 1 до 65535.')
    os.umask(0o077)
    app=Application(args.data)
    with make_server('127.0.0.1',args.port,app,handler_class=QuietHandler) as server:
        print(f'DarckHub {__version__}: http://127.0.0.1:{args.port}',flush=True)
        print('Локальный сервер разработки. Не предназначен для публичной сети.',flush=True)
        try:server.serve_forever()
        except KeyboardInterrupt:print('\nСервер остановлен.')


if __name__=='__main__':
    main()
