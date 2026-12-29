"""Existing XML text index only; no models, files or network required."""
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import date_search as dates
import engine


class DateSearchTests(unittest.TestCase):
    def setUp(self):
        c = self.c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.executescript(engine.SCHEMA)
        self.fts = False
        try:
            c.executescript(engine.FTS)
            self.fts = True
        except sqlite3.OperationalError as exc:
            if 'tokenizer' not in str(exc) and 'fts5' not in str(exc):
                raise
        for n in (1, 2):
            c.execute('INSERT INTO roots(path) VALUES(?)', (f'root{n}',))
            name = f'Обороты_{n}.xml'
            c.execute('INSERT INTO files(root,name,name_fold) VALUES(?,?,?)',
                      (n, name, engine.folded(name)))

    def row(self, tag, fields, context=(), file=1):
        record = dict(tag=tag, fields=fields, context=context)
        return self.c.execute('INSERT INTO rec(file,tag,body,data) VALUES(?,?,?,?)',
                              (file, engine.folded(tag), *engine.serialize(record))).lastrowid

    def find(self, question, fts, **filters):
        return dates.find_candidates(self.c, dict(q=question, **filters), fts)[0]

    def test_one_calendar_date_only(self):
        self.assertTrue(dates.has_topic(['Объем', 'сделок', 'за', '28.12.26']))
        self.assertFalse(dates.has_topic(['за', '28.12.26']))
        expected = ['2026-12-28', '28.12.2026', '28.12.26', '20261228']
        for variant in expected:
            self.assertEqual(dates.date_variants(['Объем сделок за', variant + '?']), expected)
        self.assertIn('29.2.24', dates.date_variants(['29.2.2024']))
        self.assertNotIn('28.12.26', dates.date_variants(['28.12.1926']))
        for query in ('объем сделок', '31.02.26', '29.02.2025', '12.3.4.26',
                      '2026122811', '12328.12.26', '28.12.26 по 29.12.26',
                      'ClientCode=20261228', 'parent:ReportDate=2026-12-28'):
            with self.subTest(q=query):
                self.assertEqual(self.find(query, self.fts), [])

    def test_dates_in_fields_context_and_text(self):
        self.row('TRADE', [('Qty', '1'), ('ReportDate', '2026-12-29')])
        self.row('OTHER', [('Note', 'Совещание 28.12.26')])
        self.row('DEAL', [('Volume', '4'), ('Code', '202612280055')])
        self.row('DEAL', [('Volume', '4'), ('Code', '0128.12.26')])
        weak = self.row('TRADE', [('Note', 'Регистрация')], [('Day', '28.12.26')])
        inherited = self.row('TRADE', [('Qty', '2')], [('ReportDate', '2026-12-28')])
        own = self.row('DEAL', [('Amount', '3'), ('TradeDate', '20261228')])
        note = self.row('TXT', [('Текст', 'Объём сделок 28.12.2026')])
        iso = self.row('TRADE', [('volume', '5'), ('ts', '2026-12-28T15:00:00')])
        for fts in {self.fts, False}:
            for q in ('Объем сделок за 28.12.26', 'объём сделки 20261228', 'Trade volume 2026-12-28'):
                self.assertEqual(self.find(q, fts), [iso, note, own, inherited, weak])
            self.assertEqual(self.find('Тарифы 28.12.26', fts), [])
            self.assertEqual(len(self.find('28.12.26', fts)), 6)

    def test_exact_filters_and_scope(self):
        fields = [('Status', 'A'), ('Код', 'а"б'), ('Qty', '3')]
        context = [('Status', 'B'), ('ReportDate', '2026-12-28')]
        self.row('TRADE', fields, context)
        selected = self.row('TRADE', fields, context, 2)
        self.row('TRADES', fields, context, 2)
        self.row('TRADE', fields, [('Status', 'C'), ('ReportDate', '2026-12-28')], 2)
        q = 'Объем сделок за 28.12.26 parent:Status=B self:Status=A Код="а\\"б"'
        for fts in {self.fts, False}:
            self.assertEqual(self.find(q, fts, file='ОБОРОТЫ_2', tag='trade'), [selected])
            self.assertEqual(self.find(q, fts, root=2, tag='TRADE'), [selected])
            self.assertEqual(self.find(q, fts, root=1, file='ты_2'), [])
            self.assertEqual(self.find(q + ' parent:Status=A', fts), [])

    def test_caps_and_rare_hit_before_recent_rows(self):
        q = {'q': 'Объем сделок за 28.12.26'}
        preferred = self.row('TRADE', [('Volume', '2'), ('Day', '28.12.26')])
        body, blob = engine.serialize(dict(tag='TRADE', fields=[('Day', '28.12.26')], context=[]))
        count = 5000
        self.c.executemany("INSERT INTO rec(file,tag,body,data) VALUES(1,'trade',?,?)",
                           [(body, blob)] * count)
        self.c.commit()
        for fts in {self.fts, False}:
            ids, checked, capped = dates.find_candidates(self.c, q, fts, limit=4, scan_limit=8)
            self.assertEqual((len(ids), len(set(ids)), checked, capped), (4, 4, 8, True))
            if fts:
                self.assertEqual(ids[0], preferred)
        if self.fts:
            # A materialized IN query would scan thousands of rowids before
            # returning the first page. The streaming query can stop early.
            ticks = []
            def guard():
                ticks.append(1)
                return int(len(ticks) > 40)
            self.c.set_progress_handler(guard, 500)
            ids, checked, capped = dates.find_candidates(self.c, {'q':'28.12.26'}, True,
                                                         limit=4, scan_limit=8)
            self.assertEqual((ids, checked, capped),
                             ([count + 1, count, count - 1, count - 2], 8, True))


if __name__ == '__main__':
    unittest.main()
