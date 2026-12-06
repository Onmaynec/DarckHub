"""Браузерная приёмка с отключённым JavaScript; Playwright нужен только в CI."""
import os
import sys
import time
import tempfile
import threading
from pathlib import Path
from contextlib import closing

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from darckhub.app import Application
from darckhub.account_security import totp
from darckhub.operations import production_server
from playwright.sync_api import sync_playwright


def main():
    output=Path('browser-artifacts');output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as data:
        with closing(production_server(Application(data),0)) as server:
            worker=threading.Thread(target=server.run,daemon=True);worker.start()
            base=f'http://127.0.0.1:{server.effective_port}'
            try:
                with sync_playwright() as p:
                    browser=p.chromium.launch(executable_path=os.environ.get("DARCKHUB_CHROMIUM_EXECUTABLE") or None)
                    ctx=browser.new_context(viewport={'width':1440,'height':900},java_script_enabled=False)
                    page=ctx.new_page()
                    page.goto(base+'/register')
                    page.keyboard.press('Tab')
                    assert page.locator('.skip').evaluate('(el) => document.activeElement === el')
                    page.keyboard.press('Enter')
                    assert page.locator('main').evaluate('(el) => document.activeElement === el')
                    page.locator('input[name=username]').fill('nullroot')
                    page.locator('input[name=password]').fill('Local-preview-password123')
                    page.locator('input[name=confirm]').fill('Local-preview-password123')
                    page.locator('form[action="/register"] button').click()
                    assert page.get_by_role('heading',name='Аккаунт создан').is_visible(), page.locator('h1').inner_text()
                    for name,description,language,visibility in [
                        ('network-lab','Инструментарий для локального анализа сетевых протоколов.','Rust','public'),
                        ('local-vault','Локальное хранилище конфигураций с контролем доступа.','Python','public'),
                        ('build-tools','Утилиты воспроизводимых сборок.','Go','public'),
                        ('private-notes','Тест приватности.','Markdown','private')]:
                        page.goto(base+'/new')
                        page.locator('input[name=name]').fill(name)
                        page.locator('textarea[name=description]').fill(description)
                        page.locator('select[name=language]').select_option(label=language)
                        page.locator('input[name=visibility][value='+visibility+']').check()
                        page.locator('form[action="/new"] button').click()
                        assert '/repo/nullroot/'+name in page.url, page.url
                    page.goto(base+'/repo/nullroot/network-lab/edit')
                    page.locator('input[name=file]').fill('src/lib.rs')
                    page.locator('textarea[name=content]').fill('pub struct Packet {\n    pub protocol: u8,\n    pub payload: Vec<u8>,\n}\n\nimpl Packet {\n    pub fn len(&self) -> usize {\n        1 + self.payload.len()\n    }\n}\n')
                    page.locator('input[name=message]').fill('Добавлен тип пакета')
                    page.get_by_role('button',name='Сохранить коммит').click()
                    assert page.locator('.code-content').filter(has_text='pub struct Packet').is_visible()
                    page.screenshot(path=str(output/'repository.png'),full_page=True)
                    page.goto(base+'/repo/nullroot/network-lab?tab=refs')
                    page.locator('form[action$="/ref"] input[name=name]').fill('feature/ui')
                    page.locator('form[action$="/ref"] button').click()
                    assert page.get_by_text('Ветка: feature/ui',exact=True).count()>0
                    page.screenshot(path=str(output/'refs.png'),full_page=True)
                    page.goto(base+'/repo/nullroot/network-lab?tab=compare')
                    page.locator('select[name=base]').select_option('refs/heads/main')
                    page.locator('select[name=target]').select_option('refs/heads/feature/ui')
                    page.get_by_role('button',name='Сравнить').click()
                    assert page.get_by_text('Изменений нет').is_visible()
                    page.goto(base+'/repo/nullroot/network-lab?tab=access')
                    page.locator('input[name=label]').fill('Browser test')
                    page.locator('select[name=scope]').select_option('read')
                    page.get_by_role('button',name='Создать токен · 30 дней').click()
                    assert page.get_by_role('heading',name='Токен создан').is_visible()
                    page.get_by_role('link',name='К Git-доступу').click()
                    assert page.get_by_text('Browser test',exact=True).is_visible()
                    page.screenshot(path=str(output/'access.png'),full_page=True)
                    page.get_by_role('button',name='Отозвать').click()
                    assert page.get_by_text('Активных токенов нет.').is_visible()

                    project='/repo/nullroot/network-lab'
                    page.goto(base+project+'?tab=issues')
                    page.locator('form[action$="/issue-create"] input[name=title]').fill('Проверить документацию')
                    page.locator('form[action$="/issue-create"] textarea').fill('Добавить пример.')
                    page.get_by_role('button',name='Создать задачу').click()
                    assert page.get_by_role('heading',name='Проверить документацию',exact=False).is_visible()
                    page.locator('form[action$="/issue-comment"] textarea').fill('Пример готов.')
                    page.get_by_role('button',name='Добавить комментарий').click()
                    assert page.get_by_text('Пример готов.',exact=True).is_visible()
                    page.screenshot(path=str(output/'issues.png'),full_page=True)

                    page.goto(base+project+'/edit?ref=refs/heads/feature/ui')
                    page.locator('input[name=file]').fill('example.txt')
                    page.locator('textarea[name=content]').fill('Collaboration example')
                    page.locator('input[name=message]').fill('Добавлен пример')
                    page.get_by_role('button',name='Сохранить коммит').click()
                    page.goto(base+project+'?tab=merge')
                    page.locator('select[name=source]').select_option(label='nullroot/network-lab · feature/ui')
                    page.locator('form[action$="/mr-create"] input[name=title]').fill('Добавить пример')
                    page.get_by_role('button',name='Открыть MR').click()
                    assert page.locator('.diff-view').get_by_text('Collaboration example',exact=False).is_visible()
                    page.screenshot(path=str(output/'merge-request.png'),full_page=True)
                    page.get_by_role('button',name='Слить изменения').click()
                    assert page.locator('.collab-status').inner_text()=='Слито'
                    page.goto(base+project+'?tab=members')
                    assert page.get_by_role('heading',name='Участники и доступ').is_visible()
                    page.screenshot(path=str(output/'members.png'),full_page=True)

                    # v0.4.0: публичное обсуждение и приватная организация с двумя аккаунтами.
                    page.goto(base+'/community')
                    thread_form=page.locator('form[action="/community/thread"]')
                    thread_form.locator('input[name=title]').fill('Документация для команды')
                    thread_form.locator('textarea[name=body]').fill('Обсудим воспроизводимый пример.')
                    thread_form.locator('button').click()
                    assert page.get_by_role('heading',name='Документация для команды').is_visible()
                    thread_url=page.url
                    page.screenshot(path=str(output/'community-thread.png'),full_page=True)

                    member_ctx=browser.new_context(viewport={'width':1440,'height':900},java_script_enabled=False)
                    member=member_ctx.new_page()
                    member.goto(base+'/register')
                    member.locator('input[name=username]').fill('memberlab')
                    member.locator('input[name=password]').fill('Local-preview-password123')
                    member.locator('input[name=confirm]').fill('Local-preview-password123')
                    member.locator('form[action="/register"] button').click()
                    assert member.get_by_role('heading',name='Аккаунт создан').is_visible()
                    member.goto(thread_url)
                    member.locator('form[action$="/comment"] textarea').fill('Согласен, добавлю тест.')
                    member.get_by_role('button',name='Добавить комментарий').click()
                    assert member.get_by_text('Согласен, добавлю тест.',exact=True).is_visible()
                    member.goto(base+'/u/nullroot')
                    member.get_by_role('button',name='Подписаться',exact=True).click()
                    member.goto(base+'/community?tab=following')
                    assert member.locator('a[href="/repo/nullroot/network-lab"]').is_visible()
                    assert member.get_by_text('private-notes').count()==0
                    member.screenshot(path=str(output/'community-following.png'),full_page=True)

                    page.goto(base+'/community?tab=organizations')
                    org_form=page.locator('form[action="/community/org"]')
                    org_form.locator('input[name=slug]').fill('local-lab')
                    org_form.locator('input[name=name]').fill('Лаборатория')
                    org_form.locator('select[name=visibility]').select_option('private')
                    org_form.locator('button').click()
                    assert page.get_by_role('heading',name='Лаборатория',exact=True).is_visible()
                    org_url=page.url
                    assert member.goto(org_url).status==404
                    page.locator('form[action$="/invite"] input[name=username]').fill('memberlab')
                    page.get_by_role('button',name='Пригласить участника').click()
                    member.goto(base+'/community?tab=invites')
                    member.get_by_role('button',name='Принять',exact=True).click()
                    assert member.url==org_url
                    assert member.get_by_text('Ваша роль:',exact=False).is_visible()
                    page.goto(org_url)
                    page.locator('form[action$="/team-create"] input[name=name]').fill('Разработка')
                    page.get_by_role('button',name='Создать команду').click()
                    page.locator('form[action$="/team-add"] select[name=username]').select_option('memberlab')
                    page.get_by_role('button',name='Добавить в команду').click()
                    page.screenshot(path=str(output/'community-organization.png'),full_page=True)
                    member.set_viewport_size({'width':390,'height':844})
                    member.goto(org_url)
                    assert member.get_by_role('heading',name='Разработка',exact=True).is_visible()
                    assert member.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    member.screenshot(path=str(output/'community-mobile.png'),full_page=True)
                    member_ctx.close()

                    # v0.5.0 Research Hub: пустой реальный каталог и личный черновик.
                    page.goto(base+'/research')
                    assert page.get_by_role('heading',name='Каталог исследований').is_visible()
                    assert page.get_by_text('0 результатов · страница 1').is_visible()
                    page.screenshot(path=str(output/'research-catalog.png'),full_page=True)
                    page.goto(base+'/research/new')
                    draft_form=page.locator('form[action="/research/new"]')
                    draft_form.locator('input[name=title]').fill('Проверка Research Hub')
                    draft_form.locator('textarea[name=abstract]').fill('Личный черновик для исследования.')
                    draft_form.locator('select[name=category]').select_option('engineering')
                    draft_form.locator('select[name=kind]').select_option('experiment')
                    draft_form.locator('select[name=scope]').select_option('public')
                    draft_form.locator('button').click()
                    assert page.get_by_role('heading',name='Проверка Research Hub',level=1).is_visible()
                    draft_url=page.url
                    isolated=browser.new_context(java_script_enabled=False)
                    outsider=isolated.new_page()
                    assert outsider.goto(draft_url).status==404
                    outsider.goto(base+'/research?q=Проверка')
                    assert outsider.get_by_text('Проверка Research Hub',exact=True).count()==0
                    isolated.close()
                    page.goto(base+'/research?tab=drafts')
                    assert page.get_by_text('Проверка Research Hub',exact=True).is_visible()
                    page.screenshot(path=str(output/'research-drafts.png'),full_page=True)
                    page.set_viewport_size({'width':390,'height':844})
                    page.goto(base+'/research?tab=drafts')
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'research-mobile.png'),full_page=True)
                    page.set_viewport_size({'width':1440,'height':900})

                    # B: Markdown, предпросмотр, явное сохранение и публикация.
                    page.goto(draft_url)
                    page.locator('textarea[name=body]').fill('# Методика\n\n**Результат:** 42\n\n```c\nreturn 42;\n```')
                    page.locator('input[name=tags]').fill('C, Test')
                    page.get_by_role('button',name='Предпросмотр').click()
                    assert page.get_by_text('Предпросмотр несохранённых изменений.').is_visible()
                    assert page.locator('.markdown-body h2').get_by_text('Методика').is_visible()
                    page.screenshot(path=str(output/'research-preview.png'),full_page=True)
                    page.get_by_role('button',name='Сохранить черновик').click()
                    assert page.get_by_text('Версия черновика: 2',exact=False).is_visible()
                    page.screenshot(path=str(output/'research-editor.png'),full_page=True)
                    page.locator('form[action$="/publish"] input[name=confirm]').check()
                    page.get_by_role('button',name='Опубликовать ревизию').click()
                    work_url=page.url
                    isolated=browser.new_context(java_script_enabled=False)
                    outsider=isolated.new_page()
                    assert outsider.goto(work_url).status==200
                    assert outsider.locator('.markdown-body strong').get_by_text('Результат:').is_visible()
                    page.get_by_role('button',name='Создать черновик новой ревизии').click()
                    page.locator('textarea[name=body]').fill('# Методика\n\nОбновлённый результат: 43')
                    page.get_by_role('button',name='Сохранить черновик').click()
                    outsider.goto(work_url)
                    assert outsider.get_by_text('Обновлённый результат: 43').count()==0
                    page.locator('form[action$="/publish"] input[name=confirm]').check()
                    page.get_by_role('button',name='Опубликовать ревизию').click()
                    page.get_by_role('link',name='История',exact=True).click()
                    assert page.get_by_role('heading',name='История ревизий').is_visible()
                    page.get_by_role('link',name='Сравнить с r1').click()
                    assert page.get_by_role('heading',name='Сравнение r1 → r2').is_visible()
                    page.screenshot(path=str(output/'research-diff.png'),full_page=True)
                    page.set_viewport_size({'width':390,'height':844})
                    page.goto(work_url)
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'research-publication-mobile.png'),full_page=True)
                    page.locator('form[action$="/archive"] input[name=confirm]').check()
                    page.get_by_role('button',name='Архивировать',exact=True).click()
                    assert outsider.goto(work_url+'/revision/1').status==404
                    assert outsider.goto(work_url+'/history').status==404
                    page.locator('form[action$="/restore"] input[name=confirm]').check()
                    page.get_by_role('button',name='Восстановить публикацию').click()
                    assert outsider.goto(work_url).status==200
                    isolated.close()
                    page.set_viewport_size({'width':1440,'height':900})

                    # C: Wiki, Snippets, личные заметки и коллекции.
                    page.goto(base+'/repo/nullroot/network-lab?tab=wiki')
                    page.get_by_role('link',name='Новая страница',exact=True).click()
                    page.locator('input[name=slug]').fill('architecture')
                    page.locator('input[name=title]').fill('Архитектура проекта')
                    page.locator('textarea[name=body]').fill('# Структура\n\n- Первый раздел\n- Второй раздел')
                    page.get_by_role('button',name='Создать страницу').click()
                    wiki_url=page.url
                    assert page.get_by_role('heading',name='Архитектура проекта').is_visible()
                    page.screenshot(path=str(output/'wiki-page.png'),full_page=True)
                    page.get_by_role('link',name='Редактировать',exact=True).click()
                    page.locator('textarea[name=body]').fill('# Структура\n\nНовая редакция')
                    page.get_by_role('button',name='Сохранить новую ревизию').click()
                    page.get_by_role('link',name='История',exact=True).click()
                    page.get_by_role('link',name='Сравнить с r1').click()
                    assert page.get_by_role('heading',name='Сравнение r1 → r2').is_visible()
                    page.goto(wiki_url)
                    page.locator('form:has(input[name=kind][value=wiki]) button').click()

                    page.goto(base+'/research?tab=snippets')
                    page.get_by_role('link',name='Новый фрагмент').click()
                    page.locator('input[name=title]').fill('Личный C-фрагмент')
                    page.locator('select[name=language]').select_option('c')
                    page.locator('select[name=scope]').select_option('personal')
                    page.locator('input[name=tags]').fill('C, Test')
                    page.locator('textarea[name=code]').fill('int main(void) { return 42; }')
                    page.get_by_role('button',name='Создать фрагмент').click()
                    snippet_url=page.url
                    assert page.locator('.snippet-code .line-number').count()==1
                    page.screenshot(path=str(output/'snippet-page.png'),full_page=True)
                    page.locator('form:has(input[name=kind][value=snippet]) button').click()
                    assert page.get_by_text('Личный C-фрагмент',exact=True).is_visible()
                    assert page.get_by_text('Архитектура проекта',exact=True).is_visible()
                    page.screenshot(path=str(output/'workspace-collection.png'),full_page=True)

                    page.goto(base+'/research?tab=notes')
                    page.locator('form[action="/research/note/folder"] input[name=name]').fill('Эксперименты')
                    page.get_by_role('button',name='Создать папку').click()
                    page.get_by_role('link',name='Новая заметка').click()
                    page.locator('input[name=title]').fill('Личный эксперимент')
                    page.locator('select[name=folder_id]').select_option(label='Эксперименты')
                    page.locator('input[name=tags]').fill('Test')
                    page.locator('textarea[name=body]').fill('# Гипотеза\n\n- [ ] Измерить\n- [x] Сохранить результат')
                    page.get_by_role('button',name='Сохранить заметку').click()
                    note_url=page.url
                    assert page.locator('.md-checklist').count()==2
                    page.screenshot(path=str(output/'workspace-note.png'),full_page=True)
                    isolated=browser.new_context(java_script_enabled=False)
                    outsider=isolated.new_page()
                    assert outsider.goto(wiki_url).status==200
                    assert outsider.goto(snippet_url+'/revision/1/raw').status==404
                    assert outsider.goto(note_url+'/export').status==404
                    isolated.close()
                    page.locator('form[action$="/archive"] input[name=confirm]').check()
                    page.get_by_role('button',name='Архивировать заметку').click()
                    assert page.get_by_text('Заметка в архиве.').is_visible()
                    page.locator('form[action$="/restore"] input[name=confirm]').check()
                    page.get_by_role('button',name='Восстановить заметку').click()
                    page.set_viewport_size({'width':390,'height':844})
                    for url,name in ((wiki_url,'wiki'),(snippet_url,'snippet'),(note_url,'note')):
                        page.goto(url)
                        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                        page.screenshot(path=str(output/('workspace-'+name+'-mobile.png')),full_page=True)
                    page.set_viewport_size({'width':1440,'height':900})

                    page.goto(base+'/')
                    assert page.get_by_role('heading',name='Обзор репозиториев').is_visible()
                    assert page.get_by_text('private-notes').count()==0
                    page.screenshot(path=str(output/'explore.png'),full_page=True)
                    # D: паспорт эксперимента, источники, Git-артефакт и обсуждение.
                    page.goto(base+'/repo/nullroot/network-lab?tab=commits')
                    sha_link=page.locator('.commit-row a[href*="/snapshot/"]').first.get_attribute('href')
                    oid=sha_link.rsplit('/',1)[1]
                    page.goto(work_url)
                    page.get_by_role('button',name='Создать черновик новой ревизии').click()
                    editor_url=page.url
                    page.get_by_role('link',name='Метаданные исследования').click()
                    page.locator('textarea[name=question]').fill('Воспроизводится ли измерение?')
                    page.locator('textarea[name=hypothesis]').fill('Результат остаётся постоянным.')
                    page.locator('textarea[name=results]').fill('| Шаг | Значение |\n| --- | --- |\n| 1 | 43 |')
                    page.get_by_role('button',name='Сохранить паспорт').click()
                    source_form=page.locator('form[action$="/source-add"]')
                    source_form.locator('input[name=title]').fill('Документация эксперимента')
                    source_form.locator('input[name=url]').fill('https://example.org/docs')
                    page.get_by_role('button',name='Добавить источник').click()
                    artifact_form=page.locator('form[action$="/git-add"]')
                    artifact_form.locator('select[name=repo_id]').select_option(label='nullroot/network-lab')
                    artifact_form.locator('input[name=commit_oid]').fill(oid)
                    artifact_form.locator('input[name=file_path]').fill('src/lib.rs')
                    page.get_by_role('button',name='Закрепить артефакт').click()
                    assert page.get_by_text('SHA-256:',exact=False).is_visible()
                    page.screenshot(path=str(output/'research-metadata.png'),full_page=True)
                    page.goto(editor_url)
                    page.locator('form[action$="/publish"] input[name=confirm]').check()
                    page.get_by_role('button',name='Опубликовать ревизию').click()
                    assert page.get_by_role('heading',name='Паспорт эксперимента').is_visible()
                    assert page.get_by_role('heading',name='Источники').is_visible()
                    assert page.get_by_role('heading',name='Закреплённые Git-артефакты').is_visible()
                    page.screenshot(path=str(output/'research-experiment.png'),full_page=True)
                    page.get_by_role('link',name='Открыть обсуждение r3').click()
                    discussion_url=page.url
                    page.locator('form[action$="/comment"] textarea[name=body]').fill('Снимок эксперимента готов.')
                    page.get_by_role('button',name='Добавить комментарий').click()
                    assert page.get_by_text('Снимок эксперимента готов.',exact=True).is_visible()
                    reviewer_ctx=browser.new_context(java_script_enabled=False)
                    reviewer=reviewer_ctx.new_page()
                    reviewer.goto(base+'/register')
                    reviewer.locator('input[name=username]').fill('reviewerlab')
                    reviewer.locator('input[name=password]').fill('Local-preview-password123')
                    reviewer.locator('input[name=confirm]').fill('Local-preview-password123')
                    reviewer.locator('form[action="/register"] button').click()
                    assert reviewer.goto(discussion_url).status==200
                    reviewer.locator('textarea[name=observations]').fill('Методика понятна.')
                    reviewer.locator('textarea[name=recommendation]').fill('Добавить повторные измерения.')
                    reviewer.get_by_role('button',name='Оставить рецензию').click()
                    assert reviewer.get_by_text('Методика понятна.',exact=True).is_visible()
                    page.goto(discussion_url)
                    page.get_by_role('button',name='Закрыть обсуждение').click()
                    assert page.get_by_text('Обсуждение в режиме только чтения.').is_visible()
                    reviewer.goto(discussion_url)
                    assert reviewer.get_by_role('button',name='Добавить комментарий').count()==0
                    reviewer_ctx.close()
                    page.screenshot(path=str(output/'research-discussion.png'),full_page=True)
                    page.set_viewport_size({'width':390,'height':844})
                    for url,name in ((work_url,'experiment'),(discussion_url,'discussion')):
                        page.goto(url)
                        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                        page.screenshot(path=str(output/('research-'+name+'-mobile.png')),full_page=True)
                    # E: общий поиск, права, переходы и мобильная выдача.
                    page.set_viewport_size({'width':1440,'height':900})
                    page.goto(base+'/research?tab=search')
                    search_form=page.locator('.search-workspace-form')
                    search_form.locator('select[name=scope]').select_option('accessible')
                    search_form.locator('select[name=kind]').select_option('snippet')
                    search_form.locator('input[name=q]').fill('Личный C-фрагмент')
                    search_form.get_by_role('button',name='Найти',exact=True).click()
                    assert page.locator('.search-result').count()==1
                    assert page.locator('.search-result').get_by_role('link',name='Личный C-фрагмент').is_visible()
                    page.screenshot(path=str(output/'research-search.png'),full_page=True)
                    isolated=browser.new_context(java_script_enabled=False)
                    outsider=isolated.new_page()
                    outsider.goto(base+'/research?tab=search&kind=snippet&q=Личный')
                    assert outsider.locator('.search-result').count()==0
                    assert outsider.goto(base+'/research?tab=search&scope=accessible').status==403
                    outsider.goto(base+'/research?tab=search&kind=publication&q=Обновлённый')
                    assert outsider.locator('.search-result').count()==1
                    isolated.close()
                    page.goto(wiki_url)
                    page.get_by_role('link',name='Материалы репозитория').click()
                    assert page.locator('.search-result').get_by_role('link',name='Архитектура проекта').is_visible()
                    page.goto(base+'/u/nullroot')
                    page.get_by_role('link',name='Материалы автора').click()
                    assert page.locator('.search-result').get_by_role('link',name='Личный C-фрагмент').is_visible()
                    assert page.locator('.search-result').get_by_role('link',name='Личный эксперимент').is_visible()
                    page.set_viewport_size({'width':390,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'research-search-mobile.png'),full_page=True)
                    page.goto(base+'/research?tab=search')
                    page.locator('.search-advanced summary').click()
                    assert page.locator('.search-advanced').get_attribute('open') is not None
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.locator('#workspace-query').focus()
                    assert page.evaluate('document.activeElement.id')=='workspace-query'
                    page.screenshot(path=str(output/'research-search-filters-mobile.png'),full_page=True)

                    page.goto(base+'/')
                    assert page.get_by_role('heading',name='Обзор репозиториев').is_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'mobile.png'),full_page=True)
                    guest=browser.new_context(java_script_enabled=False).new_page()
                    assert guest.goto(base+'/repo/nullroot/private-notes').status==404
                    # v0.6.0: центр безопасности, настройка 2FA и вход по резервному коду.
                    page.set_viewport_size({'width':1440,'height':900})
                    page.goto(base+'/settings/security')
                    assert page.get_by_role('heading',name='Безопасность аккаунта').is_visible()
                    page.screenshot(path=str(output/'account-security.png'),full_page=True)
                    setup_form=page.locator('form[action$="/setup"]')
                    setup_form.locator('input[name=password]').fill('Local-preview-password123')
                    setup_form.get_by_role('button',name='Настроить 2FA').click()
                    assert page.get_by_role('heading',name='Настройка 2FA').is_visible()
                    secret=page.locator('.recovery-code').inner_text()
                    page.locator('input[name=factor]').fill(totp(secret,int(time.time())//30))
                    page.get_by_role('button',name='Подтвердить 2FA').click()
                    assert page.get_by_role('heading',name='Резервные коды 2FA').is_visible()
                    backup=page.locator('.security-codes code').first.inner_text()
                    page.get_by_role('link',name='Готово').click()
                    assert page.get_by_text('Осталось резервных кодов:',exact=False).is_visible()
                    page.screenshot(path=str(output/'account-security-enabled.png'),full_page=True)
                    page.set_viewport_size({'width':390,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'account-security-mobile.png'),full_page=True)
                    page.locator('form[action="/logout"] button').click()
                    page.goto(base+'/login')
                    page.locator('input[name=username]').fill('nullroot')
                    page.locator('input[name=password]').fill('Local-preview-password123')
                    page.locator('form[action="/login"] button').click()
                    assert page.get_by_role('alert').get_by_text('Неверный или уже использованный код 2FA.').is_visible()
                    page.locator('input[name=username]').fill('nullroot')
                    page.locator('input[name=password]').fill('Local-preview-password123')
                    page.locator('input[name=factor]').fill(backup)
                    page.locator('form[action="/login"] button').click()
                    assert page.get_by_role('heading',name='Обзор репозиториев').is_visible()
                    page.goto(base+'/settings/security')
                    assert page.get_by_text('Осталось резервных кодов: 7').is_visible()
                    # v0.7.0: личный каталог, темы и фильтры без JavaScript.
                    page.set_viewport_size({'width':1440,'height':900})
                    page.goto(base+'/repo/nullroot/network-lab/labels')
                    page.locator('input[name=topics]').fill('документация, testing')
                    page.get_by_role('button',name='Сохранить темы').click()
                    assert page.get_by_role('status').get_by_text('Темы сохранены.').is_visible()
                    page.screenshot(path=str(output/'discovery-topics.png'),full_page=True)
                    page.get_by_role('link',name='К моим проектам').click()
                    assert page.get_by_role('heading',name='Мои и доступные репозитории').is_visible()
                    assert page.locator('.topic-chip').filter(has_text='testing').is_visible()
                    page.screenshot(path=str(output/'discovery-ru.png'),full_page=True)
                    page.locator('.locale-switch').get_by_role('link',name='EN').click()
                    assert page.get_by_role('heading',name='My repositories',exact=True).is_visible()
                    assert page.locator('html').get_attribute('lang')=='en'
                    filters=page.locator('.discovery-filters')
                    filters.locator('input[name=q]').fill('ДОКУМЕНТАЦИЯ')
                    filters.locator('select[name=role]').select_option('owner')
                    filters.locator('select[name=visibility]').select_option('public')
                    filters.get_by_role('button',name='Search',exact=True).click()
                    assert page.locator('.discovery-catalog .repo-row').count()==1
                    assert page.locator('.discovery-catalog .repo-row a[href="/repo/nullroot/network-lab"]').is_visible()
                    page.screenshot(path=str(output/'discovery-en.png'),full_page=True)
                    page.set_viewport_size({'width':390,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'discovery-mobile.png'),full_page=True)
                    guest.goto(base+'/mine')
                    assert '/login' in guest.url
                    guest.goto(base+'/')
                    assert guest.locator('.topic-chip').count()==0
                    # v0.8.0: личный черновик релиза и JSON только для владельца.
                    page.set_viewport_size({'width':1440,'height':900})
                    dev_project='/repo/nullroot/build-tools'
                    dev_path=dev_project+'/developer'
                    dev_api='/api/v1/project/nullroot/build-tools'
                    page.goto(base+dev_project)
                    page.get_by_role('link',name='Подготовка релиза').click()
                    assert page.get_by_role('heading',name='Подготовка релиза').is_visible()
                    assert page.get_by_text('Нет черновика',exact=True).is_visible()
                    page.locator('input[name=label]').fill('v1.0.0')
                    page.locator('textarea[name=notes]').fill('Проверить руководство пользователя.')
                    page.locator('input[name=check_review]').check()
                    page.locator('input[name=check_docs]').check()
                    page.get_by_role('button',name='Сохранить черновик').click()
                    assert page.get_by_role('status').get_by_text('Черновик сохранён.').is_visible()
                    assert page.get_by_text('2/4',exact=True).is_visible()
                    page.screenshot(path=str(output/'developer-draft.png'),full_page=True)
                    data=page.goto(base+dev_api).json()
                    assert data['checklist']['completed']==2
                    assert data['documents']['readme']
                    assert 'notes' not in data['draft']
                    assert guest.goto(base+dev_api).status==401
                    page.goto(base+dev_project+'/edit')
                    page.locator('input[name=file]').fill('CHANGELOG.md')
                    page.locator('textarea[name=content]').fill('# Изменения\n- Уточнена документация.')
                    page.locator('input[name=message]').fill('Обновить документацию')
                    page.get_by_role('button',name='Сохранить коммит').click()
                    page.goto(base+dev_path)
                    assert page.get_by_text('Ветка main изменилась.',exact=True).is_visible()
                    page.screenshot(path=str(output/'developer-stale.png'),full_page=True)
                    page.get_by_role('button',name='Обновить ревизию и сбросить отметки').click()
                    assert page.get_by_text('0/4',exact=True).is_visible()
                    assert page.locator('input[name=check_review]').is_checked() is False
                    assert page.locator('textarea[name=notes]').input_value()=='Проверить руководство пользователя.'
                    page.set_viewport_size({'width':390,'height':844})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.screenshot(path=str(output/'developer-mobile.png'),full_page=True)
                    browser.close()
            finally:
                server.task_dispatcher.shutdown();server.close();worker.join(timeout=5)


if __name__=='__main__': main()
