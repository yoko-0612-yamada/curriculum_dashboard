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
from tech_map_catalog import DETAILS as TECH_DETAILS, TECHNOLOGY_NAMES

NOTICES = (
    'このマップは、教室で取り組んだ学びの記録です。',
    '技術全般の習得を証明するものではありません。',
    'すべての項目を埋める必要もありません。',
)
SUBTITLE = 'ふれて、つくって、広がる。わたしの学びの地図'
STAMP_NOTICE = '完了：教室で取り組んだ学びが、一区切りついたしるしです。'
_FONT_LOCK = threading.RLock()


class PdfError(ValueError):
    """Short, teacher-facing generation failure; no partial download."""


def eligible_items(review):
    return sorted((r for r in review.get('items', [])
                   if r.get('include') is True and r.get('record_status') == 'explicit_record'
                   and (r.get('current_milestone') in (*events.EXPERIENCE_MILESTONES, events.COMPLETION) or r.get('components'))),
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
        item['technology_display_name'] = r.get('pdf_display_name', r['technology_display_name'])
        item['category'] = r.get('category', TECH_DETAILS.get(r['technology_id'], ('学びの記録',''))[0])
        item['description'] = r.get('description', TECH_DETAILS.get(r['technology_id'], ('',''))[1])
        components = r.get('components', [])
        if any(c['technology_id'] != 'html_css' for c in components):
            # Per-origin labels/dates; no invented combined milestone or combined date.
            item['component_lines'] = []
            for component in components:
                best = component['current_milestone']
                entries = [(events.MILESTONE_LABELS[best], component['milestone_event_date'], events.date_label(best))]
                own_stamp = component.get('completion_stamp')
                if own_stamp and best != events.COMPLETION:
                    entries.append((events.MILESTONE_LABELS[events.COMPLETION], own_stamp['event_date'], '完了日'))
                for label, day, day_label in entries:
                    item['component_lines'].append(component['technology_display_name']+'：'+label)
                    if day: item['component_lines'].append(day_label+'：'+day)
            item['display_status'] = ''
            item['milestone_event_date'] = ''
            projected.append(item)
            continue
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
    items = document.get('items', [])
    if not items:
        raise PdfError('PDF掲載件数を確認してください。')
    if any(r.get('technology_id') not in TECHNOLOGY_NAMES for r in items):
        raise PdfError('未登録の技術が含まれています。掲載内容を再確認してください。')
    return render_cards(document, font_path=font_path)


def render_cards(document, *, font_path=None, title='TECH MAP', subtitle=SUBTITLE,
                 prompt='どんな技術に出会ったかな？', stamp_notice=STAMP_NOTICE, empty_message=None):
    """Shared drawing only; callers validate their own IDs and source records."""
    try:
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.colors import HexColor
    except ImportError as exc:
        raise PdfError('PDF生成ライブラリが未導入です。管理者にReportLabの導入を確認してください。') from exc
    items = document.get('items', [])
    # Empty output is opt-in for certification only; TECH MAP callers keep rejecting it.
    if not items and not empty_message: raise PdfError('PDF掲載件数を確認してください。')
    path = _font_path(font_path)
    # ReportLab's font registry and subset resources are shared; serialize PDF builds.
    with _FONT_LOCK:
        try:
            font_name = 'TechMapJP_' + hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]
            if font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font_name, str(path)))
            font = pdfmetrics.getFont(font_name)
            texts = [document['student_display_name'], title, subtitle, stamp_notice, prompt, empty_message or '',
                     'MAP更新日：' + document['created_on'], '経験日：', '完了日：', ' さん'] + list(document['notices'])
            for row in items:
                texts.extend([row['technology_display_name'], row['display_status'],
                              row['milestone_event_date'], row.get('completion_event_date',''), row.get('stamp_status',''),
                              row.get('category',''), row.get('description',''), row.get('date_label','経験日')+'：', *row.get('component_lines',[])])
            if any(ord(c) not in font.face.charToGlyph for t in texts for c in str(t) if not c.isspace()):
                raise PdfError('PDF用フォントに表示できない文字があります。表示名またはフォントを確認してください。')
            output = BytesIO()
            c = canvas.Canvas(output, pagesize=A4, invariant=1, pageCompression=1)
            c.setTitle(title)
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

            def icon(x, top, key, color=accent):
                # Reuse the prototype's simple offline vector artwork, keyed by icon_key.
                light = '#ECF5F2'
                circle(x, top, 24, light)
                def ln(a, b, d, e): line(x+a, top+b, x+d, top+e, color, 1.8)
                if key in ('scratch', 'unity'):
                    rect(x-16, top-10, 32, 20, light, color, 6)
                    ln(-11,0,-3,0); ln(-7,-4,-7,4)
                    circle(x+8,top-3,1.7,color); circle(x+12,top+3,1.7,color)
                elif key in ('python', 'javascript'):
                    text('{ }', x-16, top-17, 22, 38, 1, color)
                elif key in ('html', 'css', 'html_css'):
                    rect(x-16, top-13, 32, 26, light, color, 3); ln(-16,-6,16,-6)
                    if key in ('html','html_css'): text('</>', x-12, top-3, 12, 30, 1, color)
                    else:
                        for dx, color in [(-8,color),(1,'#E0B35B'),(10,'#7795B4')]:
                            circle(x+dx,top+4,3,color)
                elif key in ('machine_learning', 'deep_learning'):
                    nodes=[(-13,-9),(-13,9),(0,0),(13,-9),(13,9)]
                    for a,b in [(0,2),(1,2),(2,3),(2,4)]: ln(*nodes[a],*nodes[b])
                    for a,b in nodes: circle(x+a,top+b,3,light,color)
                else:
                    for a,b,d,e in [(0,-15,0,15),(-15,0,15,0),(-9,-9,9,9),(-9,9,9,-9)]: ln(a,b,d,e)
                    circle(x,top,4,light,color)

            def badge(value, x, top, stamp=False):
                bg, fg = ('#E5F2EF', accent) if stamp else ('#EAF0F8', '#486A91')
                rect(x, top, 96, 22, bg, bg, 11)
                text(value, x+8, top+4, 8.5, 80, 1, fg)

            def header():
                c.setFillColor(HexColor('#FFFFFF')); c.rect(0,0,width,height,fill=1,stroke=0)
                c.setFillColor(HexColor(accent)); c.setFont('Helvetica-Bold',9)
                c.drawString(36,height-34,'LEARNING JOURNEY')
                c.setFillColor(HexColor(ink)); c.setFont('Helvetica-Bold',30)
                c.drawString(36,height-75,title)
                text(subtitle,36,86,12,width-72,1)
                text(document['student_display_name']+' さん',36,113,12,330,2)
                text('MAP更新日：'+document['created_on'],410,116,8,width-446,1,muted)
                line(36,150,width-36,150)
                text(prompt,36,164,12,width-72,1)
                text(stamp_notice,36,188,9,width-72,1,muted)

            card_width = (width-72-16)/3
            categories = {}
            for row in sorted(items, key=lambda r:r['display_order']):
                category = row.get('category') or TECH_DETAILS.get(row['technology_id'], ('学びの記録',''))[0]
                categories.setdefault(category, []).append(row)

            def card_height(row):
                description = row.get('description', TECH_DETAILS.get(row['technology_id'], ('',''))[1])
                desc_count = len(lines(description,8.5,card_width-24))
                if desc_count > 3:
                    raise PdfError('説明文が長すぎます。短くして再確認してください。')
                extra = max(0, desc_count-1)*12
                detail_count = len(row.get('component_lines', []))
                return max(130+extra, 113+extra+detail_count*13)

            # Lay out complete category rows before drawing. No card is split across pages.
            pages = [[]]; top = 239
            for category, values in categories.items():
                for start in range(0,len(values),3):
                    group = values[start:start+3]
                    row_height = max(card_height(r) for r in group)
                    if top+row_height>717:
                        if not pages[-1]:
                            raise PdfError('カード内容が長すぎます。内容を確認してください。')
                        pages.append([]); top=239
                    pages[-1].append((category,group,top,row_height))
                    top += row_height+31
            for page_number, page in enumerate(pages,1):
                header()
                if not items:
                    text(empty_message,36,239,12,width-72,3,accent)
                for category,group,top,row_height in page:
                    text(category,36,top-22,10,width-72,1,accent)
                    for col,row in enumerate(group):
                        x=36+col*(card_width+8)
                        rect(x,top,card_width,row_height)
                        icon(x+32,top+33,row['icon_key'],row.get('icon_color',accent))
                        if row.get('component_lines'):
                            pass  # Origin-specific statuses below; no combined completion claim.
                        elif row['display_status']:
                            is_stamp = row['display_status'] == events.MILESTONE_LABELS[events.COMPLETION]
                            badge(row['display_status'],x+65,top+15,row.get('is_stamp',is_stamp))
                            if row.get('stamp_status'): badge(row['stamp_status'],x+65,top+40,True)
                        name_size=12 if len(row['technology_display_name'])>8 else 15
                        text(row['technology_display_name'],x+12,top+66,name_size,card_width-24,1)
                        description=row.get('description',TECH_DETAILS.get(row['technology_id'],('',''))[1])
                        text(description,x+12,top+90,8.5,card_width-24,3,muted)
                        offset=max(0,len(lines(description,8.5,card_width-24))-1)*12
                        line(x+12,top+107+offset,x+card_width-12,top+107+offset,'#ECF5F2')
                        if row.get('component_lines'):
                            for i,value in enumerate(row['component_lines']):
                                text(value,x+12,top+113+offset+i*13,8,card_width-24,1,muted)
                        else:
                            dates=[]
                            if row['milestone_event_date']:
                                dates.append(row.get('date_label','経験日')+'：'+row['milestone_event_date'])
                            if row.get('completion_event_date'):
                                dates.append('完了日：'+row['completion_event_date'])
                            for i,value in enumerate(dates):
                                text(value,x+12,top+offset+(111 if len(dates)>1 else 116)+i*9,6.5 if len(dates)>1 else 7.5,card_width-24,1,muted)
                for i,notice in enumerate(document['notices']):
                    text(notice,36,737+i*17,9,width-72,1,muted)
                text(str(page_number)+' / '+str(len(pages)),width-75,811,9,40,1,muted)
                c.showPage()
            c.save()
            data = output.getvalue()
            if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
                raise PdfError('PDFを正常に作成できませんでした。もう一度お試しください。')
            return data
        except PdfError:
            raise
        except Exception as exc:
            raise PdfError('PDFを作成できませんでした。フォントと表示内容を管理者に確認してください。') from exc
