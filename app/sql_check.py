"""Advisory, offline checks for a single T-SQL SELECT against a local catalogue.

No connection, SQL execution or permission checks. A successful check is not a
security boundary or a guarantee that SQL Server will accept the statement.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


class _Blocked(ValueError):
    pass


@dataclass(frozen=True)
class _Token:
    text: str
    kind: str
    inner: tuple = ()

    @property
    def word(self):
        # Quoted names, literals and variables can never be statement keywords.
        return self.text.casefold() if self.kind in ('word', 'op') else ''

    @property
    def name(self):
        return self.kind in ('word', 'quoted')


_TOKEN = re.compile(
    r"\s+|--[^\r\n]*|/\*|[nN]?'|\[|\"|0[xX][a-fA-F0-9]+|"
    r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|"
    r"[\w@#$]+|<>|!=|<=|>=|.", re.DOTALL)
_COMMENT = re.compile(r'/\*|\*/')
_DENY = set("""
    insert update delete merge truncate create alter drop into exec execute
    grant revoke deny backup restore dbcc use set declare print raiserror throw
    begin commit rollback save transaction tran kill shutdown reconfigure
    checkpoint bulk waitfor go goto return if while break continue try catch
    deallocate cursor open close send receive move conversation
    enable disable add rename revert impersonate writetext updatetext readtext
    dump load disk unlock prepare unprepare call connect disconnect attach detach
    updlock xlock tablockx holdlock
""".split())
_EXTERNAL = set("""
    openquery openrowset opendatasource fn_get_audit_file fn_get_audit_file_v2
    fn_xe_file_target_read_file fn_trace_gettable dm_os_file_exists
    dm_os_enumerate_filesystem fn_virtualfilestats fn_dblog fn_dump_dblog
    fn_xe_file_target_read_file_v2
""".split())
_SETS = {'union', 'intersect', 'except'}
_CLAUSES = {'where', 'order', 'group', 'having', 'offset', 'fetch', 'option', 'for', 'window'}
_JOINS = {'join', 'apply', 'left', 'right', 'full', 'inner', 'outer', 'cross'}
_EXPR_WORDS = set("""
    and or not between is null in exists like escape any some all distinct
    case when then else end as cast try_cast convert try_convert over by
    partition order asc desc rows range preceding following unbounded current
    row within group first last nulls collate at zone current_timestamp
    current_user session_user system_user user true false
    offset fetch next only percent ties top with for
""".split())
_NOT_ALIAS = _EXPR_WORDS | _JOINS | _CLAUSES | _SETS | {
    'from', 'select', 'on', 'pivot', 'unpivot', 'tablesample', 'using'
}


def _scan(sql):
    if len(sql) > 200_000 or '\0' in sql:
        raise _Blocked('Слишком длинный SQL или недопустимый символ в тексте.')
    levels = [[]]
    i = count = 0
    while i < len(sql):
        match = _TOKEN.match(sql, i)
        raw, i = match.group(), match.end()
        if raw.isspace() or raw.startswith('--') or raw == '\ufeff':
            continue
        if raw == '/*':
            nesting = 1
            for edge in _COMMENT.finditer(sql, i):
                nesting += 1 if edge.group() == '/*' else -1
                if not nesting:
                    i = edge.end()
                    break
            else:
                raise _Blocked('Незакрытый комментарий /* … */.')
            continue
        count += 1
        if count > 20_000 or len(levels) > 64:
            raise _Blocked('Слишком сложный запрос для предварительной проверки.')
        if raw in ("'", "N'", "n'", '[', '"'):
            end = ']' if raw == '[' else raw[-1]
            start = i
            while True:
                i = sql.find(end, i)
                if i < 0:
                    raise _Blocked('Не закрыта строка или кавычка в имени объекта.')
                i += 1
                if not sql.startswith(end, i):
                    break
                i += 1
            tok = _Token(sql[start:i - 1].replace(end * 2, end),
                         'literal' if end == "'" else 'quoted')
        elif raw == '(':
            levels.append([])
            continue
        elif raw == ')':
            if len(levels) < 2:
                raise _Blocked('Лишняя закрывающая скобка.')
            tok = _Token('()', 'group', tuple(levels.pop()))
        elif raw.startswith('@'):
            tok = _Token(raw, 'variable')
        elif raw[0].isdigit() or raw.startswith('.') and len(raw) > 1:
            tok = _Token(raw, 'literal')
        elif raw[0].isalnum() or raw[0] in '_#$':
            tok = _Token(raw, 'word')
        elif raw in '.,;+-*/%&|^~!=<>' or raw in ('<>', '!=', '<=', '>='):
            tok = _Token(raw, 'op')
        else:
            raise _Blocked(f'Символ «{raw}» не поддерживается в запросах на чтение.')
        if tok.word in _DENY:
            raise _Blocked(f'Запрещено «{tok.text.upper()}». Допускается только SELECT на чтение.')
        items = levels[-1]
        if tok.kind == 'group' and items and items[-1].name:
            func = items[-1].text.casefold().rstrip()
            if func in _EXTERNAL or func.startswith('xp_'):
                raise _Blocked(f'Запрещён доступ к внешним ресурсам через «{items[-1].text}».')
        if tok.word == 'for' and len(items) >= 2 and items[-2].word == 'next' and items[-1].word == 'value':
            raise _Blocked('NEXT VALUE FOR изменяет состояние последовательности.')
        if tok.word == ';' and len(levels) > 1:
            raise _Blocked('Разрешён только один запрос SELECT.')
        items.append(tok)
    if len(levels) != 1:
        raise _Blocked('Не закрыта круглая скобка.')
    items = levels[0]
    if items and items[-1].word == ';':
        items.pop()
    if len(items) > 1 and items[0].word == ';' and items[1].word == 'with':
        items = items[1:]
    if not items or items[0].word not in ('select', 'with') or any(t.word == ';' for t in items):
        raise _Blocked('Разрешён один запрос SELECT, в том числе с WITH (CTE).')
    return items


def _parts(items):
    """Parentheses are single tokens, so only same-level commas split a list."""
    begin = 0
    for i, tok in enumerate(items):
        if tok.word == ',':
            yield items[begin:i]
            begin = i + 1
    yield items[begin:]


def _path(items, pos):
    names = [items[pos].text]
    pos += 1
    while pos < len(items) and items[pos].word == '.':
        pos += 1
        if pos < len(items) and (items[pos].name or items[pos].word == '*'):
            names.append(items[pos].text)
            pos += 1
        else:
            names.append('')   # db..table
        if len(names) > 4:
            raise _Blocked('Обращения к связанным серверам запрещены.')
    return names, pos


def _alias(tok):
    return tok.name and tok.word not in _NOT_ALIAS


# A set holds known field names. None means the shape cannot be inferred.
@dataclass
class _Source:
    label: str
    fields: set[str] | None


class _Check:
    def __init__(self, tables):
        self.errors = {}
        self.warnings = {}
        self.used = {}
        self.index = {}
        for key, table in tables.items():
            name = table.get('name') or key.rsplit('.', 1)[-1]
            ns = table.get('namespace') or key.rpartition('.')[0]
            self.index.setdefault(name.casefold(), []).append((ns.casefold(), key, table))

    def error(self, msg):
        self.errors[msg] = None

    def warn(self, msg):
        self.warnings[msg] = None

    def source(self, names, ctes):
        if len(names) >= 4:
            raise _Blocked('Четырёхчастные имена таблиц и связанные серверы запрещены.')
        name = names[-1].casefold()
        label = '.'.join(names)
        if len(names) == 1 and name in ctes:
            if ctes[name] is None:
                self.warn(f'Столбцы рекурсивного CTE «{label}» проверены частично.')
            return _Source(label, ctes[name])
        choices = self.index.get(name, [])
        if len(names) == 3:
            db, schema = (s.casefold() for s in names[:2])
            matching = [c for c in choices if (c[2].get('database') or c[0]).casefold() == db]
            if not matching:
                self.warn(f'Имя базы «{names[0]}» не подтверждено локальной схемой.')
            pool = matching or choices
            schema_match = [c for c in pool if c[0] == schema]
            choices = schema_match or (pool if schema in ('', 'dbo') else [])
        elif len(names) == 2:
            ns = names[0].casefold()
            matching = [c for c in choices if c[0] == ns]
            choices = matching or (choices if ns == 'dbo' else [])
        if not choices:
            self.error(f'Таблица «{label}» не найдена в загруженной схеме.')
            return _Source(label, None)
        if len(choices) > 1:
            self.warn(f'Уточните базу для «{label}». Найдено несколько таблиц — ' +
                      ', '.join(c[1] for c in choices) + '. Поля сверены по всем вариантам.')
        fields = set()
        for _, key, table in choices:
            self.used[key] = None
            fields.update(f.casefold() for f in table.get('fields', {}))
        if not fields:
            self.warn(f'Для «{label}» нет описания полей.')
        return _Source(label, fields or None)

    def field(self, names, scopes):
        column = names[-1].casefold()
        if len(names) > 1:
            qualifier = names[-2].casefold()
            for scope in scopes:
                if qualifier in scope:
                    src = scope[qualifier]
                    if column != '*' and src.fields is not None and column not in src.fields:
                        self.error(f'В «{src.label}» нет поля «{names[-1]}».')
                    return src.fields
            self.error(f'Неизвестный псевдоним или таблица «{names[-2]}».')
            return None
        if column == '*':
            if not scopes[0]:
                self.error('Для SELECT * требуется источник данных.')
            if any(src.fields is None for src in scopes[0].values()):
                return None
            return set().union(*(src.fields for src in scopes[0].values()))
        for scope in scopes:
            found = [alias for alias, src in scope.items() if src.fields is not None and column in src.fields]
            if len(found) > 1:
                self.error(f'Поле «{names[-1]}» неоднозначно. Укажите псевдоним таблицы.')
                return None
            if any(src.fields is None for src in scope.values()):
                self.warn(f'Не удалось однозначно проверить поле «{names[-1]}».')
                return None
            if found:
                return {column}
        self.error(f'Поле «{names[-1]}» не найдено в источниках запроса.')
        return None

    def expr(self, items, scopes, ctes, aliases=()):
        i = 0
        while i < len(items):
            tok = items[i]
            i += 1
            if tok.kind == 'group':
                if tok.inner and tok.inner[0].word in ('select', 'with'):
                    self.query(tok.inner, ctes, scopes)
                else:
                    self.expr(tok.inner, scopes, ctes)
                continue
            if tok.kind == 'variable':
                self.warn(f'Значение параметра «{tok.text}» нужно проверить отдельно.')
                continue
            if not tok.name:
                continue
            if tok.word == 'select':
                raise _Blocked('Несколько отдельных SELECT запрещены.')
            if i > 1 and items[i - 2].word in ('as', 'collate'):
                continue
            names, i = _path(items, i - 1)
            if i < len(items) and items[i].kind == 'group' and tok.word not in ('in', 'exists', 'not', 'and', 'or', 'when', 'then', 'else'):
                # Function arguments may include a data type or a date part.
                func = names[-1].casefold()
                args = items[i].inner
                if len(names) > 3:
                    raise _Blocked('Обращения к связанным серверам запрещены.')
                if len(names) > 1:
                    self.warn(f"Функция «{'.'.join(names)}» не проверена по схеме.")
                if func in ('convert', 'try_convert', 'dateadd', 'datediff', 'datediff_big',
                            'datename', 'datepart', 'datetrunc', 'date_bucket'):
                    args = args[next((p + 1 for p, t in enumerate(args) if t.word == ','), len(args)):]
                if args and args[0].word == 'select':
                    self.query(args, ctes, scopes)
                else:
                    self.expr(args, scopes, ctes)
                i += 1
            elif len(names) > 1 or (tok.word not in _EXPR_WORDS and tok.text.casefold() not in aliases):
                self.field(names, scopes)

    def sources(self, items, scopes, ctes):
        scope = scopes[0]
        i = 0
        while i < len(items):
            tok = items[i]
            if tok.word in _JOINS or tok.word == ',':
                i += 1
                continue
            if tok.word == 'on':
                start = i + 1
                i = start
                while i < len(items) and items[i].word not in _JOINS | {','}:
                    i += 1
                if start == i:
                    self.error('После ON требуется условие соединения.')
                self.expr(items[start:i], scopes, ctes)
                continue
            if tok.kind == 'group' and tok.inner and tok.inner[0].word in ('select', 'with'):
                src = _Source('подзапрос', self.query(tok.inner, ctes, scopes))
                alias = ''
                i += 1
            elif tok.name or tok.kind == 'variable':
                names, i = _path(items, i)
                alias = names[-1]
                if i < len(items) and items[i].kind == 'group':
                    if len(names) >= 4:
                        raise _Blocked('Обращения к связанным серверам запрещены.')
                    self.warn(f'Поля табличной функции «{alias}» не проверены.')
                    self.expr(items[i].inner, scopes, ctes)
                    src = _Source(alias, None)
                    i += 1
                elif tok.kind == 'variable' or tok.text.startswith('#'):
                    self.warn(f'Поля временного источника «{alias}» не проверены.')
                    src = _Source(alias, None)
                else:
                    src = self.source(names, ctes)
            else:
                self.warn('Сложный источник данных проверен частично.')
                i += 1
                continue
            if i < len(items) and items[i].word == 'as':
                i += 1
                if i == len(items) or not _alias(items[i]):
                    self.error('После AS требуется псевдоним таблицы.')
            if i < len(items) and _alias(items[i]):
                alias = items[i].text
                i += 1
            if not alias:
                self.error('Укажите псевдоним для подзапроса в FROM.')
            if alias.casefold() in scope:
                self.error(f'Псевдоним «{alias}» используется повторно.')
            if i < len(items) and items[i].kind == 'group':
                src.fields = self.column_list(items[i])
                i += 1
            scope[alias.casefold()] = src
            if i + 1 < len(items) and items[i].word == 'with' and items[i + 1].kind == 'group':
                self.warn('Подсказки WITH для таблицы проверьте вручную.')
                i += 2
        if not items or not scope or items[-1].word in _JOINS | {','}:
            self.error('После FROM или JOIN требуется таблица или подзапрос.')

    @staticmethod
    def column_list(group):
        fields = set()
        for part in _parts(group.inner):
            if len(part) != 1 or not part[0].name:
                raise _Blocked('Ожидается список имён столбцов.')
            fields.add(part[0].text.casefold())
        return fields

    def project(self, items, scopes, ctes):
        output = set()
        unknown = False
        for part in _parts(items):
            if not part:
                self.error('Пустое выражение в списке SELECT.')
                continue
            alias = None
            if (part[0].kind == 'variable' and
                    (len(part) > 1 and part[1].word == '=' or
                     len(part) > 2 and part[1].word in set('+-*/%&^|') and part[2].word == '=')):
                raise _Blocked('Присваивание переменным через SELECT запрещено.')
            if len(part) > 2 and part[0].name and part[1].word == '=':
                alias, part = part[0].text, part[2:]
            elif len(part) > 2 and part[-2].word == 'as':
                alias, part = part[-1].text, part[:-2]
            elif (len(part) > 1 and (_alias(part[-1]) or part[-1].kind == 'literal')
                  and part[-2].kind != 'op' and part[-2].word not in
                  ('when', 'then', 'else', 'is', 'not', 'and', 'or', 'collate')):
                alias, part = part[-1].text, part[:-1]
            if part[-1].word == '*' and (len(part) == 1 or part[-2].word == '.'):
                names = [t.text for t in part if t.word != '.']
                fields = self.field(names, scopes)
                if fields is None:
                    unknown = True
                else:
                    output.update(fields)
                continue
            self.expr(part, scopes, ctes)
            if alias:
                output.add(alias.casefold())
            elif part[-1].name and (len(part) == 1 or part[-2].word == '.'):
                output.add(part[-1].text.casefold())
        return None if unknown else output

    def select(self, items, ctes, outer):
        if not items or items[0].word != 'select':
            raise _Blocked('Ожидается SELECT на чтение.')
        if any(t.word == 'select' for t in items[1:]):
            raise _Blocked('Допускается один SELECT. Подзапросы заключайте в скобки.')
        scopes = ({}, *outer)
        start = 1
        if start < len(items) and items[start].word in ('all', 'distinct'):
            start += 1
        if start < len(items) and items[start].word == 'top':
            start += 2
            if start < len(items) and items[start].word == 'percent':
                start += 1
            if start + 1 < len(items) and items[start].word == 'with' and items[start + 1].word == 'ties':
                start += 2
        cuts = [i for i, t in enumerate(items) if t.word in _CLAUSES | {'from'}] + [len(items)]
        clauses = [(items[a].word, items[a + 1:b]) for a, b in zip(cuts, cuts[1:])]
        for kind, body in clauses:
            if kind == 'from':
                self.sources(body, scopes, ctes)
        output = self.project(items[start:cuts[0]], scopes, ctes)
        for kind, body in clauses:
            if kind == 'from':
                continue
            if kind in ('for', 'option', 'window'):
                self.warn(f'Раздел {kind.upper()} требует ручной проверки.')
            elif not body:
                self.error(f'После {kind.upper()} требуется выражение.')
            else:
                self.expr(body, scopes, ctes, (output or ()) if kind == 'order' else ())
        return output

    def query(self, items, ctes, outer):
        if not items:
            raise _Blocked('Не найден SELECT.')
        if items[0].word == 'with':
            ctes = ctes.copy()
            i = 1
            while True:
                if i >= len(items) or not items[i].name:
                    raise _Blocked('После WITH требуется имя CTE.')
                name = items[i].text.casefold()
                i += 1
                columns = None
                if i < len(items) and items[i].kind == 'group':
                    columns = self.column_list(items[i])
                    i += 1
                if i + 1 >= len(items) or items[i].word != 'as' or items[i + 1].kind != 'group':
                    raise _Blocked('В CTE ожидается AS (SELECT …).')
                ctes[name] = columns
                output = self.query(items[i + 1].inner, ctes, outer)
                ctes[name] = columns if columns is not None else output
                i += 2
                if i >= len(items) or items[i].word != ',':
                    break
                i += 1
            items = items[i:]
        first = None
        start = 0
        for i, tok in enumerate(items):
            if tok.word in _SETS:
                fields = self.select(items[start:i], ctes, outer)
                if start == 0:
                    first = fields
                start = i + 1
                if start < len(items) and items[start].word == 'all':
                    start += 1
        fields = self.select(items[start:], ctes, outer)
        return first if start else fields


def check_sql(sql: str, tables: dict) -> dict:
    """Return Russian diagnostics and matching catalogue keys without running SQL."""
    check = _Check(tables)
    blocked = False
    try:
        check.query(_scan(sql), {}, ())
    except _Blocked as exc:
        blocked = True
        check.error(str(exc))
    return dict(errors=list(check.errors), warnings=list(check.warnings),
                used=list(check.used), blocked=blocked)
