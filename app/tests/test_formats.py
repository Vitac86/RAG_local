"""Регрессионные проверки новой версии без реальных документов и весов моделей."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from engine import Index
from readers import iter_file


def pdf(text):
    stream=b'BT /F1 14 Tf 50 750 Td ('+text+b') Tj ET'
    objects=[b'<</Type /Catalog /Pages 2 0 R>>',
             b'<</Type /Pages /Kids [3 0 R] /Count 1>>',
             b'<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources <</Font <</F1 4 0 R>>>> /Contents 5 0 R>>',
             b'<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>',
             b'<</Length %d>>\nstream\n'%len(stream)+stream+b'\nendstream']
    data=b'%PDF-1.4\n'
    table=b'xref\n0 6\n0000000000 65535 f \n'
    for k,obj in enumerate(objects,1):
        table+=b'%010d 00000 n \n'%len(data)
        data+=b'%d 0 obj\n'%k+obj+b'\nendobj\n'
    return data+table+b'trailer\n<</Size 6 /Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n'%len(data)


class FormatTests(unittest.TestCase):
    def setUp(self):
        tree=tempfile.TemporaryDirectory()
        self.addCleanup(tree.cleanup)
        base=Path(tree.name)
        self.root=base/'Тестовые отчёты'
        self.root.mkdir()
        self.idx=Index(base/'data'/'index.db')

    def scan(self):
        self.idx.start('scan',dict(path=str(self.root)))
        self.assertTrue(self.idx.mutex.acquire(timeout=10))
        self.idx.mutex.release()
        self.assertNotIn('error',self.idx.job)

    def test_pdf(self):
        f=self.root/'Ежедневный отчёт.pdf'
        f.write_bytes(pdf(b'VERIFY-004821'))
        self.scan()
        hit,=self.idx.search(dict(q='VERIFY-004821'))['hits']
        self.assertEqual(self.idx.detail(hit['id'])['path'],'Страница 1')
        self.assertEqual(hit['name'],f.name)

    def test_email(self):
        f=self.root/'a.eml'
        f.write_bytes(b'From: a@example.invalid\r\nSubject: Order\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<html><b>order-0064</b></html>')
        row,=list(iter_file(f))
        self.assertIn('order-0064',row['raw'])
        self.assertIn(['Subject','Order'],row['context'])

    def test_code_zip_and_unknown_extensions(self):
        (self.root/'Report.unknown').write_bytes('Система поиска'.encode('cp1251'))
        (self.root/'Makefile').write_text('build: demo\n\t@echo nothing\n',encoding='utf8')
        with zipfile.ZipFile(self.root/'сборка.zip','w') as z:
            z.writestr('../folder/query.sql','-- example\nselect *\nfrom orders\nwhere client_id = 42')
            z.writestr('folder/example.xml','<Entry Id="0081"/>')
            z.writestr('data/test.csv','A;B\n001;002')
            z.writestr('sub/line.txt','Значение')
        self.scan()
        self.assertFalse(self.idx.status()['errors'])
        found,=self.idx.search(dict(mode='literal',q='client_id = 42'))['hits']
        self.assertEqual(found['line'],4)
        self.assertEqual(found['tag'],'SQL')
        self.assertIn('query.sql',self.idx.detail(found['id'])['path'])
        self.assertFalse((self.root.parent/'folder').exists())
        for q in ('A=001','Id=0081','Значение','Система поиска','build:'):
            self.assertEqual(self.idx.search(dict(q=q))['total'],1)

    def test_any_name_and_failed_file(self):
        for name,raw in [('Файл.mp4',b'\0\0abcd'),('scan.png',b'\0\1'),('invalid.xml',b'</bad>'),('ok.rs',b'fn main() {}')]:
            (self.root/name).write_bytes(raw)
        (self.root/'node_modules').mkdir()
        (self.root/'node_modules'/'ignore.js').write_bytes(b'skip')
        self.scan()
        self.assertEqual(self.idx.search(dict(mode='names'))['total'],4)
        f,=self.idx.search(dict(mode='names',q='файЛ'))['hits']
        self.assertEqual(self.idx.detail(f['id'])['tag'],'MP4')
        self.assertEqual(self.idx.status()['roots'][0]['namesonly'],2)
        self.assertEqual(len(self.idx.status()['errors']),1)
        self.assertEqual(self.idx.search(dict(q='main'))['total'],1)
        self.assertEqual(self.idx.search(dict(q='skip'))['total'],0)
        self.assertEqual(self.idx.search(dict(q='abcd'))['total'],0)

    def test_csv_quotes_and_ancestors(self):
        (self.root/'scope.xml').write_text('<Report Status="A"><Row Status="B"/></Report>',encoding='utf8')
        (self.root/'clients.csv').write_text('Код клиента;Name\n00012;ООО «Демо»\n',encoding='utf8')
        self.scan()
        self.assertEqual(self.idx.search(dict(q='self:Status=B parent:Status=A'))['total'],1)
        self.assertEqual(self.idx.search(dict(q='"Код клиента"="00012" Name="ООО «Демо»"'))['total'],1)
        with self.assertRaises(ValueError):
            self.idx.search(dict(q='Code='))

