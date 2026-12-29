"""Verify that XML detection and parsing share one forward-only file handle."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from office_reader import iter_office
from readers import iter_file
from xmlreader import iter_xml


class ShortReads(io.RawIOBase):
    """Simulate a file returning less than the requested buffer size."""
    def __init__(self, data):
        self.data = memoryview(data)
        self.pos = 0

    def readable(self):
        return True

    def readinto(self, buf):
        n = min(len(buf), 251, len(self.data) - self.pos)
        buf[:n] = self.data[self.pos:self.pos + n]
        self.pos += n
        return n


class XmlIOTests(unittest.TestCase):
    def dispatch(self, data, reader=iter_file):
        raw = ShortReads(data)
        def opened(mode, buffering=8192):
            self.assertEqual(mode, "rb")
            return io.BufferedReader(raw, buffer_size=buffering)
        with patch.object(Path, "open", side_effect=opened) as opener:
            try:
                return list(reader(Path("Отчёт.XML")))
            finally:
                self.assertEqual(opener.call_count, 1)
                self.assertTrue(raw.closed)
                self.assertEqual(raw.pos, len(data))

    def test_reports_use_original_bytes_and_block_boundaries(self):
        report = '<Report Name="Рынок">\n<Row Code="001"/>\n</Report>'
        # A two-byte UTF-8 character straddles the ordinary XML decoder's first block.
        prefix = '<Report Name="'
        boundary = prefix + 'a' * (16383 - len(prefix)) + 'Я"/>'
        for data in (report.encode('cp1251'), report.encode('utf-16'),
                     report.encode('utf-8-sig'), boundary.encode(),
                     b'<File>' + b'<Row Id="001"/>' * 10000 + b'</File>'):
            with self.subTest(length=len(data)):
                self.assertEqual(self.dispatch(data), list(iter_xml(io.BytesIO(data))))

    def test_office_after_long_preamble_and_across_probe_boundary(self):
        sheet = ('<?xml version="1.0" encoding="windows-1251"?>'
                 '<!--' + 'x' * 24000 + '-->'
                 '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet">'
                 '<Worksheet><Table><Row><Cell><Data>Код</Data></Cell></Row>'
                 + ' ' * 20000 +
                 '<Row><Cell><Data>001</Data></Cell></Row>'
                 '</Table></Worksheet></Workbook>').encode('cp1251')
        word = ('<w:wordDocument xmlns:w="http://schemas.microsoft.com/office/word/2003/wordml">'
                '<w:p><w:r><w:t>Пример</w:t></w:r></w:p></w:wordDocument>').encode('utf-16')
        for reader in (iter_file, iter_office):
            with self.subTest(reader=reader.__name__):
                header, row = self.dispatch(sheet, reader)
                self.assertEqual(header['tag'], 'XML')
                self.assertEqual(row['fields'], [['Код', '001']])
                self.assertEqual(self.dispatch(word, reader)[0]['raw'], 'Пример')
        with self.assertRaisesRegex(ValueError, 'Word'):
            self.dispatch(b'<Report/>', iter_office)

    def test_dtd_and_truncation_still_fail(self):
        with self.assertRaisesRegex(ValueError, 'DTD'):
            self.dispatch(b'<!DOCTYPE Report SYSTEM "file:///invalid"><Report/>')
        with self.assertRaisesRegex(ValueError, 'XML'):
            self.dispatch(b'<Report>' + b' ' * 32768 + b'<Row>')
        with self.assertRaisesRegex(ValueError, 'XML'):
            self.dispatch(b'<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet">')


if __name__ == "__main__":
    unittest.main()
