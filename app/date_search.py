"""Bounded lexical retrieval for an explicit day in a natural-language query.

Search the existing index, including inherited fields. Never infer a trade
date from a filename, sum values, or assume the candidate list is complete.
"""
from __future__ import annotations

from datetime import date
import heapq
import re


_DATE = re.compile(
    r'(?<![\w.])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|'
    r'[0-9]{1,2}\.[0-9]{1,2}\.(?:[0-9]{4}|[0-9]{2})|'
    r'(?:19|20)[0-9]{6})(?![0-9]|\.[0-9])'
)


def date_variants(terms):
    """Return canonical spellings for one unambiguous date in free terms."""
    dates = set()
    for match in _DATE.finditer(' '.join(terms)):
        text = match[0]
        try:
            if '.' in text:
                d, m, y = text.split('.')
                day = date(int(y) + (2000 if len(y) == 2 else 0), int(m), int(d))
            elif '-' in text:
                day = date.fromisoformat(text)
            else:
                day = date(int(text[:4]), int(text[4:6]), int(text[6:]))
        except ValueError:
            return []
        dates.add(day)
    if len(dates) != 1:
        return []
    day, = dates
    iso = day.isoformat()
    forms = [iso, f'{day.day:02}.{day.month:02}.{day.year:04}']
    if 2000 <= day.year <= 2099:
        forms.append(f'{day.day:02}.{day.month:02}.{day.year % 100:02}')
    forms.append(iso.replace('-', ''))
    if day.month < 10 or day.day < 10:
        forms.append(f'{day.day}.{day.month}.{day.year:04}')
        if 2000 <= day.year <= 2099:
            forms.append(f'{day.day}.{day.month}.{day.year % 100:02}')
    return forms


# These are hints for matching text and field names, never definitions of
# financial measures. They do not assign a meaning or unit to a field.
_ALIASES = (
    ('сделк', 'сделок', 'сделоч', 'транзакц', 'trade', 'deal', 'transaction'),
    ('объем', 'оборот', 'количеств', 'сумм', 'volume', 'quantity', 'qty', 'amount'),
)
_STOP = frozenset('какой какая какие сколько где что для при как было были найти '
                  'найди покажи показать все есть дату дата день'.split())


def _groups(terms):
    from engine import folded
    text = folded(_DATE.sub(' ', ' '.join(terms)))
    groups = []
    for token in re.findall(r'[^\W_]{3,}', text):
        if token in _STOP or token.isdecimal():
            continue
        group = next((g for g in _ALIASES if token.startswith(g)), (token,))
        if group not in groups:
            groups.append(group)
        if len(groups) == 8:
            break
    return groups


def has_topic(terms):
    """Whether dropping the topic would broaden a date search."""
    return bool(_groups(terms))


def topic_words(terms):
    """Include matching field names such as Volume in the result preview."""
    return list(dict.fromkeys(word for group in _groups(terms) for word in group))


def _disjunction(words):
    return '(' + ' OR '.join('"' + word.replace('"', '""') + '"' for word in words) + ')'


def _cursors(c, clause, args, variants, groups, fts, budget, tag, pairs):
    if not fts:
        tests = ' OR '.join('instr(r.body,?)>0' for _ in variants)
        sql = ('SELECT r.id,r.body FROM rec r JOIN files f ON f.id=r.file' + clause +
               (' AND ' if clause else ' WHERE ') + '(' + tests + ') ORDER BY r.id DESC LIMIT ?')
        yield c.execute(sql, [*args, *variants, budget])
        return

    # Start with the FTS cursor in rowid order. IN (subquery) would build a
    # list of *all* matching IDs before LIMIT can stop a common report date.
    sql = ('SELECT r.id,r.body FROM grams CROSS JOIN rec r ON r.id=grams.rowid '
           'CROSS JOIN files f ON f.id=r.file' + clause +
           (' AND ' if clause else ' WHERE ') + 'grams MATCH ? ORDER BY grams.rowid DESC LIMIT ?')
    days = _disjunction(variants)
    # Also narrow FTS postings for selective field/tag filters. The exact
    # SQL checks from conditions() still enforce scope and full equality.
    from engine import escape, field_scope
    filters = [escape(tag.strip())] if tag else []
    for key, value in pairs:
        field = escape(field_scope(key)[1]).replace('=', r'\x3d')
        filters.append('\n' + field + '=' + escape(value) + '\n')
    for phrase in filters:
        if len(phrase) >= 3:
            days += ' AND ' + _disjunction((phrase,))
    hints = [_disjunction(group) for group in groups]
    if len(hints) > 1:
        # A rare direct hit must be found even if thousands of rows with the
        # same inherited report date were added later.
        yield c.execute(sql, [*args, days + ' AND ' + ' AND '.join(hints), budget])
    any_hint = ' AND (' + ' OR '.join(hints) + ')' if hints else ''
    yield c.execute(sql, [*args, days + any_hint, budget])


def find_candidates(c, params, fts, *, limit=60, scan_limit=3000):
    """Return (ranked IDs, distinct rows inspected, truncated selection).

    Skip queries without a single valid date. Explicit filters still apply
    exactly as they do in the semantic search. Only read the normalized text
    of candidates, leaving record decompression for the selected page.
    """
    from engine import conditions
    clause, args, terms, pairs = conditions(params, False, semantic=True)
    variants = date_variants(terms)
    if not variants or limit < 1 or scan_limit < 1:
        return [], 0, False
    if fts and (params.get('file') or int(params.get('root') or 0)):
        # A filename can single out one small report in a very large day.
        # Bound the posting lists with cheap first/last ID lookups via by_file.
        # Rows between the bounds are still checked against the exact filters.
        scope, values, _, _ = conditions({k: params.get(k) for k in ('file','root')}, False)
        first, last = c.execute(
            'SELECT min((SELECT min(id) FROM rec WHERE file=f.id)),'
            'max((SELECT max(id) FROM rec WHERE file=f.id)) FROM files f' + scope,
            values).fetchone()
        if first is None:
            return [], 0, False
        clause += ' AND grams.rowid BETWEEN ? AND ?'
        args.extend((first, last))
    groups = _groups(terms)
    date_hit = re.compile(r'(?<!\d)(?:' + '|'.join(map(re.escape, variants)) + r')(?!\d)')
    seen = set()
    best = []
    capped = False
    for cursor in _cursors(c, clause, args, variants, groups, fts, scan_limit + 1,
                           params.get('tag'), pairs):
        try:
            for ident, body in cursor:
                if ident in seen:
                    continue
                if len(seen) >= scan_limit:
                    capped = True
                    break
                seen.add(ident)
                if not date_hit.search(body):
                    continue
                own = body.partition('\n\n')[0]
                matches = sum(any(word in body for word in group) for group in groups)
                if groups and not matches:
                    continue
                direct = sum(any(word in own for word in group) for group in groups)
                rank = (matches, direct, bool(date_hit.search(own)), ident)
                if len(best) < limit:
                    heapq.heappush(best, rank)
                else:
                    capped = True
                    heapq.heappushpop(best, rank)
        finally:
            cursor.close()
        if capped:
            break
    return [entry[-1] for entry in sorted(best, reverse=True)], len(seen), capped
