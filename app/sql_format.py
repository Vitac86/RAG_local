"""Whitespace-only layout for a single read-only T-SQL query and a line diff."""
from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re

from sql_check import check_sql


@dataclass(frozen=True)
class _Token:
    text: str
    kind: str
    children: tuple = ()
    # Only needed to preserve the attachment of end-of-line comments.
    line_start: bool = field(default=False, compare=False)

    @property
    def key(self):
        return self.text.casefold() if self.kind in ('word', 'symbol') else ''


_LEX = re.compile(
    r"\s+|--[^\r\n]*|/\*|[nN]?'|\[|\"|0[xX][0-9a-fA-F]+|"
    r"\$?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|"
    r"[\w@#$]+|<>|!=|!<|!>|<=|>=|\|\||<<|>>|[-+*/%&^|]=|.", re.S)
_EDGE = re.compile(r'/\*|\*/')
_COMMENTS = {'line', 'block'}
_JOINS = {'left', 'right', 'inner', 'outer', 'full', 'cross'}
_CLAUSES = {'select', 'from', 'where', 'having', 'union', 'intersect', 'except',
            'offset', 'fetch', 'option', 'for', 'window'}
_PAREN_SPACE = _CLAUSES | _JOINS | {
    'in', 'not', 'exists', 'join', 'apply', 'on', 'top', 'as', 'and', 'or', 'by',
    'over', 'with', 'all', 'any', 'some', 'distinct', 'when', 'then', 'else',
    'between', 'like', 'group', 'values', 'case', 'percent', 'ties'
}


def _tokens(sql):
    """Keep every original lexeme, including delimiters, comments and N prefixes."""
    stack = [[]]
    i = 0
    first = True
    while i < len(sql):
        start = i
        match = _LEX.match(sql, i)
        raw, i = match[0], match.end()
        if raw.isspace() or raw == '\ufeff':
            first = first or '\n' in raw or '\r' in raw
            continue
        if raw == '(':
            stack.append([])
            first = False
            continue
        if raw == ')':
            if len(stack) == 1:
                raise ValueError('Лишняя закрывающая скобка.')
            token = _Token('()', 'group', tuple(stack.pop()))
        else:
            if raw.startswith('--'):
                kind = 'line'
            elif raw == '/*':
                kind = 'block'
                depth = 1
                for marker in _EDGE.finditer(sql, i):
                    depth += 1 if marker[0] == '/*' else -1
                    if not depth:
                        i = marker.end()
                        break
                else:
                    raise ValueError('Не закрыт комментарий.')
            elif raw in ("'", "N'", "n'", '[', '"'):
                end = ']' if raw == '[' else raw[-1]
                kind = 'literal' if end == "'" else 'identifier'
                while True:
                    pos = sql.find(end, i)
                    if pos < 0:
                        raise ValueError('Не закрыта строка или имя в кавычках.')
                    i = pos + 1
                    if not sql.startswith(end, i):
                        break
                    i += 1
            elif raw[0].isdigit() or raw.startswith('.') and len(raw) > 1:
                kind = 'number'
            elif raw[0].isalnum() or raw[0] in '_#$@':
                kind = 'word'
            else:
                kind = 'symbol'
            token = _Token(sql[start:i], kind, line_start=first)
        stack[-1].append(token)
        first = False
    if len(stack) != 1:
        raise ValueError('Не закрыта круглая скобка.')
    return tuple(stack[0])


def _projection(keys, index):
    """Break a multi-column SELECT after [DISTINCT] [TOP n [PERCENT] [WITH TIES]]."""
    i = index + 1
    if keys[i] in ('distinct', 'all'):
        i += 1
    if keys[i] == 'top':
        i += 2
        if keys[i] == 'percent':
            i += 1
        if keys[i:i + 2] == ['with', 'ties']:
            i += 2
    for j in range(i, len(keys)):
        if keys[j] == ',':
            return i
        if keys[j] in _CLAUSES or keys[j] in ('group', 'order', ';'):
            break
    return -1


class _Writer:
    def __init__(self):
        self.pieces = []
        self.newline = True

    def put(self, text, depth, tight=False):
        if self.newline:
            if self.pieces:
                self.pieces.append('\n')
            self.pieces.append('    ' * depth)
        elif not tight:
            self.pieces.append(' ')
        self.pieces.append(text)
        self.newline = False

    def layout(self, tokens, depth=0, mode='query'):
        code = [t for t in tokens if t.kind not in _COMMENTS]
        keys = [t.key for t in code] + [''] * 6
        i = 0
        clause = ''
        indent = depth
        start_fields = -1
        between = False
        cases = 0
        unary = False
        after_comment = False
        for token in tokens:
            if token.kind in _COMMENTS:
                self.newline |= token.line_start
                self.put(token.text, indent)
                self.newline = token.kind == 'line' or token.line_start or '\n' in token.text or '\r' in token.text
                after_comment = True
                continue

            word, prev, following = keys[i], keys[i - 1], keys[i + 1]
            prev_token = code[i - 1] if i else None
            if word == 'end' and cases:
                cases -= 1
            join_prefix = (word in _JOINS and
                           (following in ('join', 'apply') or
                            following == 'outer' and keys[i + 2] == 'join'))
            join_start = (join_prefix or word in ('join', 'apply')) and prev not in _JOINS
            grouped = word in ('group', 'order') and following == 'by' and prev != 'within'
            if mode == 'query' and not cases and prev != '.':
                if word in _CLAUSES or grouped or join_start or word == 'on':
                    clause = 'join' if join_start else word
                    between = False
                    indent = depth + int(word == 'on')
                    self.newline = True
                    if word == 'select':
                        start_fields = _projection(keys, i)
                elif word == 'with' and (i == 0 or prev == ';'):
                    clause = 'with'
                elif prev == ',' and clause == 'with':
                    self.newline = True
                    indent = depth
                elif clause == 'select' and (i == start_fields or prev == ','):
                    self.newline = True
                    indent = depth + 1
            if mode == 'predicate' or clause in ('where', 'on', 'having'):
                if word == 'between':
                    between = True
                elif word == 'and' and between:
                    between = False
                elif not cases and word in ('and', 'or'):
                    self.newline = True
                    indent = depth + (2 if clause == 'on' else 1)
            if word == 'case':
                cases += 1

            tight = (word in (',', ';', '.') or prev == '.' or
                     unary and word not in ('-', '+') or prev == ';' and word == 'with')
            if token.kind == 'group':
                first = next((t.key for t in token.children if t.kind not in _COMMENTS), '')
                query = first in ('select', 'with')
                call = prev_token and prev_token.kind in ('word', 'identifier') and prev not in _PAREN_SPACE
                predicate = (not call and (mode == 'predicate' or clause in ('where', 'on', 'having'))
                             and any(t.key in ('and', 'or') for t in token.children))
                self.put('(', indent, tight=(tight or call) and not after_comment)
                if query or predicate:
                    self.newline = True
                    self.layout(token.children, indent + 1, 'query' if query else 'predicate')
                    self.newline = True
                elif token.children:
                    # Parentheses are already in the stream. The first inner
                    # token must touch the opening bracket unless it is a comment.
                    self.layout(token.children, indent + 1, 'inline')
                self.put(')', indent, tight=True)
            else:
                self.put(token.text, indent, tight=(tight or (i == 0 and mode == 'inline')) and not after_comment)
            unary = word in ('-', '+', '~') and (i == 0 or prev in (
                ',', '=', '<', '>', '<=', '>=', '<>', '!=', '*', '/', '%', '+', '-', 'select', 'then', 'else',
                'between', 'and', 'or', 'when', 'by', 'where', 'top'))
            i += 1
            after_comment = False


def format_sql(sql: str) -> str:
    """Return a readable query. Reject unsafe statements and changed token streams."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError('Введите запрос SELECT для форматирования.')
    result = check_sql(sql, {})
    if result['blocked']:
        raise ValueError(result['errors'][-1])
    tokens = _tokens(sql)
    writer = _Writer()
    writer.layout(tokens)
    formatted = ''.join(writer.pieces)
    if _tokens(formatted) != tokens:
        raise ValueError('Не удалось сохранить все элементы SQL. Исходный запрос оставлен без изменений.')
    return formatted


def diff_rows(before: str, after: str) -> list[tuple[str, str]]:
    """Return every line in unified-diff order with no headers or hunk elision."""
    old, new = before.splitlines(), after.splitlines()
    matcher = SequenceMatcher(None, old, new, autojunk=max(len(old), len(new)) > 2000)
    rows = []
    for op, a, b, c, d in matcher.get_opcodes():
        if op == 'equal':
            rows.extend((' ', line) for line in old[a:b])
        else:
            rows.extend(('-', line) for line in old[a:b])
            rows.extend(('+', line) for line in new[c:d])
    return rows
