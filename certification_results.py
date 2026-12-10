"""Additional exam passes only: small append-only correction/cancellation history."""
import csv
import io
import os
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4
import pandas as pd
from tech_map_events import atomic_write, backup
from tech_map import read_source

COLS=['event_id','record_id','student_id','certification_id','action','exam_date','recorded_at','target_event_id']


def validate(row):
    from certification_map import catalog
    if set(row)!=set(COLS) or any(not isinstance(v,str) for v in row.values()):raise ValueError('追加検定記録の列・値が不正です。')
    if any(not row[k].strip() for k in ('event_id','record_id','student_id')):raise ValueError('記録ID・生徒IDが必要です。')
    ids={r['certification_id'] for r in catalog() if r['source']=='additional'}
    if row['certification_id'] not in ids:raise ValueError('追加登録できない検定です。Scratchは元の結果を修正してください。')
    if row['action'] not in ('record','correction','cancellation'):raise ValueError('追加検定の操作が不正です。')
    if (row['action']=='record') == bool(row['target_event_id']):raise ValueError('訂正・取消対象が不正です。')
    try:
        if row['exam_date'] and (date.fromisoformat(row['exam_date']).isoformat()!=row['exam_date'] or date.fromisoformat(row['exam_date'])>date.today()):raise ValueError()
        if datetime.fromisoformat(row['recorded_at']).tzinfo is None:raise ValueError()
    except ValueError as exc:raise ValueError('受験日・登録日時が不正です。') from exc


def make_record(sid,cert,day,*,source=None,action='record'):
    row=dict(event_id=uuid4().hex,record_id=uuid4().hex,student_id=sid,certification_id=cert,
             action=action,exam_date=str(day) if day else '',recorded_at=datetime.now(timezone.utc).isoformat(),target_event_id='')
    if source:
        if (source['student_id'],source['certification_id'])!=(sid,cert):raise ValueError('訂正・取消対象の生徒または検定が一致しません。')
        for key in ('record_id','student_id','certification_id'):row[key]=source[key]
        row['target_event_id']=source['event_id']
        if action=='cancellation':row['exam_date']=source['exam_date']
    validate(row);return row


def resolve(frame):
    if list(frame.columns)!=COLS:raise ValueError('追加検定CSVの列構成が不正です。')
    seen={};heads={}
    for row in frame.to_dict('records'):
        validate(row);eid=row['event_id'];rid=row['record_id']
        if eid in seen:raise ValueError('追加検定イベントIDが重複しています。')
        if row['action']=='record':
            if rid in heads:raise ValueError('追加検定記録IDが重複しています。')
        else:
            parent=seen.get(row['target_event_id'])
            if not parent or any(parent[k]!=row[k] for k in ('record_id','student_id','certification_id')):raise ValueError('追加検定の訂正対象が不正です。')
            if heads[rid]['event_id']!=parent['event_id'] or parent['action']=='cancellation':raise ValueError('訂正・取消が競合しています。再読込してください。')
            if row['action']=='cancellation' and row['exam_date']!=parent['exam_date']:raise ValueError('取消対象の日付が不正です。')
        if row['action']!='cancellation' and any(h['record_id']!=rid and h['action']!='cancellation' and
                (h['student_id'],h['certification_id'])==(row['student_id'],row['certification_id']) for h in heads.values()):
            raise ValueError('この検定には有効な合格記録があります。訂正を使用してください。')
        seen[eid]=row;heads[rid]=row
    return heads


def load(path):
    try:raw=Path(path).read_text(encoding='utf-8-sig')
    except FileNotFoundError:return pd.DataFrame(columns=COLS)
    try:
        rows=list(csv.reader(io.StringIO(raw),strict=True))
        if not rows or rows[0]!=COLS or any(len(r)!=len(COLS) for r in rows[1:]):raise ValueError('列構成が不正です。')
        frame=pd.DataFrame(rows[1:],columns=COLS);resolve(frame);return frame
    except (ValueError,csv.Error) as exc:raise ValueError('追加検定結果を読み込めません：'+str(exc)) from exc


def save(directory,row):
    validate(row);root=Path(directory);path=root/'additional_certification_results.csv';lock=path.with_suffix('.csv.lock')
    try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError as exc:raise ValueError('別の検定保存中です。再試行してください。') from exc
    try:
        os.close(fd);frame=load(path)
        hit=frame[frame.event_id.eq(row['event_id'])]
        if not hit.empty:
            if hit.iloc[0].to_dict()==row:return False
            raise ValueError('同じ保存IDの内容が異なります。')
        students=read_source(root/'students.csv',['student_id'])
        if students.frame is None or students.frame.student_id.astype(str).str.strip().eq(row['student_id']).sum()!=1:raise ValueError('生徒マスタを確認できません。')
        if row['exam_date'] and date.fromisoformat(row['exam_date'])>date.today():raise ValueError('未来の受験日は保存できません。')
        result=pd.concat([frame,pd.DataFrame([row],columns=COLS)],ignore_index=True);resolve(result)
        if path.exists():backup(path)
        atomic_write(result,path)
        if load(path).to_dict('records')!=result.to_dict('records'):raise ValueError('保存後確認が不一致です。再登録せず結果を再読込してください。')
        return True
    finally:lock.unlink()
