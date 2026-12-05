"""Ограниченный серверный Markdown: только собственная разметка, без HTML/ресурсов."""
import re
from urllib.parse import urlsplit

from .views import e, highlight

MAX_BYTES = 65536
MAX_LINES = 4096
MAX_LINE = 4096
MAX_BLOCKS = 1024
LANGUAGES = {'python':'.py','py':'.py','c':'.c','cpp':'.cpp','c++':'.cpp',
             'rust':'.rs','rs':'.rs','go':'.go','javascript':'.js','js':'.js',
             'typescript':'.ts','ts':'.ts','java':'.java','sh':'.sh','bash':'.sh'}
# Никаких рекурсивных inline-конструкций; ограниченные токены и длины строк.
INLINE = re.compile(
    r'(?P<code>`[^`\n]{1,512}`)|'
    r'(?P<image>!\[[^\]\n]{0,256}\]\([^()\s]{1,1024}\))|'
    r'(?P<link>\[[^\]\n]{1,256}\]\([^()\s]{1,1024}\))|'
    r'(?P<strong>\*\*[^*\n]{1,512}\*\*)|(?P<em>\*[^*\n]{1,512}\*)')
HEADING = re.compile(r'^(#{1,6})[ \t]+(.+)$')
FENCE = re.compile(r'^```([a-zA-Z0-9_+.-]{0,32})[ \t]*$')
LIST = re.compile(r'^(?:([-+*])|([0-9]{1,9})\.)[ \t]+(.+)$')
DIVIDER = re.compile(r'^:?-{3,}:?$')


def normalized(text):
    return text.replace('\r\n','\n').replace('\r','\n')


def valid_text(text):
    """Проверка до сохранения и рендеринга, в том числе старых данных."""
    if len(text.encode('utf-8')) > MAX_BYTES:
        return False
    lines = normalized(text).split('\n')
    return len(lines) <= MAX_LINES and all(len(line) <= MAX_LINE for line in lines)


def safe_url(raw):
    # Внешние ссылки: не разрешаем относительные, protocol-relative, data:, javascript:,
    # credentials и обходы через пробелы, управляющие символы или backslash.
    if not raw or len(raw)>1024 or any(ch.isspace() or ord(ch)<32 or ord(ch)==127 or ch in '\\<>"\'' for ch in raw):
        return False
    try:
        parts=urlsplit(raw)
        return (parts.scheme in ('http','https') and bool(parts.hostname)
                and parts.username is None and parts.password is None
                and (parts.port is None or 1<=parts.port<=65535))
    except ValueError:
        return False


# Только маршруты чтения, без query, fragment, percent-escape и переходов ..
# Это ссылки пользователя, а не включение содержимого приватного объекта.
INTERNAL = re.compile(
    r'(?:/research/(?:work|snippet)/[0-9]{1,12}(?:/revision/[0-9]{1,12})?'
    r'|/repo/[a-z0-9][a-z0-9_-]{2,31}/[a-z0-9][a-z0-9_.-]{0,62}'
    r'(?:/wiki(?:/[a-z0-9][a-z0-9_-]{0,119}(?:/revision/[0-9]{1,12})?)?'
    r'|/snapshot/(?:[0-9a-f]{40}|[0-9a-f]{64}))?)\Z')


def internal_url(raw):
    return bool(INTERNAL.fullmatch(raw))


def inline(text):
    out=[]
    start=0
    for m in INLINE.finditer(text):
        out.append(e(text[start:m.start()]))
        token=m.group()
        if m.lastgroup=='code':
            out.append('<code>'+e(token[1:-1])+'</code>')
        elif m.lastgroup=='strong':
            out.append('<strong>'+e(token[2:-2])+'</strong>')
        elif m.lastgroup=='em':
            out.append('<em>'+e(token[1:-1])+'</em>')
        elif m.lastgroup=='link':
            label,raw=token[1:-1].split('](',1)
            if internal_url(raw):
                out.append(f'<a href="{e(raw)}">{e(label)}</a>')
            elif safe_url(raw):
                out.append(f'<a href="{e(raw)}" rel="noreferrer noopener">{e(label)} <span class="external-mark">↗ внешняя ссылка</span></a>')
            else:
                out.append(e(token))
        else:
            # Изображение остаётся текстом, не создаёт <img> и не загружается.
            out.append(e(token))
        start=m.end()
    out.append(e(text[start:]))
    return ''.join(out)


def cells(line):
    return [cell.strip() for cell in line.strip().strip('|').split('|')]


def table_header(line,separator):
    if '|' not in line or '|' not in separator:
        return False
    header,dividers=cells(line),cells(separator)
    return 2<=len(header)<=12 and len(header)==len(dividers) and all(DIVIDER.fullmatch(cell) for cell in dividers)


def code_block(lines,lang):
    file=LANGUAGES.get(lang.lower(),'')
    # Используем подсветку Git-вьюера только на коротких строках:
    # длинная строка выводится как обычный экранированный текст.
    content='\n'.join(highlight(line,file) if len(line)<=512 else e(line) for line in lines)
    return f'<div class="md-code"><div class="md-code-label">{e(lang or "text")}</div><pre><code>{content}</code></pre></div>'


def render(text):
    """Тот же детерминированный рендерер для предпросмотра, ревизий и экспорта UI."""
    text=normalized(text)
    if not valid_text(text):
        return '<p class="alert">Материал превышает пределы форматирования.</p><pre class="research-text">'+e(text[:MAX_BYTES])+'</pre>'
    lines=text.split('\n')
    out=[]
    i=0
    blocks=0
    while i<len(lines):
        line=lines[i]
        if not line.strip():
            i+=1
            continue
        if blocks>=MAX_BLOCKS:
            out.append('<p class="muted">Оставшийся текст показан без форматирования (лимит блоков).</p><pre class="research-text">'+e('\n'.join(lines[i:]))+'</pre>')
            break
        blocks+=1
        fence=FENCE.fullmatch(line)
        heading=HEADING.fullmatch(line)
        listing=LIST.fullmatch(line)
        if fence:
            i+=1
            code=[]
            while i<len(lines) and lines[i].strip()!='```':
                code.append(lines[i]);i+=1
            if i<len(lines):
                i+=1
            out.append(code_block(code,fence.group(1)))
        elif heading:
            # Заголовок самой публикации — h1; заголовки текста — h2..h6.
            level=min(6,len(heading.group(1))+1)
            out.append(f'<h{level}>{inline(heading.group(2))}</h{level}>')
            i+=1
        elif i+1<len(lines) and table_header(line,lines[i+1]):
            header=cells(line)
            out.append('<div class="md-table-scroll"><table><thead><tr>'+''.join('<th scope="col">'+inline(cell)+'</th>' for cell in header)+'</tr></thead><tbody>')
            i+=2
            while i<len(lines) and '|' in lines[i]:
                row=cells(lines[i])
                if len(row)!=len(header):
                    break
                out.append('<tr>'+''.join('<td>'+inline(cell)+'</td>' for cell in row)+'</tr>')
                i+=1
            out.append('</tbody></table></div>')
        elif listing:
            tag='ol' if listing.group(2) else 'ul'
            out.append('<'+tag+'>')
            while i<len(lines):
                match=LIST.fullmatch(lines[i])
                if not match or bool(match.group(2))!=(tag=='ol'):
                    break
                item=match.group(3)
                check=re.fullmatch(r'\[([ xX])\] (.*)',item) if tag=='ul' else None
                if check:
                    done=check.group(1).lower()=='x'
                    state='Выполнено' if done else 'Не выполнено'
                    out.append(f'<li class="md-checklist"><span class="tag" aria-label="{state}">{"✓" if done else "□"}</span> '+inline(check.group(2))+'</li>')
                else:
                    out.append('<li>'+inline(item)+'</li>')
                i+=1
            out.append('</'+tag+'>')
        elif line.startswith('>'):
            quoted=[]
            while i<len(lines) and lines[i].startswith('>'):
                quoted.append(inline(lines[i][1:].lstrip()));i+=1
            out.append('<blockquote>'+'<br>'.join(quoted)+'</blockquote>')
        else:
            paragraph=[inline(line)]
            i+=1
            while i<len(lines) and lines[i].strip() and not (
                FENCE.fullmatch(lines[i]) or HEADING.fullmatch(lines[i]) or LIST.fullmatch(lines[i])
                or lines[i].startswith('>') or (i+1<len(lines) and table_header(lines[i],lines[i+1]))):
                paragraph.append(inline(lines[i]));i+=1
            out.append('<p>'+'<br>'.join(paragraph)+'</p>')
    return '<div class="markdown-body">'+''.join(out)+'</div>'
