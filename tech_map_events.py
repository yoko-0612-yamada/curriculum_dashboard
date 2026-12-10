"""Explicit teacher-confirmed milestones. No progress inference or PDF dependencies."""
import csv
import io
import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4
import pandas as pd
from tech_map_settings import TECHNOLOGY_NAMES

# Presentation only: persisted values are stable IDs, never these labels.
COMPLETION = 'learning_completed'
EXPERIENCE_MILESTONES = ('experienced', 'intro_completed')
MILESTONE_LABELS = {'experienced': '学んだ', 'intro_completed': '入門クリア', COMPLETION: '完了'}
EVENT_LABELS = {'record': '新規記録', 'correction': '訂正', 'invalidation': '無効化'}
COLS = ['event_id','record_id','student_id','technology_id','event_type','milestone',
        'event_date','recorded_at','target_event_id','criteria_version','mapping_version',
        'source_course_id','source_task_ids','recorded_by','note','reason','schema_version']
IMMUTABLE = ['record_id','student_id','technology_id','milestone','criteria_version','mapping_version']


def make_event(student_id, technology_id, milestone, event_date, *, source=None,
               event_type='record', note='', reason='', source_course_id='', source_task_ids=(),
               criteria_version='', mapping_version=''):
    row = dict.fromkeys(COLS, '')
    row.update(event_id=uuid4().hex, record_id=uuid4().hex, student_id=student_id,
               technology_id=technology_id, event_type=event_type, milestone=milestone,
               event_date='' if event_date is None and milestone == COMPLETION else str(event_date), recorded_at=datetime.now(timezone.utc).isoformat(),
               criteria_version=criteria_version, mapping_version=mapping_version,
               source_course_id=source_course_id, source_task_ids=json.dumps(list(source_task_ids),ensure_ascii=False),
               note=note, reason=reason, schema_version='1')
    if source is not None:
        for key in IMMUTABLE: row[key]=source[key]
        row['target_event_id']=source['event_id']
        if event_type=='invalidation':
            for key in ['event_date','source_course_id','source_task_ids','note']:
                row[key]=source[key]
    validate_event(row)
    return row


def validate_event(row):
    if set(row)!=set(COLS) or any(not isinstance(row[k],str) for k in COLS):
        raise ValueError('記録の列・値の形式が不正です')
    for key in ['event_id','record_id','student_id']:
        if not row[key].strip(): raise ValueError('記録ID・生徒IDが必要です')
    if row['schema_version']!='1': raise ValueError('未対応の記録形式です')
    if row['technology_id'] not in TECHNOLOGY_NAMES: raise ValueError('不明な技術です')
    if row['milestone'] not in MILESTONE_LABELS: raise ValueError('不明な記録内容です')
    if row['event_type'] not in EVENT_LABELS: raise ValueError('不明な操作です')
    try:
        if not (row['milestone'] == COMPLETION and row['event_date'] == ''):
            if date.fromisoformat(row['event_date']).isoformat()!=row['event_date']: raise ValueError()
        timestamp=datetime.fromisoformat(row['recorded_at'])
        if timestamp.tzinfo is None: raise ValueError()
    except ValueError as exc: raise ValueError('日付・記録日時が不正です') from exc
    try: tasks=json.loads(row['source_task_ids'])
    except (ValueError,TypeError) as exc: raise ValueError('課題ID一覧の形式が不正です') from exc
    if (not isinstance(tasks,list) or any(not isinstance(x,str) or not x.strip() for x in tasks)
            or len(tasks)!=len(set(tasks))): raise ValueError('課題ID一覧の形式が不正です')
    if tasks and not row['source_course_id']: raise ValueError('課題の根拠教材が必要です')
    if row['event_type']=='record':
        if row['target_event_id'] or row['reason']: raise ValueError('新規記録に訂正対象・理由は指定できません')
    elif not row['target_event_id'] or not row['reason'].strip():
        raise ValueError('訂正・無効化には対象と理由が必要です')


def resolve(df):
    """Validate an ordered, unbranched chain per record, including terminal invalidation."""
    if list(df.columns)!=COLS: raise ValueError('記録CSVの列構成が不正です')
    seen,heads={},{}
    for row in df.to_dict('records'):
        validate_event(row)
        eid,rid=row['event_id'],row['record_id']
        if eid in seen: raise ValueError('イベントIDが重複しています')
        if row['event_type']=='record':
            if rid in heads: raise ValueError('記録IDが重複しています')
        else:
            parent=seen.get(row['target_event_id'])
            if parent is None: raise ValueError('対象が存在しないか、循環・履歴順序が不正です')
            if any(parent[k]!=row[k] for k in IMMUTABLE): raise ValueError('訂正対象の生徒・技術・記録内容等は変更できません')
            if heads.get(rid,{}).get('event_id')!=parent['event_id']:
                raise ValueError('履歴が分岐しています。最新状態を再読込してください')
            if parent['event_type']=='invalidation': raise ValueError('無効化済み記録には追記できません')
            if row['event_type']=='invalidation' and any(row[k]!=parent[k] for k in ['event_date','note','source_course_id','source_task_ids']):
                raise ValueError('無効化対象の内容が一致しません')
        # Enforce uniqueness at each step, not just at the final snapshot.
        if row['event_type']!='invalidation':
            key=(row['student_id'],row['technology_id'],row['milestone'])
            if any(h['record_id']!=rid and h['event_type']!='invalidation' and
                   (h['student_id'],h['technology_id'],h['milestone'])==key for h in heads.values()):
                raise ValueError('すでに有効な記録があります')
        seen[eid]=row;heads[rid]=row
    return heads


def load(path):
    """Missing is allowed; malformed/empty files stop, never silently become no history."""
    path=Path(path)
    try: raw=path.read_text(encoding='utf-8-sig')
    except FileNotFoundError: return pd.DataFrame(columns=COLS)
    try:
        rows=list(csv.reader(io.StringIO(raw),strict=True))
        if not rows or rows[0]!=COLS or any(len(r)!=len(COLS) for r in rows[1:]):
            raise ValueError('CSVの列構成が不正です')
        df=pd.DataFrame(rows[1:],columns=COLS)
        resolve(df)
        return df
    except (ValueError,csv.Error) as exc:
        raise ValueError('TECH MAP記録を正常に読み込めません。保存を停止します：'+str(exc)) from exc


def presentation(active):
    """Independent stamp and experience: no rank conversion between the two."""
    experience = next((r for r in active if r['milestone']=='intro_completed'),
                      next((r for r in active if r['milestone']=='experienced'), None))
    stamp = next((r for r in active if r['milestone']==COMPLETION), None)
    labels = [MILESTONE_LABELS[r['milestone']] for r in (experience, stamp) if r]
    return experience or stamp, stamp, ' ／ '.join(labels) or '明示記録なし'


def aggregate(df, sid, technology_id):
    heads=resolve(df)
    valid=[r for r in heads.values() if r['student_id']==sid and r['technology_id']==technology_id
           and r['event_type']!='invalidation']
    best, stamp, label = presentation(valid)
    return dict(student_id=sid,technology_id=technology_id,
                milestone=best['milestone'] if best else None,
                display_status=label, completion_stamp=stamp,
                event_date=best['event_date'] if best else '',
                criteria_version=best['criteria_version'] if best else '',
                warning='教育基準は記録時の版を参照してください' if best else '未経験とは判定しません',
                active_records=valid)


def atomic_write(df,path):
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',newline='',dir=path.parent,
                                         prefix='.'+path.name+'.',delete=False) as f:
            tmp=Path(f.name);df.to_csv(f,index=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path);tmp=None
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)


def backup(path):
    target=path.with_name(path.name+'.bak_'+uuid4().hex)
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(path.read_bytes());f.flush();os.fsync(f.fileno())


def save(path,row,validate_context):
    """Append a complete event snapshot under lock, with an idempotent request ID.

    validate_context reloads current student/evidence masters before a new write.
    No directory or file is created just by opening the UI.
    """
    validate_event(row);path=Path(path)
    lock=path.with_suffix('.csv.lock')
    try: fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError as exc: raise ValueError('別の保存処理中です。再試行してください') from exc
    try:
        os.close(fd);current=load(path)
        hit=current[current.event_id.eq(row['event_id'])]
        if not hit.empty:
            if hit.iloc[0].to_dict()==row:return False
            raise ValueError('同じイベントIDに異なる内容があります')
        heads=resolve(current)
        if row['event_type']!='record':
            head=heads.get(row['record_id'])
            if head is None or head['event_id']!=row['target_event_id'] or head['event_type']=='invalidation':
                raise ValueError('訂正・無効化が競合しました。再読込して最新状態を確認してください')
        if row['event_date'] and date.fromisoformat(row['event_date'])>date.today(): raise ValueError('未来の'+date_label(row['milestone'])+'は記録できません')
        validate_context(row)
        result=pd.concat([current,pd.DataFrame([row],columns=COLS)],ignore_index=True)
        resolve(result)
        if path.exists(): backup(path)
        atomic_write(result,path)
        if load(path).to_dict('records')!=result.to_dict('records'):
            raise ValueError('保存後確認が一致しません。再登録せず管理者へ確認してください')
        return True
    finally: lock.unlink()


def date_label(milestone):
    return '完了日' if milestone == COMPLETION else '経験日'
