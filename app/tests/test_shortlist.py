"""Exercise partial search on a real XML index, without requiring Ollama."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import engine
import ollama_local as ai
import shortlist

QUESTION = 'Объем сделок за 28.12.26'


class ShortlistTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        folder = base / 'Пример'
        folder.mkdir()
        entries = ''.join(
            f'<Trade CurrencyId="{("CNY" if i == 40 else "RUB")}" Volume="{i}"/>'
            for i in range(75))
        (folder / 'Биржа.xml').write_text(
            '<Report ReportDate="2026-12-28">' + entries + '</Report>', encoding='utf-8')
        (folder / 'Другой.xml').write_text(
            '<Report ReportDate="2026-12-29"><Trade CurrencyId="JPY" Volume="100"/></Report>',
            encoding='utf-8')
        self.index = engine.Index(base / 'idx.sqlite')
        self.index.start('scan', dict(path=str(folder)))
        self.assertTrue(self.index.mutex.acquire(timeout=8))
        self.index.mutex.release()
        self.assertFalse(self.index.job.get('error'))
        self.assertFalse(self.index.job['errors'])

    def collect(self, q=QUESTION, **kwargs):
        with patch.object(ai, '_call', side_effect=AssertionError('unexpected model call')):
            return shortlist.collect(self.index, dict(mode='semantic', q=q, **kwargs))

    def test_preview_includes_volume_and_date(self):
        result = self.collect()
        self.assertEqual(result['total'], 60)
        self.assertTrue(result['capped'] and result['has_topic'])
        self.assertEqual(result['kind'], 'По дате')
        self.assertEqual(result['question'], QUESTION)
        self.assertEqual({row['name'] for row in result['pool']}, {'Биржа.xml'})
        self.assertEqual([x[0] for x in result['hits'][0]['pairs'][:2]], ['Volume', 'ReportDate'])
        right = shortlist.page(result, engine.PAGE)
        self.assertEqual(result['hits'] + right['hits'], result['pool'])
        self.assertEqual(shortlist.page(right, -engine.PAGE), result)

    def test_filters_and_local_word_search(self):
        for use_fts in {self.index.fts, False}:
            self.index.fts = use_fts
            self.assertEqual(self.collect('сделки 20261228 self:CurrencyId=CNY')['total'], 1)
            self.assertEqual(self.collect('сделки 20261228 self:CurrencyId=JPY')['total'], 0)
            self.assertEqual(self.collect('CurrencyId=CNY')['total'], 1)
            self.assertEqual(self.collect('CNY', file='другой')['total'], 0)
            self.assertEqual(self.collect('Где CNY')['total'], 1)
            self.assertEqual(self.collect('Тарифы 28.12.26')['total'], 0)
            day = self.collect('2026-12-28', tag='trade')
            self.assertEqual(day['total'], 60)
            self.assertFalse(day['has_topic'])
        with self.assertRaises(ValueError):
            self.collect('')

    def test_temporary_ranking_is_batched_and_stable(self):
        before = self.collect()
        def fake(texts, model):
            self.assertEqual(model, 'bge-m3:latest')
            self.assertLessEqual(len(texts), 4)
            return [[1., 0.] if text == QUESTION or 'CNY' in text else [0., 1.] for text in texts]
        with patch.object(ai, 'embed', side_effect=fake) as mock:
            after = shortlist.rerank(self.index, before, 'bge-m3:latest', threading.Event())
            self.assertEqual(mock.call_count, 16)
        best = after['hits'][0]
        self.assertIn(('CurrencyId', 'CNY'), [tuple(x) for x in self.index.detail(best['id'])['fields']])
        self.assertNotEqual(before['hits'][0], best)
        self.assertEqual(after['pool'][1:], [r for r in before['pool'] if r != best])
        self.assertFalse(before['rank_model'])
        self.assertEqual(self.index.status()['vectors'], 0)

    def test_cancel_or_failed_ranking_keeps_preview(self):
        before = self.collect()
        stop = threading.Event()
        def trigger(texts, model):
            stop.set()
            return [[1., 0.]]
        with patch.object(ai, 'embed', side_effect=trigger) as mock:
            with self.assertRaises(engine.Cancelled):
                shortlist.rerank(self.index, before, 'bge-m3:latest', stop)
            self.assertEqual(mock.call_count, 1)
        stop.clear()
        with patch.object(ai, 'embed', side_effect=ai.OllamaError('HTTP 500')):
            with self.assertRaises(ai.OllamaError):
                shortlist.rerank(self.index, before, 'bge-m3:latest', stop)
        self.assertEqual(before, self.collect())
        self.assertEqual(self.index.status()['vectors'], 0)


if __name__ == '__main__':
    unittest.main()
