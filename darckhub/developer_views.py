"""Crimson: локальный кабинет владельца, без клиентского JavaScript."""
from . import developer as dev
from . import views as v

STATUS = {
    'not_started':'Нет черновика',
    'in_progress':'В работе',
    'stale':'main изменился',
    'checklist_complete':'Чек-лист заполнен',
}


def page(ctx, repo, draft, current, error='', saved=False):
    path=v.repo_url(repo)
    endpoint='/api/v1/project/'+repo['username']+'/'+repo['name']
    progress=dev.progress(draft,current)
    state=progress['state']
    title='Подготовка релиза'
    status_class='warning-text' if state=='stale' else ''
    commit=current['main_commit']
    docs=''.join(f'<div class="readiness-line"><strong>{label}</strong><span class="tag {"readiness-ok" if current["documents"][key] else "warning-text"}">{ "Найден" if current["documents"][key] else "Не найден"}</span></div>'
                 for key,label in (('readme','README'),('license','LICENSE / COPYING'),('changelog','CHANGELOG')))
    notices=v.error_box(error)
    if saved and not error:
        notices+='<div class="alert" role="status">Черновик сохранён.</div>'
    hidden=v.csrf(ctx)+f'<input type="hidden" name="revision" value="{draft["revision"] if draft else 0}"><input type="hidden" name="head" value="{v.e(commit)}">'
    if state=='stale':
        form=f'''<div class="alert warning"><strong>Ветка main изменилась.</strong><p>Старые отметки относятся к другой ревизии. Обновите закреплённый SHA; все четыре отметки будут сброшены. Название версии и заметки сохранятся.</p></div>
        <div class="readiness-line"><span>Предыдущий SHA</span><code>{v.e(draft["commit_oid"])}</code></div>
        <p class="muted release-notes">{v.e(draft["notes"])}</p><form action="{path}/developer" method="post" class="stack">{hidden}<input type="hidden" name="operation" value="refresh"><button class="primary" type="submit">Обновить ревизию и сбросить отметки</button></form>'''
    else:
        items=''.join(f'<label class="choice readiness-choice"><input type="checkbox" name="check_{name}" value="1"{" checked" if draft and draft["checks"]&(1<<i) else ""}><span>{v.e(label)}</span></label>' for i,(name,label) in enumerate(dev.CHECKS))
        form=f'''<form action="{path}/developer" method="post" class="stack">{hidden}<input type="hidden" name="operation" value="save">
        {v.form_input("Версия", "label", value=draft["label"] if draft else "", attrs='required maxlength="32" placeholder="v1.2.3"')}
        <fieldset><legend>Ручная проверка текущего коммита</legend>{items}</fieldset>
        <label>Личные заметки к релизу<textarea name="notes" rows="6" maxlength="2000" placeholder="Что изменилось и что ещё нужно проверить">{v.e(draft["notes"] if draft else "")}</textarea></label>
        <button type="submit" class="primary">Сохранить черновик</button></form>'''
    overview=f'''<section class="panel"><div class="eyebrow">DARCKHUB / DEVELOPER</div><div class="heading-row"><div><h1>{title}</h1><p class="muted"><a href="{path}">{v.e(repo["username"])} / {v.e(repo["name"])}</a> · только владелец</p></div><span class="tag {status_class}">{STATUS[state]}</span></div>
    {notices}<div class="readiness-commit"><span class="muted">Текущий main · SHA</span><code>{v.e(commit)}</code></div>
    <p class="muted">Один личный черновик на проект. Сохранение не создаёт тег или публичный релиз и не изменяет историю Git.</p>{form}</section>'''
    side=v.panel('Документация',docs+'<p class="muted">Проверяется только наличие обычных файлов в корне выбранного коммита, не их содержимое.</p>')
    side+=v.panel('Ручные отметки',f'<div class="stat-grid"><div><strong>{progress["completed"]}/{progress["total"]}</strong><span>Отмечено владельцем</span></div></div><p class="muted">Чек-лист не заменяет тестирование, проверку лицензий или аудит.</p>')
    side+=v.panel('Локальные метаданные',f'<p class="muted">JSON текущего проекта для владельца. Без исходников и личных заметок.</p><a class="button quiet" href="{v.e(endpoint)}">Открыть JSON</a><p class="muted">Только текущая веб-сессия, чтение.</p>')
    return v.layout(ctx,title,f'<div class="developer-grid">{overview}<aside>{side}</aside></div>','repos')
