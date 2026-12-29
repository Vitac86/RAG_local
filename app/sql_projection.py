"""Replace only a verified, simple T-SQL projection. No execution or reformatting."""
from __future__ import annotations

from dataclasses import dataclass
import re

from sql_check import check_sql
from sql_format import _tokens


_COMPLEX = set("""
    distinct join inner outer cross apply union except intersect pivot unpivot
    group having over window for option tablesample compute into
""".split())
_RESERVED = _COMPLEX | set("""
    all top percent with ties select as from where order by asc desc offset fetch
    first next row rows only and or not in is null true false default case when
    then else end current_timestamp current_user session_user system_user user
    current_date current_time current_timezone current_timezone_id
""".split())
_COMPLEX_MSG = 'Выберите простой SELECT из одной таблицы без подзапросов, соединений и группировки.'
_LIST_MSG = 'Для замены нужны только имена полей без выражений, литералов и псевдонимов столбцов.'
_ORDER_MSG = 'В ORDER BY укажите имена полей. Номера столбцов или выражения могут изменить сортировку.'
_SPACE = re.compile(r'[\s\ufeff]*')
_NAME = re.compile(r'[^\W\d][\w$@#]*')
_AMOUNT = re.compile(r'(?:[0-9]+|@[^\W\d][\w$@#]*)')


@dataclass(frozen=True)
class _Projection:
    query: str
    fields: frozenset[str]


def _spans(sql, tokens, pos=0):
    """Locate tokens in the original text, never matching a FROM inside a quote."""
    for token in tokens:
        pos = _SPACE.match(sql, pos).end()
        start = pos
        if token.kind == 'group':
            pos += 1
            for _, _, pos in _spans(sql, token.children, pos):
                pass
            pos = _SPACE.match(sql, pos).end() + 1
        else:
            pos += len(token.text)
        yield token, start, pos


def _code(tokens):
    return [t for t in tokens if t.kind not in ('block', 'line')]


def _name(token):
    if token.kind == 'identifier':
        end = token.text[-1]
        name = token.text[1:-1].replace(end * 2, end)
        if name.strip():
            return name.casefold()
    if token.kind == 'word' and token.key not in _RESERVED and _NAME.fullmatch(token.text):
        return token.key
    raise ValueError(_LIST_MSG)


def _path(tokens, i):
    parts = []
    while True:
        if i >= len(tokens):
            raise ValueError(_LIST_MSG)
        parts.append(_name(tokens[i]))
        i += 1
        if i == len(tokens) or tokens[i].key != '.':
            return parts, i
        i += 1


def _amount(token):
    parts = _code(token.children) if token.kind == 'group' else [token]
    if len(parts) != 1 or not _AMOUNT.fullmatch(parts[0].text):
        raise ValueError('В TOP, OFFSET или FETCH ожидается целое число или параметр.')


def _check_shape(tokens):
    for t in tokens:
        if t.key in _COMPLEX or t.key in ('select', 'from'):
            raise ValueError(_COMPLEX_MSG)
        if t.kind == 'group':
            _check_shape(t.children)


def _columns(tokens, table, alias, *, order=False):
    fields = set()
    i = 0
    while i < len(tokens):
        try:
            parts, i = _path(tokens, i)
        except ValueError:
            if order:
                raise ValueError(_ORDER_MSG) from None
            raise
        prefix = parts[:-1]
        if prefix and prefix != ([alias] if alias else table[-len(prefix):]):
            raise ValueError('Уточните таблицу или псевдоним у каждого поля.')
        if not order and parts[-1] in fields:
            raise ValueError('Список полей содержит повторяющиеся имена.')
        fields.add(parts[-1])
        if order and i < len(tokens) and tokens[i].key in ('asc', 'desc'):
            i += 1
        if i == len(tokens):
            return frozenset(fields)
        if tokens[i].key != ',':
            break
        i += 1
    raise ValueError(_ORDER_MSG if order else _LIST_MSG)


def _source(tokens):
    """Accept just one table, an optional alias, WHERE and named ORDER BY."""
    _check_shape(tokens)
    keys = [t.key for t in tokens] + [''] * 8
    table, i = _path(tokens, 0)
    if len(table) > 3:
        raise ValueError(_COMPLEX_MSG)
    alias = ''
    if i < len(tokens) and keys[i] not in ('where', 'order'):
        if keys[i] == 'as':
            i += 1
        if i >= len(tokens):
            raise ValueError(_COMPLEX_MSG)
        alias = _name(tokens[i])
        i += 1
    if keys[i] == 'where':
        i += 1
        start = i
        while i < len(tokens) and keys[i] != 'order':
            if keys[i] in (',', 'where', 'with', 'fetch', 'offset'):
                raise ValueError(_COMPLEX_MSG)
            i += 1
        if start == i:
            raise ValueError('После WHERE ожидается условие отбора.')
    if keys[i:i + 2] == ['order', 'by']:
        i += 2
        start = i
        while i < len(tokens) and keys[i] != 'offset':
            i += 1
        _columns(tokens[start:i], table, alias, order=True)
        if keys[i] == 'offset':
            if keys[i + 2] not in ('row', 'rows'):
                raise ValueError(_ORDER_MSG)
            _amount(tokens[i + 1])
            i += 3
            if keys[i] == 'fetch':
                if (keys[i + 1] not in ('first', 'next') or keys[i + 3] not in ('row', 'rows')
                        or keys[i + 4] != 'only'):
                    raise ValueError(_ORDER_MSG)
                _amount(tokens[i + 2])
                i += 5
    if i != len(tokens):
        raise ValueError(_COMPLEX_MSG)
    return table, alias


def _projection(sql):
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError('Введите SELECT со списком полей.')
    result = check_sql(sql, {})
    if result['blocked']:
        raise ValueError(result['errors'][-1])
    raw = _tokens(sql)
    spans = [(t, a, b) for t, a, b in _spans(sql, raw) if t.kind not in ('block', 'line')]
    if spans and spans[-1][0].key == ';':
        spans.pop()
    tokens = [t for t, _, _ in spans]
    keys = [t.key for t in tokens] + [''] * 6
    if keys[0] != 'select' or keys.count('from') != 1 or keys.count('select') != 1:
        raise ValueError(_COMPLEX_MSG)
    stop = keys.index('from')
    i = 1
    if keys[i] == 'distinct':
        raise ValueError('DISTINCT зависит от набора столбцов. Замену на * выполнять нельзя.')
    if keys[i] == 'all':
        i += 1
    if keys[i] == 'top':
        if i + 1 >= stop:
            raise ValueError(_LIST_MSG)
        _amount(tokens[i + 1])
        i += 2
        if keys[i] == 'percent':
            i += 1
        if keys[i:i + 2] == ['with', 'ties']:
            if 'order' not in keys[stop:]:
                raise ValueError('Для TOP WITH TIES требуется ORDER BY.')
            i += 2
    if i >= stop:
        raise ValueError(_LIST_MSG)
    if keys[stop - 1] == '*':
        raise ValueError('В списке полей уже есть звёздочка.')
    table, alias = _source(tokens[stop + 1:])
    fields = _columns(tokens[i:stop], table, alias)
    begin, end = spans[i][1], spans[stop - 1][2]
    if any(t.kind in ('line', 'block') for t in _tokens(sql[begin:end])):
        raise ValueError('В списке полей есть комментарии. Вынесите их за пределы списка.')
    before, after = sql[:begin], sql[end:]
    star = ('' if before[-1].isspace() else ' ') + '*' + ('' if after[0].isspace() else ' ')
    return _Projection(before + star + after, fields)


def all_fields(sql: str) -> str:
    """Explicit edit. The caller requests all columns even if the list is partial."""
    return _projection(sql).query


_EXPLICIT = re.compile(
    r'\b(?:перечисл\w*|явн\w*|поимен\w*|разверн\w*|раскро\w*|укаж\w*|'
    r'поряд\w*|поочеред\w*|отдельн\w*|кроме|исключ\w*|скро\w*|переимен\w*|'
    r'списком|переч\w*|запят\w*|поколоноч\w*|поименно|полностью\s+распиш\w*|'
    r'псевдоним\w*|формат\w*|без|не|только|ровно|лишь|сначала|затем|'
    r'пол[еяю]|полей|полями|полям|колон\w*|столб\w*|атрибут\w*|реквизит\w*|'
    r'код\w*|наименован\w*|назван\w*|имен\w*|имя|инн|кпп|дат\w*|адрес\w*|'
    r'телефон\w*|идентификатор\w*|номер\w*|сумм\w*|сколько|количеств\w*|'
    r'сгруппир\w*|посчита\w*|уникальн\w*|средн\w*|итог\w*|рассчита\w*|'
    r'only|except|exclude|omit|without|explicit\w*|enumerate|columns?|fields?|'
    r'distinct|count|sum|average|names?|codes?|ids?|aliases|do not)\b')
_VIEW = re.compile(
    r'\b(?:покаж\w*|вывед\w*|вывест\w*|выбер\w*|выбрать|сдела\w*|дай|найди|'
    r'список|получ\w*|выгруз\w*|верни|запрос\w*|просмотр\w*|все|всех|'
    r'show|list|select|display|fetch|return|find|get)\b')
_ALL = re.compile(r'\b(?:все\s+(?:поля|столбцы|колонки)|all\s+(?:fields|columns))\b')


def _simple_view(task, fields):
    if not isinstance(task, str):
        return False
    text = task.casefold().replace('ё', 'е')
    if not _VIEW.search(text):
        return False
    text = _ALL.sub(' ', text)
    if _EXPLICIT.search(text) or re.search(r'[,;:]|\b(?:и|плюс|and)\b', text):
        return False
    # An explicit column name is ambiguous even if the model returned every
    # field. A column used solely in a comparison is a filter.
    text = re.sub(r'\b\w+\b(?=\s*(?:[=<>]|!=))', '', text)
    if fields.intersection(re.findall(r'[\w$#@]+', text)):
        return False
    return not any(' ' in name and name in text for name in fields)


def auto_all_fields(sql: str, catalog: dict, task: str) -> str:
    """Shorten a complete projection only for an unambiguous fresh browse."""
    if not isinstance(catalog, dict) or not isinstance(sql, str):
        return sql
    tables = catalog.get('tables', catalog)
    if not isinstance(tables, dict) or not tables:
        return sql
    try:
        projection = _projection(sql)
        if len(projection.fields) < 8 or not _simple_view(task, projection.fields):
            return sql
        checked = check_sql(sql, tables)
        if checked['errors'] or checked['warnings'] or len(checked['used']) != 1:
            return sql
        fields = tables[checked['used'][0]]['fields']
        if (isinstance(fields, dict) and len(fields) == len(projection.fields)
                and {name.casefold() for name in fields} == projection.fields):
            return projection.query
    except (ValueError, AttributeError, KeyError, TypeError):
        pass
    return sql
