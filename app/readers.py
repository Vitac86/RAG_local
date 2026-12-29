"""Локальное потоковое чтение документов. Вызывающая сторона индексирует файл атомарно."""
from __future__ import annotations

import codecs
import csv
import io
import re
import zipfile
import zlib
from pathlib import Path
from xml.parsers import expat

BASIC = {".xml", ".zip", ".docx", ".txt", ".log", ".md", ".csv", ".tsv"}
_CHARS = 1800
_MIB = 1024 * 1024
_ZIP_LIMIT = 1024 * _MIB
_DOCX_PART = re.compile(r"word/(document|header[0-9]+|footer[0-9]+|footnotes|endnotes)\.xml\Z")


class _ZipSource(io.BufferedReader):
    """Ограничение памяти при чтении каталога ZIP ещё до построения ZipInfo."""
    def read(self, size=-1):
        if size > 8 * _MIB:
            raise ValueError("Каталог ZIP превышает 8 МиБ.")
        return super().read(size)


def _item(tag, path, line, fields, raw, context=None):
    return {"path": path, "line": line, "tag": tag, "fields": fields,
            "context": context or [], "raw": raw}


def _pieces(tag, path, line, value, context=None):
    # Перекрытие сохраняет слова и номера, пересекающие границу фрагмента.
    start, part = 0, 1
    while start < len(value):
        end = min(start + _CHARS, len(value))
        piece = value[start:end]
        label = path if len(value) <= _CHARS else f"{path} · часть {part}"
        if piece.strip():
            yield _item(tag, label, line, [["Текст", piece]], piece, context)
        if end == len(value):
            break
        start, part = end - 120, part + 1


def _encoding(source):
    prefix = source.peek(8192)[:8192]
    if prefix.startswith((b"PK\x03\x04", b"%PDF-")):
        raise ValueError("Содержимое файла не соответствует текстовому формату.")
    if prefix.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if prefix.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if b"\0" in prefix:
        for i, enc in ((1, "utf-16-le"), (0, "utf-16-be")):
            high = prefix[i::2]
            if high and high.count(b"\0") + high.count(b"\x04") > len(high) * .75:
                return enc
        raise ValueError("Обнаружены двоичные данные вместо текста.")
    # Судить по началу файла нельзя, длинные заголовки часто содержат только ASCII.
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while chunk := source.read(128 * 1024):
            if b"\0" in chunk:
                raise ValueError("Обнаружены двоичные данные вместо текста.")
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
        return "utf-8"
    except UnicodeDecodeError:
        return "cp1251"
    finally:
        source.seek(0)


def _paragraphs(stream, tag):
    lines, size, first, number = [], 0, 1, 0
    while True:
        raw = stream.readline(2 * _MIB + 1)
        if len(raw) > 2 * _MIB:
            raise ValueError(f"Строка {number + 1} длиннее 2 млн символов.")
        value = raw.rstrip("\r\n")
        if lines and (not value.strip() or size + len(value) > _CHARS
                      or (tag == "MD" and value.startswith("#"))):
            where = f"Строки {first}–{number}" if first != number else f"Строка {first}"
            yield from _pieces(tag, where, first, "\n".join(lines))
            lines, size = [], 0
        if not raw:
            break
        number += 1
        if not value.strip():
            continue
        if tag == "LOG" or len(value) > _CHARS:
            yield from _pieces(tag, f"Строка {number}", number, value)
        else:
            if not lines:
                first = number
            lines.append(value)
            size += len(value) + 1


def _table(stream, tag):
    first = stream.readline(131073)
    pos = 1
    while first and not first.strip():
        first = stream.readline(131073)
        pos += 1
    if not first:
        return
    if tag == "TSV":
        sep = "\t"
    elif first.rstrip("\r\n").lower() in {"sep=;", "sep=,", "sep=|", "sep=\t"}:
        sep = first[4]
        first, pos = stream.readline(131073), pos + 1
    else:
        def count(sep):
            return len(next(csv.reader([first], delimiter=sep)))
        sep = max(",;\t|", key=count)
    raw = []

    def next_lines():
        line, n = first, 0
        while line:
            if not raw:
                n = 0
            n += len(line)
            if n > 131072:
                raise ValueError("Запись таблицы длиннее 131 072 символов.")
            raw.append(line)
            yield line
            line = stream.readline(131073)

    rows = csv.reader(next_lines(), delimiter=sep, strict=True)
    titles = None
    try:
        for cells in rows:
            start = pos + rows.line_num - len(raw)
            original = "".join(raw).rstrip("\r\n")
            raw.clear()
            if not cells:
                continue
            if len(cells) > 4096:
                raise ValueError("В таблице больше 4096 столбцов.")
            if titles is None:
                titles = [s.strip() for s in cells]
                continue
            fields = []
            for n in range(max(len(titles), len(cells))):
                key = (titles[n] if n < len(titles) else "") or f"Колонка {n + 1}"
                fields.append([key, cells[n] if n < len(cells) else ""])
            yield _item(tag, f"Строка {start}", start, fields, original)
    except csv.Error as exc:
        raise ValueError(f"Не удалось разобрать таблицу около строки {pos + rows.line_num - 1}.") from exc


def _word(stream, part):
    """Текст WordprocessingML, включая таблицы. Стили оформления не индексируются."""
    word = {"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
            "http://purl.oclc.org/ooxml/wordprocessingml/main"}
    parser = expat.ParserCreate(namespace_separator="|")
    queue, tables, rows, paras = [], [], [], []
    depth, no, table_no, text_depth = 0, 0, 0, 0
    main = part == "word/document.xml"
    context = [] if main else [["Часть DOCX", part]]
    prefix = "" if main else part + " / "

    def local(qname):
        ns, _, name = qname.rpartition("|")
        return name if ns in word else ""

    def append(value):
        if paras:
            p = paras[-1]
            p["size"] += len(value)
            if p["size"] > 2 * _MIB:
                raise ValueError("Слишком длинный абзац в DOCX.")
            p["text"].append(value)

    def chars(value):
        if text_depth:
            append(value)

    def start(qname, attrs):
        nonlocal depth, no, table_no, text_depth
        depth += 1
        name = local(qname)
        if depth == 1 and (not name or (main and name != "document")):
            raise ValueError(f"Проверьте структуру DOCX в {part}.")
        if depth > 256:
            raise ValueError("Слишком большая вложенность DOCX.")
        if name == "p":
            no += 1
            paras.append({"no": no, "text": [], "size": 0})
        elif name == "t":
            text_depth += 1
        elif name in ("tab", "br", "cr", "noBreakHyphen"):
            append({"tab": "\t", "noBreakHyphen": "‑"}.get(name, "\n"))
        elif name == "tbl":
            table_no += 1
            tables.append([table_no, 0])
        elif name == "tr" and tables:
            tables[-1][1] += 1
            rows.append({"no": no + 1, "cells": [], "size": 0, "table": tuple(tables[-1])})
        elif name == "tc" and rows:
            rows[-1]["cells"].append([])
            if len(rows[-1]["cells"]) > 4096:
                raise ValueError("В таблице DOCX больше 4096 столбцов.")

    def end(qname):
        nonlocal depth, text_depth
        depth -= 1
        name = local(qname)
        if name == "t":
            text_depth -= 1
        elif name == "p":
            p = paras.pop()
            value = "".join(p["text"])
            if not value.strip():
                return
            if rows and rows[-1]["cells"]:
                row = rows[-1]
                row["size"] += len(value) + 1
                if row["size"] > 2 * _MIB:
                    raise ValueError("Слишком длинная строка таблицы DOCX.")
                row["cells"][-1].append(value)
            else:
                queue.extend(_pieces("DOCX", prefix + f"Абзац {p['no']}", p["no"], value, context))
        elif name == "tr" and rows:
            row = rows.pop()
            table, number = row["table"]
            where = prefix + f"Таблица {table} / Строка {number}"
            values = ["\n".join(cell) for cell in row["cells"]]
            raw = "\t".join(values)
            if len(raw) > _CHARS:
                queue.extend(_pieces("DOCX", where, row["no"], raw, context))
            elif raw.strip():
                pairs = [[f"Ячейка {i}", x] for i, x in enumerate(values, 1)]
                queue.append(_item("DOCX", where, row["no"], pairs, raw, context))
        elif name == "tbl":
            tables.pop()

    def forbidden(*args):
        raise ValueError("DTD и внешние сущности в DOCX запрещены.")

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = chars
    consumed = 0
    try:
        while True:
            data = stream.read(65536)
            parser.Parse(data, not data)
            consumed += len(data)
            if consumed - parser.CurrentByteIndex > 8 * _MIB:
                raise ValueError("Слишком длинная конструкция в XML документа DOCX.")
            yield from queue
            queue.clear()
            if not data:
                break
    except (expat.ExpatError, LookupError) as exc:
        raise ValueError(f"Повреждён документ DOCX в {part}, строка {parser.ErrorLineNumber}.") from exc
    finally:
        parser.StartElementHandler = parser.EndElementHandler = None
        parser.CharacterDataHandler = None


def _archive(path, word):
    with _ZipSource(path.open("rb", buffering=0)) as source, zipfile.ZipFile(source) as archive:
        if len(archive.infolist()) > 10000:
            raise ValueError("В архиве больше 10 000 элементов.")
        selected, names, size = [], set(), 0
        for info in archive.infolist():
            name = info.filename
            ext = Path(name).suffix.casefold()
            include = _DOCX_PART.fullmatch(name) if word else ext in (CODE | {'.xml','.txt','.md','.log','.csv','.tsv'})
            if not word and any(x in ('.git','.svn','node_modules','.venv','__pycache__') for x in Path(name).parts):
                continue
            if info.is_dir() or not include:
                continue
            if name in names:
                raise ValueError(f"Повторяющееся имя в архиве — {name}.")
            names.add(name)
            if info.flag_bits & 1:
                raise ValueError(f"Файл {name} защищён паролем.")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError(f"Для {name} требуется ZIP со сжатием Deflate или без сжатия.")
            size += info.file_size
            if size > _ZIP_LIMIT or info.file_size > max(8 * _MIB, 500 * info.compress_size):
                raise ValueError("Слишком большой объём или степень сжатия данных в архиве.")
            selected.append(info)
        if word and "word/document.xml" not in names:
            raise ValueError("Отсутствует основная часть DOCX.")
        if not selected:
            raise ValueError("Архив не содержит XML или поддерживаемых текстовых файлов.")
        for info in selected:
            name = info.filename
            try:
                with archive.open(info) as member:
                    if word:
                        yield from _word(member, name)
                    else:
                        from xmlreader import iter_xml
                        from code_reader import _records, _text, _rtf
                        suffix=Path(name).suffix.casefold()
                        if suffix=='.xml':
                            contents=iter_xml(member)
                        elif suffix in ('.csv','.tsv','.txt','.md','.log'):
                            buf=io.BufferedReader(member)
                            txt=io.TextIOWrapper(buf,encoding=_encoding(buf),newline='')
                            contents=(_table if suffix in ('.csv','.tsv') else _paragraphs)(txt,suffix[1:].upper())
                        else:
                            buf=io.BufferedReader(member)
                            contents=_records(_rtf(buf) if suffix=='.rtf' else _text(buf),suffix[1:].upper())
                        for hit in contents:
                            hit["path"] = name + " / " + hit["path"].lstrip("/")
                            hit["context"] = [*hit["context"], ["Архивный файл", name]]
                            yield hit
            except (ValueError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
                raise ValueError(f"Ошибка чтения {name} внутри архива. {exc}") from exc


def iter_basic(path: Path):
    ext = path.suffix.lower()
    if ext not in BASIC:
        raise ValueError(f"Формат {ext} не поддерживается.")
    if ext in (".zip", ".docx"):
        try:
            yield from _archive(path, ext == ".docx")
        except (zipfile.BadZipFile, UnicodeError, EOFError, NotImplementedError, zlib.error) as exc:
            raise ValueError("Повреждённый или неподдерживаемый архив ZIP/DOCX.") from exc
        return
    with path.open("rb") as source:
        if ext == ".xml":
            from xmlreader import iter_xml
            yield from iter_xml(source)
            return
        try:
            with io.TextIOWrapper(source, encoding=_encoding(source), newline="") as stream:
                reader = _table if ext in (".csv", ".tsv") else _paragraphs
                yield from reader(stream, ext[1:].upper())
        except UnicodeError as exc:
            raise ValueError("Не удалось прочитать текст. Сохраните файл в UTF-8 или Windows-1251.") from exc


# Расширенные форматы настольной версии. Дополнительные библиотеки лежат
# в vendor и загружаются только при чтении соответствующего формата.
import sys
import email.policy
import email.parser
from html.parser import HTMLParser
from code_reader import EXTENSIONS as CODE, iter_code
from office_reader import EXTENSIONS as OFFICE, iter_office, iter_xml_file

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
EXTENSIONS = BASIC | CODE | OFFICE | {'.pdf', '.xls', '.eml'}
BINARY = frozenset(('.png .jpg .jpeg .bmp .gif .svgz .heic .tif .tiff .webp .ico .avif .mp3 .wav '
    '.mp4 .avi .mkv .wmv .aac .mov .webm .flac .mov .doc .ppt .exe .dll .pdb .a .o .class .obj '
    '.pyd .so .bin .com .msi .rar .7z .gz .tgz .bz2 .tar .xz .jar .pyc .pyo .db .db3 .sqlite '
    '.sqlite3 .otf .ttf .woff .woff2 .psd .iso .msg .xlsxbin .xlsb .dmg .apk .pak').split())


def _pdf(path):
    from pypdf import PdfReader
    if path.stat().st_size>384*_MIB:
        raise ValueError('PDF больше 384 МБ. Разделите документ на части.')
    with path.open('rb') as f:
        try:
            pdf=PdfReader(f,strict=False)
            if pdf.is_encrypted:
                raise ValueError('Защищённый PDF. Нужна открытая копия документа.')
            for n,page in enumerate(pdf.pages,1):
                text=(page.extract_text() or '').strip()
                if text:
                    yield from _pieces('PDF', f'Страница {n}', n, text)
                else:
                    yield _item('PDF',f'Страница {n} · нет текста', n,
                                [['Распознавание','Страница без извлекаемого текста. Возможно, потребуется OCR.']],'')
        except ValueError:
            raise
        except Exception as e:
            raise ValueError('Не удалось прочитать PDF. '+str(e)[:160]) from e


def _xls(path):
    import xlrd
    if path.stat().st_size>128*_MIB:
        raise ValueError('Размер XLS больше 128 МБ.')
    try:
        book=xlrd.open_workbook(str(path),on_demand=True,use_mmap=False)
    except Exception as e:
        raise ValueError('Не удалось прочитать книгу XLS. '+str(e)[:160]) from e
    try:
        for i in range(book.nsheets):
            sheet=book.sheet_by_index(i)
            for n in range(sheet.nrows):
                values=[]
                for cell in sheet.row(n):
                    value=cell.value
                    if cell.ctype==xlrd.XL_CELL_DATE:
                        try:
                            value=xlrd.xldate_as_datetime(value,book.datemode).isoformat(' ')
                        except (ValueError,OverflowError):
                            pass
                    if isinstance(value,float) and value.is_integer():
                        value=int(value)
                    values.append(str(value))
                if n==0:
                    header=values.copy()
                if any(values):
                    fields=[[(header[j] if n and header[j] else f'Столбец {j+1}'),v] for j,v in enumerate(values) if v]
                    yield _item('XLS',f'{sheet.name} · строка {n+1}',n+1,fields,'\t'.join(values),[['Лист',sheet.name]])
            book.unload_sheet(i)
    finally:
        book.release_resources()


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values=[]
        self.hidden=False

    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):
            self.hidden=True

    def handle_endtag(self,tag):
        if tag in ('script','style'):
            self.hidden=False

    def handle_data(self,data):
        if not self.hidden:
            self.values.append(data)


def _mail(path):
    if path.stat().st_size>64*_MIB:
        raise ValueError('Письмо больше 64 МБ.')
    with path.open('rb') as stream:
        m=email.parser.BytesParser(policy=email.policy.default).parse(stream)
    ctx=[[k,str(m[k])] for k in ('Subject','From','To','Date') if m.get(k)]
    body=m.get_body(preferencelist=('plain','html'))
    text=body.get_content() if body else ''
    if body and body.get_content_type()=='text/html':
        parser=_Text()
        parser.feed(text)
        text=' '.join(parser.values)
    if not text.strip() and ctx:
        yield _item('EML','Заголовок',1,ctx,'\n'.join(k+' '+v for k,v in ctx))
    else:
        yield from _pieces('EML','Текст письма',1,text,ctx)


def looks_text(path):
    with path.open('rb') as f:
        start=f.read(16384)
    if not start:
        return False
    if start.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE,codecs.BOM_UTF8)):
        return True
    if b'\x00' in start or start.startswith((b'%PDF',b'MZ\x90',b'PK\x03\x04')):
        return False
    return sum(ch<32 and ch not in (9,10,12,13) for ch in start)<max(1,len(start)//100)


def iter_file(path):
    ext=path.suffix.lower()
    if ext=='.xml':
        yield from iter_xml_file(path)
    elif ext in BASIC:
        yield from iter_basic(path)
    elif ext in OFFICE:
        yield from iter_office(path)
    elif ext=='.pdf':
        yield from _pdf(path)
    elif ext=='.xls':
        yield from _xls(path)
    elif ext=='.eml':
        yield from _mail(path)
    elif ext in CODE or (ext not in BINARY and looks_text(path)):
        yield from iter_code(path)
    else:
        raise NameOnly('Двоичный формат. Доступен поиск по имени файла.')


class NameOnly(ValueError):
    """Файл доступен для поиска по имени, но его содержимое не индексируется."""

