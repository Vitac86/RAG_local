import unittest

from sql_check import check_sql


def table(name, fields, ns='DB'):
    return dict(name=name, namespace=ns, fields=dict.fromkeys(fields, ''),
                description='', refs={}, keys=[], source='test')


TABLES = {
    'DB.Accounts': table('Accounts', ['ID', 'AccountCode', 'ClientFirm_ID', 'DateStart', 'Balance']),
    'DB.Firms': table('Firms', ['ID', 'Name', 'Enabled']),
    'TDB.Firms': table('Firms', ['ID', 'Name', 'AID'], 'TDB'),
    'dbo.Сделки': table('Сделки', ['Номер', 'Сумма сделки', 'П]оле', 'фи"рма', 'Delete'], 'dbo'),
}


class SqlCheckTests(unittest.TestCase):
    def ok(self, sql, *used, warnings=False):
        result = check_sql(sql, TABLES)
        self.assertFalse(result['blocked'], result)
        self.assertEqual([], result['errors'])
        self.assertEqual(bool(result['warnings']), warnings, result)
        self.assertEqual(set(used), set(result['used']))
        return result

    def invalid(self, sql, *errors):
        result = check_sql(sql, TABLES)
        self.assertFalse(result['blocked'], result)
        self.assertTrue(result['errors'], result)
        for fragment in errors:
            self.assertIn(fragment.lower(), ' '.join(result['errors']).lower())

    def blocked(self, *cases):
        for sql in cases:
            with self.subTest(sql=sql):
                result = check_sql(sql, TABLES)
                self.assertTrue(result['blocked'], result)
                self.assertTrue(result['errors'])

    def test_names_and_namespaces(self):
        self.ok('SELECT [AccountCode], ID FROM [dbo].[accounts]', 'DB.Accounts')
        self.ok('SELECT dbo.Accounts.ID FROM dbo.Accounts', 'DB.Accounts')
        self.ok('SELECT [a].* FROM [DB].[dbo].[Accounts] AS [a]', 'DB.Accounts')
        self.ok('SELECT ID FROM [my_db].[dbo].[Accounts]', 'DB.Accounts', warnings=True)
        self.ok('SELECT ID FROM [my_db]..[Accounts]', 'DB.Accounts', warnings=True)
        self.ok('SELECT Id FROM Firms', 'DB.Firms', 'TDB.Firms', warnings=True)
        self.ok('SELECT f.AID FROM TDB.Firms f', 'TDB.Firms')
        self.invalid('SELECT f.AID FROM DB.Firms f', 'aid')
        self.invalid('SELECT * FROM DB.Acccounts', 'Acccounts')
        self.invalid('SELECT * FROM Missing.Accounts', 'Missing.Accounts')

    def test_database_from_ssms(self):
        tables = {'dbo.Clients': dict(table('Clients', ['ClientId', 'ClientCode'], 'dbo'), database='Demo'),
                  'dbo.Orders': dict(table('Orders', ['ClientId', 'OrderId', 'CreatedAt', 'Amount'], 'dbo'),
                                     database='Demo')}
        sql = ('SELECT c.ClientCode, COUNT(o.OrderId) AS n, COALESCE(SUM(o.Amount), 0) AS total '
               'FROM Demo.dbo.Clients c LEFT JOIN [Demo].[dbo].[Orders] o ON c.ClientId = o.ClientId '
               "AND o.CreatedAt >= '20260101' AND o.CreatedAt < '20260201' "
               'GROUP BY c.ClientCode ORDER BY total DESC')
        self.assertEqual(check_sql(sql, tables),
                         dict(errors=[], warnings=[], used=['dbo.Clients', 'dbo.Orders'], blocked=False))
        guessed = check_sql(sql.replace('Demo', 'Other'), tables)
        self.assertIn('Other', ' '.join(guessed['warnings']))

    def test_escaped_names_and_literals(self):
        self.ok('SELECT [С].[Номер], С.[Сумма сделки], [П]]оле], "фи""рма", [Delete] '
                'FROM "dbo"."Сделки" AS [С]', 'dbo.Сделки')
        self.ok("SELECT N'строка, ''DROP TABLE''; -- /**/ UPDATE EXEC GO' AS [INTO], "
                "'Д''Артаньян' AS [ALTER]; -- SELECT")
        self.ok('/* a /* DROP */ b */ SELECT 1 [UPDATE] -- text\r\n;')
        self.ok("SELECT 'EXEC SELECT INTO' AS [OPENQUERY]")
        self.invalid('SELECT [Лишнее поле] FROM Сделки', 'Лишнее поле')

    def test_aliases_joins_and_clauses(self):
        self.ok('SELECT TOP (15) a.ID, f.Name AS [Фирма], SUM(a.Balance) AS total '
                'FROM dbo.Accounts AS a LEFT JOIN DB.Firms f ON f.ID = a.ClientFirm_ID '
                'WHERE a.Balance > 0 GROUP BY a.ID, f.Name HAVING COUNT(*) > 1 '
                'ORDER BY total DESC, [Фирма]', 'DB.Accounts', 'DB.Firms')
        self.ok('SELECT a.AccountCode name, b.ID FROM Accounts a, Accounts b '
                'WHERE a.ID <> b.ID ORDER BY name', 'DB.Accounts')
        self.invalid('SELECT ID FROM Accounts a JOIN DB.Firms f ON f.ID = a.ClientFirm_ID', 'неоднозначно')
        self.invalid('SELECT x.ID, a.Bad FROM Accounts a JOIN DB.Firms f ON f.Mistake=a.ID '
                     'WHERE Wrong = 10 ORDER BY Other', 'x', 'Bad', 'Mistake', 'Wrong', 'Other')
        self.invalid('SELECT a.ID FROM Accounts a JOIN DB.Firms a ON a.ID=a.ID', 'повторно')
        self.invalid('SELECT a.ID, COUNT(*) FROM Accounts a GROUP BY a.Mistake', 'Mistake')
        self.invalid('SELECT a.ID AS x FROM Accounts a WHERE x = 123', 'x')

    def test_ctes_and_nested_scopes(self):
        self.ok(';WITH r AS (SELECT a.ID, a.AccountCode AS num FROM Accounts a), '
                's([Код], [Номер]) AS (SELECT r.ID, r.num FROM r) '
                'SELECT s.[Код] FROM s WHERE [Номер] IS NOT NULL', 'DB.Accounts')
        self.ok('WITH t AS (SELECT a.* FROM DB.Accounts a) SELECT AccountCode FROM t', 'DB.Accounts')
        self.ok('WITH t AS (SELECT ID, COUNT(*) AS n FROM Accounts GROUP BY ID) '
                'SELECT t.n FROM t', 'DB.Accounts')
        self.ok('SELECT a.ID, (SELECT MAX(f.ID) FROM DB.Firms f WHERE f.ID=a.ClientFirm_ID) AS n '
                'FROM Accounts a WHERE EXISTS (SELECT 1 FROM DB.Firms f WHERE f.ID=a.ClientFirm_ID)',
                'DB.Accounts', 'DB.Firms')
        self.ok('SELECT a.ID FROM (SELECT ID FROM Accounts) a UNION ALL SELECT ID FROM DB.Firms',
                'DB.Accounts', 'DB.Firms')
        self.invalid('WITH c AS (SELECT Bad FROM Accounts) SELECT c.NotHere FROM c', 'Bad', 'NotHere')
        self.invalid('SELECT c.AccountCode FROM (SELECT ID FROM Accounts) c', 'AccountCode')
        self.invalid('SELECT a.ID FROM Accounts a WHERE a.ID IN (SELECT Bad FROM DB.Firms)', 'Bad')

    def test_expressions(self):
        self.ok('SELECT 1, 1.00, 5.1E-4, 0x11, GETDATE(), CURRENT_TIMESTAMP')
        self.ok("SELECT ISNULL(CAST(a.ID AS nvarchar(20)), N'нет') AS code, "
                "CASE WHEN a.Balance IS NULL THEN 0 ELSE a.Balance END balance, "
                'CONVERT(date, a.DateStart, 112) AS d, DATEADD(day, 2, a.DateStart) AS nextDay, '
                'ROW_NUMBER() OVER (PARTITION BY a.ClientFirm_ID ORDER BY a.ID DESC) AS rn '
                'FROM Accounts a', 'DB.Accounts')
        self.ok('SELECT total = SUM(a.Balance * 2) FROM Accounts a WITH (NOLOCK) '
                'WHERE a.ID = @Parameter', 'DB.Accounts', warnings=True)
        self.invalid('SELECT SUM(COALESCE(a.Bad, 0)) FROM Accounts a', 'Bad')
        self.invalid('SELECT a.ID FROM Accounts a WHERE Missing IN (1,2,3)', 'Missing')
        self.invalid('SELECT a.ID FROM Accounts a ORDER BY Missing DESC', 'Missing')
        self.invalid('SELECT * FROM')
        self.invalid('SELECT FROM Accounts')
        self.invalid('SELECT 1 FROM Accounts FROM')

    def test_unsafe_statements(self):
        self.blocked('', '-- just a comment', 'USE DB', 'DECLARE @x int', 'UPDATE Accounts SET ID=0',
                     'DELETE Accounts', 'INSERT INTO Accounts VALUES (1)', 'SELECT * INTO #t FROM Accounts',
                     'WITH a AS (SELECT 1 x) DELETE FROM a', 'WITH a AS (SELECT 1 x)',
                     'EXEC dbo.RunMe', 'SELECT 1; DROP TABLE Accounts;', 'SELECT 1 SELECT 2',
                     'SELECT 1; SELECT 2;', 'SELECT 1\nGO\nSELECT 2', 'SELECT 1\nEXECUTE foo',
                     'SELECT 1 /* harmless */; -- note\rDELETE FROM Accounts',
                     'SELECT NEXT /*hi*/ VALUE FOR seq', 'SELECT @id = ID FROM Accounts',
                     'SELECT @sum += Balance FROM Accounts',
                     'SELECT * FROM dbo.Accounts WITH (UPDLOCK)', 'SELECT 1; EXEC sp_executesql N\'x\'',
                     'SELECT /* unclosed', 'SELECT [name', 'SELECT "id', "SELECT 'abc", 'SELECT (1',
                     'SELECT 1)', 'SELECT (1;2)', 'SELECT ' + '(' * 200 + '1' + ')' * 200)

    def test_external_access(self):
        self.blocked("SELECT * FROM OPENROWSET(BULK 'f.txt', SINGLE_CLOB) r",
                     "SELECT * FROM OpenQuery(server1, 'SELECT 1')",
                     "SELECT * FROM OPENDATASOURCE('provider','string').db.dbo.T",
                     "SELECT * FROM sys.[fn_get_audit_file]('file', DEFAULT, DEFAULT)",
                     "SELECT * FROM [server].[db].[dbo].[Accounts]",
                     "SELECT * FROM server...Accounts", "SELECT * FROM server...Accounts()",
                     "SELECT * FROM Accounts a CROSS APPLY [s].[d].[dbo].[GetStuff](a.ID) x",
                     "SELECT * FROM Accounts WHERE EXISTS (SELECT 1 FROM [srv].db.dbo.Accounts)",
                     "SELECT * FROM [xp_dirtree]('path')", "SELECT 1\n:r next.sql")


if __name__ == '__main__':
    unittest.main()
