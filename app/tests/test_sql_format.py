import unittest

from sql_format import diff_rows, format_sql


class SqlFormatTests(unittest.TestCase):
    def formatted(self, source, expected):
        result = format_sql(source)
        self.assertEqual(result, expected)
        self.assertEqual(format_sql(result), result)

    def test_aggregate_join_and_order(self):
        self.formatted(
            'SELECT DISTINCT TOP(12) a.ID,SUM(b.Amount) AS total FROM dbo.Accounts a '
            'LEFT OUTER JOIN dbo.Orders b ON b.ClientId=a.ID AND b.Amount>0 '
            'WHERE a.ID BETWEEN 5 AND 10 AND a.Status<>0 OR a.Status IS NULL '
            'GROUP BY a.ID HAVING COUNT(*)>0 ORDER BY total DESC OFFSET 10 ROWS '
            'FETCH NEXT 20 ROWS ONLY;',
            """SELECT DISTINCT TOP (12)
    a.ID,
    SUM(b.Amount) AS total
FROM dbo.Accounts a
LEFT OUTER JOIN dbo.Orders b
    ON b.ClientId = a.ID
        AND b.Amount > 0
WHERE a.ID BETWEEN 5 AND 10
    AND a.Status <> 0
    OR a.Status IS NULL
GROUP BY a.ID
HAVING COUNT(*) > 0
ORDER BY total DESC
OFFSET 10 ROWS
FETCH NEXT 20 ROWS ONLY;""")

    def test_top_window_and_function_arguments(self):
        self.formatted(
            'SELECT TOP 10 PERCENT WITH TIES a.*,COALESCE(a.X,-1) AS val,'
            'ROW_NUMBER() OVER(PARTITION BY a.ID,a.Y ORDER BY a.Z) AS nr '
            'FROM dbo.t AS a ORDER BY a.X',
            """SELECT TOP 10 PERCENT WITH TIES
    a.*,
    COALESCE(a.X, -1) AS val,
    ROW_NUMBER() OVER (PARTITION BY a.ID, a.Y ORDER BY a.Z) AS nr
FROM dbo.t AS a
ORDER BY a.X""")
        self.formatted('select top(1) t.Code from [MyDb]..Orders t',
                       'select top (1) t.Code\nfrom [MyDb]..Orders t')

    def test_cte_and_subqueries(self):
        self.formatted(
            ';WITH x AS(SELECT ID,Code FROM t),y AS(SELECT * FROM x) '
            'SELECT * FROM y WHERE y.ID IN(SELECT ID FROM t2 WHERE Enabled=1) '
            'UNION ALL SELECT * FROM x',
            """;WITH x AS (
    SELECT
        ID,
        Code
    FROM t
),
y AS (
    SELECT *
    FROM x
)
SELECT *
FROM y
WHERE y.ID IN (
    SELECT ID
    FROM t2
    WHERE Enabled = 1
)
UNION ALL
SELECT *
FROM x""")

    def test_comments_and_escaped_strings(self):
        self.formatted(
            """-- Вводная
SELECT a,-- не скрыть поле b
b, N'UPDATE; -- ''FROM'' /* */' AS [П]]оле] FROM "T""A" /* hi /* inner */ */ WHERE x=1 -- hi
AND y=2;""",
            """-- Вводная
SELECT
    a, -- не скрыть поле b
    b,
    N'UPDATE; -- ''FROM'' /* */' AS [П]]оле]
FROM "T""A" /* hi /* inner */ */
WHERE x = 1 -- hi
    AND y = 2;""")
        literal = "N'  первая  \r\n  вторая, (SELECT)  '"
        self.formatted('SELECT ' + literal + ' AS [FROM]', 'SELECT ' + literal + ' AS [FROM]')

    def test_expressions_and_numbers(self):
        self.formatted('SELECT $12.50 AS Price', 'SELECT $12.50 AS Price')
        self.formatted(
            'SELECT 1.1e-3,0x00Af,COALESCE(NULLIF(t.x,0),-1),'
            'CASE WHEN x>=0 AND y!=.5 THEN x- -1 ELSE -5 END FROM t',
            """SELECT
    1.1e-3,
    0x00Af,
    COALESCE(NULLIF(t.x, 0), -1),
    CASE WHEN x >= 0 AND y != .5 THEN x - -1 ELSE -5 END
FROM t""")

    def test_guard(self):
        for sql in ('', ' ', 'DELETE FROM T', 'SELECT 1; SELECT 2', 'SELECT 1 INTO #a',
                    'SELECT 1; DROP TABLE T', 'EXEC proc', 'SELECT * FROM server.db.dbo.t',
                    "SELECT * FROM OPENQUERY(s, 'SELECT 1')", "SELECT 'missing", 'SELECT (1',
                    'SELECT /* broken', 'SELECT [field', 'SELECT 1 -- harmless\nGO'):
            with self.subTest(sql=sql), self.assertRaisesRegex(ValueError, '[а-яА-Я]'):
                format_sql(sql)


class SqlDiffTests(unittest.TestCase):
    def test_all_rows_including_empty(self):
        self.assertEqual(diff_rows('A\r\nold 1\r\nold 2\r\n\r\nC', 'A\nnew\n\nC\nD'),
                         [(' ', 'A'), ('-', 'old 1'), ('-', 'old 2'), ('+', 'new'),
                          (' ', ''), (' ', 'C'), ('+', 'D')])
        self.assertEqual(diff_rows('', ''), [])
        self.assertEqual(diff_rows('', 'a\nb'), [('+', 'a'), ('+', 'b')])
        self.assertEqual(diff_rows('x\n\n', ''), [('-', 'x'), ('-', '')])
        self.assertEqual(diff_rows('  a\nb', '  a\nb'), [(' ', '  a'), (' ', 'b')])

    def test_long_unchanged_context_and_duplicates(self):
        old = ('a\n' * 25) + 'old\n' + ('b\n' * 25)
        new = old.replace('old', 'new')
        self.assertEqual(diff_rows(old, new),
                         [(' ', 'a')] * 25 + [('-', 'old'), ('+', 'new')] + [(' ', 'b')] * 25)


if __name__ == '__main__':
    unittest.main()
