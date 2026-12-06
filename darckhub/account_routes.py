"""Маршруты домена: AccountRoutes."""
import hmac
import time
from http.cookies import SimpleCookie, CookieError

from . import views as v
from . import research as research
from . import account_security as sec, account_views as security_ui
from .security import (TOKEN, USERNAME, SESSION_SECONDS, digest, token,
                       password_hash, verify_password, valid_password, issue_session, consume_attempt, ANONYMOUS_SECONDS)

from .http_types import Context, Response, HTTPError, first

class AccountRoutes:
    def session_context(self, env, db, create_session=False):
        cookies = SimpleCookie()
        try:
            cookies.load(env.get("HTTP_COOKIE", ""))
        except CookieError:
            pass
        secret = cookies["dh_session"].value if "dh_session" in cookies else ""
        if TOKEN.fullmatch(secret):
            row = db.execute("SELECT user_id,csrf FROM sessions WHERE token_hash=? AND expires_at>?",
                             (digest(secret), int(time.time()))).fetchone()
            if row:
                user = db.execute("SELECT * FROM users WHERE id=?", (row['user_id'],)).fetchone() if row['user_id'] else None
                return Context(user, secret, row['csrf'])
        if create_session:
            secret, csrf = issue_session(db, None)
            return Context(None, secret, csrf, secret)
        return Context()


    def rotate(self, ctx, db, user_id):
        if ctx.session:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(ctx.session),))
        secret, csrf = issue_session(db, user_id)
        ctx.user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
        ctx.session, ctx.csrf, ctx.new_cookie = secret, csrf, secret
        ctx.cookie_age = SESSION_SECONDS if user_id else ANONYMOUS_SECONDS


    def require_user(self, ctx):
        if not ctx.user:
            raise HTTPError("403 Forbidden", "Войдите в аккаунт для этого действия")
        return ctx.user


    def authenticate(self, ctx, db, path, form):
        mode = path[1:]
        name = first(form,"username").strip().lower()
        password = first(form,"password")
        if not USERNAME.fullmatch(name) or not valid_password(password):
            return Response(v.auth(ctx,mode,"Проверьте псевдоним (3–32 символа) и пароль (12–128 символов)."), "400 Bad Request")
        row = db.execute("SELECT * FROM users WHERE username=?",(name,)).fetchone()
        # Unknown accounts and registrations share bounded, separate budgets.
        # They must not lock valid logins for other accounts.
        subject = mode+":"+name if row and mode != 'register' else 'auth-unregistered:'+mode
        limit = 8 if row and mode != 'register' else 80
        if not consume_attempt(db,subject,limit,600):
            return Response(v.auth(ctx,mode,"Слишком много попыток. Повторите позже."), "429 Too Many Requests")
        if mode != 'login' and password != first(form,'confirm'):
            return Response(v.auth(ctx,mode,"Пароли не совпадают."), "400 Bad Request")
        if mode == 'login':
            verified = verify_password(password,row['password_hash'] if row else self.dummy_hash)
            if not row or not verified:
                if row: sec.event(db,row['id'],'login-failed')
                return Response(v.auth(ctx,mode,"Неверный псевдоним или пароль."), "401 Unauthorized")
            if not sec.verify_factor(db,row['id'],first(form,'factor')):
                sec.event(db,row['id'],'factor-failed')
                return Response(v.auth(ctx,mode,"Неверный или уже использованный код 2FA."), "401 Unauthorized")
            self.rotate(ctx,db,row['id'])
            sec.event(db,row['id'],'login')
            db.execute("DELETE FROM attempts WHERE subject=?", (subject,))
            return Response.redirect('/')
        recovery = token()
        if mode == 'register':
            if row:
                return Response(v.auth(ctx,mode,"Этот псевдоним уже занят."), "409 Conflict")
            cursor = db.execute("INSERT INTO users(username,password_hash,recovery_hash,created_at) VALUES (?,?,?,?)",
                                (name,password_hash(password),digest(recovery),int(time.time())))
            self.rotate(ctx,db,cursor.lastrowid)
        else:
            old = first(form,"recovery")
            if not row or not TOKEN.fullmatch(old) or not hmac.compare_digest(row['recovery_hash'],digest(old)):
                return Response(v.auth(ctx,mode,"Псевдоним или резервный код неверны."), "401 Unauthorized")
            if not sec.verify_factor(db,row['id'],first(form,'factor')):
                sec.event(db,row['id'],'factor-failed')
                return Response(v.auth(ctx,mode,"Неверный или уже использованный код 2FA."), "401 Unauthorized")
            db.execute("UPDATE users SET password_hash=?, recovery_hash=? WHERE id=?",(password_hash(password),digest(recovery),row['id']))
            sec.revoke_credentials(db,row['id'])
            self.rotate(ctx,db,row['id'])
            sec.event(db,row['id'],'recovery')
        return Response(v.recovery(ctx,recovery,mode=='recover'))


    def security_route(self,ctx,db,method,path,form):
        if not ctx.user:
            return Response.redirect('/login') if method=='GET' else Response(
                v.information(ctx,'Доступ запрещён','<p>Войдите в аккаунт.</p>'),'403 Forbidden')
        uid=ctx.user['id']
        if path=='/settings/security' and method=='GET':
            return security_ui.overview(ctx,sec.overview(db,uid))
        action=path.removeprefix('/settings/security/')
        if method!='POST' or action not in {'setup','enable','disable','backup','password','recovery','session','sessions','token','tokens'}:
            raise HTTPError('404 Not Found','Страница не найдена')
        current=digest(ctx.session)
        if not db.execute('SELECT 1 FROM sessions WHERE token_hash=? AND user_id=? AND expires_at>?',
                          (current,uid,int(time.time()))).fetchone():
            raise HTTPError('403 Forbidden','Сессия устарела')
        def reject(message,status='400 Bad Request'):
            return Response(security_ui.overview(ctx,sec.overview(db,uid),message),status)
        def rotate_all():
            sec.revoke_credentials(db,uid)
            self.rotate(ctx,db,uid)
        if action in ('session','sessions','token','tokens'):
            if action=='session':
                identifier=first(form,'id')
                if identifier==current or db.execute('DELETE FROM sessions WHERE token_hash=? AND user_id=?',
                                                       (identifier,uid)).rowcount!=1:
                    return reject('Сессия не найдена.','404 Not Found')
                sec.event(db,uid,'session-revoked')
            elif action=='sessions':
                db.execute('DELETE FROM sessions WHERE user_id=? AND token_hash<>?',(uid,current))
                sec.event(db,uid,'sessions-revoked')
            elif action=='token':
                if db.execute('DELETE FROM git_tokens WHERE id=? AND user_id=?',(first(form,'id'),uid)).rowcount!=1:
                    return reject('Токен не найден.','404 Not Found')
                sec.event(db,uid,'token-revoked')
            else:
                db.execute('DELETE FROM git_tokens WHERE user_id=?',(uid,))
                sec.event(db,uid,'tokens-revoked')
            return Response.redirect('/settings/security')
        # Лимит общий для всех чувствительных операций данного аккаунта.
        subject='account-security:'+str(uid)
        if not consume_attempt(db,subject,8,600):
            return reject('Слишком много попыток. Повторите позже.','429 Too Many Requests')
        enabled=sec.factor_enabled(db,uid)
        if action=='enable':
            pending=db.execute('SELECT secret FROM account_totp_pending WHERE session_hash=? AND user_id=? AND expires_at>?',
                               (current,uid,int(time.time()))).fetchone()
            if enabled or not pending:
                return reject('Настройка 2FA устарела. Начните заново.')
            secret=db.secret_box.open(pending['secret'])
            counter=sec.matching_counter(secret,first(form,'factor').strip())
            if counter is None:
                return Response(security_ui.setup(ctx,secret,'Неверный код.'),'400 Bad Request')
            db.execute('INSERT INTO account_totp(user_id,secret,last_counter) VALUES(?,?,?)',(uid,pending['secret'],counter))
            codes=sec.renew_codes(db,uid)
            rotate_all()
            sec.event(db,uid,'totp-enabled')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,codes,'Резервные коды 2FA')
        password=first(form,'password')
        account=db.execute('SELECT password_hash FROM users WHERE id=?',(uid,)).fetchone()
        if not account or not valid_password(password) or not verify_password(password,account['password_hash']):
            return reject('Текущий пароль неверен.','401 Unauthorized')
        if action=='setup':
            if enabled:
                return reject('2FA уже включена.')
            secret=sec.new_secret()
            db.execute('INSERT OR REPLACE INTO account_totp_pending(session_hash,user_id,secret,expires_at) VALUES(?,?,?,?)',
                       (current,uid,db.secret_box.seal(secret),int(time.time())+600))
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.setup(ctx,secret)
        if action in ('disable','backup') and not enabled:
            return reject('2FA не включена.')
        if action=='password':
            new=first(form,'new_password')
            if not valid_password(new) or new!=first(form,'confirm') or new==password:
                return reject('Новый пароль должен отличаться от текущего, содержать 12–128 символов и совпадать с подтверждением.')
        if not sec.verify_factor(db,uid,first(form,'factor')):
            return reject('Неверный или уже использованный код 2FA.','401 Unauthorized')
        if action=='disable':
            db.execute('DELETE FROM account_totp WHERE user_id=?',(uid,))
            db.execute('DELETE FROM account_backup_codes WHERE user_id=?',(uid,))
            rotate_all()
            sec.event(db,uid,'totp-disabled')
        elif action=='backup':
            codes=sec.renew_codes(db,uid)
            rotate_all()
            sec.event(db,uid,'backup-renewed')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,codes,'Резервные коды 2FA')
        elif action=='password':
            db.execute('UPDATE users SET password_hash=? WHERE id=?',(password_hash(new),uid))
            rotate_all()
            sec.event(db,uid,'password')
        elif action=='recovery':
            recovery=token()
            db.execute('UPDATE users SET recovery_hash=? WHERE id=?',(digest(recovery),uid))
            rotate_all()
            sec.event(db,uid,'recovery-renewed')
            db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
            return security_ui.codes(ctx,[recovery],'Новый код восстановления')
        db.execute('DELETE FROM attempts WHERE subject=?',(subject,))
        return Response.redirect('/settings/security')
