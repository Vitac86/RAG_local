import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from readers import iter_file


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def read(self, ext, value, encoding="utf-8"):
        path = self.root / ("Данные." + ext)
        path.write_bytes(value.encode(encoding))
        return list(iter_file(path))

    def packed(self, ext, files):
        path = self.root / ("Данные." + ext)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, value in files.items():
                z.writestr(name, value)
        return list(iter_file(path))

    def test_formats(self):
        for enc in ("utf-8-sig", "utf-16", "utf-16-be", "utf-32", "cp1251"):
            with self.subTest(enc=enc):
                records = self.read("TxT", "Баланс\r\nСчёт 25\r\n\r\nЛимит", enc)
                self.assertEqual([(h["line"], h["raw"]) for h in records],
                                 [(1, "Баланс\nСчёт 25"), (4, "Лимит")])
        self.assertEqual(len(self.read("MD", "# А\nтекст\n# Б")), 2)
        self.assertEqual(len(self.read("log", "a\nb")), 2)
        with self.assertRaises(ValueError):
            self.read("bin", "x")

    def test_long_lines(self):
        marker = "A1234-B6789"
        records = self.read("log", "1\n" + "x" * 1795 + marker + "x" * 10000)
        self.assertTrue(any(marker in h["raw"] for h in records[1:]))
        self.assertTrue(all(h["line"] == 2 and len(h["raw"]) <= 1800 for h in records[1:]))
        self.assertEqual(len({h["path"] for h in records}), len(records))

    def test_csv_quoted_and_mixed(self):
        data = '\r\nКод;Имя;Сумма\r\n00012;"Имя,\r\nпродолжение";1,35\r\n00034;Иван;2,05;Новый'
        a, b = self.read("csv", data, "cp1251")
        self.assertEqual((a["line"], b["line"]), (3, 5))
        self.assertEqual(a["fields"][0], ["Код", "00012"])
        self.assertEqual(a["fields"][1], ["Имя", "Имя,\r\nпродолжение"])
        self.assertEqual(b["fields"][3], ["Колонка 4", "Новый"])
        self.assertEqual(b["raw"], "00034;Иван;2,05;Новый")
        a, = self.read("csv", 'sep=;\nx;x;\ny;z;k')
        self.assertEqual(a["line"], 3)
        self.assertEqual(a["fields"], [["x", "y"], ["x", "z"], ["Колонка 3", "k"]])
        a, = self.read("tsv", 'x\ty\n1\t2,5')
        self.assertEqual(a["fields"][1], ["y", "2,5"])
        with self.assertRaises(ValueError):
            self.read("csv", 'a,b\n1,"2')

    def test_docx_including_table_and_footer(self):
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        doc = f"""<w:document {ns}><w:body>
            <w:p><w:r><w:t>Откры</w:t></w:r><w:r><w:t>тие</w:t></w:r></w:p>
            <w:tbl><w:tr>
               <w:tc><w:p><w:r><w:t>Тикер</w:t></w:r></w:p></w:tc>
               <w:tc><w:p><w:r><w:t>XYZ</w:t></w:r></w:p></w:tc>
            </w:tr></w:tbl>
            <w:p><w:r><w:t>Дата</w:t><w:tab/><w:t>01.01.2026</w:t></w:r></w:p>
            </w:body></w:document>"""
        footer = f'<w:ftr {ns}><w:p><w:r><w:t>Сноска</w:t></w:r></w:p></w:ftr>'
        records = self.packed("docx", {"word/document.xml": doc, "word/footer1.xml": footer})
        self.assertEqual([x["line"] for x in records], [1, 2, 4, 1])
        self.assertEqual([x["raw"] for x in records], ["Открытие", "Тикер\tXYZ", "Дата\t01.01.2026", "Сноска"])
        self.assertIn("footer1.xml", records[-1]["path"])
        with self.assertRaisesRegex(ValueError, "DTD"):
            self.packed("docx", {"word/document.xml": "<!DOCTYPE x>" + doc})
        with self.assertRaisesRegex(ValueError, "DOCX"):
            self.packed("docx", {"garbage": "data"})

    def test_zip_source(self):
        contents = '<?xml version="1.0" encoding="windows-1251"?><x><id>Тест</id></x>'
        rows = self.packed("zip", {"Путь/отчет.XML": contents.encode("cp1251"),
                                   "Другой.xml": '<x id="2"/>', "ignored.zip": "ignored"})
        self.assertEqual(len(rows), 2)
        self.assertIn(["Архивный файл", "Путь/отчет.XML"], rows[0]["context"])
        self.assertIn("Путь/отчет.XML", rows[0]["path"])
        self.assertEqual(rows[0]["fields"], [["id", "Тест"]])
        self.assertEqual(rows[1]["fields"], [["id", "2"]])
        self.assertEqual(list(self.root.iterdir()), [self.root / "Данные.zip"])

    def test_zip_error(self):
        with self.assertRaisesRegex(ValueError, "плохой.xml"):
            self.packed("zip", {"ok.xml": "<a/>", "плохой.xml": "<b>"})
        with self.assertRaisesRegex(ValueError, "XML"):
            self.packed("zip", {"abc.docx": "none"})
        with patch("readers._ZIP_LIMIT", 4), self.assertRaisesRegex(ValueError, "объём"):
            self.packed("zip", {"large.xml": '<a id="1"/>'})
        with self.assertRaisesRegex(ValueError, "архив"):
            self.read("docx", "not a document")
        with self.assertRaisesRegex(ValueError, "DTD"):
            self.packed("zip", {"dtd.xml": "<!DOCTYPE x><x/>"})


if __name__ == "__main__":
    unittest.main()
