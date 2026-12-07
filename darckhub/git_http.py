"""Smart HTTP только для локального Git-клиента. Без CGI-путей от пользователя."""
import base64
import binascii
import gzip
import io
import re
import time
import zlib
from dataclasses import dataclass
import os

from .gitstore import MAX_REPO_BYTES, GIT_CONFIG, GitStore, git_env, GitError, QuotaError, safe_ref
from .git_pack import inspect_pack, PackLimit
from .git_process import bounded_process, FileBody, ProcessLimit
from .security import TOKEN, digest, consume_attempt
from .access import role_for, can_view, can_write_ref, can_issue_token
from .repository_service import find_repository

MAX_REQUEST = 8 * 1024 * 1024
PATH = re.compile(r'/git/([a-z0-9][a-z0-9_-]{2,31})/([a-z0-9][a-z0-9_.-]{0,62})\.git/(info/refs|git-upload-pack|git-receive-pack)\Z')
TTL = 30 * 24 * 60 * 60
PREFIX = 'dhg_'


@dataclass
class GitResponse:
    body: bytes | FileBody = b''
    status: str = '200 OK'
    headers: tuple = ()
    mime: str = 'text/plain; charset=utf-8'
    uncertain: bool = False


def response(status, message, challenge=False):
    return GitResponse(message.encode('utf-8'),status,(("WWW-Authenticate",'Basic realm="DarckHub Git"'),) if challenge else ())


def denied():
    # Одинаковый ответ для неизвестного и недоступного приватного репозитория.
    return response('401 Unauthorized','Git authentication required.\n',True)


def credentials(env):
    auth = env.get('HTTP_AUTHORIZATION','')
    if not auth or len(auth)>512 or not auth.startswith('Basic '):
        return None
    try:
        user,secret = base64.b64decode(auth[6:],validate=True).decode('ascii').split(':',1)
    except (ValueError,UnicodeError,binascii.Error):
        return None
    if not secret.startswith(PREFIX) or not TOKEN.fullmatch(secret[len(PREFIX):]):
        return None
    return user,digest(secret)


def request_body(env):
    if env.get('HTTP_TRANSFER_ENCODING'):
        raise ValueError('Chunked HTTP is not supported.')
    try:
        length = int(env.get('CONTENT_LENGTH') or '0')
    except ValueError:
        raise ValueError('Invalid content length.')
    if not 0 <= length <= MAX_REQUEST:
        raise OverflowError('Git request exceeds 8 MiB.')
    data = env['wsgi.input'].read(length)
    if len(data) != length:
        raise ValueError('Incomplete request.')
    encoding = env.get('HTTP_CONTENT_ENCODING','')
    if encoding == 'gzip':
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data=stream.read(MAX_REQUEST+1)
        except (OSError, EOFError, zlib.error):
            raise ValueError('Invalid gzip payload.')
        if len(data)>MAX_REQUEST:
            raise OverflowError('Git request exceeds 8 MiB.')
    elif encoding not in ('','identity'):
        raise ValueError('Unsupported content encoding.')
    return data


def check_receive_commands(body, role="owner", *, with_offset=False):
    """Проверяем только pkt-line команд до pack: запрет удаления, перезаписи тегов и чужих namespace."""
    offset=0
    count=0
    updates=[]
    seen=set()
    while offset+4<=len(body):
        prefix=body[offset:offset+4]
        if not re.fullmatch(b'[0-9a-fA-F]{4}',prefix):
            raise ValueError('Invalid Git packet.')
        length=int(prefix,16)
        if length==0:
            if not count:
                raise ValueError('Empty Git receive request.')
            return (updates, offset+4) if with_offset else updates
        if not 4<=length<=65520 or offset+length>len(body):
            raise ValueError('Invalid Git packet length.')
        payload=body[offset+4:offset+length].rstrip(b'\n')
        offset+=length
        if count==0:
            payload=payload.partition(b'\0')[0]
        try:
            old,new,ref=payload.decode('ascii').split(' ')
        except (ValueError,UnicodeError):
            raise ValueError('Unsupported Git receive command.')
        if not re.fullmatch(r'[0-9a-f]{40}',old) or not re.fullmatch(r'[0-9a-f]{40}',new):
            raise ValueError('Invalid Git object identifier.')
        if not any(ref.startswith(p) and safe_ref(ref[len(p):]) for p in ('refs/heads/','refs/tags/')):
            raise PermissionError('Only branches and tags may be pushed.')
        if not can_write_ref(role,ref):
            raise PermissionError('Role cannot modify this branch or tag.')
        if new=='0'*40 or (ref.startswith('refs/tags/') and old!='0'*40):
            raise PermissionError('Ref deletion and tag replacement are disabled.')
        if ref in seen:
            raise ValueError('Duplicate Git ref command.')
        seen.add(ref)
        updates.append((ref,old,new))
        count+=1
        if count>200:
            raise ValueError('Too many Git receive commands.')
    raise ValueError('Missing Git flush packet.')


def cgi(git, repo, env, endpoint, service, body, writing, username=None):
    # Не передаём произвольные CGI-заголовки, Cookie, Authorization или пользовательский путь.
    cgi_env = git_env()
    cgi_env.update(GIT_PROJECT_ROOT=str(git.root), GIT_HTTP_EXPORT_ALL='1',
                   PATH_INFO='/' + git.folder(repo['storage_id']).name + '/' + endpoint,
                   REQUEST_METHOD=env['REQUEST_METHOD'],
                   QUERY_STRING='service='+service if endpoint=='info/refs' else '',
                   CONTENT_TYPE=env.get('CONTENT_TYPE','') if body else '',
                   CONTENT_LENGTH=str(len(body)), REMOTE_ADDR='127.0.0.1')
    if writing:
        cgi_env['REMOTE_USER']=username
    if env.get('HTTP_GIT_PROTOCOL') in ('version=1','version=2'):
        cgi_env['HTTP_GIT_PROTOCOL']=env['HTTP_GIT_PROTOCOL']
    args=['git',*GIT_CONFIG,'-c','http.getanyfile=false',
          '-c','http.receivepack='+('true' if writing else 'false'),'-c','http.uploadpack=true',
          '-c','receive.denyDeletes=true','-c','receive.denyNonFastForwards=true',
          '-c','receive.fsckObjects=true','-c','receive.maxInputSize='+str(MAX_REQUEST),
          '-c','receive.unpackLimit=1','-c','receive.advertisePushOptions=false',
          '-c','transfer.hideRefs=refs/','-c','transfer.hideRefs=!refs/heads/',
          '-c','transfer.hideRefs=!refs/tags/','http-backend']
    try:
        stream,code=bounded_process(args,body,cgi_env,timeout=30,limit=MAX_REPO_BYTES+MAX_REQUEST+8192)
    except ProcessLimit:
        result=response('503 Service Unavailable','Git backend limit exceeded.\n')
        result.uncertain=True
        return result
    except OSError:
        return response('503 Service Unavailable','Git backend unavailable.\n')
    # A bounded header scan; the pack remains on disk and is sent after SQLite commits.
    prefix=stream.read(8196)
    delimiter=b'\r\n\r\n' if b'\r\n\r\n' in prefix else b'\n\n'
    header,sep,_=prefix.partition(delimiter)
    def reject(status,message):
        stream.close()
        return response(status,message)
    if not sep or len(header)>8192:
        return reject('502 Bad Gateway','Invalid Git backend header.\n')
    offset=len(header)+len(sep)
    size=stream.seek(0,os.SEEK_END)-offset
    if size>MAX_REPO_BYTES+MAX_REQUEST:
        return reject('502 Bad Gateway','Git backend response exceeds limits.\n')
    headers={}
    for line in header.splitlines():
        name, sep, value=line.partition(b':')
        if sep:
            headers[name.lower()]=value.strip().decode('ascii','replace')
    status=headers.get(b'status','200 OK')
    if not re.fullmatch(r'[1-5][0-9]{2} [A-Za-z ]+',status):
        return reject('502 Bad Gateway','Invalid backend response.\n')
    if not status.startswith('200'):
        return reject(status,'Git operation failed.\n')
    expected='application/x-'+service+('-advertisement' if endpoint=='info/refs' else '-result')
    if code or headers.get(b'content-type')!=expected:
        return reject('502 Bad Gateway','Invalid Git backend response.\n')
    stream.seek(offset)
    return GitResponse(FileBody(stream,size),status,mime=expected)


def handle(git, db, env, path, *, journal=None):
    match=PATH.fullmatch(path)
    if not match:
        return response('404 Not Found','Git endpoint not found.\n')
    username,name,endpoint=match.groups()
    method=env['REQUEST_METHOD']
    query=env.get('QUERY_STRING','')
    if endpoint=='info/refs' and method=='GET':
        if query not in ('service=git-upload-pack','service=git-receive-pack'):
            return response('400 Bad Request','Unsupported Git service.\n')
        service=query.split('=')[1]
        if env.get('CONTENT_LENGTH') not in ('',None,'0'):
            return response('400 Bad Request','Unexpected body.\n')
    elif endpoint in ('git-upload-pack','git-receive-pack') and method=='POST' and not query:
        service=endpoint
        if env.get('CONTENT_TYPE')!='application/x-'+service+'-request':
            return response('415 Unsupported Media Type','Invalid Git content type.\n')
    else:
        return response('405 Method Not Allowed','Unsupported Git method.\n')
    writing=service=='git-receive-pack'
    repo=find_repository(db,username,name)
    auth=credentials(env)
    grant=None; role=None
    if auth and repo:
        grant=db.execute('SELECT t.scope,t.user_id FROM git_tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=? AND t.repo_id=? AND u.username=? AND t.expires_at>?',
                         (auth[1],repo['id'],auth[0],int(time.time()))).fetchone()
        if grant:
            role=role_for(db,repo,grant['user_id'])
            if not can_issue_token(role,grant['scope']):
                grant=None; role=None
    if not repo or (env.get('HTTP_AUTHORIZATION') and not grant) or not can_view(repo,role) or (writing and not grant):
        if not consume_attempt(db,'git-auth-global',120,600):
            return response('429 Too Many Requests','Too many authentication attempts.\n')
        return denied()
    if writing and grant['scope']!='write':
        return response('403 Forbidden','Write token required.\n')
    if writing and not consume_attempt(db,'git-write:'+str(repo['id']),60,600):
        return response('429 Too Many Requests','Too many Git requests.\n')
    try:
        body=request_body(env) if method=='POST' else b''
    except OverflowError as exc:
        return response('413 Payload Too Large',str(exc))
    except ValueError as exc:
        return response('400 Bad Request',str(exc))
    if not (writing and method=='POST'):
        return cgi(git,repo,env,endpoint,service,body,writing,auth[0] if auth else None)
    try:
        updates, offset=check_receive_commands(body,role,with_offset=True)
        inspect_pack(body[offset:])
    except PermissionError as exc:
        return response('403 Forbidden',str(exc))
    except PackLimit as exc:
        return response('413 Payload Too Large',str(exc))
    except ValueError as exc:
        return response('400 Bad Request',str(exc))
    sid=repo['storage_id']
    result=None
    key=None
    try:
        if any(git.raw_ref(sid,ref)!=old for ref,old,new in updates):
            return response('409 Conflict','Git refs changed. Fetch and retry.\n')
        with git.stage(sid) as work:
            staged=GitStore(work.parent)
            result=cgi(staged,repo,env,endpoint,service,body,True,auth[0])
            if result.status!='200 OK':
                # A failed backend has no access to the live refs.
                return result
            accepted=[]
            for ref,old,new in updates:
                actual=staged.raw_ref(sid,ref)
                if actual==new and new!=old:
                    accepted.append((ref,old,new))
                elif actual!=old:
                    raise GitError('Unexpected staged ref')
            if not accepted:
                return result
            # Verify only the intended refs were changed (including non-visible namespaces).
            def all_refs(folder):
                rows=git.run(folder,'for-each-ref','--format=%(refname) %(objectname)').decode('ascii').splitlines()
                return dict(row.split(' ',1) for row in rows)
            expected=all_refs(git.folder(sid))
            for ref,old,new in accepted:
                expected[ref]=new
            if all_refs(work)!=expected:
                raise GitError('Unexpected staged refs')
            git.promote(work,git.folder(sid),len(accepted))
            if journal:
                key=journal.prepare_refs(db,repo,accepted)
            git.publish_refs(sid,accepted)
            if journal:
                payload=dict(kind='refs',storage_id=sid,repo_id=repo['id'],updates=accepted,time=int(time.time()))
                journal.reconcile(db,git,payload)
                journal.applied(db,key)
            else:
                db.execute('UPDATE repositories SET updated_at=? WHERE id=?',(int(time.time()),repo['id']))
            return result
    except (GitError,OSError) as exc:
        if result and isinstance(result.body,FileBody):
            result.body.close()
        if key is not None:
            # Do not acknowledge success if the live transaction is uncertain.
            # The journal must be reconciled after a stopped restart.
            journal.mark_uncertain(key)
            raise
        if isinstance(exc,QuotaError):
            return response('413 Payload Too Large','Repository storage limit reached.\n')
        return response('503 Service Unavailable','Repository unavailable.\n')
    except BaseException:
        if result and isinstance(result.body,FileBody):
            result.body.close()
        raise
