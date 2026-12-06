"""Серверные формы центра безопасности."""
from . import views as v
from .security import digest, SESSION_SECONDS

EVENTS = {
    'login-failed':'Неудачная попытка входа', 'factor-failed':'Неудачная проверка 2FA',
    'logout':'Выход', 'token-issued':'Git-токен создан',
    'login':'Вход', 'recovery':'Восстановление пароля', 'password':'Смена пароля',
    'totp-enabled':'Двухфакторная защита включена', 'totp-disabled':'Двухфакторная защита отключена',
    'backup-renewed':'Резервные коды 2FA обновлены', 'recovery-renewed':'Код восстановления обновлён',
    'session-revoked':'Сессия завершена', 'sessions-revoked':'Другие сессии завершены',
    'token-revoked':'Git-токен отозван', 'tokens-revoked':'Все Git-токены отозваны',
}


def password():
    return v.form_input('Текущий пароль','password','password',attrs='required maxlength="128" autocomplete="current-password"')


def factor():
    return v.form_input('Код 2FA или резервный код','factor','password',attrs='required maxlength="43" autocomplete="one-time-code"')


def form(ctx,action,fields,button,kind=''):
    return f'<form class="stack security-form" method="post" action="/settings/security/{action}">{v.csrf(ctx)}{fields}<button type="submit" class="{kind}">{v.e(button)}</button></form>'


def overview(ctx,data,error=''):
    enabled=data['enabled']
    current=digest(ctx.session)
    second=factor() if enabled else ''
    security_status='<span class="tag">Включена</span>' if enabled else '<span class="tag warning-text">Выключена</span>'
    if enabled:
        two=f'<p>Осталось резервных кодов: <strong>{data["backup_count"]}</strong>.</p>'+form(ctx,'backup',password()+second,'Заменить резервные коды')+form(ctx,'disable',password()+second,'Отключить 2FA','danger')
    else:
        two='<p>Добавьте приложение-аутентификатор. Для входа будет требоваться пароль и одноразовый код.</p>'+form(ctx,'setup',password(),'Настроить 2FA','primary')
    rows=[]
    for row in data['sessions']:
        is_current=row['token_hash']==current
        info=f'<strong>{"Текущая сессия" if is_current else "Другая сессия"}</strong><p class="muted">Создана: {v.date(row["expires_at"]-SESSION_SECONDS)} · до {v.date(row["expires_at"])}</p>'
        action='' if is_current else form(ctx,'session',f'<input type="hidden" name="id" value="{v.e(row["token_hash"])}">','Завершить')
        rows.append(f'<div class="security-row">{info}{action}</div>')
    sessions=''.join(rows)+form(ctx,'sessions','', 'Завершить все другие сессии','danger')
    rows=[]
    for row in data['tokens']:
        info=f'<strong>{v.e(row["label"])}</strong><p class="muted">{v.e(row["username"])}/{v.e(row["name"])} · {v.e(row["scope"])} · до {v.date(row["expires_at"])}</p>'
        rows.append(f'<div class="security-row">{info}'+form(ctx,'token',f'<input type="hidden" name="id" value="{row["id"]}">','Отозвать')+'</div>')
    tokens=''.join(rows) or '<p class="muted">Нет активных Git-токенов.</p>'
    if rows: tokens+=form(ctx,'tokens','','Отозвать все Git-токены','danger')
    new_password=v.form_input('Новый пароль','new_password','password',attrs='required minlength="12" maxlength="128" autocomplete="new-password"')+v.form_input('Повторите пароль','confirm','password',attrs='required minlength="12" maxlength="128" autocomplete="new-password"')
    events=''.join(f'<div class="security-row"><strong>{v.e(EVENTS.get(row["action"],"Изменение безопасности"))}</strong><p class="muted">{v.date(row["created_at"])}</p></div>' for row in data['events']) or '<p class="muted">Событий пока нет.</p>'
    return v.layout(ctx,'Безопасность аккаунта',f'<div class="security-page"><section class="panel"><div class="eyebrow">DARCKHUB / ACCOUNT SECURITY</div><h1>Безопасность аккаунта</h1><p class="muted">Управляйте доступом к своему аккаунту и репозиториям. Не передавайте ключи другим людям.</p>{v.error_box(error)}<div class="stat-grid"><div><strong>{len(data["sessions"])}</strong><span>Активных сессий</span></div><div><strong>{len(data["tokens"])}</strong><span>Git-токенов</span></div></div></section><div class="security-grid">'+v.panel('Двухфакторная аутентификация',security_status+two)+v.panel('Активные сессии',sessions)+v.panel('Пароль', '<p class="muted">Смена пароля завершает другие сессии и отзывает Git-токены.</p>'+form(ctx,'password',password()+new_password+second,'Изменить пароль','primary'))+v.panel('Git-токены',tokens)+v.panel('Восстановление','<p>Код восстановления пароля отличается от резервных кодов 2FA. При включённой 2FA для восстановления нужны оба фактора.</p>'+form(ctx,'recovery',password()+second,'Заменить код восстановления'))+v.panel('Последние события защиты',events)+'</div></div>')


def setup(ctx,secret,error=''):
    # Не формируем внешний QR или URI, не помещаем секрет в адрес.
    fields=v.form_input('6-значный код из приложения','factor',attrs='required inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code"')
    return v.layout(ctx,'Настройка 2FA',f'<div class="auth-wrap wide"><section class="panel auth"><h1>Настройка 2FA</h1>{v.error_box(error)}<p>В приложении-аутентификаторе вручную добавьте аккаунт DarckHub, тип TOTP, SHA-1, 6 цифр, период 30 секунд. Используйте секрет:</p><pre class="recovery-code">{v.e(secret)}</pre><p class="muted">Секрет действует 10 минут для этого сеанса настройки. Не передавайте его другим лицам.</p>{form(ctx,"enable",fields,"Подтвердить 2FA","primary")}<a href="/settings/security">Назад</a></section></div>')


def codes(ctx,values,heading):
    rows=''.join(f'<li><code>{v.e(value)}</code></li>' for value in values)
    return v.layout(ctx,heading,f'<div class="auth-wrap wide"><section class="panel auth"><h1>{v.e(heading)}</h1><div class="alert warning">Сохраните коды сейчас. Они показываются только один раз. Не публикуйте их и не храните вместе с паролем.</div><ul class="security-codes">{rows}</ul><a href="/settings/security" class="button primary">Готово</a></section></div>')
