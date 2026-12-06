"""Эксплуатационные примитивы: один владелец каталога и безопасная телеметрия."""
import contextlib
import json
import logging
import os
import threading
import time
from pathlib import Path


@contextlib.contextmanager
def data_lock(root):
    root = Path(root).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / '.instance.lock'
    if path.is_symlink():
        raise OSError('Недопустимый файл блокировки')
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            if not handle.tell():
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class Metrics:
    """Только агрегаты процесса. Не записываем URL, IP, заголовки или исключения."""
    def __init__(self, app, *, log=None):
        self.app = app
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.completed = self.active = self.errors = self.elapsed_ms = 0
        self.log = log

    def snapshot(self):
        with self.lock:
            return dict(version=1, uptime_seconds=int(time.monotonic()-self.started),
                        completed=self.completed, active=self.active, errors=self.errors,
                        elapsed_ms=self.elapsed_ms)

    def __call__(self, env, start_response):
        from .http_types import HOST
        if (env.get('PATH_INFO') in ('/healthz', '/metrics') and
                env.get('REQUEST_METHOD') == 'GET' and HOST.fullmatch(env.get('HTTP_HOST', ''))):
            data = self.snapshot() if env['PATH_INFO'] == '/metrics' else {'process': 'ok'}
            body = json.dumps(data).encode('ascii')
            start_response('200 OK', [('Content-Type','application/json'),
                                      ('Cache-Control','no-store'),('Content-Length',str(len(body)))])
            return [body]
        with self.lock:
            self.active += 1
        started = time.monotonic()
        status = 500
        def start(value, headers, exc_info=None):
            nonlocal status
            status = int(value[:3])
            return start_response(value, headers, exc_info)

        def finish():
            elapsed = int((time.monotonic()-started)*1000)
            with self.lock:
                self.active -= 1
                self.completed += 1
                self.errors += int(status >= 500)
                self.elapsed_ms += elapsed
            if self.log:
                self.log(json.dumps({'event':'http_request','status':status,'duration_ms':elapsed}))
        try:
            result = self.app(env, start)
        except Exception:
            finish()
            raise

        def stream():
            nonlocal status
            try:
                yield from result
            except Exception:
                status = 500
                raise
            finally:
                try:
                    if hasattr(result, 'close'):
                        result.close()
                finally:
                    finish()
        return stream()


def production_server(app, port, threads=4):
    from waitress import create_server
    # Waitress error strings can include request fragments. Expose only aggregates.
    logger = logging.getLogger('waitress')
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    return create_server(app, host='127.0.0.1', port=port, threads=threads,
                         connection_limit=32, backlog=32, channel_timeout=15,
                         cleanup_interval=2, max_request_header_size=16384,
                         max_request_body_size=8*1024*1024, inbuf_overflow=256*1024,
                         outbuf_overflow=256*1024, outbuf_high_watermark=1024*1024,
                         clear_untrusted_proxy_headers=True, expose_tracebacks=False,
                         log_socket_errors=False, ident='DarckHub')
