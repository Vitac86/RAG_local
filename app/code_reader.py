"""Потоковый поиск в исходниках и произвольном тексте. Код и разметка не запускаются."""
from __future__ import annotations

import codecs
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path

EXTENSIONS = {'.' + name for name in """
cs csx csproj sln slnx vb vbproj vbs fs fsi fsx fsproj razor cshtml vbhtml aspx
xaml props targets resx config gradle groovy java kt kts scala clj cljs dart
py pyw pyi pyx pxd ipynb js cjs mjs jsx ts tsx cts mts vue svelte astro
c cc cpp cxx h hh hpp hxx m mm cu cuh go rs swift d zig nim asm s pas dpr
php phtml rb erb pl pm lua r rmd jl ex exs erl hs lhs lisp scm sh zsh bash
fish cmd bat ps1 psm1 psd1 tcl awk sql ddl dml psql plsql sqlproj gql graphql
proto thrift json jsonl ndjson jsonc json5 yaml yml toml ini cfg conf cnf
env properties reg editorconfig gitignore gitattributes dockerignore dockerfile
makefile mk cmake bzl tf tfvars hcl lock diff patch rst adoc tex bib text
rtf html htm xhtml css sass scss less styl svg xsd xsl xslt wsdl dtd rss atom
jsp hbs jinja jinja2 tpl handlebars srt vtt ics vcf po pot feature
""".split()}
_LIMIT = 2200
_OVERLAP = 240
_LINES = 12
_READ = 65536
_HTML = {'HTML', 'HTM', 'XHTML'}
_JSON = {'JSON', 'JSONL', 'NDJSON', 'JSONC', 'JSON5', 'IPYNB'}
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_CONTROL = re.compile(r'[\x01-\x08\x0b\x0e-\x1a\x1c-\x1f]')


def _encoding(sample):
    if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return 'utf-32'
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return 'utf-16'
    if sample.startswith(codecs.BOM_UTF8):
        return 'utf-8-sig'
    if sample.startswith((b'PK\x03\x04', b'%PDF-', b'MZ\x90', b'\x7fELF')):
        raise ValueError('Содержимое файла не соответствует текстовому формату.')
    # В исходниках без BOM старший байт UTF-16 обычно равен 00 или 04 (кириллица).
    if b'\0' in sample or b'\x04' in sample:
        for offset, encoding in ((1, 'utf-16-le'), (0, 'utf-16-be')):
            high = sample[offset::2]
            if high and high.count(0) + high.count(4) > len(high) * .8:
                return encoding
    return None


def _text(source):
    # Решаем между UTF-8 и Windows-1251 при появлении первых не-ASCII символов.
    # Так файл с длинным ASCII-заголовком не нужно читать дважды.
    encoding = _encoding(source.peek(8192)[:8192])
    decoder = codecs.getincrementaldecoder(encoding)() if encoding else None
    lines = io.IncrementalNewlineDecoder(None, True)
    while True:
        data = source.read(_READ)
        if not decoder and not data.isascii():
            try:
                # Если первая кириллическая буква пришлась на конец блока,
                # учитываем до трёх байтов из следующего при выборе кодировки.
                extra = source.peek(3)[:3]
                codecs.utf_8_decode(data + extra, 'strict', not extra)
                encoding = 'utf-8'
            except UnicodeDecodeError:
                encoding = 'cp1251'
            decoder = codecs.getincrementaldecoder(encoding)()
        decoded = decoder.decode(data, final=not data) if decoder else data.decode('ascii')
        if '\0' in decoded or len(_CONTROL.findall(decoded)) > len(decoded) // 100:
            raise ValueError('Обнаружены двоичные данные вместо текста.')
        yield lines.decode(decoded, final=not data)
        if not data:
            return


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ('style', 'script'):
            self.hidden = True
        if tag in ('br', 'p', 'div', 'tr', 'td', 'li', 'hr', 'th'):
            self.values.append(' ')

    def handle_endtag(self, tag):
        if tag in ('style', 'script'):
            self.hidden = False
        if tag in ('p', 'div', 'li', 'title', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.values.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.values.append(data)


def _extra(tag, text):
    if tag in _HTML and ('<' in text or '&' in text):
        page = _Page()
        try:
            page.feed(text)
            page.close()
        except (AssertionError, ValueError):
            return []
        visible = ' '.join(''.join(page.values).split())
        if visible and visible != text:
            return [['Текст страницы', visible]]
    elif tag in _JSON and '\\u' in text:
        # Декодируем только завершённые строковые литералы в этом фрагменте.
        values = []
        for match in _JSON_STRING.finditer(text):
            token = match[0]
            if '\\u' in token:
                try:
                    value = json.loads(token)
                    if '\0' not in value:
                        value.encode('utf-8')
                        values.append(value)
                except ValueError:
                    continue
        if values:
            return [['Строки JSON', '\n'.join(values)]]
    return []


def _lines(chunks):
    """Физический номер, номер части длинной строки (0 для целой), содержимое."""
    number, part, tail = 1, 0, ''
    for chunk in chunks:
        for i, fragment in enumerate(chunk.split('\n')):
            if i:
                yield number, part + 1 if part else 0, tail
                number, part, tail = number + 1, 0, ''
            value = tail + fragment
            pos = 0
            while len(value) - pos > _LIMIT:
                part += 1
                yield number, part, value[pos:pos + _LIMIT]
                pos += _LIMIT - _OVERLAP
            tail = value[pos:]
    if tail:
        yield number, part + 1 if part else 0, tail


def _record(tag, first, values, part=0):
    many = len(values) > 1
    if tag == 'RTF':
        label = 'Абзацы' if many else 'Абзац'
    else:
        label = 'Строки' if many else 'Строка'
    where = f'{label} {first}'
    if many:
        where += f'–{first + len(values) - 1}'
    if part:
        where += f' · часть {part}'
    raw = '\n'.join(values)
    if tag == 'RTF':
        # В RTF кодовые единицы UTF-16, включая суррогатные пары, идут отдельно.
        raw = raw.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace').replace('\0', ' ')
    return dict(path=where, line=first, tag=tag, fields=[['Текст', raw]] + _extra(tag, raw),
                context=[], raw=raw)


def _records(chunks, tag):
    block, first, size = [], 1, 0
    for number, part, line in _lines(chunks):
        if block and (part or len(block) >= _LINES or size + len(line) > _LIMIT):
            while block and not block[-1].strip():
                block.pop()
            if block:
                yield _record(tag, first, block)
            block, size = [], 0
        if part:
            if line.strip():
                yield _record(tag, number, [line], part)
        elif block or line.strip():
            if not block:
                first = number
            block.append(line)
            size += len(line) + 1
    while block and not block[-1].strip():
        block.pop()
    if block:
        yield _record(tag, first, block)


# RTF разбирается как поток текста. Объекты, картинки и команды полей исключены.
_RTF_TOKEN = re.compile(
    rb"\\(?:([a-zA-Z]{1,48})(-?\d{1,12})? ?|'([a-fA-F0-9]{2})|(.))|([{}])|([^\\{}\r\n]{1,4096})|[\r\n]",
    re.S,
)
_SKIP = set(b'fonttbl colortbl stylesheet info pict object objdata datastore fldinst filetbl '
            b'listtable listoverridetable generator xmlnstbl themedata colorschememapping'.split())
_SIGNS = {b'par': '\n', b'line': '\n', b'row': '\n', b'tab': '\t', b'cell': '\t',
          b'emdash': '—', b'endash': '–', b'bullet': '•', b'lquote': '‘', b'rquote': '’',
          b'ldblquote': '“', b'rdblquote': '”', b'~': '\xa0', b'_': '‑',
          b'{': '{', b'}': '}', b'\\': '\\'}
_CHARSETS = {0: 'cp1252', 161: 'cp1253', 162: 'cp1254', 163: 'cp1258', 177: 'cp1255',
             178: 'cp1256', 186: 'cp1257', 204: 'cp1251', 238: 'cp1250'}


def _tokens(source):
    data = b''
    skip = 0
    while True:
        block = source.read(_READ)
        data += block
        pos = min(skip, len(data))
        skip -= pos
        # Переносим хвост, чтобы команды на границе порций оставались целыми.
        end = len(data) - (96 if block else 0)
        while pos < end:
            match = _RTF_TOKEN.match(data, pos)
            if not match:
                raise ValueError('Повреждена управляющая последовательность RTF.')
            pos = match.end()
            if match[1] == b'bin':
                if not match[2] or int(match[2]) < 0:
                    raise ValueError('Неверный размер объекта RTF.')
                pos += int(match[2])
                if pos > len(data):
                    skip = pos - len(data)
            else:
                yield match.groups()
        data = data[pos:]
        if not block:
            if skip:
                raise ValueError('Неполный объект RTF.')
            return


def _rtf(source):
    if not source.peek(16).startswith(b'{\\rtf'):
        raise ValueError('Отсутствует заголовок RTF.')
    stack, hidden, encoding, fallback, pending = [], False, 'cp1252', 1, 0
    fonts, current, table, default = {}, None, False, encoding
    for word, arg, byte, symbol, brace, run in _tokens(source):
        if brace == b'{':
            if len(stack) >= 128:
                raise ValueError('В RTF больше 128 уровней вложенности.')
            stack.append((hidden, encoding, fallback, table, current))
            pending = 0
        elif brace == b'}':
            if not stack:
                raise ValueError('Нарушена структура RTF.')
            hidden, encoding, fallback, table, current = stack.pop()
            pending = 0
        elif word == b'fonttbl':
            table = hidden = True
        elif table and word == b'f':
            current = arg
        elif table and word == b'fcharset' and arg and current:
            if len(fonts) >= 4096:
                raise ValueError('В таблице RTF слишком много шрифтов.')
            fonts[current] = _CHARSETS.get(int(arg), default)
        elif symbol == b'*' or word in _SKIP:
            hidden = True
        elif hidden:
            continue
        elif word == b'ansicpg' and arg:
            code = int(arg)
            if code not in (437, 866, *range(1250, 1259)):
                raise ValueError(f'Кодировка RTF {code} не поддерживается. Сохраните документ в DOCX.')
            default = encoding = f'cp{code}'
        elif word == b'f' and arg:
            encoding = fonts.get(arg, default)
        elif word == b'plain':
            encoding = default
        elif word == b'uc' and arg:
            fallback = max(0, min(255, int(arg)))
        elif word == b'u' and arg:
            yield chr(int(arg) & 65535)
            pending = fallback
        else:
            if byte or run:
                data = bytes.fromhex(byte.decode('ascii')) if byte else run
                value = data[pending:].decode(encoding)
                pending = max(0, pending - len(data))
                if value:
                    yield value
            elif (word or symbol) in _SIGNS:
                if pending:
                    pending -= 1
                else:
                    yield _SIGNS[word or symbol]
    if stack:
        raise ValueError('Незавершённый документ RTF.')


def iter_code(path: Path):
    """Принимает и текстовые файлы с неизвестным либо отсутствующим расширением."""
    path = Path(path)
    tag = path.suffix[1:].upper() or 'TEXT'
    try:
        with path.open('rb') as source:
            yield from _records(_rtf(source) if tag == 'RTF' else _text(source), tag)
    except UnicodeError as exc:
        raise ValueError('Не удалось прочитать кодировку текста. Сохраните файл в UTF-8.') from exc
