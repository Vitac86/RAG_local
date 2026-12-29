"""Read-only SQL catalogue import. Files supply data, never executable code."""
from __future__ import annotations

import codecs
import csv
import hashlib
import io
import os
import re
import stat
from html.parser import HTMLParser
from pathlib import Path

_MIB = 1024 * 1024
_MAX_FILES, _MAX_BYTES, _MAX_DOCS = 512, 192 * _MIB, 8 * _MIB
_MAX_FIELDS, _MAX_TABLES = 100_000, 10_000
_DDL = {'.sql', '.tsql', '.ddl'}
_DOC = {'.docx', '.docm', '.pdf', '.xls', '.xlsx', '.xlsm', '.odt', '.ods', '.rtf'}
_ALLOWED = _DDL | _DOC | {'.txt', '.md', '.markdown', '.csv', '.tsv', '.htm', '.html'}
_QORT = re.compile(r'^(?:П?БД[^·]*·\s*)?(t?db)\.html\s*·\s*(Таблица|Константы)\s+(\w+)\s*[–—-]?\s*(.*)', re.I)
_KEY = re.compile(r'\bKey fields:\s*([\w, ]+)', re.I)
_NAME = r'(?:[^\W\d]|[#@])[\w#$@]{0,127}'
_REF = re.compile(r'(?:' + _NAME + r'\.){1,3}' + _NAME)
_HEADER = re.compile(r'^(?:[#]+\s*)?(?:Таблица|Table)\s*:?\s*((?:' + _NAME + r'\.){0,2}' + _NAME + r')\s*[—–:-]?\s*(.*)$', re.I)
_FIELD = re.compile(r'^(?:[-*]\s*)?(?:Поле|Field|Column|Столбец)\s*:?\s*(' + _NAME + r')\s*[·:—–-]?\s*(.*)$', re.I)


def _clean(value):
    return ' '.join(str(value or '').split())


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


class _Cancelled(Exception):
    pass


class _Limit(Exception):
    pass


class _Catalog:
    def __init__(self, cancel):
        self.cancel = cancel
        self.tables, self.names, self.columns = {}, {}, {}
        self.docs, self.seen, self.warnings, self.alters = [], set(), [], []
        self.files = self.fields = self.chars = 0
        self.source = ''

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise _Cancelled()

    def warn(self, message):
        if len(self.warnings) < 60:
            self.warnings.append((self.source + ' — ' if self.source else '') + message)
        elif len(self.warnings) == 60:
            self.warnings.append('Остальные предупреждения скрыты.')

    def table(self, name, description=''):
        qualified = name.casefold()
        if qualified not in self.names:
            if len(self.tables) >= _MAX_TABLES:
                raise _Limit('Превышен предел числа таблиц.')
            namespace, _, bare = name.rpartition('.')
            self.names[qualified] = name
            self.tables[name] = dict(name=bare, namespace=namespace, description='', fields={},
                                     refs={}, source=self.source, keys=[])
            self.columns[id(self.tables[name])] = {}
        row = self.tables[self.names[qualified]]
        if description and not row['description']:
            row['description'] = _clean(description)[:1500]
        return row

    def add(self, row, field, description, ref='', primary=False):
        if not field or len(field) > 128:
            return
        name = self.columns[id(row)].setdefault(field.casefold(), field)
        if name not in row['fields']:
            if self.fields >= _MAX_FIELDS:
                raise _Limit('Превышен предел числа полей.')
            self.fields += 1
        value = _clean(description)
        if ref and not value.endswith(' · Ссылка ' + ref):
            value += ' · Ссылка ' + ref
        if not row['fields'].get(name):
            row['fields'][name] = value.strip(' ·')[:2500]
        if ref and _REF.fullmatch(ref):
            row['refs'].setdefault(name, ref)
        if primary and name not in row['keys']:
            row['keys'].append(name)

    def document(self, text, header=''):
        text = text.strip()
        if not text:
            return
        offset = 0
        while offset < len(text):
            self.check()
            stop = len(text)
            if stop > offset + 1800:
                stop = text.rfind('\n', offset + 600, offset + 1800)
                if stop < 0:
                    stop = text.rfind(' ', offset + 1200, offset + 1800)
                if stop < 0:
                    stop = offset + 1800
            body = text[offset:stop].strip()
            offset = stop
            if not body:
                continue
            piece = ((header + '\n') if header else '') + body
            sig = hashlib.sha256(piece.encode('utf-8')).digest()
            if sig not in self.seen:
                if self.chars + len(piece) > _MAX_DOCS or len(self.docs) >= 12_000:
                    if self.chars <= _MAX_DOCS:
                        self.warn('Достигнут лимит пояснений. Остальные тексты пропущены.')
                        self.chars = _MAX_DOCS + 1
                    return
                self.chars += len(piece)
                self.seen.add(sig)
                self.docs.append(dict(source=self.source, text=piece))

    def finish(self):
        for table_name, keys, refs in self.alters:
            row = self.tables.get(self.names.get(table_name.casefold()))
            if row:
                fields = self.columns[id(row)]
                for k in keys:
                    field = fields.get(k.casefold())
                    if field and field not in row['keys']:
                        row['keys'].append(field)
                for k, target in refs:
                    field = fields.get(k.casefold())
                    if field:
                        row['refs'].setdefault(field, target)
        for row in self.tables.values():
            names = self.columns[id(row)]
            row['keys'] = list(dict.fromkeys(names[k.casefold()] for k in row['keys'] if k.casefold() in names))
        return dict(tables={k: v for k, v in self.tables.items() if v['fields']}, docs=self.docs,
                    files=self.files, warnings=self.warnings)


def _keys(row, line):
    found = _KEY.search(line)
    if found:
        row['keys'] = [k.strip() for k in found[1].split(',') if k.strip()]


def _constant_header(ns, name, description):
    prefix = 'БД backQORT · db.html' if ns == 'DB' else 'ПБД бэк-офиса · tdb.html'
    return f'{prefix} · Константы {name} – {description}'.strip()


def _qort_text(cat, text):
    """A table or constant heading may be repeated at every page break."""
    current, heading, values = None, '', []
    for line in text.splitlines():
        cat.check()
        line = line.strip()
        match = _QORT.match(line)
        if match:
            ns, kind, name, desc = match.groups()
            ns = ns.upper()
            new = _constant_header(ns, name, desc) if kind.lower() == 'константы' else ''
            if heading and new != heading:
                cat.document('\n'.join(values), heading)
                values.clear()
            heading = new
            current = None if new else cat.table(ns + '.' + name, desc)
        elif heading and line.startswith('Имя '):
            values.append(line)
        elif current and line.startswith('Поле '):
            field, _, value = line[5:].partition(' · ')
            ref = value.rpartition(' · Ссылка ')[2] if ' · Ссылка ' in value else ''
            cat.add(current, field, value, ref)
        elif current:
            _keys(current, line)
    if heading:
        cat.document('\n'.join(values), heading)


class _Html(HTMLParser):
    """Extract visible text and the backQORT H3 + table layout, without fetching links."""
    def __init__(self, cat, ns):
        super().__init__()
        self.cat, self.ns = cat, ns
        self.hidden = self.found = False
        self.heading, self.metadata, self.cells, self.data, self.visible = '', [], [], [], []
        self.current, self.values, self.in_table, self.in_heading = None, [], False, False
        self.kind = ''

    def handle_starttag(self, tag, attrs):
        if tag in ('style', 'script'):
            self.hidden = True
        if self.hidden:
            return
        if tag in ('p', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'div'):
            self.visible.append('\n')
        if tag == 'h3':
            self.heading, self.metadata, self.data, self.in_heading = '', [], [], True
        elif tag == 'table':
            self.in_table, self.current, self.kind, self.values = True, None, '', []
        elif tag == 'tr':
            self.cat.check()
            self.cells = []
        elif tag in ('td', 'th'):
            self.data = []
            self.visible.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.visible.append(data)
            if self.in_heading or self.in_table:
                self.data.append(data)
            elif self.heading:
                self.metadata.append(data)

    def handle_endtag(self, tag):
        if tag in ('style', 'script'):
            self.hidden = False
        elif not self.hidden:
            if tag == 'h3':
                self.heading, self.in_heading = _clean(''.join(self.data)), False
            elif tag in ('th', 'td'):
                self.cells.append(_clean(''.join(self.data)))
            elif tag == 'tr' and self.heading:
                self.row()
            elif tag == 'table':
                if self.values:
                    self.cat.document('\n'.join(self.values), self.const_header)
                self.in_table, self.heading = False, ''

    def row(self):
        c = self.cells
        if not self.kind:
            match = re.fullmatch(r'(\w+)\s*[–—-]?\s*(.*)', self.heading)
            if not match or not self.ns:
                return
            name, desc = match.groups()
            if c and c[0].lower() == 'field' and len(c) in (4, 5):
                self.kind = 'table'
                self.current = self.cat.table(self.ns + '.' + name, desc)
                _keys(self.current, _clean(' '.join(self.metadata)))
            elif c and c[0].lower() == 'name' and len(c) in (3, 4) and c[-1].lower() == 'value':
                self.kind = 'constants'
                self.const_header = _constant_header(self.ns, name, desc)
            else:
                return
            self.found = True
        elif self.kind == 'table' and len(c) in (4, 5) and re.fullmatch(_NAME, c[0]):
            parts = [c[1], 'EN ' + c[2] if len(c) == 5 and c[2] else '', 'Тип ' + c[-2]]
            self.cat.add(self.current, c[0], ' · '.join(p for p in parts if p), c[-1])
        elif self.kind == 'constants' and len(c) in (3, 4):
            parts = ['Имя ' + c[0], c[1], 'EN ' + c[2] if len(c) == 4 and c[2] else '', 'Значение ' + c[-1]]
            self.values.append(' · '.join(p for p in parts if p))


def _decode(data):
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode('utf-16')
    if b'\0' in data:
        raise ValueError('Двоичный файл вместо текста.')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return data.decode('cp1251')


def _flat_name(name):
    name = re.sub(r'[\[\]"]', '', name.strip())
    return name if re.fullmatch(r'(?:' + _NAME + r'\.){0,2}' + _NAME, name) else ''


def _delimited(cat, text):
    first = text.partition('\n')[0].strip()
    delim = max(('\t', ';', ',', '|'), key=first.count)
    if not first.count(delim):
        return False
    rows = csv.reader(io.StringIO(text), delimiter=delim, strict=True)
    norm = lambda s: re.sub(r'[\s_-]', '', s.lower())
    header = [norm(s) for s in next(rows)]
    if set('databasename schemaname tablename columnname datatype isnullable isprimarykey refschema reftable refcolumn tabledescription columndescription'.split()).issubset(header):
        from sql_metadata import parse_metadata
        parsed = parse_metadata(text, source=cat.source)
        for name, source in parsed['tables'].items():
            old = cat.tables.get(cat.names.get(name.casefold()), {})
            db = source.get('database', '')
            if db and old.get('database') and old['database'].casefold() != db.casefold():
                raise ValueError('Схема другой базы с совпадающими именами. Выберите отдельную папку.')
        for name, source in parsed['tables'].items():
            cat.check()
            table = cat.table(name, source.get('description'))
            if source.get('database'):
                table['database'] = source['database']
            for field, details in source['fields'].items():
                cat.add(table, field, details, primary=field in source.get('keys', []))
            for field, ref in source.get('refs', {}).items():
                table['refs'].setdefault(field, ref)
        for warning in parsed.get('warnings', []):
            cat.warn(str(warning))
        return True
    aliases = (
        'table tablename таблица имятаблицы названиетаблицы',
        'field fieldname column columnname поле имяполя столбец имястолбца названиеполя',
        'schema schemaname namespace схема бд база database',
        'type datatype тип типданных типполя',
        'description columndescription fielddescription описание описаниеполя описаниестолбца комментарий',
        'tabledescription описаниетаблицы',
        'fk reference references ref ссылка связь внешнийключ',
        'pk isprimarykey primarykey ключ первичныйключ')
    idx = [next((i for i, s in enumerate(header) if s in group.split()), None) for group in aliases]
    if None in idx[:2]:
        return False
    for row in rows:
        cat.check()
        if not row:
            continue
        table, field, ns, datatype, desc, title, ref, pk = (
            row[i].strip() if i is not None and i < len(row) else '' for i in idx)
        name = _flat_name(f'{ns}.{table}' if ns and '.' not in table else table)
        field = _flat_name(field)
        if not name or not field or '.' in field:
            continue
        target = re.sub(r'\((\w+)\)$', r'.\1', ref.replace('[', '').replace(']', ''))
        cat.add(cat.table(name, title), field, ' · '.join(filter(None, (datatype, desc))), target,
                pk.lower() in ('pk', '1', 'true', 'yes', 'да', 'ключ', 'primary key'))
    return True


def _notes(cat, text):
    current, explicit, chunks = None, False, []
    for line in text.splitlines():
        cat.check()
        stripped = line.strip().replace(chr(96), '')
        head = _HEADER.match(stripped)
        if head:
            current = cat.table(head[1], head[2])
            explicit = False
        elif current:
            match = _FIELD.match(stripped)
            if match:
                ref = re.search(r'(?:→|->|Ссылка|REFERENCES)\s*:?\s*([\w.]+)', match[2], re.I)
                cat.add(current, match[1], match[2], ref[1].rstrip('.') if ref else '')
            elif '|' in stripped:
                cells = [c.strip() for c in stripped.strip('|').split('|')]
                if cells[0].lower() in ('поле', 'столбец', 'field', 'column'):
                    explicit = True
                elif explicit and re.fullmatch(_NAME, cells[0]) and len(cells) >= 2:
                    cat.add(current, cells[0], ' · '.join(cells[1:]))
            else:
                _keys(current, stripped)
        if not stripped and chunks:
            cat.document('\n'.join(chunks))
            chunks.clear()
        elif stripped:
            chunks.append(line)
    cat.document('\n'.join(chunks))


# DDL is tokenized only. Quoted strings, comments and commas in DECIMAL/IDENTITY
# expressions must not create fictitious tables or columns.
_TOKEN = re.compile(
    r"""--[^\r\n]*|/\*.*?(?:\*/|\Z)|N?'(?:''|[^'])*(?:'|\Z)|"""
    r'''\[(?:\]\]|[^\]])*(?:\]|\Z)|"(?:""|[^"])*(?:"|\Z)|[\w#$@]+|[^\s]''', re.S | re.I)


def _ident(token):
    if token.startswith('[') and token.endswith(']'):
        return token[1:-1].replace(']]', ']')
    if token.startswith('"') and token.endswith('"'):
        return token[1:-1].replace('""', '"')
    return token if re.fullmatch(_NAME, token) else ''


def _qualified(tokens, i):
    parts = []
    while i < len(tokens) and len(parts) < 3:
        name = _ident(tokens[i])
        if not name or len(name) > 128:
            return '', i
        parts.append(name)
        i += 1
        if i >= len(tokens) or tokens[i] != '.':
            return '.'.join(parts), i
        i += 1
    return '', i


def _columns(tokens, start):
    try:
        left = tokens.index('(', start)
        right = tokens.index(')', left)
    except ValueError:
        return []
    return [_ident(tokens[i]) for i in range(left + 1, right)
            if i == left + 1 or tokens[i - 1] == ',']


def _definition(cat, name, tokens, alter=False):
    if not tokens:
        return
    upper = [t.upper() for t in tokens]
    field = ''
    if not alter and upper[0] not in {'CONSTRAINT', 'PRIMARY', 'FOREIGN', 'UNIQUE', 'CHECK', 'INDEX', 'PERIOD'}:
        field = _ident(tokens[0])
        if not field or len(tokens) < 2:
            return
        details = re.sub(r'\s+([),.])|(?<=[(.])\s+', r'\1', ' '.join(tokens[1:]))
        cat.add(cat.table(name), field, details)
    keys, refs = [], []
    if 'PRIMARY' in upper:
        at = upper.index('PRIMARY')
        if upper[at:at+2] == ['PRIMARY', 'KEY']:
            keys = [field] if field else _columns(tokens, at+2)
    if 'REFERENCES' in upper:
        at = upper.index('REFERENCES')
        target, pos = _qualified(tokens, at+1)
        remote = _columns(tokens, pos)
        local = [field] if field else _columns(tokens[:at], upper.index('FOREIGN')) if 'FOREIGN' in upper else []
        if target and len(local) == len(remote):
            refs = [(a, target + '.' + b) for a, b in zip(local, remote) if a and b]
    if keys or refs:
        cat.alters.append((name, keys, refs))


def _sql(cat, text):
    tokens = []
    for match in _TOKEN.finditer(text):
        if len(tokens) % 4096 == 0:
            cat.check()
        token = match[0]
        if not token.startswith(('--', '/*')):
            tokens.append(token)
        if len(tokens) > 1_000_000:
            raise ValueError('Слишком длинное описание SQL.')
    i, count = 0, 0
    while i + 2 < len(tokens):
        if i % 2048 == 0:
            cat.check()
        op = tokens[i].upper()
        if op not in ('CREATE', 'ALTER') or tokens[i+1].upper() != 'TABLE':
            i += 1
            continue
        name, i = _qualified(tokens, i+2)
        alter = op == 'ALTER'
        if not name or i == len(tokens):
            continue
        if not alter:
            if tokens[i] != '(':
                continue
            i += 1
        start, depth = i, 0
        while i < len(tokens):
            token = tokens[i]
            if not depth and (token == ')' or token.upper() in ('GO', ';', 'CREATE', 'ALTER')):
                break
            if token == ',' and depth == 0:
                _definition(cat, name, tokens[start:i], alter)
                start = i+1
            if token == '(':
                depth += 1
            elif token == ')':
                depth -= 1
            i += 1
        if not alter and (i == len(tokens) or tokens[i] != ')'):
            cat.warn('Незакрытое описание CREATE TABLE ' + name[:128] + '.')
        else:
            _definition(cat, name, tokens[start:i], alter)
        count += 1
    if not count:
        cat.warn('Не найдено определений CREATE TABLE или ALTER TABLE.')


def _read(cat, path, size):
    ext = path.suffix.lower()
    if ext in _DOC:
        from readers import iter_file
        found = False
        for row in iter_file(path):
            cat.check()
            raw = row.get('raw', '')
            if raw.strip():
                cat.document(raw, row.get('path', ''))
                found = True
            if cat.chars > _MAX_DOCS:
                break
        if not found:
            cat.warn('Не удалось извлечь текст документа.')
        return
    with path.open('rb') as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError('Размер изменился при чтении.')
    text = _decode(data).strip()
    if not text:
        return
    if ext in _DDL:
        _sql(cat, text)
    elif ext in ('.htm', '.html'):
        title = text[:3000].casefold()
        name = path.stem.casefold()
        if 'структура пбд' in title or re.fullmatch(r'tdb(?:\s*\(\d+\))?', name):
            ns = 'TDB'
        elif 'backqort' in title or re.fullmatch(r'db(?:\s*\(\d+\))?', name):
            ns = 'DB'
        else:
            ns = ''
        parser = _Html(cat, ns)
        for start in range(0, len(text), 65536):
            cat.check()
            parser.feed(text[start:start+65536])
        parser.close()
        if not parser.found:
            _notes(cat, '\n'.join(_clean(line) for line in ''.join(parser.visible).splitlines()))
    elif _QORT.match(text[:1500]):
        _qort_text(cat, text)
    elif ext in ('.txt', '.csv', '.tsv') and _delimited(cat, text):
        pass
    else:
        _notes(cat, text)


def _paths(cat, root):
    stack = [(root, 0)]
    out = []
    seen = 0
    while stack:
        base, depth = stack.pop()
        try:
            if _linked(base.lstat()) or not base.resolve(strict=True).is_relative_to(root):
                continue
            with os.scandir(base) as entries:
                for entry in entries:
                    cat.check()
                    seen += 1
                    if seen > 30000:
                        cat.warn('Остановлен обход после 30 000 объектов.')
                        return sorted(out)
                    path = Path(entry.path)
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        cat.warn('Недоступен объект в выбранной папке.')
                        continue
                    if _linked(info) or entry.name.startswith(('.', '~$')):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if depth < 16 and entry.name not in ('node_modules', '__pycache__'):
                            stack.append((path, depth+1))
                        continue
                    ext = path.suffix.lower()
                    if not stat.S_ISREG(info.st_mode) or ext not in _ALLOWED:
                        continue
                    priority = (0 if path.stem.casefold() in ('db_tables', 'tdb_tables', 'db', 'tdb', 'db_constants', 'tdb_constants')
                                else 1 if ext in _DDL or ext in ('.csv', '.tsv') else 3 if ext in _DOC else 2)
                    out.append((priority, path))
        except OSError:
            cat.warn('Недоступен подкаталог выбранной папки.')
    return sorted(out)


def parse_folder(path, cancel=None):
    """Import a local directory. No database, shell, network or state changes."""
    if not str(path).strip():
        raise ValueError('Выберите папку с описанием базы.')
    root = Path(path).absolute()
    try:
        if root.drive.startswith('\\\\') or any(_linked(p.lstat()) for p in (*reversed(root.parents), root)):
            raise ValueError('Укажите локальную папку без символических ссылок.')
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError('Укажите папку с описанием базы.')
    except OSError as exc:
        raise ValueError('Папка с описанием базы недоступна.') from exc
    cat, total = _Catalog(cancel), 0
    try:
        cat.check()
        for _, file in _paths(cat, root):
            cat.check()
            cat.source = file.relative_to(root).as_posix()
            if cat.files >= _MAX_FILES:
                cat.warn('Достигнут предел в 512 файлов.')
                break
            try:
                info = file.lstat()
                if (_linked(info) or not stat.S_ISREG(info.st_mode)
                        or not file.resolve(strict=True).is_relative_to(root)):
                    cat.warn('Путь изменился, файл пропущен.')
                    continue
                size = info.st_size
                if size > (48 if file.suffix.lower() in _DOC else 16) * _MIB or total + size > _MAX_BYTES:
                    cat.warn('Превышен лимит размера, файл пропущен.')
                    continue
                total += size
                _read(cat, file, size)
                cat.files += 1
            except (_Cancelled, _Limit):
                raise
            except (OSError, UnicodeError, csv.Error, ImportError) as exc:
                cat.warn('Ошибка чтения или формата (' + type(exc).__name__ + ').')
            except ValueError as exc:
                cat.warn(str(exc)[:200])
            except Exception as exc:
                cat.warn('Не удалось разобрать файл (' + type(exc).__name__ + ').')
        cat.check()
    except _Cancelled:
        return dict(tables={}, docs=[], files=0, warnings=['Чтение остановлено.'])
    except _Limit as exc:
        cat.warn(str(exc))
    return cat.finish()
