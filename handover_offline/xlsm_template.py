"""Replace only the approved data rows of the selected, macro-enabled template."""

from hashlib import sha256
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZipFile

from snapshot import ExportError


TEMPLATE_SHA256 = '8695fed71c275ed055fcd62c0eaac4ed3178d8abbd1356eee684f3aa962cfba4'
STORE_PART = 'xl/worksheets/sheet5.xml'
MAIN_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
MAIN = '{' + MAIN_NS + '}'
DATA_START = b'<x:sheetData>'
DATA_END = b'</x:sheetData>'
LAYOUT = (
    ('students', 'ABCD', 'nttn', 20),
    ('slots', 'GHIJK', 'nnndd', 400),
    ('tasks', 'OPQR', 'nttt', 20),
    ('assignments', 'WXYZ', 'nnnn', 400),
)
OLE_ESCAPE = re.compile(r'_x[0-9a-f]{4}_', re.IGNORECASE)
XML_INVALID = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def _cells(tables):
    if set(tables) != {name for name, *_ in LAYOUT}:
        raise ExportError('完成版Excelの入力表が一致しません。')
    rows = {}
    for name, columns, kinds, limit in LAYOUT:
        records = tables[name]
        if len(records) > limit:
            raise ExportError(f'完成版Excelの行数上限を超えています（{name}）。')
        for row_number, record in enumerate(records, 2):
            if len(record) != len(columns):
                raise ExportError(f'完成版Excelの列数が一致しません（{name}）。')
            cells = rows.setdefault(row_number, [])
            for column, kind, value in zip(columns, kinds, record, strict=True):
                if kind == 't':
                    if (not isinstance(value, str) or XML_INVALID.search(value) or OLE_ESCAPE.search(value)
                            or len(value.encode('utf-16-le')) // 2 > 32767):
                        raise ExportError(f'Excelに同じ文字列で格納できない項目があります（{name}）。')
                elif kind == 'n':
                    if type(value) is not int or not -(2**31) <= value < 2**31:
                        raise ExportError(f'VBAの整数範囲に収まらない項目があります（{name}）。')
                elif type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
                    raise ExportError(f'授業時刻の形式が一致しません（{name}）。')
                cells.append((f'{column}{row_number}', kind, value))
    return rows


def _split_sheet(raw):
    prefix, opening, tail = raw.partition(DATA_START)
    data, closing, suffix = tail.partition(DATA_END)
    header, row_end, seed = data.partition(b'</x:row>')
    if not (opening and closing and row_end and header.startswith(b'<x:row r="1">')):
        raise ExportError('完成版Excelの内部表を特定できません。')
    return prefix + opening + header + row_end, seed, closing + suffix


def _cell_xml(address, kind, value):
    if kind == 't':
        text = escape(value, {'\r': '&#13;'})
        return f'<x:c r="{address}" t="inlineStr"><x:is><x:t xml:space="preserve">{text}</x:t></x:is></x:c>'
    return f'<x:c r="{address}" t="n"><x:v>{value}</x:v></x:c>'


def _row_xml(rows):
    pieces = []
    for row_number, cells in sorted(rows.items()):
        pieces.append(f'<x:row r="{row_number}">')
        pieces.extend(_cell_xml(*cell) for cell in cells)
        pieces.append('</x:row>')
    return ''.join(pieces).encode('utf-8')


def _verify_parts(original, output, expected_rows):
    if original.namelist() != output.namelist() or output.testzip() is not None:
        raise ExportError('作成したExcelのパッケージ構成またはCRCが一致しません。')
    for name in original.namelist():
        if name != STORE_PART and original.read(name) != output.read(name):
            raise ExportError('完成版ExcelのVBA・画面・数式など、変更対象外の部品が一致しません。')

    original_prefix, _, original_suffix = _split_sheet(original.read(STORE_PART))
    exported = output.read(STORE_PART)
    prefix, _, suffix = _split_sheet(exported)
    if (prefix, suffix) != (original_prefix, original_suffix):
        raise ExportError('内部データの見出しやシート設定が一致しません。')

    root = ET.fromstring(exported)
    data = root.find(MAIN + 'sheetData')
    actual_rows = list(data)[1:]
    if len(actual_rows) != len(expected_rows):
        raise ExportError('作成したExcelのデータ行数が一致しません。')
    for (row_number, cells), row in zip(sorted(expected_rows.items()), actual_rows, strict=True):
        if row.tag != MAIN + 'row' or row.attrib != {'r': str(row_number)} or len(row) != len(cells):
            raise ExportError('作成したExcelのデータ行・列の位置が一致しません。')
        for (address, kind, expected), cell in zip(cells, row, strict=True):
            expected_type = 'inlineStr' if kind == 't' else 'n'
            if (cell.tag != MAIN + 'c' or cell.attrib != {'r': address, 't': expected_type}
                    or len(cell) != 1 or cell.find(MAIN + 'f') is not None):
                raise ExportError('作成したExcelのセル位置・型が一致しません。')
            if kind == 't':
                node = cell.find(f'{MAIN}is/{MAIN}t')
                actual = (node.text or '') if node is not None else None
            else:
                number = cell.findtext(MAIN + 'v')
                actual = (int(number) if kind == 'n' else float(number)) if number is not None else None
            if actual != expected:
                raise ExportError('作成したExcelのデータ値が一致しません。')


def _check_version(template_blob):
    if sha256(template_blob).hexdigest() != TEMPLATE_SHA256:
        raise ExportError('完成版ExcelのSHA-256が承認済みの版と一致しません。')


def verify_xlsm(template_blob, payload, tables):
    """Read independent ZIP/XML structures and verify preservation and data matches."""
    _check_version(template_blob)
    rows = _cells(tables)
    try:
        with ZipFile(BytesIO(template_blob)) as original, ZipFile(BytesIO(payload)) as output:
            _verify_parts(original, output, rows)
    except (BadZipFile, KeyError, ET.ParseError, ValueError) as error:
        raise ExportError('作成したExcelを検証用に読み戻せません。') from error


def make_xlsm(template_blob, tables):
    """Return a new workbook with only A:D/G:K/O:R/W:Z data rows replaced."""
    _check_version(template_blob)
    rows = _cells(tables)
    stream = BytesIO()
    with ZipFile(BytesIO(template_blob)) as original, ZipFile(stream, 'w') as output:
        output.comment = original.comment
        for item in original.infolist():
            raw = original.read(item)
            if item.filename == STORE_PART:
                prefix, _, suffix = _split_sheet(raw)
                raw = prefix + _row_xml(rows) + suffix
            output.writestr(item, raw)
    payload = stream.getvalue()
    verify_xlsm(template_blob, payload, tables)
    return payload
