"""Хранилище настоящих bare Git-репозиториев без выполнения пользовательского кода."""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

MAX_FILE = 128 * 1024
PATH_PART = re.compile(r"[a-zA-Z0-9_.-]{1,80}\Z")
OBJECT_ID = re.compile(r"[0-9a-f]{40,64}\Z")


class GitError(Exception):
    pass


def safe_path(path):
    return (0 < len(path) <= 240 and all(PATH_PART.fullmatch(x) and
            x.lower() not in (".", "..", ".git") for x in path.split("/")))


class GitStore:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def folder(self, storage_id):
        if not re.fullmatch(r"[0-9a-f]{32}", storage_id):
            raise GitError("Неверный идентификатор хранилища")
        return self.root / (storage_id + ".git")

    def run(self, folder, *args, data=None, extra_env=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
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
            self.run(folder, "init", "--bare", "--initial-branch=main", "--template=")
            self.commit_file(storage_id, username, "README.md", f"# {name}\n\nНовый репозиторий DarckHub.\n",
                             "Создание репозитория", initial=True)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def head(self, storage_id):
        return self.run(self.folder(storage_id), "rev-parse", "refs/heads/main").decode().strip()

    def files(self, storage_id):
        folder = self.folder(storage_id)
        result = []
        for entry in self.run(folder, "ls-tree", "-r", "-z", "refs/heads/main").split(b"\0"):
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.decode().split()
            if kind == "blob" and mode in ("100644", "100755"):
                result.append((path.decode("utf-8", "replace"), oid))
        return result

    def read(self, storage_id, path):
        for filename, oid in self.files(storage_id):
            if filename == path and OBJECT_ID.fullmatch(oid):
                folder = self.folder(storage_id)
                size = int(self.run(folder, "cat-file", "-s", oid))
                if size > MAX_FILE:
                    raise GitError("Файл слишком большой для просмотра")
                raw = self.run(folder, "cat-file", "blob", oid)
                if b"\0" in raw:
                    raise GitError("Двоичные файлы пока не отображаются")
                return raw.decode("utf-8", "replace")
        raise GitError("Файл не найден")

    def history(self, storage_id):
        output = self.run(self.folder(storage_id), "log", "-30", "--format=%h%x00%an%x00%at%x00%s", "refs/heads/main")
        return [line.decode("utf-8", "replace").split("\0", 3) for line in output.splitlines()]

    def commit_file(self, storage_id, username, path, content, message, initial=False, expected_head=None):
        if not safe_path(path) or len(content.encode("utf-8")) > MAX_FILE:
            raise GitError("Недопустимый путь или размер файла")
        if not message.strip() or len(message) > 160 or "\n" in message or "\r" in message:
            raise GitError("Нужен короткий однострочный комментарий коммита")
        folder = self.folder(storage_id)
        parent = None if initial else self.head(storage_id)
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
            self.run(folder, "update-ref", "refs/heads/main", commit, parent or "0" * 40, extra_env=env)
            return commit
