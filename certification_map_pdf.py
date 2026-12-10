"""Validated certification projection -> existing card renderer; no source I/O."""
from datetime import date
from tech_map_pdf import PdfError, render_cards
from certification_map import catalog


def generate_pdf(review, *, created_on=None, font_path=None):
    if review['errors'] or not review['student_id'] or not review['student_display_name'].strip():
        raise PdfError('検定結果・生徒情報を確認できないためPDFを出力できません。')
    definitions={r['certification_id']:r for r in catalog()}
    ids=[r['certification_id'] for r in review['items']]
    if len(ids)!=len(set(ids)) or set(ids)!=set(definitions):raise PdfError('検定の掲載定義が一致しません。')
    items=[]
    for r in review['items']:
        definition=definitions[r['certification_id']]
        items.append(dict(technology_id=r['certification_id'],technology_display_name=r['name'],
            display_order=r['order'],icon_key=r['icon'],icon_color=r['color'],category=r['category'],
            description=definition['description'],
            display_status='合格' if r['passed'] else '',is_stamp=True,milestone_event_date=r['exam_date'] if r['passed'] else '',date_label='受験日'))
    document=dict(student_display_name=review['student_display_name'],created_on=(created_on or date.today()).isoformat(),items=items,
        notices=['教室で確認した検定の合格記録です。合格証明書そのものではありません。',
                 '日付は受験日です。空欄の項目は、教室で合格記録を確認していない項目です。',
                 'すべての項目を埋める必要はありません。'])
    return render_cards(document,font_path=font_path,title='CERTIFICATION MAP',
        subtitle='挑戦して、広がる。わたしの検定の記録',prompt='これまでの挑戦を振り返ろう',
        stamp_notice='合格のしるしと、その検定を受けた日を記録しています。')
