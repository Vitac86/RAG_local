"""Incremental, read-only XML record extraction. Only the standard library is needed.

An attributed node is its own record. Single scalar child elements stay with
their parent, repeated scalar siblings become separate records. Container
nodes with no data are skipped. A record inherits ancestor attributes and
scalar fields already read, never the contents of another complex record.
'raw' is reconstructed XML, not an exact reproduction of the source bytes.
"""
from __future__ import annotations

import codecs
import io
import re
from dataclasses import dataclass, field
from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr

_BLOCK = 16384
_MAX_DEPTH = 96
_MAX_FIELDS = 2048
_MAX_CHARS = 2 * 1024 * 1024
_MAX_CONTEXT = 256 * 1024
_MAX_TOKEN = 8 * 1024 * 1024
_MAX_NAME = 512


def _encoding(head):
    # Expat handles XML declarations, including Windows-1251, natively.
    if head.startswith((b'\xff\xfe', b'\xfe\xff', b'<\0', b'\0<')):
        return "UTF-16"
    if head.startswith(codecs.BOM_UTF8) or re.match(br'^<\?xml\s', head):
        return None
    # Some older reports omit the declaration. Don't treat the final
    # incomplete UTF-8 character in this first block as a decoding error.
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)
    except UnicodeDecodeError:
        return "windows-1251"
    return None


def _local(name):
    return name.rsplit(":", 1)[-1]


def _reject(*args):
    raise ValueError("DTD и внешние сущности XML запрещены.")


def _require(ok, msg):
    if not ok:
        raise ValueError("Превышено ограничение XML: " + msg)


@dataclass(slots=True)
class _Node:
    name: str
    path: str
    line: int
    attrs: dict
    pairs: list
    size: int
    text: io.StringIO = field(default_factory=io.StringIO)
    counts: dict = field(default_factory=dict)
    simple: dict = field(default_factory=dict)
    branches: bool = False
    inherited: list | None = None

    def add_size(self, extra):
        self.size += extra
        _require(self.size <= _MAX_CHARS, "более 2 млн знаков в одной записи.")

    def fields(self):
        return self.pairs + [[key, value] for key, (_, value) in self.simple.items()]

    def fragment(self, text):
        attr = "".join(f" {key}={quoteattr(val)}" for key, val in self.attrs.items())
        if not (text or self.simple or self.branches):
            return f"<{self.name}{attr}/>"
        body = [escape(text)] if text else []
        for child, value in self.simple.values():
            body.append(child.fragment(value))
        if self.branches:
            body.append("<!-- Вложенные записи показаны отдельно -->")
        return f"<{self.name}{attr}>" + "".join(body) + f"</{self.name}>"


class _Reader:
    def __init__(self, encoding):
        self.parser = expat.ParserCreate(encoding)
        self.parser.StartDoctypeDeclHandler = _reject
        self.parser.EntityDeclHandler = _reject
        self.parser.ExternalEntityRefHandler = _reject
        self.parser.StartElementHandler = self.start
        self.parser.EndElementHandler = self.end
        self.parser.CharacterDataHandler = self.characters
        self.stack = []
        self.ready = []

    def start(self, name, attrs):
        _require(len(self.stack) < _MAX_DEPTH, "глубина более 96 уровней.")
        _require(len(attrs) <= _MAX_FIELDS, "слишком много атрибутов.")
        _require(len(name) <= _MAX_NAME and all(len(k) <= _MAX_NAME for k in attrs),
                 "имя длиннее 512 знаков.")
        tag = _local(name)
        path, number = "", 1
        if self.stack:
            parent = self.stack[-1]
            path = parent.path
            number = parent.counts.get(tag, 0) + 1
            parent.counts[tag] = number
            _require(len(parent.counts) <= _MAX_FIELDS, "слишком много разных имён дочерних полей.")
            # At the second occurrence we can distinguish an array of values
            # from an ordinary scalar column, retaining at most the first.
            if tag in parent.simple:
                prev, value = parent.simple.pop(tag)
                parent.size -= prev.size
                parent.inherited = None
                self.emit(prev, value)

        pairs = [[_local(k), v] for k, v in attrs.items()
                 if k != "xmlns" and not k.startswith("xmlns:")
                 and k not in ("xsi:noNamespaceSchemaLocation", "xsi:schemaLocation")]
        node = _Node(name, f"{path}/{tag}[{number}]", self.parser.CurrentLineNumber,
                     attrs, pairs, 0)
        node.add_size(len(name) + sum(len(k) + len(v) for k, v in attrs.items()))
        self.stack.append(node)

    def characters(self, data):
        if self.stack:
            node = self.stack[-1]
            # Do not accumulate indentation between millions of siblings.
            if node.counts and not data.strip() and not node.text.tell():
                return
            node.add_size(len(data))
            node.text.write(data)

    def end(self, name):
        node = self.stack.pop()
        value = node.text.getvalue().strip()
        node.text.close()
        if self.stack and not node.counts and not node.attrs:
            parent = self.stack[-1]
            tag = _local(name)
            if parent.counts[tag] == 1:
                parent.add_size(node.size)
                parent.simple[tag] = (node, value)
                parent.inherited = None
                _require(len(parent.pairs) + len(parent.simple) <= _MAX_FIELDS,
                         "более 2048 полей в записи.")
                return
        self.emit(node, value)

    def emit(self, node, value):
        if self.stack:
            self.stack[-1].branches = True
        pairs = node.fields()
        if value or (not pairs and not node.counts and not node.attrs):
            pairs.append(["#text", value])
        if not pairs:
            return

        # Reuse immutable snapshots across siblings. For millions of XML
        # records this avoids constructing the same header on every event.
        context = self.stack[-1].inherited if self.stack else []
        if context is None:
            context = []
            size = 0
            for parent in reversed(self.stack):
                fields = parent.fields()
                size += sum(len(k) + len(v) for k, v in fields)
                _require(size <= _MAX_CONTEXT and len(context) + len(fields) <= _MAX_FIELDS,
                         "слишком большой контекст родительских полей.")
                context.extend(fields)
            self.stack[-1].inherited = context
        self.ready.append(dict(path=node.path, line=node.line, tag=_local(node.name),
                               fields=pairs, context=context, raw=node.fragment(value)))

    def close(self):
        # Break reference cycles as soon as the current file is processed.
        self.parser.StartElementHandler = None
        self.parser.EndElementHandler = None
        self.parser.CharacterDataHandler = None


def iter_xml(stream):
    """Yield records from a binary stream (including non-seekable ZIP members).

    Errors may occur late in the stream. Index each document in a transaction.
    """
    block = stream.read(_BLOCK)
    reader = _Reader(_encoding(block))
    consumed = 0
    try:
        while True:
            reader.parser.Parse(block, not block)
            consumed += len(block)
            _require(consumed - reader.parser.CurrentByteIndex <= _MAX_TOKEN,
                     "слишком длинная конструкция XML.")
            for record in reader.ready:
                # The caller owns its own list, independent of the cache.
                record["context"] = [pair.copy() for pair in record["context"]]
                yield record
            reader.ready.clear()
            if not block:
                break
            block = stream.read(_BLOCK)
    except (expat.ExpatError, LookupError, UnicodeError) as exc:
        raise ValueError(f"Ошибка XML, строка {reader.parser.CurrentLineNumber}: {exc}") from exc
    finally:
        reader.close()
