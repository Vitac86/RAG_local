"""Offline tests with invented schema fragments; no server, credentials or model."""
from pathlib import Path
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sql_schema
from sql_schema import parse_folder


class SchemaImport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, path, value, encoding='utf-8-sig'):
        f = self.root / path
        f.parent.mkdir(exist_ok=True, parents=True)
        f.write_text(value, encoding=encoding)
        return f

    def test_text_two_databases_duplicates_constants(self):
        heading = 'БД backQORT · db.html · Таблица Accounts – физические счета\n'
        body = (heading + 'Key fields: Code, Class.\nПоле Code · Код · Тип VARCHAR (30)\n\n' +
                heading + 'Поле Class · Вид · Тип int · Ссылка CLASS\n'
                'Поле Asset_ID · Актив · Тип ROW_ID · Ссылка ASSETS.ID\n')
        self.write('db_Tables.txt', body)
        self.write('copy/DB.txt', body)
        self.write('other/tdb_Tables.txt',
                   'ПБД бэк-офиса · tdb.html · Таблица Accounts – счета\n'
                   'Поле AID · Ключ · Тип BIGINT IDENTITY (1, 1)\n'
                   'Поле Asset_ShortName · Значение DB.Assets.ShortName. · Тип VARCHAR (48)')
        constants = 'БД backQORT · db.html · Константы CLASS – вид\nИмя CLASS_A · Значение 2'
        self.write('db_Constants.txt', constants)
        self.write('const_copy.txt', constants)
        cat = parse_folder(self.root)
        self.assertEqual(cat['warnings'], [])
        self.assertEqual(set(cat['tables']), {'DB.Accounts', 'TDB.Accounts'})
        db = cat['tables']['DB.Accounts']
        self.assertEqual(db['keys'], ['Code', 'Class'])
        self.assertEqual(db['refs'], {'Asset_ID': 'ASSETS.ID'})
        self.assertEqual(db['description'], 'физические счета')
        self.assertIn('VARCHAR', db['fields']['Code'])
        other = cat['tables']['TDB.Accounts']
        self.assertIn('AID', other['fields'])
        self.assertNotIn('AID', db['fields'])
        self.assertFalse(other['refs'])
        self.assertEqual(other['source'], 'other/tdb_Tables.txt')
        self.assertEqual(len(cat['docs']), 1)

    def test_html_1251_tdb_and_db(self):
        table = '''<H3 id="FIRMS">Firms&nbsp –организации</H3>
            <b>Key fields:</b> Code.<br><table>
            <tr><th>Field</th><th>Description</th><th>Description(eng.)</th>
            <th>Type</th><th>Reference</th></tr>
            <tr><td>Code</td><td>Код</td><td>Code</td><td>int</td>
            <td><a href="#ACCOUNTS">ACCOUNTS.ID</a></td></tr>
            <tr><td>AC_Const</td><td>Категория AC</td><td></td><td>int</td>
            <td><a href="#AC">AC</a></td></tr></table>
            <H3 id="AC">AC&nbsp - Категории</H3>
            <table><tr><th>Name</th><th>Description</th><th>Value</th></tr>
            <tr><td>AC_Z</td><td>Общая</td><td>1</td></tr></table>'''
        self.write('db(1).html', table, 'cp1251')
        self.write('exchange.html', '<h1>Структура ПБД (бэк-офис)</h1>' + table, 'cp1251')
        cat = parse_folder(self.root)
        self.assertEqual(set(cat['tables']), {'DB.Firms', 'TDB.Firms'})
        db = cat['tables']['DB.Firms']
        self.assertEqual(db['keys'], ['Code'])
        self.assertEqual(db['refs'], {'Code': 'ACCOUNTS.ID'})
        self.assertIn('Ссылка AC', db['fields']['AC_Const'])
        self.assertEqual(db['description'], 'организации')
        self.assertEqual(len(cat['docs']), 2)
        self.assertTrue(all('AC_Z' in d['text'] for d in cat['docs']))

    def test_ddl_keys_and_references(self):
        self.write('tables.sql', '''
            -- CREATE TABLE dbo.Fake (Fake bit);
            /* CREATE TABLE Other (i int); */
            CREATE TABLE [dbo].[Clients]([Id] INT PRIMARY KEY, [Title] nvarchar(250));
            GO
            CREATE TABLE [dbo].[Orders] (
              [Id] int IDENTITY(1,1) NOT NULL,
              ClientId int NOT NULL REFERENCES [dbo].[Clients]([Id]),
              [Value] decimal(18, 4) DEFAULT ((0)),
              [Note] nvarchar(100) DEFAULT N'created, CREATE TABLE Another (x int)''s',
              CONSTRAINT PK_Ord PRIMARY KEY CLUSTERED ([Id] ASC, [ClientId] DESC)
            );
            CREATE TABLE Items (OrderId int, OwnerId int, OtherId int,
              CONSTRAINT FK_Ord FOREIGN KEY (OrderId, OwnerId) REFERENCES dbo.Orders(Id, ClientId));
        ''', 'utf-16')
        self.write('alter.sql', '''
            ALTER TABLE [Items] WITH CHECK ADD CONSTRAINT [FK_C]
              FOREIGN KEY ([OtherId]) REFERENCES [dbo].[Clients] ([Id])
            GO
        ''')
        cat = parse_folder(self.root)
        self.assertEqual(cat['warnings'], [])
        self.assertEqual(set(cat['tables']), {'dbo.Clients', 'dbo.Orders', 'Items'})
        orders = cat['tables']['dbo.Orders']
        self.assertEqual(orders['keys'], ['Id', 'ClientId'])
        self.assertEqual(orders['refs'], {'ClientId': 'dbo.Clients.Id'})
        self.assertEqual(set(orders['fields']), {'Id', 'ClientId', 'Value', 'Note'})
        self.assertIn('decimal', orders['fields']['Value'])
        self.assertEqual(cat['tables']['Items']['refs'],
                         dict(OrderId='dbo.Orders.Id', OwnerId='dbo.Orders.ClientId', OtherId='dbo.Clients.Id'))

    def test_csv_and_ssms(self):
        self.write('ru.csv', 'Таблица;Поле;Тип;Описание;Ключ;Ссылка\nПлатежи;ИД;int;"Ид; номер";да;\n'
                   'Платежи;Счет;int;Счёт;;Баланс.ИД', 'cp1251')
        from sql_metadata import EXAMPLE, parse_metadata
        self.write('ssms.txt', EXAMPLE)
        cat = parse_folder(self.root)
        self.assertEqual(cat['warnings'], [])
        self.assertEqual(cat['tables']['Платежи']['keys'], ['ИД'])
        self.assertEqual(cat['tables']['Платежи']['refs'], {'Счет': 'Баланс.ИД'})
        for name, table in parse_metadata(EXAMPLE, source='ssms.txt')['tables'].items():
            self.assertEqual(cat['tables'][name], table)

    def test_notes_html_and_markdown(self):
        self.write('readme.md', '## Таблица crm.Clients — Клиенты\n| Поле | Тип |\n|---|---|\n| ID | INT |\n'
                   'Поле Code — nvarchar(14)\n\nОстатки считаются отдельно.')
        self.write('page.html', '<script>hidden</script><p>Описание инструмента</p>')
        cat = parse_folder(self.root)
        self.assertEqual(set(cat['tables']['crm.Clients']['fields']), {'ID', 'Code'})
        docs = '\n'.join(d['text'] for d in cat['docs'])
        self.assertIn('Остатки', docs)
        self.assertIn('Описание инструмента', docs)
        self.assertNotIn('hidden', docs)

    def test_bad_file_does_not_block_others(self):
        self.write('hello.txt', 'Таблица Products: каталог\nПоле Price · decimal(18, 2)')
        (self.root / 'binary.txt').write_bytes(b'x\x00y\x00')
        self.write('not_doc.exe', 'excluded')
        cat = parse_folder(self.root)
        self.assertIn('Products', cat['tables'])
        self.assertTrue(cat['warnings'])
        self.assertTrue(all('excluded' not in d['text'] for d in cat['docs']))
        cancel = threading.Event()
        cancel.set()
        self.assertFalse(parse_folder(self.root, cancel)['tables'])
        with patch.object(sql_schema, '_MAX_BYTES', 1):
            limited = parse_folder(self.root)
        self.assertTrue(limited['warnings'])
        self.assertFalse(limited['tables'])

    def test_no_symlink_following(self):
        path = self.write('outside/db.sql', 'CREATE TABLE Hidden (ID int);')
        self.write('inside/ok.sql', 'CREATE TABLE Visible (ID int);')
        try:
            os.symlink(path, self.root / 'inside' / 'link.sql')
            os.symlink(path.parent, self.root / 'inside' / 'linked', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('No local symlink support')
        cat = parse_folder(self.root / 'inside')
        self.assertEqual(set(cat['tables']), {'Visible'})
        with self.assertRaises(ValueError):
            parse_folder(self.root / 'inside' / 'linked')


if __name__ == '__main__':
    unittest.main()
