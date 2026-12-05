"""HTML для воспроизводимости, обсуждений и публичной очереди модерации."""
from . import markdown, research as r, research_extras as x, research_feedback as f, research_views as rv, views as v
from .collab_views import form


def textarea(label,name,text='',limit=4000,required=False,rows=4):
    return f'<label>{v.e(label)}<textarea name="{name}" rows="{rows}" maxlength="{limit}" {"required" if required else ""}>\n{v.e(text)}</textarea></label>'


def revision_path(row):
    return f'/research/work/{row["id"]}/revision/{x.revision_of(row)}'


def source_html(row):
    title=v.e(row['title']);url=row['url']
    if url and markdown.safe_url(url):
        title=f'<a href="{v.e(url)}" rel="noreferrer noopener">{title} <span class="external-mark">↗ внешняя ссылка</span></a>'
    return (f'<h3>{title}</h3><p class="muted">Автор: {v.e(row["author"] or "не указан")} · '
            f'Дата доступа: {v.e(row["accessed_on"] or "не указана")} · Лицензия: {v.e(row["license"] or "не указана")}</p>')


def artifact_html(row):
    if row.get('unavailable'):
        return '<h3>Недоступная связь</h3><p class="muted">Удалите связь или восстановите доступ перед публикацией.</p>'
    path=f'/repo/{v.e(row["repo_owner"])}/{v.e(row["repo_name"])}/snapshot/{v.e(row["commit_oid"])}'
    link=v.url(path,file=row['file_path']) if row['file_path'] else path
    title=v.e(row['repo_owner']+'/'+row['repo_name'])
    body=f'<h3><a href="{link}">{title}</a></h3><p><code>{v.e(row["commit_oid"])}</code></p>'
    if row['file_path']:
        body+=f'<p>Файл: <code>{v.e(row["file_path"])}</code></p><p class="muted">SHA-256: <code>{v.e(row["sha256"])}</code></p>'
    return body


def snapshot_sections(ctx,db,git,row):
    experiment=x.experiment(db,row)
    sources=x.sources(db,row)
    links=x.visible_links(db,ctx,git,row)
    rev=x.revision_of(row)
    body=''
    if any(experiment.values()) or row['kind']=='experiment':
        body+='<section class="research-preview"><h2>Паспорт эксперимента</h2><p class="muted">Методика, наблюдения и результаты заявлены автором; не являются подтверждением платформы.</p>'
        for key,label in x.FIELDS.items():
            if experiment[key]:
                body+=f'<h3>{v.e(label)}</h3>'+markdown.render(experiment[key])
        if not any(experiment.values()):
            body+='<p class="muted">Структурированные данные не заполнены.</p>'
        body+='</section>'
    if sources:
        body+='<section class="research-preview"><h2>Источники</h2><p class="muted">Происхождение и условия использования указаны автором. Адреса не проверяются автоматически.</p>'
        body+=''.join('<article class="research-artifact">'+source_html(item)+'</article>' for item in sources)+'</section>'
    if links:
        body+='<section class="research-preview"><h2>Закреплённые Git-артефакты</h2><p class="muted">Доступность коммитов и хеши текстовых файлов проверены локально. Это не подтверждает результаты исследования.</p>'
        body+=''.join('<article class="research-artifact">'+artifact_html(item)+'</article>' for item in links)+'</section>'
    current=f.state(db,row)
    closed=current['closed'] or row['state']!='published'
    body+=f'<section class="research-preview"><h2>Обсуждение и рецензирование</h2><p class="muted">Отдельно для r{rev}. {"Обсуждение закрыто." if closed else "Обсуждение открыто."} Отзывы не являются академической сертификацией.</p><a class="button quiet" href="{revision_path(row)}/discussion">Открыть обсуждение r{rev}</a></section>'
    return body


def draft_metadata(ctx,db,git,row):
    r.require_edit(db,ctx,row)
    path=f'/research/draft/{row["id"]}/metadata'
    common={'version':row['version'],'base_revision':row['base_revision'] or 0}
    values=x.experiment(db,row,True)
    fields=''.join(textarea(label,key,values[key]) for key,label in x.FIELDS.items())
    body=f'<a href="/research/draft/{row["id"]}">← К редактору черновика</a><h1>Метаданные исследования</h1><p class="muted">{v.e(row["title"])} · Версия черновика: {row["version"]} · Только автору</p>'
    body+='<section class="research-editor-actions"><h2>Паспорт эксперимента</h2><p class="muted">Опишите воспроизводимые шаги, среду, ожидаемый и наблюдаемый результаты отдельно. В таблице можно использовать Markdown. Поля необязательны, до 4000 символов.</p>'+form(ctx,path,'experiment',fields,'Сохранить паспорт',common,primary=True)+'</section>'
    body+='<section class="research-editor-actions"><h2>Источники</h2>'
    for item in x.sources(db,row,True):
        body+='<article class="research-artifact">'+source_html(item)+form(ctx,path,'source-remove','','Убрать источник',{**common,'item':item['id']})+'</article>'
    fields=(v.form_input('Название','title',attrs='required maxlength=160')+v.form_input('Автор / организация','author',attrs='maxlength=160')+
            v.form_input('Адрес http/https','url',attrs='maxlength=1024')+v.form_input('Дата доступа','accessed_on',kind='date')+
            v.form_input('Лицензия / условия','license',attrs='maxlength=120'))
    body+=form(ctx,path,'source-add',fields,'Добавить источник',common,primary=True)+'</section>'
    body+='<section class="research-editor-actions"><h2>Git-артефакты</h2><p class="muted">Выберите разрешённый репозиторий, вставьте полный SHA из истории коммитов и, при необходимости, путь текстового файла. Для файла будет вычислен SHA-256. Ссылка не исполняет и не загружает код из сети.</p>'
    for item in x.visible_links(db,ctx,git,row,True):
        body+='<article class="research-artifact">'+artifact_html(item)+form(ctx,path,'git-remove','','Убрать артефакт',{**common,'item':item['id']})+'</article>'
    choices={str(repo['id']):repo['username']+'/'+repo['name'] for repo in x.link_repositories(db,ctx,row)}
    if choices:
        fields=(f'<label>Репозиторий<select name="repo_id">{rv.options(choices)}</select></label>'+
                v.form_input('Полный SHA коммита','commit_oid',attrs='required maxlength=64')+
                v.form_input('Путь текстового файла (необязательно)','file_path',attrs='maxlength=240'))
        body+=form(ctx,path,'git-add',fields,'Закрепить артефакт',common,primary=True)
    else:
        body+='<p class="muted">В выбранной области нет доступных репозиториев для связи.</p>'
    body+='</section><p class="muted">Все изменения сохраняются только в черновике. Будущая публикация зафиксирует их в отдельной ревизии.</p>'
    return rv.shell(ctx,'drafts',body,'Метаданные исследования')


def compare_metadata(ctx,db,git,left,right):
    a=x.experiment(db,left);b=x.experiment(db,right)
    body=''
    for key,label in x.FIELDS.items():
        if a[key]!=b[key]:
            body+=f'<h3>{v.e(label)}</h3><div class="research-diff"><pre class="diff-del">− {v.e(a[key])}</pre><pre class="diff-add">+ {v.e(b[key])}</pre></div>'
    for name,getter,fields in (
        ('Источники',lambda row:x.sources(db,row),x.SOURCE_FIELDS.split(',')),
        ('Доступные Git-артефакты',lambda row:x.visible_links(db,ctx,git,row),('repo_owner','repo_name','commit_oid','file_path','sha256')),
    ):
        old=[tuple(item[key] for key in fields) for item in getter(left)]
        new=[tuple(item[key] for key in fields) for item in getter(right)]
        if old!=new:
            # Списки не включают закрытые Git-связи, даже в сравнении.
            body+=f'<h3>{name}</h3><div class="research-diff">'
            body+=''.join(f'<pre class="diff-del">− {v.e(" · ".join(item))}</pre>' for item in old if item not in new)
            body+=''.join(f'<pre class="diff-add">+ {v.e(" · ".join(item))}</pre>' for item in new if item not in old)
            body+='</div>'
    return '<h2>Воспроизводимость</h2>'+body if body else ''


def report_form(ctx,path,comment_id=None):
    label='Пожаловаться на комментарий' if comment_id is not None else 'Пожаловаться на материал'
    fields={'comment_id':comment_id} if comment_id is not None else {}
    return '<details class="research-report"><summary>'+label+'</summary>'+form(ctx,path,'report',textarea('Причина','reason',limit=500,required=True), 'Отправить жалобу',fields)+'</details>'


def feedback_pagination(path,key,page,total,other):
    links=''
    if page>1: links+=f'<a class="button quiet" href="{v.url(path,**{key+"_page":page-1,**other})}">Назад</a>'
    if page*f.PAGE_SIZE<total: links+=f'<a class="button quiet" href="{v.url(path,**{key+"_page":page+1,**other})}">Далее</a>'
    return f'<div class="pagination"><span class="muted">{total} · страница {page}</span><div>{links}</div></div>'


def discussion(ctx,db,row,query):
    path=revision_path(row);link=path+'/discussion'
    status=f.state(db,row)
    data=f.listing(db,row,query)
    comments,nc,pc=data['comments'];reviews,nr,pr=data['reviews']
    can_write=bool(ctx.user and row['state']=='published' and not status['closed'])
    public=f.public_target(db,row) and row['state']=='published'
    body=f'<a href="{path}">← Ревизия r{x.revision_of(row)}</a><h1>Обсуждение и рецензии</h1><p>{v.e(row["title"])}</p><p class="muted">Отзывы относятся только к r{x.revision_of(row)}, а не к будущим версиям.</p><span class="tag">{"Закрыто" if status["closed"] or row["state"]!="published" else "Открыто"}</span>'
    if row['state']=='published' and r.may_edit(db,ctx,row):
        body+=form(ctx,path,'discussion','','Открыть обсуждение' if status['closed'] else 'Закрыть обсуждение',
                   {'version':status['version'],'closed':0 if status['closed'] else 1})
    if ctx.user and public:
        body+=report_form(ctx,path)
    body+=f'<h2>Комментарии · {nc}</h2>'
    for comment in comments:
        body+=f'<article class="research-card"><p class="muted"><a href="/u/{v.e(comment["author"])}">{v.e(comment["author"])}</a> · {v.date(comment["created_at"])}</p>'+markdown.render(comment['body'])
        if ctx.user and public: body+=report_form(ctx,path,comment['id'])
        body+='</article>'
    if not comments: body+='<p class="muted">Комментариев пока нет.</p>'
    body+=feedback_pagination(link,'comments',pc,nc,{'reviews_page':pr})
    if can_write:
        body+=form(ctx,path,'comment',textarea('Комментарий','body',limit=6000,required=True),'Добавить комментарий',primary=True)
    body+=f'<h2>Технические рецензии · {nr}</h2><p class="muted">Добровольные отзывы пользователей, не независимая верификация платформы.</p>'
    for review in reviews:
        body+=f'<article class="research-card"><p class="muted"><a href="/u/{v.e(review["author"])}">{v.e(review["author"])}</a> · {v.date(review["created_at"])} · r{x.revision_of(row)}</p>'
        for key,label in (('observations','Замечания'),('limitations','Ограничения'),('recommendation','Рекомендация')):
            if review[key]: body+=f'<h3>{label}</h3>'+markdown.render(review[key])
        body+='</article>'
    if not reviews: body+='<p class="muted">Рецензий пока нет.</p>'
    body+=feedback_pagination(link,'reviews',pr,nr,{'comments_page':pc})
    if can_write and r.uid(ctx)!=row['author_id'] and not f.already_reviewed(db,ctx,row):
        fields=(textarea('Замечания','observations',limit=6000,required=True)+textarea('Ограничения','limitations',limit=6000)+
                textarea('Рекомендация','recommendation',limit=6000,required=True))
        body+=form(ctx,path,'review',fields,'Оставить рецензию',primary=True)
    elif not ctx.user:
        body+='<p><a href="/login">Войдите</a>, чтобы участвовать в обсуждении.</p>'
    elif not can_write:
        body+='<p class="muted">Обсуждение в режиме только чтения.</p>'
    elif r.uid(ctx)!=row['author_id']:
        body+='<p class="muted">Вы уже рецензировали эту ревизию.</p>'
    return rv.shell(ctx,'catalog',body,'Обсуждение и рецензии')


def moderation(ctx,db,query):
    tab,rows,total,page=f.queue(db,ctx,query)
    base='/research/moderation'
    body='<h1>Модерация исследований</h1><p class="muted">Только публичные материалы и комментарии. Скрытие обратимо; приватные данные и Git-история не затрагиваются.</p><div class="actions">'
    for value,label in (('reports','Жалобы'),('hidden','Скрытые'),('audit','Журнал')):
        body+=f'<a class="button {"primary" if tab==value else "quiet"}" href="{v.url(base,tab=value)}">{label}</a>'
    body+='</div>'
    for item in rows:
        body+=f'<article class="research-card"><h3>{v.e(item["title"])}</h3>'
        if tab=='reports':
            body+=f'<p><a class="button quiet" href="/research/work/{item["publication_id"]}/revision/{item["revision"]}">Открыть ревизию</a></p><p class="muted">r{item["revision"]} · Жалоба от {v.e(item["reporter"])} · {v.date(item["created_at"])}</p><p>{v.e(item["reason"])}</p>'
            if item['comment_id'] is not None: body+='<h3>Комментарий</h3><pre class="research-text">'+v.e(item['comment_body'])+'</pre>'
            body+=form(ctx,base,'hide',textarea('Причина скрытия','reason',limit=500,required=True),'Скрыть комментарий' if item['comment_id'] is not None else 'Скрыть публикацию',{'report_id':item['report_id']})
            body+=form(ctx,base,'resolve',textarea('Причина решения','reason',limit=500,required=True),'Закрыть без скрытия',{'report_id':item['report_id']})
        elif tab=='hidden':
            body+=f'<p class="muted">r{item["revision"]} · {"Комментарий" if item["comment_id"] is not None else "Публикация"}</p>'
            if item['comment_id'] is not None: body+='<pre class="research-text">'+v.e(item['comment_body'])+'</pre>'
            fields={'publication_id':item['publication_id']}
            if item['comment_id'] is not None: fields['comment_id']=item['comment_id']
            body+=form(ctx,base,'restore',textarea('Причина восстановления','reason',limit=500,required=True),'Восстановить',fields)
        else:
            labels={'hide':'Скрытие','resolve':'Закрытие жалобы','restore':'Восстановление'}
            body+=f'<p class="muted">{labels[item["action"]]} · {v.e(item["moderator"])} · {v.date(item["created_at"])} · {"Комментарий" if item["comment_id"] is not None else "Публикация"}</p><p>{v.e(item["reason"])}</p>'
        body+='</article>'
    if not rows: body+='<p class="empty">Записей нет.</p>'
    links=''
    if page>1: links+=f'<a class="button quiet" href="{v.url(base,tab=tab,page=page-1)}">Назад</a>'
    if page*f.MOD_PAGE<total: links+=f'<a class="button quiet" href="{v.url(base,tab=tab,page=page+1)}">Далее</a>'
    body+=f'<div class="pagination"><span class="muted">{total} результатов · страница {page}</span><div>{links}</div></div>'
    return rv.shell(ctx,'catalog',body,'Модерация исследований',total)
