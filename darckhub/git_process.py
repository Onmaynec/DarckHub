"""Ограниченный вывод subprocess без накопления произвольного пакета в RAM."""
import os
import signal
import subprocess
import tempfile
import threading
import time


class ProcessLimit(OSError):
    pass


def terminate(proc):
    if os.name == 'posix':
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        # Best effort on Windows: no Job Object / hard sandbox in this release.
        try:
            subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
        except (OSError,subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            proc.kill()


def bounded_process(args, body, env, *, timeout, limit):
    """Return (file, code). File ownership passes to caller only on success.

    A bounded reader writes at most limit bytes. On timeout or overflow the
    process group is killed on POSIX. No preexec_fn in the threaded server.
    """
    output = tempfile.TemporaryFile()
    error = []
    done = threading.Event()
    with tempfile.TemporaryFile() as input_file:
        input_file.write(body or b'')
        input_file.seek(0)
        try:
            proc = subprocess.Popen(args,stdin=input_file,stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,env=env,
                                    start_new_session=os.name=='posix')
        except BaseException:
            output.close()
            raise

        def drain():
            remaining = limit
            try:
                while data := proc.stdout.read(min(65536,remaining+1)):
                    if len(data)>remaining:
                        error.append('limit')
                        return
                    output.write(data)
                    remaining -= len(data)
            except OSError:
                error.append('io')
            finally:
                done.set()

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        deadline = time.monotonic()+timeout
        try:
            if not done.wait(timeout) or error:
                raise ProcessLimit('Git output or timeout limit')
            try:
                code = proc.wait(timeout=max(0,deadline-time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise ProcessLimit('Git timeout') from exc
        except BaseException:
            terminate(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            # If descendants retain a pipe on Windows, the reader owns cleanup.
            if done.wait(5):
                proc.stdout.close()
                output.close()
            else:
                def dispose():
                    done.wait()
                    proc.stdout.close()
                    output.close()
                threading.Thread(target=dispose,daemon=True).start()
            raise
        proc.stdout.close()
    output.seek(0)
    return output,code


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
