"""NEXT STAGE response history. Imported only by its management screen.
No PDF, recommendation, or production-data access at import time.
"""
from pathlib import Path
from datetime import date, datetime
from uuid import uuid4
import json
import os
import pandas as pd

VERSION = 'next_stage_v2'
# Event rows reuse the existing columns without rewriting old responses.
# response_id is the event ID; supersedes_response_id is the observed head;
# recorded_at / recorded_by / correction_reason record event metadata.
INVALIDATION_SCHEMA = '1/session_invalidation'
QUESTIONS = {
 'q1': ('interest_technology', 'いま気になる技術は？', dict(zip(
  ['scratch','python','unity','html_css','javascript','machine_learning','deep_learning','generative_ai','undecided'],
  ['Scratch','Python','Unity','HTML / CSS','JavaScript','機械学習','ディープラーニング','生成AI','まだ分からない']))),
 'q2': ('project_type', 'どんなものを作ってみたい？', dict(zip(
  ['game','website','app','ai_project','utility_tool','media_art','robot_sensor','undecided'],
  ['ゲーム','Webサイト','アプリ','AIを使った作品','便利なツール','映像・音・アート','ロボット／センサー','まだ分からない']))),
 'q3': ('learning_style', 'どんなふうに学んでみたい？', dict(zip(
  ['teacher_support','self_research','use_ai','collaboration','certification','explore_first','undecided'],
  ['先生と一緒に進めたい','自分で調べながら進めたい','AIも使いながら作りたい','友達と一緒に作ってみたい','検定にも挑戦したい','まずはいろいろ体験したい','まだ分からない']))),
}
FREE = {'q4':'「こんなの作れたらいいな」と思うものはある？',
        'q5':'次にちょっと挑戦してみたいことはある？'}
STATUS = {'answered':'回答あり','unanswered':'質問したが未回答','not_asked':'今回は質問していない'}
LEVEL = {None:'未入力',0:'0：まだ分からない',1:'1：少し気になる',2:'2：やってみたい',3:'3：かなりやってみたい'}
COLS = ['response_id','session_id','student_id','answered_date','recorded_at','questionnaire_version',
        'schema_version','recorded_by','supersedes_response_id','correction_reason']
for q in QUESTIONS: COLS += [q+'_status', q+'_answers']
for q in FREE: COLS += [q+'_status',q+'_memo']
COLS += ['teacher_memo']


def is_invalidation(row):
    return row['schema_version'] == INVALIDATION_SCHEMA


def make_invalidation(source, reason, event_id=None):
    """Capture the observed response ID for conflict detection; never copy answers."""
    row=dict.fromkeys(COLS,'')
    row.update(response_id=event_id or uuid4().hex, session_id=source['session_id'],
               student_id=source['student_id'], answered_date=source['answered_date'],
               recorded_at=datetime.now().astimezone().isoformat(timespec='microseconds'),
               questionnaire_version=VERSION, schema_version=INVALIDATION_SCHEMA,
               supersedes_response_id=source['response_id'], correction_reason=reason.strip())
    return row


def validate(row):
    for k in ['response_id','session_id','student_id']:
        if not str(row[k]).strip(): raise ValueError(f'{k}が空です')
    if row['schema_version'] not in ('1', INVALIDATION_SCHEMA) or row['questionnaire_version'] != VERSION:
        raise ValueError('未対応の回答形式／設問版です')
    date.fromisoformat(row['answered_date'])
    datetime.fromisoformat(row['recorded_at'])
    if bool(row['supersedes_response_id'].strip()) != bool(row['correction_reason'].strip()):
        raise ValueError('訂正対象と短い訂正理由が必要です')
    if is_invalidation(row):
        if not row['supersedes_response_id'].strip() or not row['correction_reason'].strip():
            raise ValueError('無効化対象と理由が必要です')
        if any(row[k] for k in COLS if k.startswith(('q1_', 'q2_', 'q3_', 'q4_', 'q5_')) or k=='teacher_memo'):
            raise ValueError('無効化イベントに回答内容は保存できません')
        return
    for q in list(QUESTIONS)+list(FREE):
        status=row[q+'_status']
        if status not in STATUS: raise ValueError(f'{q}: 回答状態を選択してください')
        if q in QUESTIONS:
            answers=json.loads(row[q+'_answers'])
            if not isinstance(answers,list): raise ValueError(f'{q}: JSON配列が必要です')
            ids=[]
            for a in answers:
                if not isinstance(a,dict) or set(a)!={'answer_id','interest_level'}:
                    raise ValueError(f'{q}: 回答形式が不正です')
                if a['answer_id'] not in QUESTIONS[q][2]: raise ValueError(f'{q}: 不正なanswer_idです')
                level=a['interest_level']
                if level is not None and (type(level) is not int or level not in range(4)):
                    raise ValueError(f'{q}: 興味レベルが不正です')
                if q=='q3' and level is not None: raise ValueError('Q3に興味レベルはありません')
                ids.append(a['answer_id'])
            if len(ids)!=len(set(ids)): raise ValueError(f'{q}: 選択肢が重複しています')
            if 'undecided' in ids and len(ids)>1: raise ValueError('「まだ分からない」と具体的な選択肢は同時選択できません')
            has_value=bool(answers)
        else: has_value=bool(row[q+'_memo'].strip())
        if (status=='answered') != has_value:
            raise ValueError(f'{q}: 回答状態と回答内容が一致しません')


def validation_message(row, error):
    """Translate the existing validator's first failure; never decide validity."""
    message=str(error)
    if message=='訂正対象と短い訂正理由が必要です':
        return '訂正理由を入力してください'
    for q in list(QUESTIONS)+list(FREE):
        if message==f'{q}: 回答状態を選択してください':
            return f'{q.upper()}の回答状態を選択してください'
        if message==f'{q}: 回答状態と回答内容が一致しません':
            if row[q+'_status']=='answered':
                return f'{q.upper()}は「回答あり」ですが、回答が未入力です'
            return f'{q.upper()}の回答状態と内容を確認してください'
    if message=='「まだ分からない」と具体的な選択肢は同時選択できません':
        for q in QUESTIONS:
            try:
                ids=[a['answer_id'] for a in json.loads(row[q+'_answers'])]
            except (ValueError, KeyError, TypeError):
                continue
            if 'undecided' in ids and len(ids)>1:
                return f'{q.upper()}で「まだ分からない」と他の選択肢は同時に選べません'
    return '入力内容を確認してください。解消しない場合は管理者へ確認してください'


def load(path):
    path=Path(path)
    if not path.exists(): return pd.DataFrame(columns=COLS)
    try:
        df=pd.read_csv(path,dtype=str,keep_default_na=False)
        if list(df.columns)!=COLS: raise ValueError('列構成が不正です')
        validate_history(df)
        return df
    except Exception as exc:
        raise ValueError(f'NEXT STAGEの読込・検証に失敗しました。保存しません: {exc}') from exc


def validate_history(df):
    """A session is one append-only, unbranched chain for exactly one student.
    File order establishes ancestry; wall-clock changes cannot select an older head.
    """
    seen, heads, invalidated = {}, {}, set()
    for row in df.to_dict('records'):
        validate(row)
        rid, session, parent = row['response_id'], row['session_id'], row['supersedes_response_id']
        if rid in seen: raise ValueError('回答IDが重複しています')
        if session in invalidated: raise ValueError('無効化済みの会話に追記できません')
        if parent:
            if parent not in seen: raise ValueError('訂正元が存在しないか、履歴の順序が不正です')
            source=seen[parent]
            if source['session_id'] != session or source['student_id'] != row['student_id']:
                raise ValueError('訂正元の会話ID・生徒IDが一致しません')
            if heads.get(session) != parent: raise ValueError('訂正履歴が分岐しています')
        elif session in heads:
            raise ValueError('会話IDが重複しています')
        seen[rid]=row
        if is_invalidation(row):
            if row['answered_date'] != seen[parent]['answered_date']:
                raise ValueError('無効化対象の会話日が一致しません')
            invalidated.add(session)
        else:
            heads[session]=rid


def history(df,sid):
    """Effective responses, ordered by conversation date, never correction time."""
    validate_history(df)
    invalidated=set(df.loc[df.schema_version.eq(INVALIDATION_SCHEMA),'session_id'])
    df=df[~df.session_id.isin(invalidated)]
    replaced=set(df.supersedes_response_id)-{''}
    result=df[df.student_id.eq(sid) & ~df.response_id.isin(replaced)].copy()
    roots=df[df.supersedes_response_id.eq('')].set_index('session_id').recorded_at
    result['_conversation_recorded_at']=result.session_id.map(roots)
    return result.sort_values(['answered_date','_conversation_recorded_at','session_id'],
                             ascending=False,kind='stable').drop(columns='_conversation_recorded_at')


def correction_history(df,session_id):
    """Oldest first, with all original values preserved."""
    validate_history(df)
    return df[df.session_id.eq(session_id) & df.schema_version.eq('1')].copy()


def invalidation_history(df,sid):
    validate_history(df)
    return df[df.student_id.eq(sid) & df.schema_version.eq(INVALIDATION_SCHEMA)].copy()


def save(path,row,eligible_ids,atomic_writer):
    """Single file append under an exclusive lock; same request ID is idempotent.
    eligible_ids is a callback that reloads/validates the current student master.
    A leftover lock fails closed; never automatically remove another process's lock.
    """
    path=Path(path); validate(row)
    lock=path.with_suffix('.csv.lock')
    try: fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError: raise ValueError('別の保存処理中です。再試行してください。ロックが残る場合は管理者へ確認してください')
    try:
        os.close(fd)
        current=load(path)  # Always reread, even on duplicate requests.
        hit=current[current.response_id.eq(row['response_id'])]
        if not hit.empty:
            if hit.iloc[0].to_dict()==row: return False
            raise ValueError('同じ回答IDに異なる内容があります')
        if row['supersedes_response_id']:
            target=current[current.response_id.eq(row['supersedes_response_id'])]
            if target.empty: raise ValueError('訂正対象が見つかりません。再読込してください')
            source=target.iloc[0]
            if source.session_id != row['session_id'] or source.student_id != row['student_id']:
                raise ValueError('生徒変更・会話変更はできません')
            effective=history(current,row['student_id'])
            if not effective.response_id.eq(source.response_id).any():
                raise ValueError('別の訂正または無効化が保存されています。再読込して最新状態を確認してください')
        else:
            if current.session_id.eq(row['session_id']).any(): raise ValueError('会話IDが重複しています')
            if row['student_id'] not in eligible_ids(): raise ValueError('現在在籍している生徒ではないため、新規保存できません')
        if date.fromisoformat(row['answered_date'])>date.today(): raise ValueError('未来の会話日は保存できません')
        if path.exists():
            # Backup failure aborts before replacing the original.
            backup=path.with_name(path.name+'.bak_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+uuid4().hex)
            with backup.open('xb') as f:
                f.write(path.read_bytes());f.flush();os.fsync(f.fileno())
        result=pd.concat([current,pd.DataFrame([row],columns=COLS)],ignore_index=True)
        validate_history(result)
        atomic_writer(result,path)
        reread=load(path)
        if reread.to_dict("records") != result.to_dict("records"): raise ValueError('保存後の再読込結果が一致しません。再登録せず確認してください')
        return True
    finally:
        lock.unlink()


def render(st,path,students_path,enrollment_mask,atomic_writer):
    st.subheader('NEXT STAGE')
    st.caption('今の興味・希望を会話ごとに残します。能力評価ではありません。訂正は元回答を残して保存します。生徒の変更・削除はできません。')
    try:
        responses=load(path)
        students=pd.read_csv(students_path,dtype=str,keep_default_na=False)
        if not {'student_id','display_name'}.issubset(students.columns): raise ValueError('生徒マスタの列が不足しています')
        if students.student_id.eq('').any() or students.student_id.duplicated().any(): raise ValueError('生徒IDが空／重複しています')
    except Exception as exc:
        st.error(str(exc)); return
    def eligible():
        fresh=pd.read_csv(students_path,dtype=str,keep_default_na=False)
        if not {'student_id','display_name'}.issubset(fresh.columns): raise ValueError('生徒マスタの列が不足しています')
        if fresh.student_id.eq('').any() or fresh.student_id.duplicated().any(): raise ValueError('生徒IDが空／重複しています')
        return set(fresh.loc[enrollment_mask(fresh,date.today()),'student_id'])
    try: current=eligible()
    except Exception as exc:
        current=set();st.error(f'在籍判定を確認してください。新規保存できません: {exc}')
    names=dict(zip(students.student_id,students.display_name))
    ids=sorted(current|set(responses.student_id))
    if not ids: st.info('対象生徒・保存済み履歴はありません'); return
    sid=st.selectbox('生徒選択',ids,format_func=lambda x:f'{names.get(x,"マスタ未登録")}（{x}）'+('／履歴閲覧' if x not in current else ''),key='next_stage_student')
    h=history(responses,sid)
    def show(row, actions=True, include_history=False):
        st.caption(f"会話日：{row['answered_date']} ／ 記録日時：{row['recorded_at']} ／ {row['questionnaire_version']}")
        for q,(_,label,choices) in QUESTIONS.items():
            st.write(f'{q.upper()}｜{label}：{STATUS[row[q+"_status"]]}')
            for a in json.loads(row[q+'_answers']):
                level=a['interest_level']
                st.text(choices[a['answer_id']]+(f' ／ 今の興味：{LEVEL[level]}' if q!='q3' else ''))
        for q,label in FREE.items():
            st.write(f'{q.upper()}｜{label}：{STATUS[row[q+"_status"]]}')
            if row[q+'_memo']: st.text(row[q+'_memo'])
        if row['teacher_memo']: st.write('先生の補足');st.text(row['teacher_memo'])
        if actions:
            if st.button('訂正',key='ns_correct_'+row['response_id']):
                st.session_state[f'next_stage_edit_{sid}']=dict(row)
            if st.button('無効化',key='ns_invalidate_'+row['response_id']):
                st.session_state[f'next_stage_invalidate_{sid}']={'source':dict(row),'event_id':uuid4().hex}
        if actions or include_history:
            chain=correction_history(responses,row['session_id'])
            if len(chain)>1:
                with st.expander('訂正履歴を見る'):
                    records=chain.to_dict('records')
                    for i,old in enumerate(records[:-1]):
                        replacement=records[i+1]
                        st.caption(f"訂正日時：{replacement['recorded_at']} ／ 訂正理由：{replacement['correction_reason']}")
                        show(old,actions=False)
    st.markdown('### 最新のNEXT STAGE')
    if h.empty: st.info('通常表示する有効な会話記録はありません')
    else: show(h.iloc[0])
    if st.session_state.pop('next_stage_saved',False): st.success('会話を保存し、再読込を確認しました')
    def editor(base=None):
        target_heading=st.empty()
        st.caption('番号は表示用です。「まだ分からない」と他の選択肢は同時保存できません。未保存入力は生徒・画面の切替前に保存してください。')
        token_key=f'next_stage_token_{sid}' if base is None else f'next_stage_edit_token_{base["response_id"]}'
        if token_key not in st.session_state: st.session_state[token_key]=uuid4().hex
        token=st.session_state[token_key]; prefix=f'ns_{sid}_{token}_'
        row=dict.fromkeys(COLS,'')
        row.update(response_id=token,session_id=token,student_id=sid,questionnaire_version=VERSION,schema_version='1')
        if base is not None:
            row.update(session_id=base['session_id'], supersedes_response_id=base['response_id'])
            row['correction_reason']=st.text_input('訂正理由（短く必須。例：入力ミス）',key=prefix+'reason')
        row['answered_date']=st.date_input('会話日',value=date.fromisoformat(base['answered_date']) if base else date.today(),max_value=date.today(),key=prefix+'date').isoformat()
        target_name=names.get(sid, f'マスタ未登録（{sid}）')
        target_date=date.fromisoformat(row['answered_date']).strftime('%Y/%m/%d')
        target_heading.text(('NEXT STAGEを記録' if base is None else 'NEXT STAGEを訂正')
                            + f'\n{target_name} さん\n会話日：{target_date}'
                            + ('\n元の回答を訂正しています。' if base is not None else ''))
        for q,(_,label,choices) in QUESTIONS.items():
            st.markdown(f'**{q.upper()}｜{label}**')
            status=st.selectbox('回答状態',[None,*STATUS],index=[None,*STATUS].index(base[q+'_status']) if base else 0,format_func=lambda x:STATUS.get(x,'選択してください'),key=prefix+q+'status')
            row[q+'_status']=status or ''
            answers=[]
            if status=='answered':
                selected=st.multiselect('回答（複数可）',list(choices),default=[a['answer_id'] for a in json.loads(base[q+'_answers'])] if base else [],format_func=lambda x, choices=choices:f'{list(choices).index(x)+1} {choices[x]}',key=prefix+q+'answers')
                if 'undecided' in selected and len(selected)>1: st.warning('「まだ分からない」と他の回答は同時保存できません')
                for aid in selected:
                    level=None
                    if q!='q3' and aid!='undecided':
                        previous={a['answer_id']:a['interest_level'] for a in json.loads(base[q+'_answers'])} if base else {}
                        level=st.selectbox(f'{choices[aid]}：今の興味（任意・能力評価ではありません）',list(LEVEL),index=list(LEVEL).index(previous.get(aid)),format_func=LEVEL.get,key=prefix+q+aid)
                    answers.append(dict(answer_id=aid,interest_level=level))
            row[q+'_answers']=json.dumps(answers,ensure_ascii=False)
        for q,label in FREE.items():
            st.markdown(f'**{q.upper()}｜{label}**')
            status=st.selectbox('回答状態',[None,*STATUS],index=[None,*STATUS].index(base[q+'_status']) if base else 0,format_func=lambda x:STATUS.get(x,'選択してください'),key=prefix+q+'status')
            row[q+'_status']=status or ''
            if status=='answered': row[q+'_memo']=st.text_area('本人の回答（聞き取り要約）',value=base[q+'_memo'] if base else '',key=prefix+q+'memo')
        row['teacher_memo']=st.text_area('先生の補足（本人の回答とは分けて記録）',value=base['teacher_memo'] if base else '',key=prefix+'teacher')
        st.caption('会話に不要な個人情報・センシティブな内容は記録しないでください。')
        st.text(f'{target_name} さん／{target_date} の'
                + ('NEXT STAGEを保存します' if base is None else '回答を訂正します'))
        confirmed=st.checkbox('生徒・会話日・回答を確認しました',key=prefix+'confirm')
        row['recorded_at']=datetime.now().astimezone().isoformat(timespec='microseconds')
        reasons=[]
        try: validate(row); valid=True
        except ValueError as exc:
            valid=False
            reasons.append(validation_message(row,exc))
        if not confirmed: reasons.append('保存前の確認にチェックしてください')
        if reasons:
            st.info('保存する前に確認してください\n\n'+'\n\n'.join('・'+reason for reason in reasons))
        if st.button('訂正を保存' if base else '会話を保存',disabled=not confirmed or not valid,key=prefix+'save'):
            # Keep the exact payload for retry after a successful write but interrupted UI.
            payload_key=prefix+'payload'
            if payload_key not in st.session_state: st.session_state[payload_key]=row
            try:
                save(path,st.session_state[payload_key],eligible,atomic_writer)
            except Exception as exc:
                st.error(f'保存を完了できませんでした: {exc}')
                # If nothing was committed, edits may be retried with the same ID.
                try:
                    if not load(path).response_id.eq(token).any(): st.session_state.pop(payload_key,None)
                except ValueError: pass
            else:
                st.session_state[token_key]=uuid4().hex
                st.session_state.pop(payload_key,None)
                st.session_state.pop(f'next_stage_edit_{sid}',None)
                st.session_state['next_stage_saved']=True
                st.rerun()

    if sid in current:
        with st.expander('新しい会話を記録'):
            editor()
    else: st.info('現在在籍していないため新規登録できません。過去回答の閲覧・訂正は可能です')
    st.markdown('### 過去の会話履歴')
    for row in h.iloc[1:].to_dict('records'):
        with st.expander(f"{row['answered_date']} ／ {row['recorded_at']}"): show(row)

    edit=st.session_state.get(f'next_stage_edit_{sid}')
    if edit and edit['session_id'] not in set(invalidation_history(responses,sid).session_id):
        st.markdown('### 回答を訂正')
        st.caption('元回答は残ります。別の生徒への変更はできません。')
        if st.button('訂正を閉じる／最新を再読込',key='ns_close_edit'):
            st.session_state.pop(f'next_stage_edit_{sid}',None)
            st.rerun()
        editor(edit)

    request_key=f'next_stage_invalidate_{sid}'
    request=st.session_state.get(request_key)
    if request:
        source=request['source']; prefix='ns_invalidate_confirm_'+request['event_id']
        st.markdown('### 会話記録の無効化を確認')
        st.warning(f"{names.get(sid, sid)} ／ 会話日 {source['answered_date']} の会話全体を通常表示から外します。訂正履歴は残ります。今回は取消できません。")
        reason=st.text_input('無効化理由（必須。例：別生徒へ誤登録、二重登録）',key=prefix+'_reason')
        confirmed=st.checkbox('対象生徒・会話日と、取消できないことを確認しました',key=prefix+'_confirm')
        if st.button('閉じる／最新を再読込',key=prefix+'_close'):
            st.session_state.pop(request_key,None);st.rerun()
        if st.button('この会話記録を無効化する',disabled=not confirmed or not reason.strip(),key=prefix+'_save'):
            if 'payload' not in request:
                request['payload']=make_invalidation(source,reason,request['event_id'])
            try:
                save(path,request['payload'],eligible,atomic_writer)
            except Exception as exc:
                st.error(f'無効化を完了できませんでした: {exc}')
                try:
                    if not load(path).response_id.eq(request['event_id']).any(): request.pop('payload',None)
                except ValueError: pass
            else:
                st.session_state.pop(request_key,None)
                st.session_state.pop(f'next_stage_edit_{sid}',None)
                st.session_state['next_stage_invalidated']=True
                st.rerun()
    if st.session_state.pop('next_stage_invalidated',False):
        st.success('会話全体を無効化し、再読込を確認しました。元回答・訂正履歴は残っています。')
    invalidations=invalidation_history(responses,sid)
    if not invalidations.empty:
        with st.expander('無効化された記録を見る'):
            for event in invalidations.to_dict('records')[::-1]:
                st.caption(f"会話日：{event['answered_date']} ／ 無効化日時：{event['recorded_at']} ／ 記録者：{event['recorded_by'] or '未設定'}")
                st.text('無効化理由：'+event['correction_reason'])
                final_response=responses.loc[responses.response_id.eq(event['supersedes_response_id'])].iloc[0]
                show(final_response,actions=False,include_history=True)
