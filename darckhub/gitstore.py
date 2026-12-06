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
    # Do not inherit application credentials, API tokens or arbitrary GIT_* overrides.
    allowed = {'PATH','SYSTEMROOT','SYSTEMDRIVE','WINDIR','COMSPEC','PATHEXT',
               'TEMP','TMP','TMPDIR','HOME','USERPROFILE','HOMEDRIVE','HOMEPATH',
               'APPDATA','LOCALAPPDATA','PROGRAMFILES','PROGRAMFILES(X86)','PROGRAMDATA'}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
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

    def run(self, folder, *args, data=None, extra_env=None, strict_stderr=False):
        env = git_env()
        env.update(extra_env or {})
        try:
            result = subprocess.run(["git", f"--git-dir={folder}", "-c", "core.hooksPath=" + os.devnull,
                                     *args], input=data, capture_output=True, timeout=15, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError("Git недоступен или превышено время операции") from exc
        if result.returncode or (strict_stderr and result.stderr):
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

    def raw_ref(self, storage_id, ref):
        if not any(ref.startswith(prefix) and safe_ref(ref[len(prefix):])
                   for prefix in ('refs/heads/', 'refs/tags/')):
            raise GitError('Недопустимый ref в журнале')
        folder = self.folder(storage_id)
        rows = self.run(folder, 'for-each-ref', '--format=%(objectname) %(refname)', ref,
                        strict_stderr=True).decode('ascii').splitlines()
        for row in rows:
            oid, name = row.split(' ', 1)
            if name == ref:
                if not OBJECT_ID.fullmatch(oid):
                    raise GitError('Недопустимый объект Git')
                self.run(folder, 'cat-file', '-e', oid)
                return oid
        return '0' * 40

    def resolve(self, storage_id, ref="refs/heads/main"):
        if ref not in self.refs(storage_id):
            raise GitError("Ветка или тег не найдены")
        oid = self.run(self.folder(storage_id), "rev-parse", "--verify", ref + "^{commit}").decode().strip()
        if not OBJECT_ID.fullmatch(oid):
            raise GitError("Некорректный объект Git")
        return oid

    def reachable_commit(self, storage_id, oid):
        """Полный SHA и достижимость из видимых веток/тегов, не произвольный объект."""
        if not OBJECT_ID.fullmatch(oid):
            raise GitError("Коммит не найден")
        folder=self.folder(storage_id)
        if self.run(folder,'cat-file','-t',oid).strip()!=b'commit':
            raise GitError("Коммит не найден")
        containing=self.run(folder,'for-each-ref','--contains='+oid,'--format=%(refname)','refs/heads/','refs/tags/')
        allowed=set(self.refs(storage_id))
        if not any(raw.decode('utf-8','replace') in allowed for raw in containing.splitlines()):
            raise GitError("Коммит не найден")
        return oid

    def head(self, storage_id, ref="refs/heads/main"):
        return self.resolve(storage_id, ref)

    def size(self, storage_id):
        return sum(f.stat().st_size for f in self.folder(storage_id).rglob('*') if f.is_file() and not f.is_symlink())

    def check_write(self, storage_id):
        if self.size(storage_id) >= MAX_REPO_BYTES:
            raise GitError("Достигнут лимит объёма репозитория")

    def create_ref(self, storage_id, kind, name, source, before_ref=None):
        self.check_write(storage_id)
        if kind not in ('branch','tag') or not safe_ref(name):
            raise GitError("Недопустимое имя ветки или тега")
        ref = ('refs/heads/' if kind=='branch' else 'refs/tags/') + name
        folder = self.folder(storage_id)
        self.run(folder, 'check-ref-format', ref)
        oid = self.resolve(storage_id, source)
        if ref in self.refs(storage_id):
            raise GitError("Ветка или тег с таким именем уже существуют")
        if before_ref:
            before_ref(ref, '0' * len(oid), oid)
        self.run(folder, 'update-ref', ref, oid, '0' * len(oid))
        return ref

    def file_page(self, storage_id, oid, page=1):
        if not OBJECT_ID.fullmatch(oid):
            raise GitError("Некорректный объект Git")
        page=max(1,page)
        # Count eligible regular files across the whole tree; retain only a bounded page.
        entries = self.run(self.folder(storage_id), "ls-tree", "-r", "-z", oid)
        total = 0
        result, last_page = [], []
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, kind, blob = metadata.decode().split()
            if kind != "blob" or mode not in ("100644", "100755"):
                continue
            try:
                name = path.decode('utf-8')
            except UnicodeDecodeError:
                continue
            if any(ord(c)<32 or ord(c)==127 for c in name):
                continue
            if total % MAX_FILES == 0:
                last_page = []
            last_page.append((name, blob))
            if (page-1)*MAX_FILES <= total < page*MAX_FILES:
                result.append((name, blob))
            total += 1
        pages = max(1, (total + MAX_FILES - 1) // MAX_FILES)
        return (last_page if page>pages else result), total, min(page,pages)

    def files_at(self, storage_id, oid):
        return self.file_page(storage_id, oid)[0]

    def files(self, storage_id, ref="refs/heads/main"):
        return self.files_at(storage_id, self.resolve(storage_id, ref))

    def file_entry(self, storage_id, oid, path):
        # Literal exact match, not a Git pathspec or revision expression.
        if not OBJECT_ID.fullmatch(oid) or not path or any(ord(c)<32 or ord(c)==127 for c in path):
            return None
        raw = self.run(self.folder(storage_id), "--literal-pathspecs", "ls-tree", "--full-tree", "-z", oid, "--", path)
        for entry in raw.split(b"\0"):
            if entry:
                metadata, name = entry.split(b"\t",1)
                if name == path.encode('utf-8'):
                    mode, kind, blob = metadata.decode().split()
                    return mode, kind, blob
        return None

    def read_at(self, storage_id, path, oid):
        entry = self.file_entry(storage_id, oid, path)
        if not entry or entry[0] not in ('100644','100755') or entry[1]!='blob' or not OBJECT_ID.fullmatch(entry[2]):
            raise GitError("Файл не найден")
        folder = self.folder(storage_id)
        blob = entry[2]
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

    def read(self, storage_id, path, ref="refs/heads/main"):
        return self.read_at(storage_id,path,self.resolve(storage_id,ref))

    def history(self, storage_id, ref="refs/heads/main"):
        oid = self.resolve(storage_id,ref)
        output = self.run(self.folder(storage_id), "log", "-30", "-z", "--format=%H%x00%an%x00%at%x00%s", oid, '--')
        fields = output.decode('utf-8','replace').split('\0')
        rows = []
        for i in range(0,len(fields)-3,4):
            h, author, timestamp, subject = fields[i:i+4]
            if OBJECT_ID.fullmatch(h) and timestamp.isdigit() and int(timestamp)<=253402300799:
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
                    expected_head=None, ref="refs/heads/main", before_ref=None):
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
        existing = self.file_entry(storage_id, parent, path) if parent else None
        if existing and (existing[0] not in ('100644','100755') or existing[1] != 'blob'):
            raise GitError("Редактор не изменяет специальные Git-объекты")
        mode = existing[0] if existing else '100644'
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            env = {"GIT_INDEX_FILE": str(Path(temp) / "index"),
                   "GIT_AUTHOR_NAME": username, "GIT_COMMITTER_NAME": username,
                   "GIT_AUTHOR_EMAIL": f"{username}@darckhub.invalid",
                   "GIT_COMMITTER_EMAIL": f"{username}@darckhub.invalid"}
            if parent:
                self.run(folder, "read-tree", parent, extra_env=env)
            oid = self.run(folder, "hash-object", "-w", "--stdin", data=content.encode(), extra_env=env).decode().strip()
            self.run(folder, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}", extra_env=env)
            tree = self.run(folder, "write-tree", extra_env=env).decode().strip()
            args = ["commit-tree", tree, "-m", message]
            if parent:
                args.extend(["-p", parent])
            commit = self.run(folder, *args, extra_env=env).decode().strip()
            if before_ref:
                before_ref(ref, parent or "0" * len(commit), commit)
            self.run(folder, "update-ref", ref, commit, parent or "0" * len(commit), extra_env=env)
            return commit

    def fork(self, source_id, target_id):
        """Независимая bare-копия публичного проекта, без hardlinks и общих объектов."""
        source=self.folder(source_id)
        target=self.folder(target_id)
        if self.size(source_id)>MAX_REPO_BYTES or target.exists():
            raise GitError('Не удалось создать форк: превышен размер или каталог занят')
        try:
            result=subprocess.run(['git','-c','core.hooksPath='+os.devnull,'clone','--bare',
                                   '--no-local','--no-hardlinks','--template=','--',str(source),str(target)],
                                  capture_output=True,timeout=30,env=git_env())
            if result.returncode:
                raise GitError('Git не смог создать форк')
            # Не оставляем remote со служебным файловым путём исходного проекта.
            self.run(target,'config','--remove-section','remote.origin')
        except (OSError,subprocess.TimeoutExpired,GitError) as exc:
            shutil.rmtree(target,ignore_errors=True)
            raise GitError('Git не смог создать форк') from exc

    def import_commit(self, target_folder, source_id, oid):
        if not OBJECT_ID.fullmatch(oid):
            raise GitError('Некорректный объект Git')
        # Источник задаётся внутренним UUID из базы. Не передаются URL или произвольные refspec.
        self.run(target_folder,'-c','fetch.fsckObjects=true','fetch','--no-tags','--no-recurse-submodules',
                 '--no-write-fetch-head','--',str(self.folder(source_id)),oid)

    def diff_objects(self, folder, left, right):
        if not OBJECT_ID.fullmatch(left) or not OBJECT_ID.fullmatch(right):
            raise GitError('Некорректный объект Git')
        flags=('--no-ext-diff','--no-textconv','--no-color','--no-renames')
        stat=self.run(folder,'diff',*flags,'--stat',left,right,'--').decode('utf-8','replace')
        patch=self.run(folder,'diff',*flags,'--patch',left,right,'--')
        return stat[:24000],patch[:MAX_FILE].decode('utf-8','replace'),len(patch)>MAX_FILE

    def request_diff(self, target_id, source_id, target_oid, source_oid):
        if target_id==source_id:
            folder=self.folder(target_id)
            base=self.run(folder,'merge-base',target_oid,source_oid).decode().strip()
            return self.diff_objects(folder,base,source_oid)
        # Просмотр MR из форка не добавляет объекты в основной репозиторий.
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            folder=Path(temp)/'review.git'
            self.run(folder,'init','--bare','--template=','--object-format=sha1')
            self.import_commit(folder,target_id,target_oid)
            self.import_commit(folder,source_id,source_oid)
            base=self.run(folder,'merge-base',target_oid,source_oid).decode().strip()
            return self.diff_objects(folder,base,source_oid)

    def merge_request(self, target_id, source_id, target_ref, source_ref,
                      expected_target, expected_source, username, number, before_ref=None):
        """Слияние рассмотренного снимка. CAS защищает целевую ветку; конфликт не меняет refs."""
        if not target_ref.startswith('refs/heads/') or not source_ref.startswith('refs/heads/'):
            raise GitError('MR может объединять только ветки')
        self.check_write(target_id)
        if self.resolve(target_id,target_ref)!=expected_target or self.resolve(source_id,source_ref)!=expected_source:
            raise GitError('Ветки изменились. Обновите снимок MR и проверьте diff повторно.')
        folder=self.folder(target_id)
        if target_id!=source_id:
            if self.size(source_id)+self.size(target_id)>MAX_REPO_BYTES:
                raise GitError('Недостаточно места для импорта изменений форка')
            self.import_commit(folder,source_id,expected_source)
        try:
            base=self.run(folder,'merge-base',expected_target,expected_source).decode().strip()
        except GitError as exc:
            raise GitError('Ветки не имеют общей истории') from exc
        if base==expected_source:
            raise GitError('Все изменения уже включены в целевую ветку')
        if base==expected_target:
            merged=expected_source
        else:
            try:
                tree=self.run(folder,'merge-tree','--write-tree',expected_target,expected_source).decode().splitlines()[0]
            except (GitError,IndexError) as exc:
                raise GitError('Конфликт слияния или недоступен merge-tree. Исправьте изменения в Git.') from exc
            if not OBJECT_ID.fullmatch(tree):
                raise GitError('Не удалось объединить деревья Git')
            env={'GIT_AUTHOR_NAME':username,'GIT_COMMITTER_NAME':username,
                 'GIT_AUTHOR_EMAIL':username+'@darckhub.invalid','GIT_COMMITTER_EMAIL':username+'@darckhub.invalid'}
            merged=self.run(folder,'commit-tree',tree,'-p',expected_target,'-p',expected_source,
                            '-m',f'Merge request #{number}',extra_env=env).decode().strip()
        if not OBJECT_ID.fullmatch(merged):
            raise GitError('Не удалось создать коммит слияния')
        if before_ref:
            before_ref(target_ref, expected_target, merged)
        self.run(folder,'update-ref',target_ref,merged,expected_target)
        return merged
