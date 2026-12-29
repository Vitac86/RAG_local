"""Локальная выборка справочных сведений из уже выбранной базы и диалога."""
from __future__ import annotations

import json
import re

from sql_check import check_sql
from sql_retrieval import _GENERIC, _RU_ENDING, _clean, _norm, _scope, _words


_ALIASES = re.compile(r'[,;|/()\n]|\s+[–—-]\s+')
_NOISE = _GENERIC | _words('dbo пример запросы отчет отчёт выборка таблица теперь также надо '
                          'сделать только эти этих этот еще тот же далее верни можно пусть '
                          'сортировка группировка фильтр вывод результат колонка значения значение')
_FOLLOWUP = re.compile(r'\b(?:ещё|еще|теперь|тоже|там|их|ним|них|также|те же|эти\w*|'
                       r'добав\w+|убер\w+|исправ\w+|остав\w+|измени\w*|предыдущ\w*)\b', re.I)


def _cost(value):
    """Расход знаков внутри JSON-строки с учётом экранирования."""
    return len(json.dumps(value, ensure_ascii=False)) - 2


def _clip(text, limit):
    line = _clean(text)
    return line if len(line) <= limit else line[:limit-1].rstrip()+'…'


def _phrases(text):
    words = re.findall(r'\w+', _norm(text))
    # В словаре не расширяем синонимы автоматически. «Заявка» и «заказ»
    # могут обозначать разные сущности, а аббревиатура должна совпасть целиком.
    stems = [_RU_ENDING.sub(r'\1', w) if len(w) > 4 else w for w in words]
    return ' '+' '.join(words)+' ', ' '+' '.join(stems)+' '


def _terms(terms, task, previous):
    queries = [_phrases(task)]
    if previous:
        queries.append(_phrases(previous))
    found = []
    for row in terms:
        best = 0
        for alias in _ALIASES.split(row['title']):
            literal, stem = _phrases(alias)
            if len(literal.strip()) < 2:
                continue
            for i, (raw, normalized) in enumerate(queries):
                if literal in raw or stem in normalized:
                    best = max(best, (200 if i == 0 else 0) + min(120,len(literal)))
        if best:
            found.append((best,row))
    return [r for _,r in sorted(found, key=lambda item:-item[0])]


def _examples(rows, task, definitions, prior_keys):
    """Предпочитаем тематику и бизнес-название, затем упоминания объектов."""
    direct = _words(task) - _NOISE
    indirect = (_words(definitions) - _NOISE) - direct
    prior = _words(' '.join(prior_keys)) - _NOISE
    ranked = []
    for row in rows:
        sql = row['sql']
        if not sql.strip() or len(sql) > 6000:
            continue
        title = _words(row['title']) - _NOISE
        description = _words(row.get('description','')) - _NOISE - title
        # Имена полей вида ClientId не должны сами по себе привлекать
        # к запросу о клиентах все образцы с этим внешним ключом.
        sources = re.findall(r'\b(?:FROM|JOIN)\s+([\w.\[\]"]+)',sql,re.I)
        identifiers = _words(' '.join(s.rsplit('.',1)[-1] for s in sources)) - _NOISE - title - description
        def relevance(words):
            return 6*len(title & words) + 3*len(description & words) + len(identifiers & words)
        primary = relevance(direct)
        secondary = relevance(indirect)
        score = 4*primary + 2*secondary + relevance(prior)
        if not (primary or secondary) and (not score or direct):
            continue
        ranked.append((score,row))
    return [r for _,r in sorted(ranked, key=lambda item:-item[0])[:24]]


def select(catalog, task, previous, pins, examples, terms, history, budget):
    """Собрать небольшие целые блоки. SQL не обрезаем и не выполняем."""
    result = dict(text='', cost=0, sources=[], hints='', example_ids=[], term_ids=[], history_count=0)
    if budget < 40 or not (terms or examples or history):
        return result
    tables = catalog['tables']
    scopes = {_norm(tables[k]['namespace']) for k in pins if k in tables}
    scope = next(iter(scopes)) if len(scopes)==1 else _scope(_norm(task))

    def append(label, content):
        block = '\n\n'+label+'\n'+content
        size = _cost(block)
        if result['cost'] + size > budget:
            return False
        result['cost'] += size
        result['text'] += block
        result['sources'].append(label)
        return True

    # Ответ «Начиная с января» сам по себе не указывает на таблицу.
    # Восстановим цепочку уточнений до последнего готового запроса.
    turns = list(history)[-3:]
    pending = []
    for turn in reversed(turns):
        if turn.get('sql','').strip():
            break
        question = _clip(turn.get('task',''),320)
        if question:
            pending.append(question)
    hints = list(reversed(pending))
    prior = '\n'.join([previous, *hints])
    for row in _terms(terms,task,prior):
        if len(result['term_ids']) >= 5:
            break
        definition = _clip(row.get('description',''), 480)
        if not definition or row['id'] in result['term_ids']:
            continue
        label = 'Словарь · '+_clip(row['title'],100)
        if append(label,definition):
            result['term_ids'].append(row['id'])
            hints.append(definition)

    definitions = ' '.join(hints)
    # Один и тот же SELECT FROM [Position] встречается в ОБД и ПБД.
    # Проверяем его в явно выбранной области и не смешиваем совпадения.
    scope = scope or _scope(_norm(definitions))
    visible = tables
    if scope in ('db','tdb'):
        visible = {k:t for k,t in tables.items()
                   if _norm(t['namespace']) not in {'db','tdb'}-{scope}}

    def check(sql):
        verdict = check_sql(sql, visible)
        if verdict['blocked'] or verdict['errors'] or not verdict['used']:
            return []
        if {'db','tdb'} <= {_norm(visible[k]['namespace']) for k in verdict['used']}:
            return []
        return verdict['used']

    ranked = iter(_examples(examples, task, definitions, pins if previous else ()))
    seen_sql = {previous.strip()}
    def take_example():
        for row in ranked:
            sql = row['sql'].strip()
            if sql in seen_sql or row['id'] in result['example_ids'] or len(sql)>budget-result['cost']:
                continue
            description = _clip(row.get('description',''),200)
            label = 'Проверенный пример · '+_clip(row['title'],100)
            used = check(sql)
            if used and append(label, (description+'\n' if description else '')+sql):
                hints.extend(used)
                seen_sql.add(sql)
                result['example_ids'].append(row['id'])
                break

    # В текущем разборе уточнение важнее необязательного образца.
    if not pending:
        take_example()
    # Недавние реплики помещаем в исходном порядке. Если previous_sql уже
    # содержит последний запрос, достаточно передать его исходную задачу.
    recent = []
    remaining = budget-result['cost']
    for turn in reversed(turns):
        question = _clip(turn.get('task',''),320)
        sql = turn.get('sql','').strip()
        note = _clip(turn.get('explanation',''),200)
        if not question:
            continue
        body = 'Задача: '+question
        used = []
        if sql and sql == previous.strip():
            body += '\nSQL передан в previous_sql.'
        elif sql:
            if len(sql)>remaining or sql in seen_sql:
                continue
            used = check(sql)
            if not used:
                continue
            body += '\n'+sql
        if note:
            body += '\nПояснение: '+note
        size = _cost(body+'\n\n')
        if size + 30 > remaining:
            continue
        if not recent and not previous and not pending and (_FOLLOWUP.search(task) or not (_words(task)-_NOISE)):
            hints.extend(used or [question])
        recent.append(body)
        seen_sql.add(sql)
        remaining -= size
    if recent and append('История диалога','\n\n'.join(reversed(recent))):
        result['history_count'] = len(recent)
    if pending:
        take_example()
    if result['example_ids']:
        take_example()
    result['hints'] = '\n'.join(hints)
    return result
