"""Teacher-only explicit recording UI, isolated from progress and PDF rendering."""
import json
from datetime import date
from pathlib import Path
import pandas as pd
from tech_map_criteria import CRITERIA, MAPPING_DRAFTS
from tech_map_settings import load as load_settings
from tech_map_catalog import effective_technologies, LEGACY_COMPONENTS
import tech_map_events as events


def validate_context(directory, row):
    """Reread masters inside the event lock. Retired students remain valid IDs."""
    from tech_map import read_source
    directory=Path(directory)
    students=read_source(directory/'students.csv',['student_id'])
    if students.frame is None: raise ValueError('生徒マスタを確認できません')
    ids=students.frame.student_id.astype(str).str.strip()
    if ids.eq(row['student_id']).sum()!=1: raise ValueError('生徒IDが不明または重複しています')
    load_settings(directory/'tech_map_config'/'display.json')
    # Invalidation preserves historical evidence even if a master was retired/deleted.
    if row['event_type']=='invalidation': return
    course=row['source_course_id'];tasks=json.loads(row['source_task_ids'])
    if course:
        master=read_source(directory/'curriculum_courses.csv',['course_id'])
        if master.frame is None or master.frame.course_id.eq(course).sum()!=1:
            raise ValueError('根拠教材を確認できません。選択を見直してください')
    if tasks:
        master=read_source(directory/'curriculum_tasks.csv',['course_id','task_id','student_id'])
        if master.frame is None: raise ValueError('根拠課題を確認できません')
        for task in tasks:
            match=master.frame[master.frame.course_id.eq(course)&master.frame.task_id.eq(task)]
            if len(match)!=1 or match.iloc[0].student_id not in ('',row['student_id']):
                raise ValueError('根拠課題が不明、または別生徒の個別課題です')


def render(st,directory,sid,name,display_config,sources,*,feedback=None):
    feedback=st if feedback is None else feedback
    directory=Path(directory);path=directory/'tech_map_events.csv'
    st.subheader('TECH MAP 明示記録')
    st.caption('記録の追加や訂正を行います。過去の履歴は保持します。')
    if display_config is None:
        feedback.warning('表示設定を確認できないため、明示記録操作を停止します。');return
    try: df=events.load(path);heads=events.resolve(df)
    except (ValueError,OSError,UnicodeError) as exc:
        feedback.error(str(exc));return
    technologies=effective_technologies(display_config)
    labels={r['technology_id']:r['display_name']+('（表示対象外）' if not r['include'] else '') for r in technologies}
    # All configured technologies stay accessible, including hidden histories.
    tech=st.selectbox('記録・確認する技術',list(labels),format_func=labels.get,key='tech_map_event_technology')
    legacy_view = False
    if tech == 'html_css':
        old = [key for key in LEGACY_COMPONENTS if any(
            r['student_id']==sid and r['technology_id']==key for r in df.to_dict('records'))]
        if old:
            with st.expander('旧HTML／CSSの記録（履歴・訂正・無効化）'):
                selected = st.selectbox('確認する記録', ['html_css', *old],
                    format_func=lambda key: {'html_css':'HTML / CSS（統合記録）','html':'HTML（旧記録）','css':'CSS（旧記録）'}[key],
                    key='tm_legacy_technology_'+sid)
            tech = selected
            legacy_view = tech in LEGACY_COMPONENTS
            labels.update(html='HTML（旧記録）', css='CSS（旧記録）')
    summary=events.aggregate(df,sid,tech)
    st.write('現在の明示記録：'+summary['display_status'])
    if summary['event_date']:st.caption(events.date_label(summary['milestone'])+'：'+summary['event_date'])
    else:st.caption(summary['warning'])
    criteria=CRITERIA.get(tech,{})
    if criteria:
        st.warning('教育基準は未承認の案です。正式な修了判定ではなく、先生が確認した経験として記録してください。')
        st.caption('参照する基準：'+criteria['criteria_version'])
    else:st.warning('この技術の教育基準は未設定です。技術・学習経験を先生が確認してください。')
    mapping=MAPPING_DRAFTS.get(tech,{})
    approved=mapping.get('approval_status')=='approved'
    if not approved:st.caption('正式mappingは未設定です。根拠教材・課題の自動推薦はしません。')
    state_key='tech_map_event_operation'
    operation=st.session_state.get(state_key)
    if operation and (operation['student_id']!=sid or operation['technology_id']!=tech):
        st.session_state.pop(state_key,None);operation=None
    student_source=sources['students']
    known=(student_source.frame is not None and student_source.frame.student_id.eq(sid).sum()==1)
    if not known:feedback.warning('生徒マスタで対象を一意に確認できないため保存できません。履歴は閲覧できます。')
    flash=st.session_state.pop('tech_map_event_success',None)
    if flash:feedback.success(flash)
    if not legacy_view:
        milestone=st.selectbox('新規記録の内容',['',*events.EXPERIENCE_MILESTONES],
                               format_func=lambda x:events.MILESTONE_LABELS.get(x,'選択してください'),key=f'tm_new_milestone_{sid}_{tech}')
        exists=any(r['milestone']==milestone for r in summary['active_records'])
        if exists:st.info('すでに有効な記録があります。変更は訂正を使用してください。')
        if st.button('新しい明示記録を入力',disabled=not known or not milestone or exists,key='tm_new'):
            st.session_state[state_key]=dict(student_id=sid,technology_id=tech,milestone=milestone,event_type='record',source=None,token=events.uuid4().hex)
            st.rerun()
    for record in summary['active_records']:
        st.write(events.MILESTONE_LABELS[record['milestone']]+' ／ '+events.date_label(record['milestone'])+'：'+(record['event_date'] or '日付不明'))
        if record['note']:st.write(record['note'])
        c1,c2=st.columns(2)
        for col,typ,label in [(c1,'correction','訂正'),(c2,'invalidation','無効化')]:
            if col.button(label,key=f"tm_{typ}_{record['event_id']}",disabled=not known):
                st.session_state[state_key]=dict(student_id=sid,technology_id=tech,milestone=record['milestone'],event_type=typ,source=record,token=events.uuid4().hex)
                st.rerun()
    if operation:
        typ=operation['event_type'];source=operation['source'];token=operation['token'];milestone=operation['milestone']
        st.markdown('#### '+events.EVENT_LABELS[typ]+'：'+name+' さん ／ '+labels[tech]+' ／ '+events.MILESTONE_LABELS[milestone])
        if source and (heads.get(source['record_id'],{}).get('event_id')!=source['event_id'] or heads[source['record_id']]['event_type']=='invalidation'):
            feedback.warning('対象は更新済みです。入力を閉じて最新の記録からやり直してください。')
        else:
            if typ=='invalidation':
                st.warning('この記録と訂正履歴全体を通常表示から外します。削除はしません。無効化の取消は未実装です。')
                st.write(events.date_label(milestone)+'：'+(source['event_date'] or '日付不明'))
                day=date.fromisoformat(source['event_date']) if source['event_date'] else None;course=source['source_course_id'];tasks=json.loads(source['source_task_ids']);note=source['note']
            else:
                unknown = milestone==events.COMPLETION and st.checkbox('日付不明', value=bool(source and not source['event_date']),key='tm_unknown_'+token)
                initial = date.fromisoformat(source['event_date']) if source and source['event_date'] else (None if source else date.today())
                day=None if unknown else st.date_input(events.date_label(milestone),value=initial,key='tm_date_'+token)
                master=sources['curriculum_courses'].frame
                choices=[''] if master is None else ['']+list(dict.fromkeys(master.course_id.astype(str)))
                original=source['source_course_id'] if source else ''
                if original and original not in choices:choices.append(original)
                course_names={} if master is None else dict(zip(master.course_id,master.course_name))
                course=st.selectbox('先生が選ぶ参考教材（任意・正式mappingとは別）',choices,index=choices.index(original),
                    format_func=lambda x:course_names.get(x,x) if x else '指定なし',key='tm_course_'+token)
                task_master=sources['curriculum_tasks'].frame
                available=[];task_names={}
                if task_master is not None and course:
                    eligible=task_master[task_master.course_id.eq(course)&task_master.student_id.isin(['',sid])]
                    available=list(dict.fromkeys(eligible.task_id));task_names=dict(zip(eligible.task_id,eligible.task_name))
                defaults=json.loads(source['source_task_ids']) if source and course==original else []
                available=list(dict.fromkeys(available+defaults))
                tasks=st.multiselect('参考課題（任意）',available,default=defaults,format_func=lambda x:task_names.get(x,x),key='tm_tasks_'+token+'_'+course)
                note=st.text_area('補足（先生が確認した経験）',value=source['note'] if source else '',key='tm_note_'+token)
            reason=st.text_input('理由（必須）',key='tm_reason_'+token) if typ!='record' else ''
            day_display = day.isoformat() if day else '日付不明'
            st.info(f'{name} さん ／ {labels[tech]} ／ {day_display} ／ {events.MILESTONE_LABELS[milestone]} を{events.EVENT_LABELS[typ]}します')
            confirmed=st.checkbox('対象生徒・技術・内容を確認しました',key='tm_confirm_'+token)
            reasons=[]
            if not confirmed:reasons.append('対象と内容の確認にチェックしてください')
            if typ!='record' and not reason.strip():reasons.append('理由を入力してください')
            if day and day>date.today():reasons.append('未来の'+events.date_label(milestone)+'は記録できません')
            if not known:reasons.append('生徒マスタを確認してください')
            if reasons:st.caption('保存前に確認：'+' ／ '.join(reasons))
            if st.button('この内容で保存',key='tm_save_'+token,disabled=bool(reasons),type='primary'):
                try:
                    row=events.make_event(sid,tech,milestone,day,source=source,event_type=typ,note=note,reason=reason,
                        source_course_id=course,source_task_ids=tasks,criteria_version=criteria.get('criteria_version',''),
                        mapping_version=mapping.get('mapping_version','') if approved else '')
                    # A stable request payload survives a post-write verification failure/retry.
                    pending=operation.get('pending')
                    if pending:
                        compare=[k for k in events.COLS if k not in ('event_id','record_id','recorded_at')]
                        if any(pending[k]!=row[k] for k in compare):
                            raise ValueError('前回の保存結果を確認する必要があります。入力を閉じ、履歴を確認してください')
                        row=pending
                    else:operation['pending']=row
                    events.save(path,row,lambda r:validate_context(directory,r))
                    st.session_state.pop(state_key,None)
                    st.session_state['tech_map_event_success']=name+' さんのTECH MAP記録を保存しました'
                    st.rerun()
                except (ValueError,OSError,UnicodeError) as exc:feedback.error(str(exc))
        if st.button('入力を閉じる',key='tm_close_'+token):
            st.session_state.pop(state_key,None);st.rerun()
    selected=df[df.student_id.eq(sid)&df.technology_id.eq(tech)]
    with st.expander('明示記録の履歴（訂正前・無効化済みを含む）'):
        if selected.empty:st.caption('履歴はありません')
        for rid,chain in selected.groupby('record_id',sort=False):
            invalid=heads[rid]['event_type']=='invalidation'
            st.write('記録：'+events.MILESTONE_LABELS[chain.iloc[0].milestone]+(' ／ 無効化済み' if invalid else ''))
            for row in chain.to_dict('records'):
                st.write(events.EVENT_LABELS[row['event_type']]+' ／ '+events.date_label(row['milestone'])+'：'+(row['event_date'] or '日付不明')+' ／ 記録日時：'+row['recorded_at'])
                if row['note']:st.write('補足：'+row['note'])
                if row['reason']:st.write('理由：'+row['reason'])
                st.caption('基準：'+(row['criteria_version'] or '未設定')+' ／ mapping：'+(row['mapping_version'] or '未設定'))
            with st.expander('先生向け詳細（ID・根拠）：'+rid[:8]):st.dataframe(chain,hide_index=True)
