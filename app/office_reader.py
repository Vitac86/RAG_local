"""Read-only Office and OpenDocument extraction. No shell, macros or formula engine.

Only named XML parts inside the local package are opened. DTDs and external
entities are rejected. Relationships are resolved as ZIP member names only.
"""
from __future__ import annotations

import datetime as dt
import posixpath
import re
import zipfile
import zlib
from pathlib import Path
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat

_EXCEL = {".xlsx", ".xlsm", ".xltx", ".xltm"}
_POWERPOINT = {".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm"}
_WORD = {".docm", ".dotx", ".dotm"}
_ODF = {".ods", ".ots", ".odt", ".ott", ".odp", ".otp"}
_FLAT = {".fods", ".fodt", ".fodp"}
EXTENSIONS = _EXCEL | _POWERPOINT | _WORD | _ODF | _FLAT
_MIB = 1024 * 1024
_ZIP_LIMIT = 1024 * _MIB
_MAX_ROW = 2 * _MIB
_MAX_COLS = 16384
_MAX_ROWS = 1_048_576
_PROBE_BYTES = 32768
_XML_2003 = {
    "urn:schemas-microsoft-com:office:spreadsheet}Workbook": "xls",
    "http://schemas.microsoft.com/office/word/2003/wordml}wordDocument": "doc",
}


def _forbidden(*args):
    raise ValueError("DTD и внешние сущности запрещены в офисных документах.")


def _parser():
    p = expat.ParserCreate(namespace_separator="}")
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ExternalEntityRefHandler = _forbidden
    return p


def _office_2003(head):
    class Found(Exception):
        pass

    def first(name, attrs):
        raise Found(_XML_2003.get(name))

    p = _parser()
    p.StartElementHandler = first
    try:
        p.Parse(head, False)
    except Found as exc:
        return exc.args[0]
    except (expat.ExpatError, LookupError, ValueError):
        pass
    return None


def is_office_xml(path: Path) -> bool:
    """Identify legacy single-file Word/Excel XML without parsing a report twice."""
    if path.suffix.lower() != ".xml":
        return False
    with path.open("rb") as stream:
        return bool(_office_2003(stream.read(_PROBE_BYTES)))


class _XmlInput:
    """Replay the probe bytes without reopening or seeking on network drives."""
    def __init__(self, source):
        self.source = source
        # A buffered read fills the complete probe even after a short raw read.
        # peek() may stop before the root name of a legacy Office document.
        self.head = source.read(_PROBE_BYTES)
        self.pos = 0

    def read(self, size):
        block = self.head[self.pos:self.pos + size]
        self.pos += len(block)
        if len(block) < size and len(self.head) == _PROBE_BYTES:
            block += self.source.read(size - len(block))
        return block


def iter_xml_file(path: Path, *, office_only=False):
    """Dispatch a standalone .xml using one handle and the original byte stream."""
    with path.open("rb", buffering=128 * 1024) as source:
        stream = _XmlInput(source)
        kind = _office_2003(stream.head)
        if kind:
            yield from _document(stream, "XML", kind)
        elif office_only:
            raise ValueError("Файл не является XML-документом Word или Excel 2003.")
        else:
            from xmlreader import iter_xml
            yield from iter_xml(stream)


def _units(stream, roots, capture, watch=()):
    """Build one row, paragraph or metadata block at a time with Expat."""
    p = _parser()
    depth = level = count = size = consumed = skipped = 0
    builder = None
    queue = []

    def start(name, attrs):
        nonlocal depth, builder, level, size, count, skipped
        depth += 1
        name = name.rsplit("}", 1)[-1]
        if depth == 1 and name not in roots:
            raise ValueError(f"Неожиданная структура офисного XML, корень {name[:70]}.")
        if depth > 192 or len(attrs) > 4096:
            raise ValueError("Слишком большая вложенность или число атрибутов в офисном XML.")
        if skipped:
            return
        if name in {"binary-data", "scripts", "script"}:
            skipped = depth
            return
        if builder is None and name not in capture and name not in watch:
            return
        attrs = {("r:id" if k.endswith("}id") and "relationships}" in k
                  else k.rsplit("}", 1)[-1]): v for k, v in attrs.items()}
        if builder is None:
            if name in watch:
                queue.append(Element(name, attrs))
                return
            builder = TreeBuilder()
            level, size, count = depth, 0, 0
        size += sum(len(k) + len(v) for k, v in attrs.items()) + len(name)
        count += 1
        if size > 8 * _MIB or count > 150000:
            raise ValueError("Слишком большая строка, абзац или группа стилей в офисном XML.")
        builder.start(name, attrs)

    def text(value):
        nonlocal size
        if builder is not None and not skipped:
            size += len(value)
            if size > 8 * _MIB:
                raise ValueError("Слишком длинный фрагмент офисного XML.")
            builder.data(value)

    def end(name):
        nonlocal depth, builder, skipped
        if skipped:
            if depth == skipped:
                skipped = 0
        elif builder is not None:
            builder.end(name.rsplit("}", 1)[-1])
            if level == depth:
                queue.append(builder.close())
                builder = None
        depth -= 1

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, text
    try:
        while True:
            block = stream.read(32768)
            p.Parse(block, not block)
            consumed += len(block)
            if consumed - p.CurrentByteIndex > 8 * _MIB:
                raise ValueError("Слишком длинная конструкция в офисном XML.")
            yield from queue
            queue.clear()
            if not block:
                break
    except (expat.ExpatError, LookupError) as exc:
        raise ValueError(f"Ошибка офисного XML, строка {p.ErrorLineNumber}.") from exc
    finally:
        p.StartElementHandler = p.EndElementHandler = p.CharacterDataHandler = None


def _part(z, name, roots, capture, watch=()):
    try:
        with z.open(name) as stream:
            yield from _units(stream, roots, capture, watch)
    except KeyError as exc:
        raise ValueError(f"В документе отсутствует часть {name}.") from exc
    except ValueError as exc:
        raise ValueError(f"В части {name} обнаружена ошибка. {exc}") from exc


def _links(z, source):
    base, filename = posixpath.split(source)
    meta = f"{base}/_rels/{filename}.rels"
    result = {}
    if meta in z.NameToInfo:
        for rel in _part(z, meta, {"Relationships"}, {"Relationship"}):
            key, target = rel.get("Id"), rel.get("Target", "")
            if rel.get("TargetMode", "").lower() == "external" or not target:
                continue
            if ":" in target or "\\" in target or target.startswith("//"):
                continue
            dest = posixpath.normpath(posixpath.join(base, target)).lstrip("/")
            if key and dest.startswith(source.split("/")[0] + "/"):
                if len(result) >= 10000 or len(dest) > 1024 or len(key) > 256:
                    raise ValueError("Слишком много или слишком длинные связи в документе.")
                result[key] = dest
    return result


def _ordered_parts(z, excel):
    source, folder, stem, key = (
        ("xl/workbook.xml", "xl/worksheets/", "sheet", "sheet") if excel else
        ("ppt/presentation.xml", "ppt/slides/", "slide", "sldId"))
    links = _links(z, source)
    parts, seen, year1904 = [], set(), False
    if source in z.NameToInfo:
        for n in _part(z, source, {"workbook" if excel else "presentation"}, {key, "workbookPr"}):
            if n.tag == "workbookPr":
                year1904 = n.get("date1904", "").lower() in {"1", "true"}
                continue
            target = links.get(n.get("r:id"))
            if target is None and not links:
                target = f"{folder}{stem}{len(parts)+1}.xml"
            if not target or not target.startswith(folder) or not target.endswith(".xml"):
                continue  # Chartsheets and external relationships.
            if target not in z.NameToInfo:
                raise ValueError(f"В документе отсутствует часть {target}.")
            if target in seen:
                raise ValueError(f"Повторяющаяся часть документа {target}.")
            seen.add(target)
            label = n.get("name", "") or f"Лист{len(parts)+1}"
            parts.append((target, label[:256]))
    if not parts and not links:
        found = [(int(m[1]), name) for name in z.namelist()
                 if (m := re.fullmatch(folder + stem + r"([0-9]{1,8})\.xml", name))]
        parts = [(name, f"Лист{i}") for i, name in sorted(found)]
    if not parts:
        raise ValueError("Нет доступных листов." if excel else "Нет доступных слайдов.")
    return parts, year1904


def _num(value, maximum=_MAX_ROWS, minimum=1):
    if not re.fullmatch(r"[0-9]{1,10}", str(value)) or not minimum <= int(value) <= maximum:
        raise ValueError("Неверный номер ячейки, строки или число повторений в документе.")
    return int(value)


def _letters(number):
    result = ""
    while number:
        number, rest = divmod(number - 1, 26)
        result = chr(65 + rest) + result
    return result


def _column(ref):
    match = re.fullmatch(r"([A-Za-z]{1,3})[0-9]{1,7}", ref)
    if not match:
        raise ValueError(f"Неверный адрес ячейки {ref[:24]}.")
    n = 0
    for char in match[1].upper():
        n = n * 26 + ord(char) - 64
    return _num(n, _MAX_COLS)


class _Sheet:
    def __init__(self, name, tag):
        self.name, self.tag = name[:256], tag
        self.number = 0
        self.headers = {}

    def row(self, cells, number=None, repeat=1):
        first = _num(number if number is not None else self.number + 1)
        self.number = first + repeat - 1
        if not cells:
            return
        if self.number > _MAX_ROWS:
            raise ValueError("Слишком много строк на листе.")
        fields, raw, used = [], [], set()
        for col, value in sorted(cells.items()):
            letter = _letters(col)
            title = self.headers.get(col, letter)
            if title in used:
                title += f" ({letter})"
            used.add(title)
            fields.append([title, value])
            raw.append(f"{letter}{first}  {value}")
        # Retain row 1 even when it is a header. A merged report title may
        # precede the first row with several actual column names.
        if not self.headers or (len(self.headers) == 1 and len(cells) > 1):
            self.headers = {i: s.strip() for i, s in cells.items() if 0 < len(s.strip()) <= 256}
        label = f"строка {first}" if repeat == 1 else f"строки {first}–{self.number}"
        yield {"tag": self.tag, "line": first, "path": f"{self.name} / {label}",
               "fields": fields, "raw": "\n".join(raw), "context": [["Лист", self.name]]}


def _rich(node):
    # Ignore phonetic guides (rPh), which otherwise duplicate some original text.
    return "".join((e.text or "") if e.tag == "t" else (e.findtext("t") or "")
                   for e in node if e.tag in ("t", "r"))


def _formats(z):
    result, custom = [], {}
    if "xl/styles.xml" in z.NameToInfo:
        for block in _part(z, "xl/styles.xml", {"styleSheet"}, {"numFmt", "cellXfs"}):
            if block.tag == "numFmt":
                if len(custom) > 65536:
                    raise ValueError("Слишком много форматов Excel.")
                custom[block.get("numFmtId", "")[:16]] = block.get("formatCode", "")[:256]
            else:
                for style in block.findall("xf"):
                    code = style.get("numFmtId", "0")
                    fmt = custom.get(code, "")
                    if not fmt:
                        fmt = ("ymd" if code in {"14","15","16","17","27","28","29","30","31","34","35","36","50","51","52","53","54","55","56","57","58"}
                               else "hm" if code in {"18","19","20","21","32","33","45","47"}
                               else "ymdhm" if code == "22" else "")
                    result.append(re.sub(r'"[^"]*"|\\.|\[[^]]*\]', "", fmt.lower().split(";")[0]))
                if len(result) > 65536:
                    raise ValueError("Слишком много стилей Excel.")
    return result


def _formatted(value, fmt, year1904):
    if value.isdigit() and re.fullmatch(r"0{2,64}", fmt):
        return value.zfill(len(fmt))
    if not value or not re.search("[ydhs]", fmt):
        return value
    try:
        serial = float(value)
        if not 0 <= serial < 3000000 or (not year1904 and 60 <= serial < 61):
            return value
        epoch = dt.datetime(1904, 1, 1) if year1904 else dt.datetime(1899, 12, 30 if serial >= 61 else 31)
        value_dt = epoch + dt.timedelta(milliseconds=round(serial * 86400000))
        if "y" not in fmt and "d" not in fmt:
            return value_dt.time().isoformat() if serial < 1 else value
        if value_dt.time() == dt.time():
            return value_dt.date().isoformat()
        return value_dt.isoformat(sep=" ")
    except (OverflowError, ValueError):
        return value


def _excel(z, tag):
    parts, year1904 = _ordered_parts(z, True)
    styles, strings, size = _formats(z), [], 0
    if "xl/sharedStrings.xml" in z.NameToInfo:
        for item in _part(z, "xl/sharedStrings.xml", {"sst"}, {"si"}):
            value = _rich(item)
            size += len(value)
            if len(strings) >= 1000000 or size > 24 * _MIB:
                raise ValueError("Таблица общих строк Excel слишком велика.")
            strings.append(value)
    for name, label in parts:
        sheet = _Sheet(label, tag)
        for row in _part(z, name, {"worksheet"}, {"row"}):
            cells, col, size = {}, 0, 0
            for cell in row.findall("c"):
                col = _column(cell.get("r")) if cell.get("r") else _num(col + 1, _MAX_COLS)
                kind = cell.get("t", "n")
                value = cell.findtext("v") or ""
                if kind == "inlineStr":
                    inline = cell.find("is")
                    value = _rich(inline) if inline is not None else ""
                elif kind == "s" and value:
                    value = strings[_num(value.strip(), len(strings) - 1, 0)]
                elif kind == "b" and value:
                    value = "TRUE" if value in {"1", "true"} else "FALSE"
                elif kind == "n" and value:
                    style = _num(cell.get("s", "0"), 65535, 0)
                    if style < len(styles):
                        value = _formatted(value, styles[style], year1904)
                # Prefer the last value saved by the author. Never execute a formula.
                if not value and cell.findtext("f"):
                    value = "=" + cell.findtext("f")
                if value:
                    size += len(value)
                    if size > _MAX_ROW:
                        raise ValueError("Строка Excel длиннее 2 млн символов.")
                    cells[col] = value
            yield from sheet.row(cells, row.get("r"))


def _paragraph(node, odf=False):
    out, size = [], 0

    def append(text):
        nonlocal size
        if text:
            size += len(text)
            if size > _MAX_ROW:
                raise ValueError("Слишком длинный абзац офисного документа.")
            out.append(text)

    def visit(e):
        if e.tag in {"br", "line-break", "cr"}:
            append("\n")
        elif e.tag == "tab":
            append("\t")
        elif odf and e.tag == "s":
            append(" " * _num(e.get("c", "1"), 65536))
        elif e.tag not in {"binary-data", "script", "scripts"}:
            if odf or e.tag == "t":
                append(e.text)
            for child in e:
                visit(child)
                if odf:
                    append(child.tail)
    visit(node)
    return "".join(out)


def _slide(tag, number, parts, label=""):
    from readers import _pieces
    lines, size = [], 0
    for part in parts:
        size += len(part) + 1
        if size > _MAX_ROW:
            raise ValueError("Слишком много текста на одном слайде.")
        if part.strip():
            lines.append(part)
    location = f"Слайд {number}" + (f" / {label}" if label else "")
    yield from _pieces(tag, location, number, "\n".join(lines), [["Слайд", str(number)]])


def _powerpoint(z, tag):
    parts, _ = _ordered_parts(z, False)
    for number, (name, _) in enumerate(parts, 1):
        nodes = _part(z, name, {"sld"}, {"p"})
        yield from _slide(tag, number, (_paragraph(n) for n in nodes))
        for target in set(_links(z, name).values()):
            if target.startswith("ppt/notesSlides/") and target.endswith(".xml"):
                nodes = _part(z, target, {"notes"}, {"p"})
                yield from _slide(tag, number, (_paragraph(n) for n in nodes), "Заметки")


def _open_row(row, old=False):
    cells, col, size = {}, 1, 0
    for c in row:
        if old and c.tag == "Cell":
            col = _num(c.get("Index", str(col)), _MAX_COLS)
            repeat = 1
            data = c.find("Data")
            value = "".join(data.itertext()) if data is not None else ""
            if not value:
                value = c.get("Formula", "")
        elif not old and c.tag in {"table-cell", "covered-table-cell"}:
            repeat = _num(c.get("number-columns-repeated", "1"), _MAX_ROWS)
            pieces, length = [], 0
            for e in c.findall("p"):
                text = _paragraph(e, True)
                length += len(text) + 1
                if length > _MAX_ROW:
                    raise ValueError("Слишком длинный текст в ячейке OpenDocument.")
                pieces.append(text)
            value = "\n".join(pieces)
            if not value:
                value = next((c.get(k) for k in ("string-value", "date-value", "time-value", "boolean-value",
                                                "value", "formula") if c.get(k)), "")
        else:
            continue
        if value:
            size += len(value) * repeat
            if col + repeat - 1 > _MAX_COLS or size > _MAX_ROW:
                raise ValueError("Слишком много данных или повторений в строке таблицы.")
            for i in range(col, col + repeat):
                cells[i] = value
        col += repeat
        if old:
            col += _num(c.get("MergeAcross", "0"), _MAX_COLS, 0)
    return cells


def _document(stream, tag, kind):
    from readers import _pieces
    old = kind in {"xls", "doc"}
    roots = {"Workbook", "wordDocument"} if old else {"document", "document-content"}
    if kind in {"xls", "s"}:
        watch, units = ({"Worksheet"}, {"Row"}) if old else ({"table"}, {"table-row"})
        sheet = None
        for e in _units(stream, roots, units, watch):
            if e.tag in watch:
                sheet = _Sheet(e.get("Name" if old else "name", "Лист"), tag)
            elif sheet is not None:
                repeat = _num(e.get("number-rows-repeated", "1"))
                yield from sheet.row(_open_row(e, old), e.get("Index"), repeat)
    elif kind == "p":
        number, label, lines, size = 0, "", [], 0
        for e in _units(stream, roots, {"p", "h"}, {"page"}):
            if e.tag == "page":
                if number:
                    yield from _slide(tag, number, lines, label)
                number += 1
                label, lines, size = e.get("name", "")[:256], [], 0
            elif number:
                text = _paragraph(e, True)
                size += len(text) + 1
                if size > _MAX_ROW:
                    raise ValueError("Слишком много текста на одном слайде.")
                if text.strip():
                    lines.append(text)
        if number:
            yield from _slide(tag, number, lines, label)
    else:
        number = table_no = 0
        sheet = None
        for e in _units(stream, roots, {"p", "h", "table-row"}, {"table"}):
            if e.tag == "table":
                table_no += 1
                sheet = _Sheet(e.get("name") or f"Таблица {table_no}", tag)
            elif e.tag == "table-row" and sheet is not None:
                repeat = _num(e.get("number-rows-repeated", "1"))
                yield from sheet.row(_open_row(e), repeat=repeat)
                number += sum(1 for _ in e.iter("p"))
            else:
                number += 1
                yield from _pieces(tag, f"Абзац {number}", number, _paragraph(e, not old))


def iter_office(path: Path):
    from readers import _archive, _ZipSource
    ext = path.suffix.lower()
    tag = ext[1:].upper()
    if ext == ".xml":
        yield from iter_xml_file(path, office_only=True)
        return
    if ext in _FLAT:
        with path.open("rb") as stream:
            yield from _document(stream, tag, ext[-1])
        return
    try:
        if ext in _WORD:
            for record in _archive(path, True):
                record["tag"] = tag
                yield record
            return
        with _ZipSource(path.open("rb", buffering=0)) as source, zipfile.ZipFile(source) as z:
            if len(z.infolist()) > 10000 or len(z.NameToInfo) != len(z.infolist()):
                raise ValueError("Слишком много частей документа или повторяющиеся имена.")
            size = 0
            for info in z.infolist():
                if not info.filename.lower().endswith((".xml", ".rels")):
                    continue
                if info.flag_bits & 1:
                    raise ValueError("Документ защищён паролем.")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError("Метод сжатия офисного документа не поддерживается.")
                size += info.file_size
                if size > _ZIP_LIMIT or info.file_size > max(8 * _MIB, 500 * info.compress_size):
                    raise ValueError("Слишком большой объём или степень сжатия офисного документа.")
            if ext in _EXCEL:
                yield from _excel(z, tag)
            elif ext in _POWERPOINT:
                yield from _powerpoint(z, tag)
            elif ext in _ODF:
                if "content.xml" not in z.NameToInfo:
                    raise ValueError("В документе OpenDocument отсутствует content.xml.")
                with z.open("content.xml") as stream:
                    yield from _document(stream, tag, ext[-1])
            else:
                raise ValueError("Неизвестный формат офисного документа.")
    except (zipfile.BadZipFile, UnicodeError, EOFError, NotImplementedError, zlib.error) as exc:
        raise ValueError("Повреждённый, зашифрованный или неподдерживаемый офисный файл.") from exc
