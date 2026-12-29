"""Integration tests with isolated, synthetic reports and a local model stub."""
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine


REPORT = """<?xml version="1.0" encoding="windows-1251"?>
<Report ReportDate="2031-02-01">
  <Account BankAccId="T-001">
    <Row TrdAccId="000123" CurrencyId="RUB" Note="Расчёт по сделке" Code=""/>
    <Row TrdAccId="0001234" CurrencyId="EUR" Note="Расчёт без сделки" Code="К2"/>
  </Account>
  <Account BankAccId="T-002">
    <Row TrdAccId="000124" CurrencyId="USD" Note="Фонд &quot;Лето&quot;" Code="X=7"/>
  </Account>
</Report>"""


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.folder = self.base / "Учебные отчёты"
        self.folder.mkdir()
        self.report = self.folder / "Папка" / "Торги №1.XML"
        self.report.parent.mkdir()
        self.index = engine.Index(self.base / "db" / "index.sqlite")

    def job(self, action="scan", **options):
        if action == "scan" and "root" not in options:
            options.setdefault("path", str(self.folder))
        self.index.start(action, options)
        self.assertTrue(self.index.mutex.acquire(timeout=10), "Background job timeout")
        try:
            result = self.index.job.copy()
        finally:
            self.index.mutex.release()
        self.assertFalse(result["active"])
        self.assertNotIn("error", result, result.get("error"))
        return result

    def load(self):
        self.report.write_bytes(REPORT.encode("cp1251"))
        self.assertEqual(self.job()["errors"], 0)

    def query(self, query="", **params):
        return self.index.search({"q": query, **params})

    def test_exact_id_substring_and_ancestor(self):
        self.load()
        for fts in {self.index.fts, False}:
            with self.subTest(fts=fts):
                self.index.fts = fts
                self.assertEqual(self.query("000123")["total"], 2)
                self.assertEqual(self.query("TrdAccId=123")["total"], 0)
                hit, = self.query("@trdaccid = 000123 BankAccId=T-001 currencyID=rub")["hits"]
                self.assertIn(["TrdAccId", "000123", True], hit["pairs"])
                self.assertIn(["BankAccId", "T-001", True], hit["pairs"])
                self.assertEqual(hit["line"], 4)
                row = self.index.detail(hit["id"])
                self.assertEqual(row["path"], "/Report[1]/Account[1]/Row[1]")
                self.assertIn(["ReportDate", "2031-02-01"], row["context"])
                self.assertIn('TrdAccId="000123"', row["raw"])
                self.assertEqual(self.query("BankAccId=T-002 currencyId=RUB")["total"], 0)
                self.assertEqual(self.query("000124 EUR")["total"], 0)
                self.assertEqual(self.query("T-001", tag="ROW", file="ТОРГИ")["total"], 2)
                self.assertEqual(self.query("T-001", tag="row", file="нет файла")["total"], 0)

    def test_quotes_unicode_empty_field_and_equals(self):
        self.load()
        self.assertEqual(self.query("расчет")["total"], 2)
        self.assertEqual(self.query("«расчет по»")["total"], 1)
        self.assertEqual(self.query('Note="расчёт ПО сделке"')["total"], 1)
        self.assertEqual(self.query('Note="Расчёт по"')["total"], 0)
        self.assertEqual(self.query('Code=""')["total"], 1)
        self.assertEqual(self.query('Code="X=7"')["total"], 1)
        self.assertEqual(self.query(r'Note="Фонд \"Лето\""')["total"], 1)
        with self.assertRaises(ValueError):
            self.query('Note="Фонд')

    def test_incremental_replacement_deletion_and_persistence(self):
        self.load()
        initial, = self.query("CurrencyId=RUB")["hits"]
        self.assertEqual(self.job()["changed"], 0)
        self.index = engine.Index(self.index.path)
        self.assertEqual(self.index.detail(initial["id"])["line"], 4)
        self.report.write_text('<Row TrdAccId="A-000009"/>', encoding="utf-8")
        self.assertEqual(self.job()["changed"], 1)
        self.assertEqual(self.query("CurrencyId=RUB")["total"], 0)
        self.assertEqual(self.query("TrdAccId=A-000009")["total"], 1)
        with self.assertRaises(ValueError):
            self.index.detail(initial["id"])
        self.report.unlink()
        self.job()
        self.assertEqual(self.query()["total"], 0)
        self.assertEqual(self.index.status()["roots"][0]["files"], 0)

    def test_broken_updated_file_leaves_no_old_or_partial_rows(self):
        self.load()
        (self.folder / "valid.xml").write_bytes(b'<Row Code="valid"/>')
        # A complete parser block is consumed before the syntax error.
        self.report.write_bytes(b"<Bad>" + b'<Row Code="partial"/>' * 910 + b"</Wrong>")
        self.assertEqual(self.job()["errors"], 1)
        self.assertEqual(self.query("000123")["total"], 0)
        self.assertEqual(self.query("partial")["total"], 0)
        self.assertEqual(self.query("valid")["total"], 1)
        self.assertEqual(self.query()["total"], 1)
        status = self.index.status()
        self.assertEqual(status["roots"][0]["records"], 1)
        self.assertEqual(len(status["errors"]), 1)
        self.report.write_bytes(b'<Recovered Code="new"/>')
        self.job()
        self.assertEqual(self.index.status()["errors"], [])
        self.assertEqual(self.query("new")["total"], 1)

    def test_folder_scope_and_removal_preserve_sources(self):
        self.load()
        another = self.base / "Отдельная"
        another.mkdir()
        other = another / "other.xml"
        other.write_bytes(b'<Row TrdAccId="000123"/>')
        self.job(path=str(another))
        first, second = self.index.status()["roots"]
        self.assertEqual(self.query("TrdAccId=000123")["total"], 2)
        selected, = self.query("TrdAccId=000123", root=second["id"])["hits"]
        self.assertEqual(selected["name"], other.name)
        self.job("remove", root=first["id"])
        self.assertEqual(self.query()["total"], 1)
        self.assertEqual(self.report.read_bytes(), REPORT.encode("cp1251"))
        self.assertTrue(other.is_file())

    def test_pagination_and_csv_export_include_all_matches(self):
        n = engine.PAGE + 7
        elements = ''.join(f'<Row Code="{i:05d}" Memo="текст; &quot;строка&quot;"/>' for i in range(n))
        self.report.write_text(f'<Report id="Х1">{elements}<Row Code="other"/></Report>', encoding="utf-8")
        self.job()
        params = dict(q="текст", tag="row")
        first = self.index.search(params)
        next_page = self.index.search({**params, "offset": first["page"]})
        self.assertEqual(first["total"], n)
        self.assertEqual(len(first["hits"]), engine.PAGE)
        self.assertEqual(len(next_page["hits"]), 7)
        self.assertEqual(len({h["id"] for h in first["hits"] + next_page["hits"]}), n)
        raw = b"".join(self.index.export({**params, "offset": engine.PAGE}))
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        header, *rows = csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";")
        self.assertEqual(len(header), 6)
        self.assertEqual(len(rows), n)
        for row in rows:
            self.assertEqual(len(row), 6)
            self.assertEqual(Path(row[0]).resolve(), self.report.resolve())
            self.assertTrue(row[1].startswith("/Report[1]/Row["))
            self.assertIn('текст; "строка"', row[4])
            self.assertIn("id=Х1", row[5])
        self.assertTrue(any("Code=00000" in row[4] for row in rows))
        with self.assertRaises(ValueError):
            list(self.index.export({"mode": "semantic"}))

    def test_semantic_ranking_filters_and_incremental_refresh(self):
        self.load()

        def mock_embed(inputs, model):
            self.assertEqual(model, "synthetic")
            return [[1., 0.] if "RUB" in s or "рубли" in s else [0., 1.] for s in inputs]

        with patch.object(engine.ai, "models", return_value=["synthetic"]), \
             patch.object(engine.ai, "embed", side_effect=mock_embed) as embed:
            self.job("vectors", model="synthetic")
            self.assertEqual(self.index.status()["vectors"], self.query()["total"])
            self.assertEqual(self.query("рубли")["total"], 0)
            hits = self.query("рубли BankAccId=T-001", mode="semantic", tag="row")["hits"]
            self.assertEqual(len(hits), 2)
            self.assertIn(["CurrencyId", "RUB"], self.index.detail(hits[0]["id"])["fields"])
            self.assertEqual(embed.call_args.args[0], ["рубли"])
            (self.folder / "new.xml").write_bytes(b'<Row CurrencyId="CNY"/>')
            self.job()
            with self.assertRaises(ValueError):
                self.query("рубли", mode="semantic")
            embed.reset_mock()
            self.job("vectors", model="synthetic")
            self.assertEqual(embed.call_count, 1)
            self.assertEqual(len(embed.call_args.args[0]), 1)
            self.assertIn("CNY", embed.call_args.args[0][0])
            self.report.unlink()
            self.job()
            self.assertEqual(self.index.status()["vectors"], 1)
            self.job("clearvectors")
            self.assertEqual(self.index.status()["vectors"], 0)
            with self.assertRaises(ValueError):
                self.query("рубли", mode="semantic")


if __name__ == "__main__":
    unittest.main()
