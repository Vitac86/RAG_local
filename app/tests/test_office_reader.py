"""Synthetic packages only. No Microsoft Office, LibreOffice, network or plugins."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from office_reader import is_office_xml, iter_office
from readers import iter_file


REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
ODF = ('xmlns:o="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
       'xmlns:s="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
       'xmlns:d="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
       'xmlns:t="urn:oasis:names:tc:opendocument:xmlns:text:1.0"')


class OfficeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def packed(self, ext, files):
        path = self.root / ("Тест." + ext)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return list(iter_file(path))

    def test_excel_headers_styles_shared_strings_and_formula_cache(self):
        files = {
            "xl/workbook.xml": f'<workbook {REL}><sheets><sheet name="Рынок" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": """<Relationships>
                <Relationship Id="r1" Target="/xl/worksheets/sheet4.xml"/>
                <Relationship Id="r8" TargetMode="External" Target="https://example.invalid"/>
                </Relationships>""",
            "xl/styles.xml": """<styleSheet><numFmts><numFmt numFmtId="167" formatCode="000000"/></numFmts>
               <cellXfs><xf numFmtId="0"/><xf numFmtId="167"/><xf numFmtId="14"/></cellXfs></styleSheet>""",
            "xl/sharedStrings.xml": """<sst><si><r><t>Код </t></r><r><t>клиента</t></r>
                <rPh><t>Фонетика</t></rPh></si><si><t>Сумма</t></si></sst>""",
            "xl/worksheets/sheet4.xml": """<worksheet><sheetData>
                <row r="3"><c r="A3" t="s"><v>0</v></c><c r="C3" t="s"><v>1</v></c>
                <c r="D3" t="inlineStr"><is><t>Дата</t></is></c></row>
                <row r="8"><c r="A8" s="1"><v>45</v></c><c r="C8"><f>1+1</f><v>2</v></c>
                <c r="D8" s="2"><v>43831</v></c><c r="AA8" t="b"><v>1</v></c></row>
                <row r="9"><c><f>SUM(C8)</f></c></row></sheetData></worksheet>""",
            "xl/vbaProject.bin": b"ignored",
        }
        for ext in ("xlsx", "XLSM", "xltx", "xltm"):
            with self.subTest(ext=ext):
                top, row, extra = self.packed(ext, files)
                self.assertEqual(top["line"], 3)
                self.assertEqual(top["fields"], [["A", "Код клиента"], ["C", "Сумма"], ["D", "Дата"]])
                self.assertEqual(row["tag"], ext.upper())
                self.assertEqual(row["line"], 8)
                self.assertIn("Рынок", row["path"])
                self.assertIn(["Лист", "Рынок"], row["context"])
                self.assertEqual(row["fields"], [["Код клиента", "000045"], ["Сумма", "2"],
                                                 ["Дата", "2020-01-01"], ["AA", "TRUE"]])
                self.assertIn("C8", row["raw"])
                self.assertIn("=SUM(C8)", extra["raw"])

    def test_slide_order_rich_text_and_notes(self):
        files = {
            "ppt/presentation.xml": f"""<presentation {REL}><sldIdLst>
                <sldId id="256" r:id="r10"/><sldId id="257" r:id="r9"/>
                </sldIdLst></presentation>""",
            "ppt/_rels/presentation.xml.rels": """<Relationships>
                <Relationship Id="r9" Target="slides/slide1.xml"/>
                <Relationship Id="r10" Target="slides/slide2.xml"/></Relationships>""",
            "ppt/slides/slide2.xml": "<sld><p><r><t>Пе</t></r><r><t>рвый</t></r></p><p><t>Слайд</t></p></sld>",
            "ppt/slides/slide1.xml": "<sld><p><t>Второй</t></p></sld>",
            "ppt/slides/_rels/slide2.xml.rels": """<Relationships>
                <Relationship Id="r9" Target="../notesSlides/notesSlide4.xml"/></Relationships>""",
            "ppt/notesSlides/notesSlide4.xml": "<notes><p><t>Комментарий</t></p></notes>",
        }
        for ext in ("pptx", "ppsx", "pptm"):
            with self.subTest(ext=ext):
                a, note, b = self.packed(ext, files)
                self.assertEqual([a["line"], note["line"], b["line"]], [1, 1, 2])
                self.assertEqual(a["raw"], "Первый\nСлайд")
                self.assertEqual(note["raw"], "Комментарий")
                self.assertIn("Заметки", note["path"])
                self.assertEqual(b["raw"], "Второй")

    def test_ods_sparse_repeated_rows(self):
        xml = f"""<o:document-content {ODF}><s:table s:name="Данные">
          <s:table-row><s:table-cell><t:p>Код</t:p></s:table-cell>
          <s:table-cell/><s:table-cell><t:p>Цена</t:p></s:table-cell></s:table-row>
          <s:table-row s:number-rows-repeated="3"><s:table-cell s:number-columns-repeated="16384"/></s:table-row>
          <s:table-row s:number-rows-repeated="2">
          <s:table-cell><t:p>00<t:span>17</t:span></t:p></s:table-cell>
          <s:covered-table-cell/><s:table-cell o:value="10.25"/></s:table-row></s:table></o:document-content>"""
        top, row = self.packed("ods", {"content.xml": xml})
        self.assertEqual(row["line"], 5)
        self.assertIn("5–6", row["path"])
        self.assertEqual(row["fields"], [["Код", "0017"], ["Цена", "10.25"]])
        self.assertEqual(top["line"], 1)

    def test_odt_odp_and_utf16_flat(self):
        xml = f"""<o:document-content {ODF}><o:body><o:text>
            <t:h>Заголовок</t:h><t:p>А<t:s t:c="2"/><t:span>Б</t:span><t:tab/>В<t:line-break/>Г</t:p>
            </o:text></o:body></o:document-content>"""
        rows = self.packed("odt", {"content.xml": xml})
        self.assertEqual([r["raw"] for r in rows], ["Заголовок", "А  Б\tВ\nГ"])
        flat = self.root / "Тест.fodt"
        flat.write_bytes(xml.encode("utf-16"))
        self.assertEqual([r["raw"] for r in iter_file(flat)], [r["raw"] for r in rows])
        show = f"""<o:document-content {ODF}><d:page d:name="Первый">
           <t:p>А</t:p><t:p>Б</t:p></d:page><d:page><t:p>В</t:p></d:page></o:document-content>"""
        a, b = self.packed("odp", {"content.xml": show})
        self.assertEqual((a["line"], a["raw"], b["line"], b["raw"]), (1, "А\nБ", 2, "В"))

    def test_odt_embedded_table_and_scripts(self):
        xml = f'''<o:document-content {ODF}>
             <o:scripts><o:script><t:p>Игнорировать</t:p></o:script></o:scripts>
             <o:body><o:text><t:h>Данные</t:h><s:table s:name="Счета">
             <s:table-row><s:table-cell><t:p>Код</t:p></s:table-cell></s:table-row>
             <s:table-row><s:table-cell><t:p>005</t:p></s:table-cell></s:table-row>
             </s:table><t:p>Итого</t:p></o:text></o:body></o:document-content>'''
        title, head, row, foot = self.packed("odt", {"content.xml": xml})
        self.assertEqual(title["raw"], "Данные")
        self.assertIn("Счета", head["path"])
        self.assertEqual(row["fields"], [["Код", "005"]])
        self.assertEqual((foot["raw"], foot["line"]), ("Итого", 4))

    def test_office_xml_2003_and_unrelated_report(self):
        f = self.root / "Отчёт.xml"
        f.write_text('<Report Code="001"/>', encoding="utf-8")
        self.assertFalse(is_office_xml(f))
        self.assertEqual(next(iter_file(f))["fields"], [["Code", "001"]])
        old = """<?xml version="1.0" encoding="windows-1251"?>
          <Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
                    xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
          <Worksheet ss:Name="Отчёт"><Table><Row><Cell ss:Index="2"><Data>Тикер</Data></Cell></Row>
          <Row ss:Index="7"><Cell ss:Index="2"><Data>TEST</Data></Cell></Row>
          </Table></Worksheet></Workbook>"""
        f.write_bytes(old.encode("cp1251"))
        self.assertTrue(is_office_xml(f))
        head, row = iter_file(f)
        self.assertEqual(head["fields"], [["B", "Тикер"]])
        self.assertEqual(row["fields"], [["Тикер", "TEST"]])
        self.assertEqual(row["line"], 7)
        word = """<w:wordDocument xmlns:w="http://schemas.microsoft.com/office/word/2003/wordml">
                  <w:p><w:r><w:t>Пример</w:t><w:br/><w:t>документа</w:t></w:r></w:p></w:wordDocument>"""
        f.write_text(word, encoding="utf-16")
        self.assertEqual(next(iter_file(f))["raw"], "Пример\nдокумента")

    def test_word_macro_package(self):
        doc = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
            <w:body><w:p><w:r><w:t>Данные</w:t></w:r></w:p></w:body></w:document>"""
        row, = self.packed("docm", {"word/document.xml": doc, "word/vbaProject.bin": b"ignored"})
        self.assertEqual((row["tag"], row["raw"]), ("DOCM", "Данные"))

    def test_rejected_input(self):
        with self.assertRaisesRegex(ValueError, "DTD"):
            self.packed("xlsx", {"xl/worksheets/sheet1.xml": '<!DOCTYPE root SYSTEM "file:///invalid"><worksheet/>'})
        with self.assertRaisesRegex(ValueError, "DTD"):
            self.packed("odt", {"content.xml": '<!DOCTYPE x [<!ENTITY y "z">]><document>&y;</document>'})
        with self.assertRaisesRegex(ValueError, "объём"):
            with patch("office_reader._ZIP_LIMIT", 1):
                self.packed("pptx", {"ppt/slides/slide1.xml": "<sld/>"})
        with self.assertRaisesRegex(ValueError, "content.xml"):
            self.packed("ods", {"empty": "nothing"})
        bad = self.root / "bad.xlsx"
        bad.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "офисный"):
            list(iter_office(bad))


if __name__ == "__main__":
    unittest.main()
