"""Импорт метаданных SQL Server из сетки SSMS, текстового файла или CSV."""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

DIR = Path(__file__).resolve().parent / 'SQL'
EXPORT_SQL = (DIR / 'Schema_SQL_Server.sql').read_text(encoding='utf-8-sig')
EXAMPLE = (DIR / 'Example.tsv').read_text(encoding='utf-8-sig')
SAMPLE_TASK = ('Покажи код клиента, количество и сумму его заявок за период от @DateFrom '
               'включительно до @DateTo исключительно. Оставь и клиентов без заявок.')
HEADERS = EXAMPLE.splitlines()[0].split('\t')
_ALIASES = {
    'database': 'DatabaseName', 'db': 'DatabaseName', 'база': 'DatabaseName',
    'schema': 'SchemaName', 'tableschema': 'SchemaName', 'схема': 'SchemaName',
    'table': 'TableName', 'таблица': 'TableName', 'имятаблицы': 'TableName',
    'column': 'ColumnName', 'field': 'ColumnName', 'fieldname': 'ColumnName',
    'поле': 'ColumnName', 'имяполя': 'ColumnName', 'столбец': 'ColumnName',
    'type':'DataType', 'тип': 'DataType', 'типданных':'DataType',
    'nullable':'IsNullable','pk':'IsPrimaryKey','primarykey':'IsPrimaryKey',
    'description':'ColumnDescription','описание':'ColumnDescription',
    'описаниеполя':'ColumnDescription','описаниетаблицы':'TableDescription',
    'referencedschema':'RefSchema', 'referencedtable':'RefTable',
    'referencedcolumn':'RefColumn', 'referencedschemaname':'RefSchema',
    'referencedtablename':'RefTable', 'referencedcolumnname':'RefColumn',
}
_ALIASES.update({k.lower(): k for k in HEADERS})


def _header(value):
    return _ALIASES.get(re.sub(r'[\s_\[\]-]', '', value.casefold().lstrip('\ufeff')), '')


def _clean(v):
    return '' if v.strip().casefold() in {'null', '(null)'} else ' '.join(v.split())


def _flag(val):
    if val.casefold() in {'1','y','yes','true','да','pk'}:
        return True
    if val.casefold() in {'0','n','no','false','нет'}:
        return False
    return None


def parse_metadata(text, source='Результат SSMS'):
    """Одна таблица метаданных за раз. Не угадываем произвольные строки данных."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Вставьте строки из сетки результатов SSMS.')
    if len(text) > 32_000_000 or '\x00' in text:
        raise ValueError('Нужен текст до 32 млн знаков без нулевых байтов.')
    text = text.lstrip('\ufeff\r\n ')
    first = text.partition('\n')[0]
    delim = '\t' if '\t' in first else (';' if first.count(';') > first.count(',') else ',')
    if delim not in first:
        raise ValueError('Ожидается таблица с табуляцией или CSV. Скопируйте сетку, а не текст запроса.')
    # SSMS copies a grid as plain tab-separated cells, including literal double quotes.
    mode = csv.QUOTE_NONE if delim == '\t' and not first.startswith('"') else csv.QUOTE_MINIMAL
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delim, quoting=mode)
    tables, warnings, dbs, conflicts = {}, [], set(), set()
    skipped = 0
    try:
        for number, row in enumerate(reader, 1):
            if not any(v.strip() for v in row):
                continue
            if number == 1:
                headers = [_header(v) for v in row]
                if 'TableName' in headers and 'ColumnName' in headers:
                    if any(k and headers.count(k) > 1 for k in headers):
                        raise ValueError('В сетке повторяются заголовки полей. Вставьте один результат.')
                    continue
                if (delim == '\t' and 7 <= len(row) <= 12 and _flag(row[5]) is not None
                        and _flag(row[6]) is not None):
                    headers = HEADERS
                else:
                    raise ValueError('Нужны столбцы TableName и ColumnName. Используйте «Скопировать с заголовками» в SSMS.')
            if len(row) > len(headers) or len(row) < 2:
                skipped += 1
                continue
            cells = dict(zip(headers, map(_clean,row)))
            get = lambda k: cells.get(k,'')
            tbl, col, ns = get('TableName'), get('ColumnName'), get('SchemaName')
            if not tbl or not col or (tbl=='TableName' and col=='ColumnName'):
                skipped += 1
                continue
            if max(map(len,(tbl,col,ns)))>256:
                raise ValueError('Слишком длинное имя объекта. Проверьте разделитель столбцов.')
            if get('DatabaseName'):
                dbs.add(get('DatabaseName'))
                if len(dbs)>1:
                    raise ValueError('В результате несколько баз. Скопируйте схему одной базы, чтобы не смешивать таблицы.')
            key = '.'.join(filter(None,(ns,tbl)))
            table = tables.setdefault(key, dict(name=tbl,namespace=ns,description=get('TableDescription'),
                fields={},refs={},source=source,keys=[],database=get('DatabaseName')))
            parts=[get('DataType')]
            nulls=_flag(get('IsNullable'))
            if nulls is not None:
                parts.append('NULL' if nulls else 'NOT NULL')
            if _flag(get('IsPrimaryKey')):
                parts.append('PK')
                if col not in table['keys']:
                    table['keys'].append(col)
            if get('RefTable') and get('RefColumn'):
                ref='.'.join(filter(None,(get('RefSchema'),get('RefTable'),get('RefColumn'))))
                old = table['refs'].get(col)
                if old and old != ref:
                    conflicts.add((key,col))
                    table['refs'].pop(col)
                if (key,col) not in conflicts:
                    table['refs'][col]=ref
            parts.append(get('ColumnDescription'))
            table['fields'][col]=' · '.join(filter(None,parts))
            if number > 150_000:
                raise ValueError('Более 150 000 строк. Ограничьте выгрузку нужными схемами.')
    except csv.Error as exc:
        raise ValueError('Не удалось разобрать сетку. Повторите копирование с заголовками.') from exc
    if not tables:
        raise ValueError('В результате нет описаний полей. Скопируйте заголовки вместе со строками.')
    if skipped:
        warnings.append(f'Пропущено строк с некорректным набором полей — {skipped}.')
    if conflicts:
        warnings.append(f'Несколько внешних ключей у одного поля. Проверьте связи вручную ({len(conflicts)}).')
    return dict(tables=tables,docs=[],warnings=warnings,files=1)
