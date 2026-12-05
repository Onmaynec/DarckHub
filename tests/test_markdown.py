import unittest
from html.parser import HTMLParser

from darckhub import markdown


class Elements(HTMLParser):
    def __init__(self,source):
        super().__init__()
        self.tags=[]
        self.feed(source)

    def handle_starttag(self,tag,attrs):
        self.tags.append((tag,dict(attrs)))


class MarkdownTests(unittest.TestCase):
    def test_supported_blocks_and_inline(self):
        text = """# Заголовок
Параграф **жирный** и *курсив*, `x < y`.

- Первый
- Второй

1. Один
2. Два

> Цитата
> Вторая строка

| Среда | Результат |
| --- | :---: |
| C | 42 |

```c
int main() { return 0; }
// <script>
```
[Источник](https://example.org/doc?a=1&b=2)
"""
        result=markdown.render(text)
        for expected in ('<h2>Заголовок</h2>','<strong>жирный</strong>','<em>курсив</em>',
                         '<code>x &lt; y</code>','<ul><li>Первый</li>','<ol><li>Один</li>',
                         '<blockquote>Цитата<br>Вторая строка</blockquote>','<thead><tr>',
                         '<td>42</td>','syntax-keyword','&lt;script&gt;',
                         'href="https://example.org/doc?a=1&amp;b=2"','rel="noreferrer noopener"'):
            self.assertIn(expected,result)

    def test_no_html_resources_or_unsafe_schemes(self):
        text = """<script>alert(1)</script><img src=x onerror=alert(1)>
<iframe src="https://example.org"></iframe><svg onload=alert(1)>
[bad](javascript:alert)
[bad](JaVaScRiPt:alert%281%29)
[bad](data:text/html;base64,abc)
[bad](file:///etc/passwd)
[bad](//example.org)
[bad](https://user@example.org/path)
[bad](https://example.org\\evil)
[bad](https://example.org:99999)
[bad](javascript&#58;alert)
![image](https://example.org/logo.png)
[<img onerror=alert>](https://example.org/)
```html
<script>alert(1)</script>
```
"""
        result=markdown.render(text)
        parsed=Elements(result)
        self.assertEqual([x[1]['href'] for x in parsed.tags if x[0]=='a'],['https://example.org/'])
        for tag,attrs in parsed.tags:
            self.assertNotIn(tag,('script','iframe','svg','img','object','style','link','form'))
            self.assertFalse(any(k.startswith('on') or k=='src' for k in attrs))
        self.assertIn('&lt;script&gt;',result)
        self.assertIn('![image](https://example.org/logo.png)',result)
        for url in ('https://','javascript:1','https://bad:bad','https://bad\t.com','https://user:pass@bad',
                    'data:text/html','http://[::1','https://bad.com/ a','https://bad.com/\x00'):
            self.assertFalse(markdown.safe_url(url),url)

    def test_nested_malformed_and_unicode(self):
        source='**вложенный *текст***\n[[x](https://example.org)]\n`**<b>**`\n\n```unknown\n<svg>\n😀 конец'
        result=markdown.render(source)
        self.assertIn('😀 конец',result)
        self.assertIn('<code>**&lt;b&gt;**</code>',result)
        self.assertIn('&lt;svg&gt;',result)
        self.assertNotIn('<svg>',result)
        self.assertEqual(result,markdown.render(source))

    def test_boundaries_and_block_fallback(self):
        self.assertTrue(markdown.valid_text(('😀'*4096+'\n')*3))
        self.assertFalse(markdown.valid_text(('😀'*4096+'\n')*4))
        self.assertTrue(markdown.valid_text('a'*4096))
        self.assertFalse(markdown.valid_text('a'*4097))
        self.assertFalse(markdown.valid_text('\n'*4096))
        self.assertEqual(markdown.normalized('a\r\nb\rc'),'a\nb\nc')
        result=markdown.render('# x\n'*1025+'<script>')
        self.assertIn('лимит блоков',result)
        self.assertIn('&lt;script&gt;',result)
        self.assertNotIn('<script>',result)
        self.assertIn('превышает пределы',markdown.render('x'*4097))
