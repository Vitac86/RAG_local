import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import code_reader as code


class CodeReaderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def records(self, name, text, encoding='utf-8'):
        path = self.base / name
        path.write_bytes(text if isinstance(text, bytes) else text.encode(encoding))
        return list(code.iter_code(path))

    def test_extensions_and_unknown(self):
        self.assertTrue({'.py', '.cs', '.js', '.ts', '.sql', '.json', '.yaml', '.ini',
                         '.rtf', '.html', '.cpp', '.ps1'} <= code.EXTENSIONS)
        self.assertTrue(code.EXTENSIONS.isdisjoint(
            {'.xml', '.zip', '.docx', '.txt', '.log', '.md', '.csv', '.tsv'}))
        for name, tag in [('Скрипт.CS', 'CS'), ('Makefile', 'TEXT'),
                          ('Dockerfile', 'TEXT'), ('файл.xyz', 'XYZ')]:
            row, = self.records(name, '\n\nПервая\n\nЧетвёртая\n')
            self.assertEqual(row['tag'], tag)
            self.assertEqual(row['path'], 'Строки 3–5')
            self.assertEqual(row['line'], 3)
            self.assertEqual(row['fields'], [['Текст', 'Первая\n\nЧетвёртая']])
            self.assertEqual(row['raw'], row['fields'][0][1])
        self.assertEqual(self.records('empty.js', ' \n\t\n'), [])

    def test_encodings_and_line_numbers(self):
        text = '\r\n' * 3 + 'Код = "00125"\r\n# Платёж\rконец'
        for enc in ['utf-8', 'utf-8-sig', 'utf-16', 'utf-16-le', 'utf-16-be', 'utf-32', 'cp1251']:
            with self.subTest(encoding=enc):
                row, = self.records('test.py', text, enc)
                self.assertEqual(row['line'], 4)
                self.assertEqual(row['path'], 'Строки 4–6')
                self.assertEqual(row['raw'], 'Код = "00125"\n# Платёж\nконец')
        with patch.object(code, '_READ', 19):
            rows = self.records('тест.cfg', 'x\r\n' * 20 + 'Привет', 'cp1251')
            self.assertIn('Привет', rows[-1]['raw'])
            rows = self.records('тест.ini', 'x' * 18 + 'ёж\nпроверка', 'utf-8')
            self.assertIn('ёж\nпроверка', rows[-1]['raw'])
            rows = self.records('тест.ini', 'x' * 18 + 'Договор', 'cp1251')
            self.assertIn('Договор', rows[-1]['raw'])

    def test_many_lines_with_blank_lines(self):
        lines = [f'  строка {i}' if i % 7 in (1, 2, 3, 4) else '' for i in range(1, 121)]
        records = self.records('query.sql', '\n'.join(lines))
        seen = []
        for row in records:
            data = row['raw'].split('\n')
            start = row['line'] - 1
            self.assertLessEqual(len(data), code._LINES)
            self.assertEqual(lines[start:start+len(data)], data)
            seen.extend(x for x in data if x)
        self.assertEqual(seen, [x for x in lines if x])

    def test_minified_script_and_streaming(self):
        marker = 'Identifier_Ж123'
        text = 'x' * (code._LIMIT - 3) + marker + 'x' * 2_200_000 + '\n\n// ok'
        source = io.BufferedReader(io.BytesIO(text.encode('utf-8')))
        with patch.object(Path, 'open', return_value=source):
            rows = code.iter_code(Path('bundle.js'))
            one = next(rows)
            self.assertLess(source.tell(), len(text))
            rest = list(rows)
        self.assertEqual(one['line'], 1)
        self.assertIn(marker, rest[0]['raw'])
        self.assertTrue(all(len(r['raw']) <= code._LIMIT and r['line'] == 1 for r in rest[:-1]))
        self.assertEqual(rest[-1]['line'], 3)
        self.assertEqual(len(set(r['path'] for r in rest)), len(rest))

    def test_html_json_and_code_are_not_executed(self):
        payload = 'from pathlib import Path;Path(' + repr(str(self.base / 'danger')) + ').touch()'
        row, = self.records('code.py', payload)
        self.assertEqual(row['raw'], payload)
        self.assertFalse((self.base / 'danger').exists())
        page = '<p>Торговый <b>счёт</b>&nbsp;№ 17</p><script>alert(1)</script>'
        row, = self.records('page.html', page)
        self.assertEqual(row['raw'], page)
        self.assertIn(['Текст страницы', 'Торговый счёт № 17'], row['fields'])
        data = {'Заголовок': 'Положение о торгах'}
        raw = json.dumps(data, ensure_ascii=True)
        row, = self.records('data.json', raw)
        self.assertEqual(row['raw'], raw)
        self.assertIn('Положение о торгах', dict(row['fields'])['Строки JSON'])

    def test_rtf_control_words_and_objects(self):
        text = (r"{\rtf1\ansi\ansicpg1251\uc1 {\fonttbl{\f0 Test;}}"
                r"\'ce\'f2\'f7\'b8\'f2 \b \u1044?\b0 \par "
                r"{\*\generator Secret;}{\pict IgnoreMe}Код\tab 0012\par "
                r"\uc0\u-10179\u-8704 \{фигурные\}}")
        row, = self.records('page.rtf', text, 'cp1251')
        self.assertEqual(row['raw'], 'Отчёт Д\nКод\t0012\n😀{фигурные}')
        self.assertEqual(row['path'], 'Абзацы 1–3')
        with patch.object(code, '_READ', 64):
            raw = b'{\\rtf1 A{\\pict\\bin256 ' + b'}'*256 + b'}B}'
            row, = self.records('image.rtf', raw)
            self.assertEqual(row['raw'], 'AB')
        fonts = r"{\rtf1\ansi\ansicpg1252{\fonttbl{\f1\fcharset204 Arial;}}\f1 \'ce\'ea}"
        row, = self.records('fonts.rtf', fonts)
        self.assertEqual(row['raw'], 'Ок')

    def test_index_search_preserves_literal_code_and_unknown_text(self):
        from engine import Index
        folder = self.base / 'src'
        folder.mkdir()
        statement = 'if (code == "001" && value >= 20)'
        (folder / 'Program.cs').write_text('\n\n' + statement + '\n    return true;', encoding='utf-8')
        (folder / 'Makefile').write_text('build:\n\tmake -j4', encoding='utf-8')
        (folder / 'example.myformat').write_text('код=0042', encoding='cp1251')
        idx = Index(self.base / 'db' / 'index.db')
        idx.start('scan', {'path': str(folder)})
        self.assertTrue(idx.mutex.acquire(timeout=10))
        idx.mutex.release()
        self.assertNotIn('error', idx.job)
        self.assertEqual(idx.job['errors'], 0)
        for q, name in [(statement, 'Program.cs'), ('make -j4', 'Makefile'),
                        ('код=0042', 'example.myformat')]:
            hit, = idx.search({'q': q, 'mode': 'literal'})['hits']
            self.assertEqual(hit['name'], name)
            self.assertIn(q, idx.detail(hit['id'])['raw'])

    def test_reject_bad_files(self):
        for bad in [b'MZ\x90abc', b'\x00' * 256, b'\xff\xfe\x01', b'\x01\x06\x07abc']:
            with self.assertRaises(ValueError):
                self.records('binary.ts', bad)
        for bad in [b'plain', b'{\\rtf1 incomplete', b'{\\rtf1 \\bin123 abc}']:
            with self.assertRaisesRegex(ValueError, 'RTF'):
                self.records('broken.rtf', bad)


if __name__ == '__main__':
    unittest.main()
