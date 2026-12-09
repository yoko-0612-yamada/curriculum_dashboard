"""Individual, offline TECH MAP PDF. Consumes confirmed projections, never progress files."""
from datetime import date
from io import BytesIO
from pathlib import Path
import hashlib
import os
import re
import threading
import unicodedata
import tech_map_events as events

NOTICES = (
    'TECH MAPは、これまで教室でどんな技術を学んできたかを振り返るためのものです。',
    '技術の習熟度や能力を評価する成績表ではありません。',
    'すべての項目を埋める必要もありません。',
)
ICON_TEXT = {'scratch': 'S', 'python': 'Py', 'unity': 'U', 'html': '<>',
             'css': '{}', 'javascript': 'JS', 'machine_learning': 'ML',
             'deep_learning': 'DL', 'generative_ai': 'AI'}
_FONT_LOCK = threading.RLock()


class PdfError(ValueError):
    """Short, teacher-facing generation failure; no partial download."""


def eligible_items(review):
    return sorted((r for r in review.get('items', [])
                   if r.get('include') is True and r.get('record_status') == 'explicit_record'
                   and r.get('current_milestone') in (*events.EXPERIENCE_MILESTONES, events.COMPLETION)),
                  key=lambda r: r['display_order'])


def prepare_pdf(confirmed, latest, *, acknowledged=False, created_on=None):
    """Authorize a fresh review and project only printable fields. Does not read or save."""
    if (not confirmed.get('signature') or confirmed.get('student_id') != latest.get('student_id')
            or confirmed['signature'] != latest.get('signature')):
        raise PdfError('内容が変更されています。再確認してください。')
    if (latest.get('readiness') not in ('READY', 'REVIEW') or latest.get('blocking_errors')
            or not str(latest.get('student_display_name', '')).strip()):
        raise PdfError('確認内容に問題があるためPDFを作成できません。再確認してください。')
    if latest['readiness'] == 'REVIEW' and not acknowledged:
        raise PdfError('確認事項を確認し、確認チェックを入れてください。')
    items = eligible_items(latest)
    if not items:
        raise PdfError('現在PDFへ掲載できる明示記録がありません。')
    # display_status comes from Phase C's shared presentation definition, not a PDF label table.
    fields = ('technology_id', 'technology_display_name', 'display_status', 'icon_key',
              'display_order', 'milestone_event_date', 'criteria_version', 'mapping_version')
    projected = []
    for r in items:
        item = {k: r[k] for k in fields}
        stamp = r.get('completion_stamp')
        if stamp and r['current_milestone'] != events.COMPLETION:
            item['display_status'] = events.MILESTONE_LABELS[r['current_milestone']]
            item['stamp_status'] = events.MILESTONE_LABELS[events.COMPLETION]
        projected.append(item)
    return dict(student_display_name=latest['student_display_name'],
                created_on=(created_on or date.today()).isoformat(),
                config_version=latest.get('config_version'),
                items=projected, notices=list(NOTICES))


def safe_filename(name, created_on):
    day = date.fromisoformat(str(created_on)).strftime('%Y%m%d')
    name = unicodedata.normalize('NFKC', str(name))
    name = ''.join(c for c in name if not unicodedata.category(c).startswith('C'))
    name = re.sub(r'[<>:"/\\|?*\s]+', '_', name).strip(' ._')[:48].rstrip(' ._')
    return 'TECH_MAP_' + (name or 'student') + '_' + day + '.pdf'


def _font_path(explicit=None):
    configured = explicit or os.environ.get('TECH_MAP_PDF_FONT')
    candidates = [Path(configured)] if configured else [
        Path('/Library/Fonts/Arial Unicode.ttf'),
        Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msgothic.ttc',
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise PdfError('日本語フォントが見つかりません。管理者にPDF用フォントの設定を確認してください。')


def generate_pdf(document, *, font_path=None):
    """Printable intermediate data -> complete PDF bytes, with an embedded local font.

    No application data reads, network access, output files, or state inference.
    Explicit font paths allow the same renderer to be used on Mac and Windows.
    """
    try:
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.colors import HexColor
    except ImportError as exc:
        raise PdfError('PDF生成ライブラリが未導入です。管理者にReportLabの導入を確認してください。') from exc
    items = document.get('items', [])
    if not 1 <= len(items) <= 9:
        raise PdfError('PDF掲載件数を確認してください（1〜9件）。')
    path = _font_path(font_path)
    # ReportLab's font registry and subset resources are shared; serialize PDF builds.
    with _FONT_LOCK:
        try:
            font_name = 'TechMapJP_' + hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]
            if font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font_name, str(path)))
            font = pdfmetrics.getFont(font_name)
            texts = [document['student_display_name'], 'TECH MAP', '学びの経験を振り返ろう',
                     '作成日：' + document['created_on'], '経験日：', ' さん'] + list(document['notices'])
            for row in items:
                texts.extend([row['technology_display_name'], row['display_status'],
                              row['milestone_event_date'], row.get('stamp_status',''), ICON_TEXT.get(row['icon_key'], '+')])
            if any(ord(c) not in font.face.charToGlyph for t in texts for c in str(t) if not c.isspace()):
                raise PdfError('PDF用フォントに表示できない文字があります。表示名またはフォントを確認してください。')
            output = BytesIO()
            c = canvas.Canvas(output, pagesize=A4, invariant=1, pageCompression=1)
            c.setTitle('TECH MAP')
            c.setAuthor('LUMAI')
            width, height = A4
            ink, accent, muted = '#253F48', '#267D83', '#50656C'

            def lines(value, size, available):
                result, line = [], ''
                for char in str(value):
                    if char == '\n' or (line and pdfmetrics.stringWidth(line + char, font_name, size) > available):
                        result.append(line); line = ''
                    if char != '\n': line += char
                return result + [line]

            def text(value, x, top, size, available, max_lines, color=ink):
                wrapped = lines(value, size, available)
                if len(wrapped) > max_lines:
                    raise PdfError('表示名または文言が長すぎます。短くして再確認してください。')
                c.setFillColor(HexColor(color)); c.setFont(font_name, size)
                for i, line in enumerate(wrapped):
                    c.drawString(x, height - top - size - i * size * 1.4, line)

            c.setFillColor(HexColor('#FAFCFB')); c.rect(0, 0, width, height, fill=1, stroke=0)
            c.setFillColor(HexColor(accent)); c.rect(34, height - 43, 42, 4, fill=1, stroke=0)
            text('TECH MAP', 34, 55, 26, width - 68, 1)
            text('学びの経験を振り返ろう', 34, 96, 11, width - 68, 1, muted)
            text(document['student_display_name'] + ' さん', 34, 124, 16, width - 68, 2)
            text('作成日：' + document['created_on'], 34, 176, 9, width - 68, 1, muted)
            columns = 2 if len(items) <= 6 else 3
            gap = 12
            card_width = (width - 68 - gap * (columns - 1)) / columns
            for index, row in enumerate(items):
                x = 34 + (index % columns) * (card_width + gap)
                top = 214 + (index // columns) * 170
                c.setFillColor(HexColor('#FFFFFF')); c.setStrokeColor(HexColor('#D3E2E1'))
                c.roundRect(x, height - top - 158, card_width, 158, 10, fill=1, stroke=1)
                c.setFillColor(HexColor('#E7F2EF'))
                c.circle(x + 25, height - top - 25, 14, fill=1, stroke=0)
                text(ICON_TEXT.get(row['icon_key'], '+'), x + 13, top + 17, 11, 28, 1, accent)
                text(row['technology_display_name'], x + 13, top + 46, 13, card_width - 26, 3)
                text(row['display_status'], x + 13, top + 104, 11, card_width - 26, 1, accent)
                if row.get('stamp_status'):
                    text(row['stamp_status'], x + 13, top + 122, 10, card_width - 26, 1, accent)
                if row['milestone_event_date']:
                    text('経験日：' + row['milestone_event_date'], x + 13, top + 143, 8, card_width - 26, 1, muted)
            c.setStrokeColor(HexColor('#D3E2E1')); c.line(34, 125, width - 34, 125)
            top = height - 109
            for notice in document['notices']:
                wrapped = lines(notice, 9, width - 68)
                text(notice, 34, top, 9, width - 68, 2, muted)
                top += len(wrapped) * 12.6 + 6
            c.showPage(); c.save()
            data = output.getvalue()
            if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
                raise PdfError('PDFを正常に作成できませんでした。もう一度お試しください。')
            return data
        except PdfError:
            raise
        except Exception as exc:
            raise PdfError('PDFを作成できませんでした。フォントと表示内容を管理者に確認してください。') from exc
