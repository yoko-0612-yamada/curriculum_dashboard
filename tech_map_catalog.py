"""Presentation registry. Legacy IDs remain valid evidence, never rewritten as combined records."""
from copy import deepcopy

TECHNOLOGY_NAMES = {
    'scratch': 'Scratch', 'python': 'Python', 'unity': 'Unity',
    'html': 'HTML', 'css': 'CSS', 'javascript': 'JavaScript',
    'machine_learning': '機械学習（Python）',
    'deep_learning': 'ディープラーニング（Python）', 'generative_ai': '生成AI',
    'html_css': 'HTML / CSS',
}
LEGACY_COMPONENTS = ('html', 'css')
# Historical identity contract, independent of newly registered presentation items.
REQUIRED_IDS = frozenset(('scratch','python','unity','html','css','javascript',
                          'machine_learning','deep_learning','generative_ai'))
DETAILS = {
    'scratch': ('つくって動かす', 'ブロックで作品を動かす'),
    'python': ('つくって動かす', '文字でプログラムを作る'),
    'unity': ('つくって動かす', '3Dやゲームを作る'),
    'html': ('Webをつくる', 'Webページの中身を作る'),
    'css': ('Webをつくる', 'Webページの見た目を作る'),
    'html_css': ('Webをつくる', 'Webページの中身と見た目をつくる'),
    'javascript': ('Webをつくる', 'Webページに動きをつける'),
    'machine_learning': ('AIを学ぶ・使う', 'Pythonで、データから予測するしくみを学ぶ'),
    'deep_learning': ('AIを学ぶ・使う', 'Pythonで、画像などを学習するAIをつくる'),
    'generative_ai': ('AIを学ぶ・使う', 'AIと考えたり作ったりする'),
}
PDF_HEADINGS = {'machine_learning': '機械学習', 'deep_learning': 'ディープラーニング'}
# Included in review signatures: older confirmed PDFs must be reviewed after presentation changes.
PRESENTATION_VERSION = 'grouped_web_v1'


def effective_technologies(config, *, include_legacy=False):
    """Read-only compatibility projection; preserve all stored visibility decisions.

    Old nine-ID settings gain a virtual combined destination only. Component visibility
    is still checked separately when projecting legacy evidence into its card.
    """
    rows = deepcopy(config['technologies'])
    if not any(r['technology_id'] == 'html_css' for r in rows):
        old = [r for r in rows if r['technology_id'] in LEGACY_COMPONENTS]
        rows.append(dict(technology_id='html_css', display_name='HTML / CSS',
                         include=any(r['include'] for r in old),
                         display_order=min(r['display_order'] for r in old),
                         icon_key='html_css', category='Webをつくる'))
    for row in rows:
        key = row['technology_id']
        if row['display_name'] == PDF_HEADINGS.get(key):
            row['display_name'] = TECHNOLOGY_NAMES[key]
        if not row['category'] or row['category'] == 'AIにふれる':
            row['category'] = DETAILS.get(key, ('学びの記録', ''))[0]
    return sorted((r for r in rows if include_legacy or r['technology_id'] not in LEGACY_COMPONENTS),
                  key=lambda r: r['display_order'])


def presentation_fields(item):
    key = item['technology_id']
    category, description = DETAILS.get(key, ('学びの記録', ''))
    name = item['display_name']
    # Preserve custom display names; split only the standard Python annotation.
    if name == TECHNOLOGY_NAMES.get(key):
        name = PDF_HEADINGS.get(key, name)
    return dict(pdf_display_name=name, category=item['category'] or category,
                description=description)
