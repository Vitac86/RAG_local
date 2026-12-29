"""Synthetic XML only. Run from the application directory with unittest discover."""
import io
import unittest
from xml.etree import ElementTree

from xmlreader import iter_xml


def read(text, encoding="utf-8"):
    return list(iter_xml(io.BytesIO(text.encode(encoding))))


class XMLReaderTests(unittest.TestCase):
    def test_account_context_and_line(self):
        rows = read("""<?xml version="1.0" encoding="windows-1251"?>
<MICEX_DOC>
 <DOC_REQUISITES DOC_NO="X" />
 <EQM20 ReportDate="2030-01-02">
  <BANKACC BankAccId="001"><TRDACC>
   <RECORDS CurrencyId="RUB" Name="Рубль"/>
   <RECORDS CurrencyId="EUR" Name="Евро"/>
  </TRDACC></BANKACC>
  <BANKACC BankAccId="002"><TRDACC>
   <RECORDS CurrencyId="USD"/>
  </TRDACC></BANKACC>
 </EQM20>
</MICEX_DOC>""", "cp1251")
        self.assertEqual(len(rows), 7)
        self.assertEqual(len(set(r["path"] for r in rows)), 7)
        a, b, c = [r for r in rows if r["tag"] == "RECORDS"]
        self.assertEqual(a["line"], 6)
        self.assertEqual(b["path"], "/MICEX_DOC[1]/EQM20[1]/BANKACC[1]/TRDACC[1]/RECORDS[2]")
        self.assertEqual(dict(a["fields"])["Name"], "Рубль")
        self.assertEqual(a["context"], [["BankAccId", "001"], ["ReportDate", "2030-01-02"]])
        self.assertEqual(c["context"][0], ["BankAccId", "002"])
        self.assertNotIn("CurrencyId", dict(c["context"]))
        self.assertNotIn("DOC_NO", dict(c["context"]))
        a["context"][0][1] = "changed"
        self.assertEqual(b["context"][0][1], "001")

    def test_scalar_columns_and_fragment(self):
        a, b = read("""<rows>
<row id="001"><isin>XX001</isin><memo> &lt;a&gt; &amp; ПАО </memo></row>
<row><isin>XX002</isin><memo><![CDATA[ООО "Банк"]]></memo><empty/></row>
</rows>""")
        self.assertEqual(a["fields"], [["id", "001"], ["isin", "XX001"], ["memo", "<a> & ПАО"]])
        self.assertEqual(b["fields"], [["isin", "XX002"], ["memo", 'ООО "Банк"'], ["empty", ""]])
        self.assertEqual(a["context"], [])
        self.assertEqual(b["context"], [])
        self.assertEqual(ElementTree.fromstring(a["raw"]).findtext("memo"), "<a> & ПАО")

    def test_repeated_scalar_rows(self):
        rows = read('<doc id="1"><code>A</code>\n<code>B</code><code>C</code></doc>')
        self.assertEqual([r["fields"] for r in rows[:3]], [[["#text", n]] for n in "ABC"])
        self.assertEqual([r["line"] for r in rows], [1, 2, 2, 1])
        self.assertEqual(rows[1]["context"], [["id", "1"]])
        self.assertEqual(rows[3]["fields"], [["id", "1"]])
        self.assertEqual(rows[2]["path"], "/doc[1]/code[3]")

    def test_inheritance_of_prior_scalar(self):
        rows = read('<doc><Date>2030</Date><row id="A"/><bank>Б</bank><row id="B"/></doc>')
        self.assertEqual(rows[0]["context"], [["Date", "2030"]])
        self.assertEqual(rows[1]["context"], [["Date", "2030"], ["bank", "Б"]])

    def test_namespace_and_bom(self):
        for enc in ("utf-16", "utf-16le", "utf-16be", "utf-8-sig", "cp1251"):
            with self.subTest(enc=enc):
                r, = read('<d:doc xmlns:d="urn:demo"><d:row d:Code="001">Биржа</d:row></d:doc>', enc)
                self.assertEqual(r["tag"], "row")
                self.assertEqual(r["fields"], [["Code", "001"], ["#text", "Биржа"]])

    def test_hostile_or_broken_input(self):
        for xml in ('<!DOCTYPE root SYSTEM "file:///example"><root/>',
                    '<!DOCTYPE x [<!ENTITY y "text">]><x>&y;</x>', '<x>&unknown;</x>',
                    '<x><y></x>', '', "<a>"*100 + "</a>"*100):
            with self.subTest(xml=xml[:24]):
                with self.assertRaises(ValueError):
                    read(xml)

    def test_streaming(self):
        class Bounded(io.BytesIO):
            def read(self, n=-1):
                if not 0 < n <= 65536:
                    raise AssertionError("Reader must use bounded chunks")
                return super().read(n)
        contents = b'<root>' + b'<entry id="1"/>\n' * 5000 + b'</root>'
        stream = Bounded(contents)
        parser = iter_xml(stream)
        self.assertEqual(next(parser)["path"], "/root[1]/entry[1]")
        self.assertLess(stream.tell(), len(contents))
        self.assertEqual(sum(1 for _ in parser), 4999)


if __name__ == "__main__":
    unittest.main()
