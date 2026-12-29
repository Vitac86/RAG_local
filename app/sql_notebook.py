"""Local SQL history, reviewed examples and terminology. No schema text is stored."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from sql_check import check_sql


def scope_id(catalog, scope='') -> str:
    """Stable catalogue identity, independent of dict order or the order of SSMS rows.

    The folder importer supplies relative filenames. The caller adds the selected
    absolute folder as catalog['origin'] to distinguish two copies of the same tree.
    """
    catalog = catalog or {}
    origin = str(catalog.get('origin') or catalog.get('path') or '')
    if origin:
        origin = os.path.normcase(os.path.normpath(origin))
    digest = hashlib.sha256()

    def feed(data):
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode('utf-8', 'surrogatepass')
        digest.update(encoded)
        digest.update(b'\n')

    feed(['folio-notebook-v1', origin, scope])
    for name, table in sorted(catalog.get('tables', {}).items()):
        feed(['table', name, table.get('database', ''), table.get('namespace', ''),
              table.get('name', ''), table.get('source', ''), table.get('fields', {}),
              sorted(table.get('keys', ())), table.get('refs', {})])
    for source, fingerprint in sorted(
            (doc.get('source', ''), hashlib.sha256(
                doc.get('text', '').encode('utf-8', 'surrogatepass')).hexdigest())
            for doc in catalog.get('docs', ())):
        feed(['doc', source, fingerprint])
    return digest.hexdigest()


def _required(value, label):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError('Заполните поле «' + label + '».')
    return value


def _collection(kind, scope):
    _required(scope, 'Источник')
    if kind not in ('example', 'term'):
        raise ValueError('Выберите библиотеку запросов или словарь.')


def _rows(cursor):
    result = []
    for row in cursor:
        data = dict(row)
        data['updated'] = datetime.fromtimestamp(data['updated'] // 1_000_000_000).strftime('%Y-%m-%d %H:%M:%S')
        result.append(data)
    return result


class Notebook:
    """Use short transactions and close each connection, including on exceptions."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript("""
                BEGIN;
                CREATE TABLE IF NOT EXISTS notebook_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('example','term')),
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    sql TEXT NOT NULL,
                    updated INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS notebook_item_list
                    ON notebook_items(scope, kind, updated DESC, id DESC);
                CREATE TABLE IF NOT EXISTS notebook_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    dialog_id TEXT NOT NULL,
                    task TEXT NOT NULL,
                    sql TEXT NOT NULL,
                    explanation TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    updated INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS notebook_scope ON notebook_history(scope, id);
                CREATE INDEX IF NOT EXISTS notebook_dialog ON notebook_history(scope, dialog_id, id);
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=0.6)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA secure_delete=ON')
            with db:
                yield db
        finally:
            db.close()

    def save_item(self, kind, scope, title, description, sql='', item_id=None) -> int:
        _collection(kind, scope)
        title = _required(title, 'Название').strip()
        if not isinstance(description, str) or not isinstance(sql, str):
            raise ValueError('Описание и SQL должны быть текстом.')
        if kind == 'term':
            _required(description, 'Описание')
        else:
            _required(sql, 'SQL')
        if sql.strip():
            check = check_sql(sql, {})
            if check['blocked']:
                raise ValueError('Для библиотеки нужен один SELECT или WITH … SELECT. ' +
                                 ' '.join(check['errors'][:1]))
        values = title, description.strip(), sql.strip(), time.time_ns(), scope, kind
        with self._db() as db:
            if item_id is None:
                cur = db.execute("""INSERT INTO notebook_items
                    (title,description,sql,updated,scope,kind) VALUES(?,?,?,?,?,?)""", values)
                return cur.lastrowid
            cur = db.execute("""UPDATE notebook_items SET title=?,description=?,sql=?,updated=?
                                WHERE scope=? AND kind=? AND id=?""", values + (item_id,))
            if not cur.rowcount:
                raise ValueError('Запись в выбранной библиотеке не найдена. Обновите список.')
            return int(item_id)

    def items(self, kind, scope) -> list[dict]:
        _collection(kind, scope)
        with self._db() as db:
            return _rows(db.execute("""SELECT id,title,description,sql,updated FROM notebook_items
                                       WHERE scope=? AND kind=? ORDER BY updated DESC,id DESC""",
                                    (scope, kind)))

    def delete_item(self, kind, scope, item_id):
        _collection(kind, scope)
        with self._db() as db:
            db.execute('DELETE FROM notebook_items WHERE scope=? AND kind=? AND id=?',
                       (scope, kind, item_id))

    def append(self, scope, dialog_id, task, sql, explanation='', kind='answer') -> int:
        """History can include unfinished drafts and clarification replies without SQL."""
        _required(scope, 'Источник')
        _required(dialog_id, 'Диалог')
        _required(kind, 'Тип сообщения')
        with self._db() as db:
            cur = db.execute("""INSERT INTO notebook_history
                     (scope,dialog_id,task,sql,explanation,kind,updated) VALUES(?,?,?,?,?,?,?)""",
                             (scope, dialog_id, task, sql, explanation, kind, time.time_ns()))
            return cur.lastrowid

    def history(self, scope, dialog_id=None) -> list[dict]:
        _required(scope, 'Источник')
        query = 'SELECT id,dialog_id,task,sql,explanation,kind,updated FROM notebook_history WHERE scope=?'
        args = (scope,)
        if dialog_id is not None:
            query += ' AND dialog_id=?'
            args += (_required(dialog_id, 'Диалог'),)
        with self._db() as db:
            return _rows(db.execute(query + ' ORDER BY id', args))

    def delete_dialog(self, scope, dialog_id):
        _required(scope, 'Источник')
        _required(dialog_id, 'Диалог')
        with self._db() as db:
            db.execute('DELETE FROM notebook_history WHERE scope=? AND dialog_id=?', (scope, dialog_id))

    def clear_history(self, scope):
        _required(scope, 'Источник')
        with self._db() as db:
            db.execute('DELETE FROM notebook_history WHERE scope=?', (scope,))
