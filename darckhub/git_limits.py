"""Ограничения ресурсов Git. Никакого preexec_fn в многопоточном процессе."""
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024


@dataclass(frozen=True)
class ProcessPolicy:
    memory: int = 512 * MIB
    job_memory: int = 768 * MIB
    cpu_seconds: int = 20
    job_cpu_seconds: int = 30
    file_bytes: int = 80 * MIB
    processes: int = 32
    descriptors: int = 256


DEFAULT = ProcessPolicy()


class Cgroup:
    """Optional v2 delegation. A configured but unusable group is an error."""
    def __init__(self, parent, policy):
        parent = Path(parent)
        if not parent.is_absolute() or not (parent / 'cgroup.controllers').is_file():
            raise OSError('Некорректный делегированный cgroup v2')
        self.path = parent / ('darckhub-' + uuid.uuid4().hex)
        self.path.mkdir()
        try:
            values = {'memory.max': str(policy.job_memory), 'pids.max': str(policy.processes),
                      'cpu.max': '100000 100000', 'memory.swap.max': '0'}
            for file, value in values.items():
                target = self.path / file
                if not target.is_file():
                    raise OSError('Контроллер cgroup не делегирован')
                target.write_text(value, encoding='ascii')
                if target.read_text(encoding='ascii').strip() != value:
                    raise OSError('Лимит cgroup не применён')
            if not (self.path / 'cgroup.kill').is_file():
                raise OSError('cgroup.kill недоступен')
        except BaseException:
            self.path.rmdir()
            raise

    def kill(self):
        (self.path / 'cgroup.kill').write_text('1', encoding='ascii')

    def close(self):
        self.kill()
        for attempt in range(50):
            try:
                self.path.rmdir()
                return
            except OSError:
                if attempt == 49:
                    raise
                time.sleep(.02)


def posix_command(args, policy, group=None):
    if sys.platform.startswith('linux') and shutil.which('prlimit'):
        command = [shutil.which('prlimit'), '--as='+str(policy.memory),
                   '--cpu='+str(policy.cpu_seconds), '--fsize='+str(policy.file_bytes),
                   '--nofile='+str(policy.descriptors), '--core=0', '--', *args]
    else:
        command = [sys.executable, '-I', '-S', str(Path(__file__).with_name('git_worker.py')),
                   str(policy.memory), str(policy.cpu_seconds), str(policy.file_bytes),
                   str(policy.descriptors), *args]
    if group:
        # Fixed script, all variable values are positional parameters.
        command = ['/bin/sh', '-c', 'printf "%s" "$$" > "$1/cgroup.procs" || exit 125; shift; exec "$@"',
                   'darckhub-cgroup', str(group.path), *command]
    return command


class IsolatedProcess:
    def __init__(self, args, policy, **kwargs):
        self.group = self.job = None
        self.proc = None
        try:
            if os.name == 'nt':
                from .windows_job import WindowsJob
                self.job = WindowsJob(policy)
                self.proc = subprocess.Popen(args, creationflags=0x00000004, **kwargs)
                self.job.attach_and_resume(self.proc.pid)
            elif os.name == 'posix':
                cgroup = os.environ.get('DARCKHUB_GIT_CGROUP')
                if cgroup:
                    if not sys.platform.startswith('linux'):
                        raise OSError('cgroup v2 поддерживается только Linux')
                    self.group = Cgroup(cgroup, policy)
                self.proc = subprocess.Popen(posix_command(args, policy, self.group),
                                             start_new_session=True, **kwargs)
            else:
                raise OSError('Платформа не поддерживает ограничения Git')
        except BaseException:
            if self.proc is not None:
                with contextlib.suppress(OSError):
                    self.proc.kill()
                    self.proc.wait(timeout=5)
                for pipe in (self.proc.stdout, self.proc.stderr):
                    if pipe:
                        pipe.close()
            self.close()
            raise

    def kill(self):
        if self.job:
            self.job.terminate()
        if self.group:
            self.group.kill()
        if self.proc and os.name == 'posix':
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        # Even on successful exit, don't leave orphan descendants.
        try:
            if self.proc:
                self.kill()
                self.proc.wait(timeout=5)
        finally:
            try:
                if self.job:
                    self.job.close()
                    self.job = None
            finally:
                if self.group:
                    self.group.close()
                    self.group = None


def isolation_mode():
    if os.name == 'nt':
        return 'windows-job'
    if os.name == 'posix':
        return 'cgroup-v2+rlimit' if os.environ.get('DARCKHUB_GIT_CGROUP') else 'rlimit-process-group'
    return 'unsupported'
