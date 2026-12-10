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
    'このマップは、教室で取り組んだ学びの記録です。',
    '技術全般の習得を証明するものではありません。',
    'すべての項目を埋める必要もありません。',
)
SUBTITLE = 'ふれて、つくって、広がる。わたしの学びの地図'
STAMP_NOTICE = '完了：教室で取り組んだ学びが、一区切りついたしるしです。'
# Presentation only, adapted from prototype_tech_map/generate.py; no mapping or state rules.
TECH_DETAILS = {
    'scratch': ('つくって動かす', 'ブロックで作品を動かす'),
    'python': ('つくって動かす', '文字でプログラムを作る'),
    'unity': ('つくって動かす', '3Dやゲームを作る'),
    'html': ('Webをつくる', 'Webページの中身を作る'),
    'css': ('Webをつくる', 'Webページの見た目を作る'),
    'javascript': ('Webをつくる', 'Webページに動きをつける'),
    'machine_learning': ('AIにふれる', 'データからパターンを見つける'),
    'deep_learning': ('AIにふれる', '画像や音の特徴を学ぶAI'),
    'generative_ai': ('AIにふれる', 'AIと考えたり作ったりする'),
}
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
        item['date_label'] = events.date_label(r['current_milestone'])
        if stamp and r['current_milestone'] != events.COMPLETION:
            item['display_status'] = events.MILESTONE_LABELS[r['current_milestone']]
            item['stamp_status'] = events.MILESTONE_LABELS[events.COMPLETION]
            item['completion_event_date'] = stamp['event_date']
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
            texts = [document['student_display_name'], 'TECH MAP', SUBTITLE, STAMP_NOTICE, 'どんな技術に出会ったかな？',
                     'MAP更新日：' + document['created_on'], '経験日：', '完了日：', ' さん'] + list(document['notices'])
            for row in items:
                texts.extend([row['technology_display_name'], row['display_status'],
                              row['milestone_event_date'], row.get('completion_event_date',''), row.get('stamp_status',''), *TECH_DETAILS.get(row['technology_id'], ('学びの記録', ''))])
            if any(ord(c) not in font.face.charToGlyph for t in texts for c in str(t) if not c.isspace()):
                raise PdfError('PDF用フォントに表示できない文字があります。表示名またはフォントを確認してください。')
            output = BytesIO()
            c = canvas.Canvas(output, pagesize=A4, invariant=1, pageCompression=1)
            c.setTitle('TECH MAP')
            c.setAuthor('LUMAI')
            width, height = A4
            ink, accent, muted = '#203D44', '#287D78', '#586E73'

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

            def line(x, top, x2, top2, color='#CEDBD9', weight=.8):
                c.setStrokeColor(HexColor(color)); c.setLineWidth(weight)
                c.line(x, height-top, x2, height-top2)

            def circle(x, top, radius, fill, stroke=None):
                c.setFillColor(HexColor(fill)); c.setStrokeColor(HexColor(stroke or fill))
                c.circle(x, height-top, radius, fill=1, stroke=1)

            def rect(x, top, w, h, fill='#FFFFFF', stroke='#CEDBD9', radius=10):
                c.setFillColor(HexColor(fill)); c.setStrokeColor(HexColor(stroke)); c.setLineWidth(.7)
                c.roundRect(x, height-top-h, w, h, radius, fill=1, stroke=1)

            def icon(x, top, key):
                # Reuse the prototype's simple offline vector artwork, keyed by icon_key.
                light = '#ECF5F2'
                circle(x, top, 24, light)
                def ln(a, b, d, e): line(x+a, top+b, x+d, top+e, accent, 1.8)
                if key in ('scratch', 'unity'):
                    rect(x-16, top-10, 32, 20, light, accent, 6)
                    ln(-11,0,-3,0); ln(-7,-4,-7,4)
                    circle(x+8,top-3,1.7,accent); circle(x+12,top+3,1.7,accent)
                elif key in ('python', 'javascript'):
                    text('{ }', x-16, top-17, 22, 38, 1, accent)
                elif key in ('html', 'css'):
                    rect(x-16, top-13, 32, 26, light, accent, 3); ln(-16,-6,16,-6)
                    if key == 'html': text('</>', x-12, top-3, 12, 30, 1, accent)
                    else:
                        for dx, color in [(-8,accent),(1,'#E0B35B'),(10,'#7795B4')]:
                            circle(x+dx,top+4,3,color)
                elif key in ('machine_learning', 'deep_learning'):
                    nodes=[(-13,-9),(-13,9),(0,0),(13,-9),(13,9)]
                    for a,b in [(0,2),(1,2),(2,3),(2,4)]: ln(*nodes[a],*nodes[b])
                    for a,b in nodes: circle(x+a,top+b,3,light,accent)
                else:
                    for a,b,d,e in [(0,-15,0,15),(-15,0,15,0),(-9,-9,9,9),(-9,9,9,-9)]: ln(a,b,d,e)
                    circle(x,top,4,light,accent)

            def badge(value, x, top, stamp=False):
                bg, fg = ('#E5F2EF', accent) if stamp else ('#EAF0F8', '#486A91')
                rect(x, top, 96, 22, bg, bg, 11)
                text(value, x+8, top+4, 8.5, 80, 1, fg)

            c.setFillColor(HexColor('#FFFFFF')); c.rect(0,0,width,height,fill=1,stroke=0)
            c.setFillColor(HexColor(accent)); c.setFont('Helvetica-Bold',9)
            c.drawString(36,height-34,'LEARNING JOURNEY')
            c.setFillColor(HexColor(ink)); c.setFont('Helvetica-Bold',30)
            c.drawString(36,height-75,'TECH MAP')
            text(SUBTITLE,36,86,12,width-72,1)
            text(document['student_display_name']+' さん',36,113,12,330,2)
            text('MAP更新日：'+document['created_on'],410,116,8,width-446,1,muted)
            line(36,150,width-36,150)
            text('どんな技術に出会ったかな？',36,164,12,width-72,1)
            text(STAMP_NOTICE,36,188,9,width-72,1,muted)
            card_width = (width-72-16)/3
            # Keep configured order, including mixed-category rows, without inflating sparse maps.
            for start in range(0,len(items),3):
                group = items[start:start+3]
                categories = list(dict.fromkeys(TECH_DETAILS.get(r['technology_id'],('学びの記録',''))[0] for r in group))
                top = 239 + (start//3)*163
                text(' ／ '.join(categories),36,top-22,10,width-72,1,accent)
                for col,row in enumerate(group):
                    x=36+col*(card_width+8)
                    rect(x,top,card_width,130)
                    icon(x+32,top+33,row['icon_key'])
                    is_stamp = row['display_status'] == events.MILESTONE_LABELS[events.COMPLETION]
                    badge(row['display_status'],x+65,top+15,is_stamp)
                    if row.get('stamp_status'): badge(row['stamp_status'],x+65,top+40,True)
                    name_size=12 if len(row['technology_display_name'])>8 else 15
                    text(row['technology_display_name'],x+12,top+66,name_size,card_width-24,1)
                    text(TECH_DETAILS.get(row['technology_id'],('',''))[1],x+12,top+90,8.5,card_width-24,1,muted)
                    dates = []
                    if row['milestone_event_date']:
                        dates.append(row.get('date_label','経験日')+'：'+row['milestone_event_date'])
                    if row.get('completion_event_date'):
                        dates.append('完了日：'+row['completion_event_date'])
                    line(x+12,top+107,x+card_width-12,top+107,'#ECF5F2')
                    for i,value in enumerate(dates):
                        text(value,x+12,top+(111 if len(dates)>1 else 116)+i*9,6.5 if len(dates)>1 else 7.5,card_width-24,1,muted)
            for i,notice in enumerate(document['notices']):
                text(notice,36,737+i*17,9,width-72,1,muted)
            text('01',width-49,811,9,20,1,muted)
            c.showPage(); c.save()
            data = output.getvalue()
            if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
                raise PdfError('PDFを正常に作成できませんでした。もう一度お試しください。')
            return data
        except PdfError:
            raise
        except Exception as exc:
            raise PdfError('PDFを作成できませんでした。フォントと表示内容を管理者に確認してください。') from exc
