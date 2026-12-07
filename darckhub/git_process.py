"""Ограниченный вывод, deadline и изоляция дерева Git-процессов."""
import subprocess
import tempfile
import threading
import time

from .git_limits import DEFAULT, IsolatedProcess


class ProcessLimit(OSError):
    pass


SLOTS = threading.BoundedSemaphore(4)
MAX_CAPTURE = 16 * 1024 * 1024
MAX_STDERR = 256 * 1024


def bounded_process(args, body, env, *, timeout, limit, with_stderr=False, policy=DEFAULT):
    """Output remains in an anonymous file; failures terminate the entire job.

    with_stderr preserves bounded diagnostics for internal checks only.
    All budgets apply before Git executes.
    """
    if not SLOTS.acquire(timeout=min(timeout,5)):
        raise ProcessLimit('Git worker limit')
    output = None
    errors = None
    success = False
    try:
        output = tempfile.TemporaryFile()
        errors = tempfile.TemporaryFile()
        with tempfile.TemporaryFile() as input_file:
            input_file.write(body or b'')
            input_file.seek(0)
            job = IsolatedProcess(args, policy, stdin=input_file, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env)
            proc = job.proc
            failed = threading.Event()
            readers = []
            def drain(pipe, destination, budget):
                try:
                    while data := pipe.read(min(65536,budget+1)):
                        if len(data)>budget:
                            failed.set()
                            return
                        destination.write(data)
                        budget -= len(data)
                except (OSError,ValueError):
                    failed.set()
            try:
                for pipe, dest, cap in ((proc.stdout,output,limit),(proc.stderr,errors,MAX_STDERR)):
                    reader = threading.Thread(target=drain,args=(pipe,dest,cap),daemon=True)
                    readers.append(reader)
                    reader.start()
                deadline = time.monotonic()+timeout
                while any(reader.is_alive() for reader in readers) or proc.poll() is None:
                    if failed.is_set() or time.monotonic()>=deadline:
                        raise ProcessLimit('Git output or timeout limit')
                    failed.wait(.005)
                if failed.is_set():
                    raise ProcessLimit('Git output limit')
                code = proc.wait()
            finally:
                try:
                    job.close()
                finally:
                    for reader in readers:
                        reader.join(timeout=5)
                    if any(reader.is_alive() for reader in readers):
                        raise ProcessLimit('Git pipe did not close')
                    for pipe in (proc.stdout,proc.stderr):
                        pipe.close()
        output.seek(0)
        errors.seek(0)
        stderr = errors.read()
        success = True
        return (output,code,stderr) if with_stderr else (output,code)
    except subprocess.TimeoutExpired as exc:
        raise ProcessLimit('Git timeout') from exc
    finally:
        if errors is not None:
            errors.close()
        if output is not None and not success:
            output.close()
        SLOTS.release()


def capture(args, body, env, *, timeout=15, limit=MAX_CAPTURE):
    stream,code,stderr=bounded_process(args,body,env,timeout=timeout,limit=limit,with_stderr=True)
    with stream:
        return subprocess.CompletedProcess(args,code,stream.read(),stderr)


class FileBody:
    """WSGI iterable for a completed and validated Git payload."""
    def __init__(self, stream, length):
        self.stream, self.length = stream, length

    def __iter__(self):
        try:
            while data := self.stream.read(65536):
                yield data
        finally:
            self.close()

    def close(self):
        self.stream.close()
