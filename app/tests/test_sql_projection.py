"""Explicit and automatic selection of every field. Uses only local text."""
import unittest

from sql_projection import all_fields, auto_all_fields


FIELDS = ['Id', 'Name', 'Active', 'Code', 'Phone', 'Address', 'Kind', 'Country']
CAT = {'tables': {'DB.Stores': dict(name='Stores', namespace='DB', fields=dict.fromkeys(FIELDS, ''))}}
VIEW = 'Покажи все активные магазины'
QUERY = 'SELECT ' + ', '.join('[' + f + ']' for f in FIELDS) + ' FROM [DB].[Stores] WHERE [Active] = 1'
STAR = 'SELECT * FROM [DB].[Stores] WHERE [Active] = 1'


class AllFieldsTests(unittest.TestCase):
    def test_long_query_exact_suffix(self):
        before = '-- Таблица магазинов\r\nSELECT TOP (150) '
        after = ("\r\nFROM [DB].[Stores]\r\nWHERE [Active] = 1 AND [Name] <> N'из FROM, ''SELECT''  '"
                 "\r\nORDER BY [Name], [ID] DESC; -- комментарий\r\n")
        cols = ',\r\n    '.join(f'[Column_{i}]' for i in range(150))
        self.assertEqual(all_fields(before + cols + after), before + '*' + after)
        self.assertEqual(all_fields(QUERY), STAR)

    def test_aliases_identifiers_and_pagination(self):
        prefix = '\ufeffselect top (@Limit) /* примечание */ '
        fields = '[а].[Поле]]1], "а"."имя""2", а.[FROM], а.[JOIN]'
        suffix = (' -- оставить\nfrom [my_db].[dbo].[Справочник] AS [а] '
                  'WHERE (а.[ID] IN (1,2,3) OR а.[ID] IS NULL) '
                  'ORDER BY а.[Поле]]1] OFFSET @Start ROWS FETCH NEXT 5 ROWS ONLY;')
        self.assertEqual(all_fields(prefix + fields + suffix), prefix + '*' + suffix)
        self.assertEqual(all_fields('SELECT TOP 15 PERCENT WITH TIES a,b FROM t ORDER BY b'),
                         'SELECT TOP 15 PERCENT WITH TIES * FROM t ORDER BY b')
        self.assertEqual(all_fields('SELECT[t].[A],[dbo].[t].[B]FROM dbo.t'),
                         'SELECT * FROM dbo.t')
        self.assertEqual(all_fields('SELECT a,b FROM T t WHERE t.x BETWEEN 1 AND 2'),
                         'SELECT * FROM T t WHERE t.x BETWEEN 1 AND 2')

    def test_refuse_non_columns(self):
        for fields in ['a AS b, c', 'a b, c', 'x=a, c', '@var, a', 'a, NULL', 'CURRENT_TIMESTAMP',
                       'a, 1', "'text'", "N'текст'", 'a+1', 'a * b', 'x.y, z', 'a, a',
                       'a,[A]', 'MAX(a)', 'COUNT(*)', 'ROW_NUMBER() OVER (ORDER BY a)',
                       'CASE WHEN a=1 THEN a END', '*', 't.*', 'a,', 'a, /* важно */ b',
                       'a, -- не удалять\nb', 'a, (SELECT b FROM other)']:
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, '[а-яА-Я]'):
                all_fields('SELECT ' + fields + ' FROM t')

    def test_unsafe_or_ambiguous(self):
        for sql in ('', 'SELECT', 'SELECT a', 'SELECT a FROM', 'SELECT a INTO dest FROM t',
                    'SELECT DISTINCT id, name FROM t', 'SELECT a FROM t, u',
                    'SELECT t.a FROM t f', 'SELECT a FROM (SELECT a FROM t) t',
                    'SELECT t.a FROM t JOIN x ON t.a=x.a', 'SELECT a FROM t CROSS APPLY f(t.id) b',
                    'WITH c AS (SELECT a FROM t) SELECT a FROM c', 'SELECT a FROM t UNION SELECT a FROM b',
                    'SELECT a FROM t WHERE id IN (SELECT id FROM b)', 'SELECT a FROM t GROUP BY a',
                    'SELECT a FROM t HAVING COUNT(*)>0', 'SELECT TOP (SELECT x FROM n) a FROM t',
                    'SELECT a FROM t; SELECT b FROM t', 'SELECT a FROM t WHERE',
                    'SELECT a FROM t FOR JSON PATH', 'SELECT a FROM t ORDER BY 1',
                    'SELECT a,b FROM t ORDER BY a, 2 DESC', 'SELECT a FROM t ORDER BY (1)',
                    'SELECT a FROM t ORDER BY 1 OFFSET 2 ROWS', "SELECT 'oops FROM t"):
            with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, '[а-яА-Я]'):
                all_fields(sql)


class AutoAllFieldsTests(unittest.TestCase):
    def test_only_complete_set_any_order(self):
        self.assertEqual(auto_all_fields(QUERY, CAT, VIEW), STAR)
        flipped = ', '.join('f.' + f.lower() for f in reversed(FIELDS))
        query = 'SELECT TOP 12 ' + flipped + ' FROM [DB].[Stores] f ORDER BY f.Name'
        for task in (VIEW, 'Покажи все поля Stores', 'Список активных магазинов', 'Show all Stores'):
            with self.subTest(task=task):
                self.assertEqual(auto_all_fields(query, CAT['tables'], task), query.replace(flipped, '*'))

    def test_explicit_requests_and_unknown_intent(self):
        for task in ('', 'Stores', 'Покажи ID и наименование', 'Выведи только Phone',
                     'Покажи название магазина', 'Выведи все поля явно', 'Покажи столбцы',
                     'Перечисли все поля', 'Список полей Stores', 'Выведи все колонки без звездочки',
                     'Покажи все магазины с кодом', 'Покажи все магазины, кроме Name',
                     'Выведи все магазины. Не используй *', 'Show all columns explicitly',
                     'Show only Name', 'Сумма по клиентам', 'Посчитай все строки'):
            with self.subTest(task=task):
                self.assertEqual(auto_all_fields(QUERY, CAT, task), QUERY)

    def test_partial_extra_unverified_or_ambiguous(self):
        dual = {'tables': {**CAT['tables'], 'TDB.Stores': dict(name='Stores', namespace='TDB',
                                                             fields=dict.fromkeys(FIELDS, ''))}}
        for query, cat in [(QUERY, {}), (QUERY, {'tables': {}}), (QUERY, {'tables': {'Stores': None}}),
                           (QUERY.replace('[Id], ', ''), CAT), (QUERY.replace('[Id]', '[Unknown]'), CAT),
                           (QUERY.replace('[Id]', '[Name]'), CAT), (QUERY.replace('[Id]', '[Id] AS [x]'), CAT),
                           (QUERY.replace('[Id]', '[Id], [Other]'), CAT), (QUERY.replace('[DB].', ''), dual),
                           (QUERY.replace('[DB].', '[dbo].'), dual),
                           (QUERY.replace('[Active] =', '[Bad] ='), CAT), (QUERY + ' ORDER BY 1', CAT),
                           (QUERY.replace('[DB].[Stores]', '[Prod].[dbo].[Stores]'), CAT),
                           (QUERY.replace('SELECT', 'SELECT DISTINCT'), CAT), (STAR, CAT),
                           ('SELECT x, y FROM t', {'t': {'fields': {'x': '', 'y': ''}}})]:
            with self.subTest(query=query, cat=cat):
                self.assertEqual(auto_all_fields(query, cat, VIEW), query)


if __name__ == '__main__':
    unittest.main()
