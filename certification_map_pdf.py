"""Validated certification projection -> existing card renderer; no source I/O."""
from datetime import date
from tech_map_pdf import PdfError, render_cards
from certification_map import catalog

OUTPUT_VERSION = 'passed_only_v1'
EMPTY_MESSAGE = 'これからの挑戦が、ここに記録されていきます。'


def prepare_pdf(review, *, created_on=None):
    if review['errors'] or not review['student_id'] or not review['student_display_name'].strip():
        raise PdfError('検定結果・生徒情報を確認できないためPDFを出力できません。')
    definitions={r['certification_id']:r for r in catalog()}
    ids=[r['certification_id'] for r in review['items']]
    if len(ids)!=len(set(ids)) or set(ids)!=set(definitions):raise PdfError('検定の掲載定義が一致しません。')
    items=[]
    for r in review['items']:
        definition=definitions[r['certification_id']]
        if type(r.get('passed')) is not bool:raise PdfError('検定の合格状態を確認できません。')
        if not r['passed']:continue
        items.append(dict(technology_id=r['certification_id'],technology_display_name=r['name'],
            display_order=r['order'],icon_key=r['icon'],icon_color=r['color'],category=r['category'],
            description=definition['description'],
            display_status='合格',is_stamp=True,milestone_event_date=r['exam_date'],date_label='受験日'))
    return dict(student_display_name=review['student_display_name'],created_on=(created_on or date.today()).isoformat(),items=items,
        notices=['教室で確認した検定の合格記録です。合格証明書そのものではありません。',
                 '日付は受験日です。確認できる合格実績だけを掲載しています。',
                 '一つひとつの挑戦が、学びの歩みになっています。'] if items else [])
def render_pdf(document, *, font_path=None):
    return render_cards(document,font_path=font_path,title='CERTIFICATION MAP',
        subtitle='挑戦して、広がる。わたしの検定の記録',prompt='これまでの挑戦を振り返ろう' if document['items'] else '',
        stamp_notice='合格のしるしと、その検定を受けた日を記録しています。' if document['items'] else '',
        empty_message=EMPTY_MESSAGE if not document['items'] else None)


def generate_pdf(review, *, created_on=None, font_path=None):
    return render_pdf(prepare_pdf(review, created_on=created_on), font_path=font_path)
