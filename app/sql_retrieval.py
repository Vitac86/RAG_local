"""Локальный подбор описаний для SQL. Ссылки добавляются только при совпадении
обоих полей в каталоге. Термины помогают найти таблицу, но не задают её схему.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re

_WORD = re.compile(r"[^\W]+")
_PART = re.compile(r"_|(?<=[a-zа-яё])(?=[A-ZА-ЯЁ])")
_SPACE = re.compile(r"\s+")
_STOP = set("""в на и или по из под не за что когда где от да для к у как со с без про при
все всех всю каждом каждого есть через ли чтобы базе базу базы данных таблице таблицу
таблицы поля поле полями столбец столбцы нужен нужный нужно запрос запросом
выведи вывести покажи показать выбери выбрать список напиши составь сделай
создай найди получить получи дай добавь sql tsql select from top join left right inner as by on
order group with where and the for of is a to data db tdb бд пбд qort backqort""".split())
# Короткие ассоциативные ряды, только для ранжирования. Не подставляются в SQL.
_SYNONYMS = {
    'subacc': 'субсчет субсчетов субсчета субсчетам субсчету субсчете субсчетах субсчетом субсчетами subaccount subaccounts subaccs',
    'position': 'остаток остатки остатков остаткам остатка остатку остатках остатками позиции позиция позициям позиций позициях позицию positions balances balance',
    'trade': 'сделка сделки сделок сделкам сделку сделке сделками сделках трейды trades',
    'order': 'заявка заявки заявок заявкам заявке заявку заявкой заявках orders заказ заказы заказов заказам заказа заказу заказе',
    'account': 'счет счета счетов счету счетам счете счетах счетом accounts',
    'customer': 'клиент клиенты клиентов клиента клиентам клиенту клиентские customer customers clients client',
    'asset': 'актив активам активы активов активу актива активе активами assets',
    'security': 'sec инструмент инструменты инструментов инструментам инструмента инструменту инструментами securities бумага бумаги бумаг бумагам',
    'firm': 'организация организации фирма фирмы фирм фирму фирме партнер партнеры партнеров контрагент контрагента контрагенты контрагентов контрагентам контрагенту firms',
    'date': 'дата дате даты дату период вчера сегодня месяц месяца месяцев год года неделю недели дня дней день date dates',
    'code': 'код коды кодом коду кодов кодами кодам codes',
    'name': 'имя наименование наименованием наименования название названия names',
    'currency': 'валюта валюты валюте валют валютам валюту валютой валютах валютами currencies',
    'qty': 'количество кол-во quantity',
    'price': 'цена цене ценой цены цену цен prices',
    'amount': 'сумма суммой сумме суммы сумму сумм amount total',
    'owner': 'владелец владельца владельцем владельцев',
    'agree': 'договор договора договоры договорам договоров договору договоре agrees agreements agreement contracts contract',
    'instr': 'поручение поручений поручения поручению поручениям instructions',
    'volume': 'объем объемы объему объемов volumes',
    'free': 'свободные свободного свободных свободный свободным',
    'blocked': 'заблокированные заблокированных блокировки заблокировано',
    'hist': 'история историю истории исторические исторических history',
}
_EQ = {word: name for name, words in _SYNONYMS.items() for word in words.split()}
_GENERIC = set('id name code qty volume price date amount time номер результат последн перв данные текущ активн год'.split())
_RU_ENDING = re.compile(r'^([а-я]{4,}?)(?:иями|ении|ого|ему|ыми|ами|ям|ях|ов|ый|ая|ых|ой|ам|ом|ы|и|у|а|е)$')


def _norm(t):
    return t.casefold().replace('ё', 'е')


def _clean(s):
    return _SPACE.sub(' ', str(s).replace('\x00', '')).strip()


def _token(w):
    return _EQ.get(w) or _RU_ENDING.sub(r'\1', w)


def _words(s):
    s = re.sub(r'(?i:subacc(?:ount)?s?)(?=\W|_|[A-Z]|$)', ' subacc ', s)
    return {_token(w) for w in _WORD.findall(_norm(_PART.sub(' ', s)))
            if len(w) > 1 and w not in _STOP and not w.isdecimal()}


def _scope(s):
    if re.search(r'\b(?:пбд|tdb|промежуточн\w*)\b', s):
        return 'tdb'
    if re.search(r'\b(?:db|основн\w* (?:бд|баз\w*))\b', s):
        return 'db'
    return ''


class _Question:
    def __init__(self, text):
        self.text = _norm(text[:4096]).replace('[', '').replace(']', '')
        self.terms = _words(text[:4096])
        self.raw = {w for w in _WORD.findall(self.text)
                    if len(w) >= 2 and w not in _STOP and not w.isnumeric()}
        self.qualified = set(re.findall(r'\b\w+(?:\.\w+)+', self.text))
        self.scope = _scope(self.text)
        self.hist = 'hist' in self.terms
        self.prefix = self.text.strip() if re.fullmatch(r'\s*[\w.]+\s*', self.text) else ''
        self.matches = {}

    def scores(self, tables):
        # Ассоциации нужны только при поиске по словарю backQORT.
        # Они не формируют SQL или связи между таблицами.
        if 'DB.Subaccs' in tables and 'DB.Position' in tables:
            if self.terms & {'isin', 'тикер'} or {'position','security'} <= self.terms:
                self.terms.add('asset')
            if {'trade','asset'} <= self.terms:
                self.terms.add('security')
            if self.terms & {'position','order'} and self.terms & {'customer','owner'}:
                self.terms.add('subacc')
            if self.terms & {'position','order','trade'} and 'currency' in self.terms:
                self.terms.add('asset')
        freq = Counter(_norm(f) for t in tables.values() for f in t['fields'])
        result = {}
        for key, table in tables.items():
            name = _norm(table['name'])
            ns = _norm(table['namespace'])
            label = _words(table['name'])
            desc = _words(table['description'])
            direct = set(label) if len(label)==1 else set()
            if ns in ('db','tdb'):
                extra = {'firms': {'firm','customer','owner'}, 'clientagrees': {'agree'},
                         'clientinstr': {'instr'}, 'tradeinstrs':{'instr'}}
                direct.update(extra.get(name, ()))
                if name=='tradeinstrs' and any(w.startswith('торгов') for w in self.terms):
                    direct.update(w for w in self.terms if w.startswith('торгов'))
            features = {}
            for w in self.terms & (direct | label | desc):
                weight = (46 if w in direct else 19 if w in label else 22 if len(desc)==1
                          else 13 / (len(desc) ** .35))
                features[w] = weight * (.25 if w in _GENERIC else 1)
            if name in self.raw:
                features['@'+name] = 120
            if _norm(key) in self.qualified:
                features['@'+name] = 240
            if self.prefix and (self.prefix in name or _norm(key).startswith(self.prefix)):
                features['prefix'] = 8
            for field in table['fields']:
                word = _norm(field)
                if word in self.raw and word not in _GENERIC:
                    features['.'+word] = 15 + 40 / (freq[word] ** .5)
                    if field in table.get('keys',[]):
                        features['.'+word] += 16
                elif self.prefix and len(self.prefix)>2 and self.prefix in word:
                    features.setdefault('prefix', 2)
            if not features:
                continue
            multiplier = 1
            if ns in ('db','tdb'):
                if self.scope and ns != self.scope:
                    multiplier = .1
                elif not self.scope and ns == 'tdb':
                    multiplier = .78
            if not self.hist and ('hist' in label or name.endswith('hist')):
                multiplier *= .35
            self.matches[key] = {w:v*multiplier for w,v in features.items()}
            result[key] = sum(self.matches[key].values())
        # Резервный поиск по пояснениям столбцов для редких терминов.
        if not result and self.terms:
            needles = sorted((w for w in self.terms if len(w)>3 and w not in _GENERIC), key=lambda w:(-len(w),w))[:12]
            if needles:
                for key,table in tables.items():
                    content = _norm(' '.join(table['fields'].values()))
                    found = {w for w in needles if w in content}
                    if found:
                        self.matches[key] = {w:5 for w in found}
                        result[key] = 5*len(found)
        return dict(sorted(result.items(), key=lambda kv: (-kv[1], _norm(kv[0]))))


def rank(catalog: dict, question: str, limit: int = 50) -> list[str]:
    """Совпадения имён, описаний таблиц и полей. Пустой поиск показывает каталог."""
    tables = catalog.get('tables', {})
    limit = max(0, limit)
    if not question.strip():
        return sorted(tables, key=_norm)[:limit]
    return list(_Question(question).scores(tables))[:limit]


def _relations(tables):
    """Не выводим FK по похожим именам. Учитывается namespace и регистр исходника."""
    by_name = {(_norm(t['namespace']), _norm(t['name'])): k for k,t in tables.items()}
    fields = {k: {_norm(f): f for f in t['fields']} for k,t in tables.items()}
    graph = defaultdict(dict)
    for key,t in tables.items():
        ns = _norm(t['namespace'])
        for field, target in t.get('refs', {}).items():
            bits = _norm(target).replace('[','').replace(']','').strip('. ').split('.')
            if len(bits) < 2:
                continue
            db = '.'.join(bits[:-2]) if len(bits) > 2 else ns
            other = by_name.get((db, bits[-2]))
            if not other or key == other or {ns,db} == {'tdb','db'}:
                continue
            left = fields[key].get(_norm(field))
            right = fields[other].get(bits[-1])
            if not left or not right:
                continue
            item = (key, left, other, right)
            graph[key].setdefault(other, []).append(item)
            graph[other].setdefault(key, []).append(item)
    return graph


def _choose(tables, q, pins, scores, graph):
    selected = list(pins)
    spaces = {_norm(tables[k]['namespace']) for k in pins}
    scope = next(iter(spaces)) if len(spaces)==1 else q.scope
    # Разные понятия получают место в контексте раньше, чем несколько
    # второстепенных таблиц с одним и тем же словом в заголовке.
    covered = Counter()
    for key in pins:
        covered |= Counter(q.matches.get(key,{}))
    while len(selected)<6:
        best, highest = None, 0
        for k in scores:
            if k in selected:
                continue
            ns = _norm(tables[k]['namespace'])
            if scope in {'db','tdb'} and ns in {'db','tdb'} and ns != scope:
                continue
            gain = sum(max(0,value-covered[w]) for w,value in q.matches[k].items()
                       if not selected or w not in _GENERIC)
            if selected and gain < 9:
                continue
            if selected and any(k in graph[s] for s in selected):
                gain *= 1.25
            if gain > highest:
                best,highest = k,gain
        if not best:
            break
        selected.append(best)
        covered |= Counter(q.matches[best])
        ns = _norm(tables[best]['namespace'])
        if scope not in ('db','tdb') and ns in ('db','tdb'):
            scope = ns
    # Вставка одного промежуточного звена только между сильными совпадениями.
    # Связи на пользователя, создавшего запись, не должны соединять все таблицы.
    anchors = [k for k in selected if k in pins or scores.get(k,0) >= 12][:5]
    for pos, k in enumerate(anchors[1:], 1):
        prior = anchors[:pos]
        if any(k in graph[p] for p in prior) or len(selected) >= 8:
            continue
        bridges = (set(graph[k]) & set().union(*(graph[p] for p in prior))) - set(selected)

        def quality(a,b):
            # Sales.user_created и Orders.user_created не указывают на связь
            # продаж с заказами. У связки Entity_ID → Entities.ID приоритет выше.
            rel = [edge for edge in graph[a][b]
                   if not re.search(r'(?i)created|modified', edge[1])]
            if not rel:
                return -1
            return max(3 if _canonical(edge,tables) else 1 for edge in rel)

        def strength(b):
            best_parent = max(quality(p,b) for p in prior if b in graph[p])
            side = quality(k,b)
            if side < 0 or best_parent < 0:
                return -1
            value = side + best_parent
            # У большой служебной таблицы часто десятки боковых ссылок.
            if len(graph[b])>20 and value<6 and b not in scores:
                return -1
            return value + min(1,scores.get(b,0)/10) - min(.8,len(graph[b])*.02)

        if bridges:
            best = min(bridges,key=lambda b:(-strength(b), _norm(b)))
            if strength(best)>0:
                selected.append(best)
    return selected


def _canonical(edge, tables):
    a, f, b, g = edge
    col = _norm(f).removesuffix('id').rstrip('_')
    name = _norm(tables[b]['name'])
    return bool(col) and (col == name.rstrip('s') or _token(col)==_token(name))


def _field_score(q, name, desc):
    n = _norm(name)
    value = 100 if n in q.raw else 0
    parts = _words(name)
    value += 15 * len(q.terms & parts) + 6 * len(q.terms & _words(desc))
    if parts & {'name','code','qty','amount','volume','price','date','isin','номер'}:
        value += 4
    if n in ('enabled','name','shortname','id','code','number','qty','price','date','status'):
        value += 4
    if 'position' in q.terms and n in ('volfree','volblocked'):
        value += 25
    if 'trade' in q.terms and n in ('tradedate','tradetime','tradenum','qty','price','buysell'):
        value += 18
    if 'owner' in q.terms and 'owner' in parts:
        value += 10
    if re.search('created|modified|не используется', n+' '+_norm(desc)):
        value -= 5
    return value


def _useful_edges(chosen, graph, tables, q):
    # На широких схемах у одной пары таблиц могут оказаться десятки ссылок.
    # Ранжируем явно запрошенные и предметные ссылки выше служебных.
    def weight(edge):
        a, f, b, g = edge
        score = _field_score(q,f,tables[a]['fields'][f])
        if _norm(f)=='ownerfirm_id' and q.terms & {'customer','owner'}:
            score += 45
        return score + 40*_canonical(edge,tables)

    groups = []
    for i,k in enumerate(chosen):
        for j in chosen[i+1:]:
            if j in graph[k]:
                groups.append(sorted(graph[k][j],key=weight,reverse=True))

    component = {k:k for k in chosen}
    edges = []
    for group in sorted(groups,key=lambda g:weight(g[0]),reverse=True):
        a,_,b,_ = group[0]
        # Оставить связный остов и явно названные альтернативы. Не показывать
        # боковую связь вроде валюты расчётов вместо инструмента сделки.
        if component[a] == component[b]:
            edges.extend(e for e in group if _norm(e[1]) in q.raw)
            continue
        old = component[b]
        for k in chosen:
            if component[k] == old:
                component[k] = component[a]
        for edge in group:
            # Составной ключ может ссылаться на разные столбцы одной таблицы.
            if (edge[3]!=group[0][3] or edge==group[0] or _norm(edge[1]) in q.raw
                    or weight(edge)>=weight(group[0])-5):
                edges.append(edge)
    return edges


def _docs(catalog, q, scope, limit):
    """Фрагменты неструктурированных документов, включая справочники констант."""
    terms = q.terms
    scored = []
    for d in catalog.get('docs', []):
        source = d['source']
        body = d['text']
        head = body[:160].split('\n')[0]
        ns = _scope(_norm(source+' '+head))
        if scope in ('db','tdb') and ns and scope != ns:
            continue
        const = 'константы' in _norm(head)
        if const and not any('_' in w for w in q.raw) and not any(
                w.startswith(('констант','флаг','статус','тип','направлен')) for w in q.terms):
            continue
        for start in range(0,len(body),850):
            text = _clean(body[start:start+1000])
            found = _words(text) & terms
            exact = q.raw.intersection(_WORD.findall(_norm(text)))
            if const and not any('_' in w for w in exact) and 'констант' not in terms and len(found)<2:
                continue
            relevance = len(found) + sum(3 for w in exact if '_' in w or len(w)>6)
            if const and not any('_' in w for w in exact):
                relevance *= .7
            if relevance:
                scored.append((relevance,source,text))
    chunks, sources, seen = [], [], set()
    for _,src,t in sorted(scored,key=lambda row:-row[0]):
        if limit<120:
            break
        if t in seen:
            continue
        seen.add(t)
        label = 'Документ '+_clean(src)[:180]+'\n'
        size = min(1100,limit)-len(label)
        if size < 20:
            continue
        if len(t)>size:
            # Соответствующее поле может оказаться в самом конце длинного абзаца.
            needle = next((m for m in _WORD.finditer(_norm(t)) if m.group() in q.raw
                           or _token(m.group()) in terms), None)
            start = min(len(t)-size,max(0,needle.start()-size//3)) if needle else 0
            t = t[start:start+size]
        piece = label+t
        chunks.append(piece)
        sources.append(src)
        limit -= len(piece)+2
    return chunks,sources


def retrieve(catalog: dict, question: str, pinned: list[str] | None = None,
             budget: int = 10000) -> dict:
    """Вернуть только подтверждённые фрагменты, источники и использованные ключи."""
    q = _Question(question)
    tables = catalog.get('tables',{})
    pins = list(dict.fromkeys(k for k in (pinned or []) if k in tables))
    scores = q.scores(tables)
    graph = _relations(tables)
    chosen = _choose(tables,q,pins,scores,graph)
    budget = max(0,budget)
    chosen = chosen[:max(1,budget//200)]
    spaces = {_norm(tables[k]['namespace']) for k in chosen}
    scope = next(iter(spaces)) if len(spaces)==1 else q.scope
    docs,sources = _docs(catalog,q,scope, min(budget//5,1800) if chosen else budget)
    doc_cost = sum(len(d)+2 for d in docs)
    edges = _useful_edges(chosen,graph,tables,q)
    linked = defaultdict(set)
    for a,f,b,g in edges:
        linked[a].add(f)
        linked[b].add(g)
    result = {'text':'','keys':[],'sources':[],'links':[]}
    chunks = []
    included = {}
    left = budget-doc_cost
    for i,k in enumerate(chosen):
        t=tables[k]
        remaining = len(chosen)-i
        # Оставить место для каждого выбранного источника, независимо от ширины схемы.
        size = left//remaining
        head = 'Таблица '+_clean(k)
        if t.get('database'):
            head += ' · База '+_clean(t['database'])[:128]
        if t['description']:
            head += ' · '+_clean(t['description'])[:min(180,size//5)]
        head += '\nИсточник: '+_clean(t['source'])[:min(180,size//5)]
        if len(head)>=size:
            continue
        lines=[head]
        used=len(head)
        names=set()
        keys={_norm(n) for n in t.get('keys',[])}
        def priority(f):
            return (f in linked[k] or _norm(f) in q.raw, _norm(f) in keys or _norm(f)=='id',
                    _field_score(q, f, t['fields'][f]))
        for f in sorted(t['fields'],key=priority,reverse=True):
            desc = _clean(t['fields'][f])
            desc = re.sub(r' · EN .*?(?= · Тип |$)','',desc)
            if f in t.get('refs', {}):
                desc = desc.partition(' · Ссылка ')[0]
            annotation = ' (ключ)' if _norm(f) in keys else ''
            dests = [b+'.'+g for a,ff,b,g in edges if a==k and ff==f]
            if dests:
                annotation += ' → '+', '.join(dests)
            line = f + annotation
            room = size - used - 1 - len(line)
            if room < 0:
                continue
            if desc and room>6:
                n = min(145, room-3)
                if len(desc)>n:
                    desc = desc[:n-1].rstrip()+'…'
                line += ' · '+desc
            lines.append(line)
            used += 1+len(line)
            names.add(f)
        if not names:
            continue
        chunk='\n'.join(lines)
        chunks.append(chunk)
        left-=len(chunk)+2
        result['keys'].append(k)
        result['sources'].append(t['source'])
        included[k]=names
    result['links']=[f'{a}.{f} → {b}.{g}' for a,f,b,g in edges
                     if f in included.get(a,()) and g in included.get(b,())]
    result['text']='\n\n'.join(chunks+docs)[:budget]
    result['sources']=list(dict.fromkeys(result['sources']+sources))
    return result
