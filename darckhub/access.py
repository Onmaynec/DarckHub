"""Единая модель доступа для веб-интерфейса и Git Smart HTTP."""


def role_for(db, repo, user_id):
    if user_id is None:
        return None
    if repo['owner_id']==user_id:
        return 'owner'
    if repo['hidden']:
        return None
    row=db.execute('SELECT role FROM repo_members WHERE repo_id=? AND user_id=?',(repo['id'],user_id)).fetchone()
    return row['role'] if row else None


def can_view(repo, role):
    return bool(role in ('owner','contributor','reader') or is_public(repo))


def can_write_ref(role, ref):
    return ((can_manage(role) and ref.startswith(('refs/heads/','refs/tags/'))) or
            (role=='contributor' and ref.startswith('refs/heads/') and ref!='refs/heads/main'))


def can_issue_token(role, scope):
    return (can_contribute(role) and scope in ('read','write')) or (role=='reader' and scope=='read')


def repository_read_sql(user_id):
    """Предикат для JOIN repositories r; эквивалент can_view/role_for."""
    public = "(r.visibility='public' AND r.hidden=0)"
    if user_id is None:
        return public, []
    return (f"(r.owner_id=? OR {public} OR (r.hidden=0 AND EXISTS "
            "(SELECT 1 FROM repo_members rm WHERE rm.repo_id=r.id AND rm.user_id=?)))",
            [user_id,user_id])


def can_manage(role):
    return role == 'owner'


def can_contribute(role):
    return role in ('owner','contributor')


def is_public(repo):
    return repo['visibility']=='public' and not repo['hidden']


def can_develop(repo, user_id):
    return repo is not None and not repo['hidden'] and repo['owner_id']==user_id


def can_personalize(db, repo, user_id):
    return not repo['hidden'] and role_for(db, repo, user_id) is not None
