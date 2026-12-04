"""Bare Git-хранилище: безопасное чтение, refs и оптимистическая запись."""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

MAX_FILE = 128 * 1024
MAX_FILES = 2000
MAX_REPO_BYTES = 64 * 1024 * 1024
PATH_PART = re.compile(r"[a-zA-Z0-9_.-]{1,80}\Z")
OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
REF_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}\Z")


class GitError(Exception):
    pass


def safe_path(path):
    return (0 < len(path) <= 240 and all(PATH_PART.fullmatch(x) and
            x.lower() not in (".", "..", ".git") for x in path.split("/")))


def safe_ref(name):
    return bool(REF_NAME.fullmatch(name) and '..' not in name and
                all(p and not p.startswith('.') and not p.endswith(('.', '.lock'))
                    for p in name.split('/')))


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
    return env


class GitStore:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def folder(self, storage_id):
        if not re.fullmatch(r"[0-9a-f]{32}", storage_id):
            raise GitError("Неверный идентификатор хранилища")
        return self.root / (storage_id + ".git")

    def run(self, folder, *args, data=None, extra_env=None):
        env = git_env()
        env.update(extra_env or {})
        try:
            result = subprocess.run(["git", f"--git-dir={folder}", "-c", "core.hooksPath=" + os.devnull,
                                     *args], input=data, capture_output=True, timeout=15, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError("Git недоступен или превышено время операции") from exc
        if result.returncode:
            raise GitError("Операция Git не выполнена")
        return result.stdout

    def init(self, storage_id, name, username):
        folder = self.folder(storage_id)
        folder.mkdir(mode=0o700)
        try:
            self.run(folder, "init", "--bare", "--initial-branch=main", "--template=", "--object-format=sha1")
            self.commit_file(storage_id, username, "README.md", f"# {name}\n\nНовый репозиторий DarckHub.\n",
                             "Создание репозитория", initial=True)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def refs(self, storage_id):
        raw = self.run(self.folder(storage_id), "for-each-ref", "--format=%(refname)", "refs/heads/", "refs/tags/")
        # Только допустимые имена из явных namespaces. Они никогда не интерпретируются как rev-выражения.
        refs = []
        for item in raw.splitlines():
            name = item.decode('utf-8', 'replace')
            if any(name.startswith(prefix) and safe_ref(name[len(prefix):]) for prefix in ('refs/heads/','refs/tags/')):
                refs.append(name)
        return refs

    def resolve(self, storage_id, ref="refs/heads/main"):
        if ref not in self.refs(storage_id):
            raise GitError("Ветка или тег не найдены")
        oid = self.run(self.folder(storage_id), "rev-parse", "--verify", ref + "^{commit}").decode().strip()
        if not OBJECT_ID.fullmatch(oid):
            raise GitError("Некорректный объект Git")
        return oid

    def head(self, storage_id, ref="refs/heads/main"):
        return self.resolve(storage_id, ref)

    def size(self, storage_id):
        return sum(f.stat().st_size for f in self.folder(storage_id).rglob('*') if f.is_file() and not f.is_symlink())

    def check_write(self, storage_id):
        if self.size(storage_id) >= MAX_REPO_BYTES:
            raise GitError("Достигнут лимит объёма репозитория")

    def create_ref(self, storage_id, kind, name, source):
        self.check_write(storage_id)
        if kind not in ('branch','tag') or not safe_ref(name):
            raise GitError("Недопустимое имя ветки или тега")
        ref = ('refs/heads/' if kind=='branch' else 'refs/tags/') + name
        folder = self.folder(storage_id)
        self.run(folder, 'check-ref-format', ref)
        oid = self.resolve(storage_id, source)
        if ref in self.refs(storage_id):
            raise GitError("Ветка или тег с таким именем уже существуют")
        self.run(folder, 'update-ref', ref, oid, '0' * len(oid))
        return ref

    def files_at(self, storage_id, oid):
        if not OBJECT_ID.fullmatch(oid):
            raise GitError("Некорректный объект Git")
        result = []
        for entry in self.run(self.folder(storage_id), "ls-tree", "-r", "-z", oid).split(b"\0"):
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, kind, blob = metadata.decode().split()
            if kind == "blob" and mode in ("100644", "100755"):
                try:
                    name = path.decode('utf-8')
                except UnicodeDecodeError:
                    continue
                if any(ord(c)<32 or ord(c)==127 for c in name):
                    continue
                result.append((name, blob))
                if len(result) >= MAX_FILES:
                    break
        return result

    def files(self, storage_id, ref="refs/heads/main"):
        return self.files_at(storage_id, self.resolve(storage_id, ref))

    def read_at(self, storage_id, path, oid):
        for filename, blob in self.files_at(storage_id, oid):
            if filename == path and OBJECT_ID.fullmatch(blob):
                folder = self.folder(storage_id)
                size = int(self.run(folder, "cat-file", "-s", blob))
                if size > MAX_FILE:
                    raise GitError("Файл слишком большой для просмотра")
                raw = self.run(folder, "cat-file", "blob", blob)
                if b"\0" in raw:
                    raise GitError("Двоичные файлы пока не отображаются")
                try:
                    return raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise GitError("Файл не является текстом UTF-8")
        raise GitError("Файл не найден")

    def read(self, storage_id, path, ref="refs/heads/main"):
        return self.read_at(storage_id,path,self.resolve(storage_id,ref))

    def history(self, storage_id, ref="refs/heads/main"):
        oid = self.resolve(storage_id,ref)
        output = self.run(self.folder(storage_id), "log", "-30", "-z", "--format=%h%x00%an%x00%at%x00%s", oid, '--')
        fields = output.decode('utf-8','replace').split('\0')
        rows = []
        for i in range(0,len(fields)-3,4):
            h, author, timestamp, subject = fields[i:i+4]
            if re.fullmatch(r'[0-9a-f]{4,64}',h) and timestamp.isdigit() and int(timestamp)<=253402300799:
                rows.append([h,author,timestamp,subject])
        return rows

    def compare(self, storage_id, base, target):
        left,right = self.resolve(storage_id,base),self.resolve(storage_id,target)
        folder = self.folder(storage_id)
        flags = ('--no-ext-diff','--no-textconv','--no-color','--no-renames')
        stat = self.run(folder,'diff',*flags,'--stat',left,right,'--').decode('utf-8','replace')
        patch = self.run(folder,'diff',*flags,'--patch',left,right,'--')
        truncated = len(patch)>MAX_FILE
        return stat[:24000],patch[:MAX_FILE].decode('utf-8','replace'),truncated

    def commit_file(self, storage_id, username, path, content, message, initial=False,
                    expected_head=None, ref="refs/heads/main"):
        if not safe_path(path) or len(content.encode("utf-8")) > MAX_FILE:
            raise GitError("Недопустимый путь или размер файла")
        if not message.strip() or len(message) > 160 or "\n" in message or "\r" in message:
            raise GitError("Нужен короткий однострочный комментарий коммита")
        if not ref.startswith('refs/heads/') or not safe_ref(ref[len('refs/heads/'):]):
            raise GitError("Изменять можно только ветки")
        folder = self.folder(storage_id)
        if not initial:
            self.check_write(storage_id)
        parent = None if initial else self.head(storage_id,ref)
        if not initial and expected_head != parent:
            raise GitError("Ветка изменилась. Откройте редактор заново.")
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            env = {"GIT_INDEX_FILE": str(Path(temp) / "index"),
                   "GIT_AUTHOR_NAME": username, "GIT_COMMITTER_NAME": username,
                   "GIT_AUTHOR_EMAIL": f"{username}@darckhub.invalid",
                   "GIT_COMMITTER_EMAIL": f"{username}@darckhub.invalid"}
            if parent:
                self.run(folder, "read-tree", parent, extra_env=env)
            oid = self.run(folder, "hash-object", "-w", "--stdin", data=content.encode(), extra_env=env).decode().strip()
            self.run(folder, "update-index", "--add", "--cacheinfo", f"100644,{oid},{path}", extra_env=env)
            tree = self.run(folder, "write-tree", extra_env=env).decode().strip()
            args = ["commit-tree", tree, "-m", message]
            if parent:
                args.extend(["-p", parent])
            commit = self.run(folder, *args, extra_env=env).decode().strip()
            self.run(folder, "update-ref", ref, commit, parent or "0" * len(commit), extra_env=env)
            return commit
