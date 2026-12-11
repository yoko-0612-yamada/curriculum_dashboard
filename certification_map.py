"""Certification catalog and read-only projection. Never infer passing from practice."""
from datetime import date, datetime
from pathlib import Path
import hashlib
import csv
import io
import json
from tech_map import read_source, student_options, Source
from certification_results import load, resolve

CATALOG = (
    dict(certification_id='scratch_entry', name='Entry（4級）', grade='4', source='scratch', description='Scratchを使うプログラミング検定', order=1, category='ジュニア・プログラミング検定（Scratch）', icon='scratch', color='#338C79'),
    dict(certification_id='scratch_bronze', name='Bronze（3級）', grade='3', source='scratch', description='Scratchを使うプログラミング検定', order=2, category='ジュニア・プログラミング検定（Scratch）', icon='scratch', color='#AA7047'),
    dict(certification_id='scratch_silver', name='Silver（2級）', grade='2', source='scratch', description='Scratchを使うプログラミング検定', order=3, category='ジュニア・プログラミング検定（Scratch）', icon='scratch', color='#708595'),
    dict(certification_id='scratch_gold', name='Gold（1級）', grade='1', source='scratch', description='Scratchを使うプログラミング検定', order=4, category='ジュニア・プログラミング検定（Scratch）', icon='scratch', color='#AA8525'),
    dict(certification_id='python_3', name='3級', grade='3', source='additional', description='Pythonを使うプログラミング検定', order=5, category='Pythonプログラミング能力認定試験', icon='python', color='#287D78'),
    dict(certification_id='pken_3', name='3級', grade='3', source='additional', description='P検の合格記録', order=6, category='P検', icon='html_css', color='#287D78'),
    dict(certification_id='pken_2', name='2級', grade='2', source='additional', description='P検の合格記録', order=7, category='P検', icon='html_css', color='#287D78'),
)
SCRATCH_PASS_RESULTS = ('', '合格', 'pass', 'passed')


def catalog():
    ids=[r['certification_id'] for r in CATALOG]
    if len(ids)!=len(set(ids)) or not ids: raise ValueError('検定の定義IDが不正です。')
    return sorted(CATALOG,key=lambda r:r['order'])


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def read_sources(directory, *, include_candidate_frame=False):
    root=Path(directory)
    students = read_source(
        root / 'students.csv', ['student_id', 'display_name'],
        include_candidate_frame=include_candidate_frame,
    )
    scratch_path=root/'kentei_results.csv'
    scratch=read_source(scratch_path,['student_id','grade'])
    # Legacy files may omit result and date; identity and grade must still be present.
    if scratch.frame is not None:
        try:
            try:raw=scratch_path.read_text(encoding='utf-8-sig')
            except UnicodeError:raw=scratch_path.read_text(encoding='cp932')
            rows=list(csv.reader(io.StringIO(raw),strict=True))
            if len(rows[0])!=len(set(rows[0])) or any(len(r)!=len(rows[0]) for r in rows[1:]):raise ValueError('CSVの列数が一致しません。')
            if 'pass_date' not in scratch.frame:scratch.frame['pass_date']=''
        except (ValueError,csv.Error,OSError) as exc:scratch=Source('error',error=str(exc))
    additional=load(root/'additional_certification_results.csv')
    return students,scratch,additional


def options(sources,status_display,*,excluded_student_ids=(),student_candidate_mask=None):
    students,scratch,additional=sources
    return student_options(
        dict(students=students,kentei_results=scratch,additional=Source('ok',additional)),
        status_display,date.today(),excluded_student_ids=excluded_student_ids,
        student_candidate_mask=student_candidate_mask,
    )


def exam_day(value):
    value=str(value).strip()
    if not value:return ''
    for fmt in ('%Y-%m-%d','%Y/%m/%d'):
        try:
            parsed=datetime.strptime(value,fmt).date()
            if parsed>date.today():return None
            return parsed.isoformat()
        except ValueError:pass
    return None


def _scratch_history(frame, sid):
    if frame is None:
        return []
    rows = frame.fillna('').astype(str).to_dict('records')
    return [{k: v.strip() for k, v in row.items()} for row in rows if row['student_id'].strip() == sid]


def _scratch_item(history, grade):
    records = [
        row for row in history
        if row['grade'] == grade and row.get('result', '').lower() in SCRATCH_PASS_RESULTS
    ]
    days = [exam_day(row.get('pass_date', '')) for row in records]
    known = [day for day in days if day]
    return records, min(known, default=''), None in days


def scratch_map_days(results, sid):
    """The visible Scratch achievements, keyed by grade with their published exam dates."""
    history = _scratch_history(results, sid)
    entries = {}
    for definition in catalog():
        if definition['source'] != 'scratch':
            continue
        grade = definition['grade']
        records, day, _ = _scratch_item(history, grade)
        if records:
            entries[grade] = day
    return entries


def review(directory,sid,status_display,*,sources=None):
    sources=read_sources(directory) if sources is None else sources
    students,scratch,additional=sources
    entries=options(sources,status_display)
    who=entries.get(sid)
    errors=[];warnings=[]
    if students.frame is None:errors.append('生徒マスタを読み込めません。')
    elif students.frame.student_id.astype(str).str.strip().eq(sid).sum()!=1 or not who or not who['name'].strip() or who['warning'] or not students.frame.loc[students.frame.student_id.astype(str).str.strip().eq(sid),'display_name'].astype(str).str.strip().ne('').all():
        errors.append('生徒を一意に確認できません。生徒マスタを確認してください。')
    if scratch.frame is None:errors.append('Scratch検定結果を読み込めません。記録なしとして扱わず、出力を停止します。')
    history = _scratch_history(scratch.frame, sid)
    heads=resolve(additional)
    own=[r for r in additional.to_dict('records') if r['student_id']==sid]
    items=[];known_grades={r['grade'] for r in catalog() if r['source']=='scratch'}
    for row in history:
        if row['grade'] not in known_grades:
            warnings.append('対応が未設定のScratch級があります。元の検定結果を確認してください。')
        if row.get('result','').lower() not in (*SCRATCH_PASS_RESULTS,'不合格','fail','failed','後で登録'):
            errors.append('合否を判別できないScratch記録があります。元の検定結果を確認してください。')
    for definition in catalog():
        item=dict(definition,passed=False,exam_date='',records=[])
        if definition['source']=='scratch':
            records, day, unknown = _scratch_item(history, definition['grade'])
            # A valid legacy identity/grade row is an explicit pass under the existing contract.
            if unknown:warnings.append(definition['name']+'：受験日を確認できない合格記録があります。日付は補完しません。')
            item.update(passed=bool(records),exam_date=day,records=records)
        else:
            records=[r for r in heads.values() if r['student_id']==sid and r['certification_id']==definition['certification_id'] and r['action']!='cancellation']
            known=sorted(r['exam_date'] for r in records if r['exam_date'])
            item.update(passed=bool(records),exam_date=known[0] if known else '',records=records)
        items.append(item)
    result=dict(student_id=sid,student_display_name=who['name'] if who else '',items=items,
                errors=sorted(set(errors)),warnings=sorted(set(warnings)),additional_history=own)
    result['signature']=fingerprint(dict(result=result,scratch=history,student=who,catalog=catalog()))
    return result
