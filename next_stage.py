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


def validate(row):
    for k in ['response_id','session_id','student_id']:
        if not str(row[k]).strip(): raise ValueError(f'{k}が空です')
    if row['schema_version'] != '1' or row['questionnaire_version'] != VERSION:
        raise ValueError('未対応の回答形式／設問版です')
    date.fromisoformat(row['answered_date'])
    datetime.fromisoformat(row['recorded_at'])
    if bool(row['supersedes_response_id'].strip()) != bool(row['correction_reason'].strip()):
        raise ValueError('訂正対象と短い訂正理由が必要です')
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
    seen, heads = {}, {}
    for row in df.to_dict('records'):
        validate(row)
        rid, session, parent = row['response_id'], row['session_id'], row['supersedes_response_id']
        if rid in seen: raise ValueError('回答IDが重複しています')
        if parent:
            if parent not in seen: raise ValueError('訂正元が存在しないか、履歴の順序が不正です')
            source=seen[parent]
            if source['session_id'] != session or source['student_id'] != row['student_id']:
                raise ValueError('訂正元の会話ID・生徒IDが一致しません')
            if heads.get(session) != parent: raise ValueError('訂正履歴が分岐しています')
        elif session in heads:
            raise ValueError('会話IDが重複しています')
        seen[rid]=row
        heads[session]=rid


def history(df,sid):
    """Effective responses, ordered by conversation date, never correction time."""
    validate_history(df)
    replaced=set(df.supersedes_response_id)-{''}
    result=df[df.student_id.eq(sid) & ~df.response_id.isin(replaced)].copy()
    roots=df[df.supersedes_response_id.eq('')].set_index('session_id').recorded_at
    result['_conversation_recorded_at']=result.session_id.map(roots)
    return result.sort_values(['answered_date','_conversation_recorded_at','session_id'],
                             ascending=False,kind='stable').drop(columns='_conversation_recorded_at')


def correction_history(df,session_id):
    """Oldest first, with all original values preserved."""
    return df[df.session_id.eq(session_id)].copy()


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
                raise ValueError('別の訂正が保存されています。再読込して最新回答から訂正してください')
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
    def show(row, actions=True):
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
            chain=correction_history(responses,row['session_id'])
            if len(chain)>1:
                with st.expander('訂正履歴を見る'):
                    records=chain.to_dict('records')
                    for i,old in enumerate(records[:-1]):
                        replacement=records[i+1]
                        st.caption(f"訂正日時：{replacement['recorded_at']} ／ 訂正理由：{replacement['correction_reason']}")
                        show(old,actions=False)
    st.markdown('### 最新のNEXT STAGE')
    if h.empty: st.info('まだ会話記録はありません')
    else: show(h.iloc[0])
    if st.session_state.pop('next_stage_saved',False): st.success('会話を保存し、再読込を確認しました')
    def editor(base=None):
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
        confirmed=st.checkbox('生徒・会話日・回答を確認しました',key=prefix+'confirm')
        row['recorded_at']=datetime.now().astimezone().isoformat(timespec='microseconds')
        try: validate(row); valid=True
        except ValueError: valid=False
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
    if edit:
        st.markdown('### 回答を訂正')
        st.caption('元回答は残ります。別の生徒への変更はできません。')
        if st.button('訂正を閉じる／最新を再読込',key='ns_close_edit'):
            st.session_state.pop(f'next_stage_edit_{sid}',None)
            st.rerun()
        editor(edit)
