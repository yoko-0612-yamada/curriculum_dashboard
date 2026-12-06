"""Phase A educational drafts and unapproved mapping scaffolds; no inference."""
CRITERIA = {
    'scratch': {
        'criteria_version': 'scratch_criteria_draft_v1', 'approval_status': 'draft',
        'experienced': ['承認済み体験課題でブロックを組む／変更する', '実行する', '動きの変化を確かめる'],
        'intro_completed': ['イベントをきっかけに処理を動かす', '処理を順番に組む', '繰り返し', '条件分岐',
                            'スプライト等を操作して動作確認・修正', '自分の意図を作品へ反映'],
    },
    'python': {
        'criteria_version': 'python_criteria_draft_v1', 'approval_status': 'draft',
        'experienced': ['承認済み体験課題でPythonコードの一部を入力／変更', '実行する', '結果の変化を確認する'],
        'intro_completed': ['コード実行', '値・変数', '条件分岐', '繰り返し', '出力／描画等で結果確認',
                            '簡単なエラーや意図違いの修正', '小さなプログラムの制作／改造'],
    },
}
# Distinct from criteria and display settings. Empty IDs never grant recording permission.
MAPPING_DRAFTS = {
    key: {'mapping_version': key+'_mapping_draft_v1', 'approval_status': 'unapproved',
          'course_ids': (), 'task_ids': (), 'criteria_version': CRITERIA[key]['criteria_version']}
    for key in ('scratch','python')
}


def candidate_courses(courses):
    """Name-based leads only, never formal mapping or evidence of educational fit."""
    result=[]
    for _,row in courses.iterrows():
        label=' '.join(str(row.get(k,'')) for k in ('course_name','genre_name')).lower()
        for technology,words in [('scratch',('scratch','スクラッチ')),('python',('python','パイソン'))]:
            if any(word in label for word in words):
                result.append({'technology_id':technology,'course_id':str(row.get('course_id','')),
                               'course_name':str(row.get('course_name','')), '状態':'名称からの候補／未承認'})
    return result
