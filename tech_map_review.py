"""Read-only publication review. Explicit events only; no progress inference or PDF."""
import hashlib
import json
from datetime import date
from pathlib import Path
import tech_map_events as events
import tech_map_settings as settings
from tech_map_criteria import CRITERIA
from tech_map_catalog import effective_technologies, presentation_fields, PRESENTATION_VERSION, LEGACY_COMPONENTS

MESSAGES = {
    'no_explicit_record': '明示記録なし。未経験とは判定しません。',
    'criteria_unapproved': '未承認の教育基準で登録されています。',
    'criteria_unknown': '記録時の教育基準を確認してください。',
    'mapping_unset': '正式mappingは未設定です。明示記録は有効です。',
    'inactive_source': '現在inactiveの教材を根拠にした記録です。過去経験は保持します。',
    'source_unavailable': '根拠教材の現在の状態を確認できません。',
    'retired_student': '退会済み生徒です。再発行・履歴確認の対象を確認してください。',
    'student_needs_review': '入会前または在籍状態に確認事項があります。',
    'no_included_technology': '掲載対象の技術がありません。',
    'student_name_unknown': '生徒表示名を確認できません。生徒マスタを確認してください。',
    'student_unknown': '生徒マスタで対象を一意に確認できません。',
    'config_failed': '表示設定を読み込めません。',
    'events_failed': '明示記録の読込・履歴検証に失敗しました。',
    'students_failed': '生徒マスタを読み込めません。',
}
ICONS = dict(scratch='🧩',python='🐍',unity='🎮',html='🌐',css='🎨',html_css='🌐',javascript='⚙️',machine_learning='🤖',deep_learning='🧠',generative_ai='✨')


def signature(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                                    separators=(',',':')).encode()).hexdigest()


def build_review(sid, student, config, frame, courses=None, *, errors=()):
    """Pure projection; validates the entire event file, but hashes this student's evidence only."""
    blocked=list(errors)
    try: settings.validate(config)
    except (ValueError,TypeError): blocked.append('config_failed')
    try: heads=events.resolve(frame)
    except (ValueError,TypeError,AttributeError):
        heads={};blocked.append('events_failed')
    if not student or not student.get('master_known'): blocked.append('student_unknown')
    if student and (not str(student.get('name','')).strip() or student.get('display_name_known') is False):
        blocked.append('student_name_unknown')
    student=student or dict(name=sid,state='マスタ未登録／履歴のみ',warning='')
    warnings=[]
    if student.get('state')=='退会': warnings.append('retired_student')
    elif student.get('state')!='在籍' or student.get('warning'): warnings.append('student_needs_review')
    rows=[]
    if 'config_failed' not in blocked and 'events_failed' not in blocked:
        for item in effective_technologies(config, include_legacy=True):
            tech=item['technology_id']
            active=[r for r in heads.values() if r['student_id']==sid and r['technology_id']==tech and r['event_type']!='invalidation']
            active.sort(key=lambda r:r['event_id'])
            best, stamp, label = events.presentation(active)
            flags=[]
            if not best: flags.append('no_explicit_record')
            for record in active:
                if record['milestone']==events.COMPLETION:
                    continue  # Teacher's closure stamp does not certify educational criteria.
                criteria=CRITERIA.get(tech,{})
                if not record['criteria_version'] or record['criteria_version']!=criteria.get('criteria_version'):
                    flags.append('criteria_unknown')
                elif criteria.get('approval_status')!='approved': flags.append('criteria_unapproved')
                if not record['mapping_version']: flags.append('mapping_unset')
                if record['source_course_id']:
                    matches=[] if courses is None else [r for r in courses.to_dict('records') if r['course_id']==record['source_course_id']]
                    if len(matches)!=1: flags.append('source_unavailable')
                    elif str(matches[0].get('is_active','')).lower() in ('false','0'): flags.append('inactive_source')
            flags=sorted(set(flags))
            row=dict(student_id=sid,student_display_name=student['name'],technology_id=tech,
                     technology_display_name=item['display_name'],include=item['include'],
                     display_order=item['display_order'],icon_key=item['icon_key'],
                     current_milestone=best['milestone'] if best else None,
                     display_status=label, completion_stamp=stamp,
                     milestone_event_date=best['event_date'] if best else '',
                     criteria_version=best['criteria_version'] if best else '',
                     mapping_version=best['mapping_version'] if best else '',
                     record_status='explicit_record' if best else 'no_explicit_record',
                     warning_codes=flags,blocking_errors=[],active_records=active)
            row.update(presentation_fields(item))
            rows.append(row)
        combined=next(r for r in rows if r['technology_id']=='html_css')
        legacy=[r for r in rows if r['technology_id'] in LEGACY_COMPONENTS]
        components=[dict(r) for r in [combined,*legacy] if r['include'] and r['active_records']] if combined['include'] else []
        combined['components']=components
        if components:
            combined['record_status']='explicit_record'
            combined['display_status']=' ／ '.join(
                (r['technology_display_name']+'：' if len(components)>1 or r['technology_id']!='html_css' else '')+r['display_status']
                for r in components)
            combined['active_records']=[event for r in components for event in r['active_records']]
            combined['warning_codes']=sorted({code for r in components for code in r['warning_codes']})
        # Legacy rows retain their original visibility; their visible evidence lives in the combined card.
        for row in rows:
            if row['include'] and row['technology_id'] not in LEGACY_COMPONENTS:
                warnings.extend(row['warning_codes'])
        if not any(r['include'] and r['technology_id'] not in LEGACY_COMPONENTS for r in rows): warnings.append('no_included_technology')
    # Canonical event order makes unrelated appends and input row ordering irrelevant.
    own_history=sorted([r for r in frame.to_dict('records') if r.get('student_id')==sid],key=lambda r:r.get('event_id','')) if hasattr(frame,'to_dict') else []
    result=dict(student_id=sid,student_display_name=student['name'],student_state=student['state'],
                config_version=config.get('config_version') if isinstance(config,dict) else None,
                items=[r for r in rows if r['include'] and r['technology_id'] not in LEGACY_COMPONENTS],
                hidden_items=[r for r in rows if not r['include'] or (r['technology_id'] in LEGACY_COMPONENTS and not combined['include'])],
                warning_codes=sorted(set(warnings)),blocking_errors=sorted(set(blocked)))
    result['readiness']='BLOCKED' if blocked else 'REVIEW' if warnings else 'READY'
    result['signature']=signature(dict(review=result,config=config,history=own_history,student=student,
                                       presentation_version=PRESENTATION_VERSION))
    return result


def load_review(directory,sid,status_display):
    """Fresh read on confirmation and revalidation. Never creates files."""
    from tech_map import read_source, student_options, normalized, SPECS
    root=Path(directory);errors=[]
    try: config,_=settings.load(root/'tech_map_config'/'display.json')
    except (ValueError,OSError): config=None;errors.append('config_failed')
    try: frame=events.load(root/'tech_map_events.csv')
    except (ValueError,OSError,UnicodeError): frame=None;errors.append('events_failed')
    master=read_source(root/'students.csv',SPECS['students'])
    entries=student_options({'students':master},status_display,date.today())
    student=entries.get(sid)
    if master.frame is None: errors.append('students_failed')
    if student:
        matching=normalized(master.frame).loc[lambda f:f.student_id.eq(sid)]
        student=dict(student,master_known=bool(len(matching)==1),
                     display_name_known=bool(len(matching)==1 and matching.iloc[0]['display_name']))
    courses=read_source(root/'curriculum_courses.csv',SPECS['curriculum_courses'])
    return build_review(sid,student,config,frame,courses.frame,errors=errors)


def render(st,directory,sid,status_display,*,details=None):
    detail_container=st if details is None else details
    key='tech_map_confirmed_review'
    pressed=st.button('TECH MAP内容を確認',key='tm_review_confirm',disabled=not sid,use_container_width=True)
    saved=st.session_state.get(key)
    if saved and saved['student_id']!=sid:
        st.session_state.pop(key,None);saved=None
        st.info('生徒を変更しました。再確認してください。')
    current=None
    if pressed or saved:
        current=load_review(directory,sid,status_display)
    if pressed:
        st.session_state[key]=current;saved=current
    elif saved and current['signature']!=saved['signature']:
        st.session_state.pop(key,None);saved=None
        st.info('設定・記録・生徒情報が変わりました。再確認してください。')
    if not saved:
        st.session_state.pop('tech_map_generated_pdf',None)
        st.caption('確認ボタンで最新の掲載内容を確認してください。');return
    st.subheader(saved['student_display_name']+' さんのTECH MAP掲載内容')
    label={'READY':'PDF作成可能','REVIEW':'要確認','BLOCKED':'作成停止'}[saved['readiness']]
    if saved['readiness']=='BLOCKED':
        st.session_state.pop('tech_map_generated_pdf',None)
        st.error(label)
        for code in saved['blocking_errors']: st.error(MESSAGES[code])
        return
    st.success(label) if saved['readiness']=='READY' else st.info(label)
    for row in saved['items']:
        if row['record_status']=='no_explicit_record': continue
        with st.container(border=True):
            st.write(ICONS.get(row['icon_key'],'🧭')+' '+row['technology_display_name']+' ｜ '+row['display_status'])
            details=row.get('components') or [row]
            for detail in details:
                prefix=(detail['technology_display_name']+' ／ ') if row.get('components') else ''
                if detail['milestone_event_date']: st.caption(prefix+events.date_label(detail['current_milestone'])+'：'+detail['milestone_event_date'])
                stamp = detail.get('completion_stamp')
                if stamp and detail['current_milestone'] != events.COMPLETION:
                    st.caption(prefix+'完了日：'+(stamp['event_date'] or '日付不明'))
    unrecorded=[row['technology_display_name'] for row in saved['items'] if row['record_status']=='no_explicit_record']
    if unrecorded:
        with st.expander('明示記録のない項目'):
            st.write('、'.join(unrecorded))
            st.caption('記録なしは未経験を意味しません。PDFには掲載しません。')
    if saved['warning_codes']:
        with st.expander('要確認事項',expanded=True):
            for code in saved['warning_codes']: st.write('・'+MESSAGES[code])
    from tech_map_pdf_ui import render as render_pdf
    render_pdf(st,saved,lambda: load_review(directory,sid,status_display))

    with detail_container:
        with st.expander('先生向け詳細（根拠・保存日時）'):
            st.caption('訂正・無効化・記録履歴は詳細・管理の「記録の追加・履歴・訂正・無効化」で対象技術を選んで確認できます。')
            for row in saved['items']:
                st.write(row['technology_display_name'])
                for record in row['active_records']:
                    st.write(events.date_label(record['milestone'])+'：'+(record['event_date'] or '日付不明')+' ／ 記録日時：'+record['recorded_at'])
                    st.json(record)
        if saved['hidden_items']:
            with st.expander('非掲載の記録（履歴は保持）'):
                for row in saved['hidden_items']: st.write(row['technology_display_name']+' ｜ '+row['display_status'])
