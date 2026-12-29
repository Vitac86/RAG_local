"""Local SQL notebook isolation and persistence with an ephemeral database."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sql_notebook import Notebook, scope_id


class NotebookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'nested' / 'book.sqlite'
        self.book = Notebook(self.path)

    def test_identity(self):
        c = {'tables': {'dbo.T': {'database': 'One', 'namespace': 'dbo', 'source': 'Результат SSMS',
                                  'keys': ['a', 'b'], 'fields': {'a': 'int', 'b': 'date'}},
                        'dbo.U': {'fields': {'x': 'int'}}},
             'docs': [{'source': '1.md', 'text': 'One'}, {'source': '2.md', 'text': 'Two'}]}
        digest = scope_id(c)
        reordered = deepcopy(c)
        reordered['tables'] = dict(reversed(reordered['tables'].items()))
        row = reordered['tables']['dbo.T']
        row.update(fields={'b': 'date', 'a': 'int'}, keys=['b', 'a'])
        reordered['docs'].reverse()
        reordered['warnings'] = ['outside identity']
        self.assertEqual(scope_id(reordered), digest)
        self.assertNotEqual(scope_id(c, 'DB'), scope_id(c, 'TDB'))
        self.assertNotEqual(scope_id(dict(c, origin='first')), scope_id(dict(c, origin='second')))
        for key, new in [('database', 'Two'), ('source', 'Учебная схема'),
                         ('fields', {'a': 'int'}), ('refs', {'a': 'U.x'})]:
            other = deepcopy(c)
            other['tables']['dbo.T'][key] = new
            self.assertNotEqual(scope_id(other), digest)
        self.assertNotEqual(scope_id({'docs':c['docs']}), scope_id({'docs':c['docs'][:1]}))

    def test_examples_terms_and_scoped_edits(self):
        id1 = self.book.save_item('example', 'a', 'Клиент', '', 'SELECT Code FROM dbo.Clients')
        id2 = self.book.save_item('term', 'a', 'Клиент', 'Контрагент')
        self.assertTrue(self.path.is_file())
        db = Notebook(self.path)
        self.assertEqual(db.items('example', 'b'), [])
        self.assertEqual([r['id'] for r in db.items('term','a')], [id2])
        for kind, scope in [('example','b'),('term','a')]:
            with self.assertRaises(ValueError):
                db.save_item(kind, scope, 'Другой', 'описание', 'SELECT 42', id1)
            db.delete_item(kind, scope, id1)
        self.assertEqual(db.items('example','a')[0]['title'], 'Клиент')
        self.assertEqual(db.save_item('example','a','Правка','Пример','SELECT 1;',id1), id1)
        actual = db.items('example','a')
        self.assertEqual(len(actual), 1)
        self.assertEqual(set(actual[0]), {'id','title','description','sql','updated'})
        self.assertEqual(actual[0]['sql'], 'SELECT 1;')
        db.delete_item('example','a',id1)
        self.assertFalse(db.items('example','a'))
        self.assertGreater(db.save_item('term','a','Ещё','Слово'), id1)

    def test_library_validation(self):
        for args in [('unknown','a','T','D'), ('term','a','  ','D'), ('term','a','T','\n'),
                     ('example','a','T','', ' '), ('example','a','T','','DELETE FROM X'),
                     ('example','a','T','','SELECT 1; SELECT 2;')]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.book.save_item(*args)
        self.book.save_item('example', 'a', 'CTE', '', 'WITH q AS (SELECT 1 AS id) SELECT id FROM q')
        self.assertEqual(len(self.book.items('example','a')), 1)

    def test_history_order_and_scoped_delete(self):
        db = self.book
        db.save_item('term','a','Актив','Определение')
        with patch('sql_notebook.time.time_ns', return_value=1234567890000000000):
            first = db.append('a','dialog','Запрос с кавычкой «А»', 'SELECT 1;', 'Правило')
            second = db.append('a','other','Вопрос', '', 'Уточнить?', 'question')
            third = db.append('a','dialog','Замена', 'SELECT 2;', kind='revision')
            db.append('b','dialog','Скрытая запись', 'SELECT 9;')
        self.assertEqual([r['id'] for r in db.history('a')], [first,second,third])
        self.assertEqual([r['id'] for r in db.history('a','dialog')], [first,third])
        row = db.history('a','dialog')[0]
        self.assertEqual(set(row), {'id','dialog_id','task','sql','explanation','kind','updated'})
        self.assertEqual(row['kind'], 'answer')
        db.delete_dialog('a','dialog')
        self.assertEqual([r['id'] for r in db.history('a')], [second])
        db.clear_history('a')
        self.assertEqual(db.history('a'), [])
        self.assertEqual(len(db.history('b','dialog')), 1)
        self.assertEqual(len(db.items('term','a')), 1)

    def test_scope_only_stores_fingerprint(self):
        text = 'PRIVATE DOCUMENT THAT IS NOT AN ARCHIVE ENTRY'
        scope = scope_id({'docs':[{'source':'secret.md', 'text':text}]})
        self.book.append(scope, 'one', "Уточнить 'что'?", '', "Не хватает данных.", 'question')
        self.assertNotIn(text.encode(), self.path.read_bytes())
        self.assertNotIn(b'secret.md', self.path.read_bytes())


if __name__ == '__main__':
    unittest.main()
