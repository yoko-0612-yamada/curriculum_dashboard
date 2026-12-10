"""Optional progress-screen entrance. Reads persisted evidence; writes only Phase B events."""
import json
from datetime import date
from pathlib import Path

from tech_map import read_source, SPECS
from tech_map_criteria import CRITERIA, MAPPING_DRAFTS
from tech_map_settings import load as load_settings
from tech_map_catalog import effective_technologies
from tech_map_events_ui import validate_context
import tech_map_events as events


def candidates(config, mappings, course_id, task_ids):
    """Approved mappings only; task restrictions narrow, never broaden, course matches."""
    result = []
    for technology in effective_technologies(config):
        mapping = mappings.get(technology['technology_id'], {})
        if not technology['include'] or mapping.get('approval_status') != 'approved':
            continue
        if course_id not in mapping.get('course_ids', ()):
            continue
        required = set(mapping.get('task_ids', ()))
        matched = sorted(set(task_ids) & required) if required else sorted(task_ids)
        if required and not matched:
            continue
        result.append(dict(technology, source_task_ids=matched,
                           mapping_version=mapping.get('mapping_version', '')))
    return result


def context(directory, sid, course_id, progress_day):
    """Only completed, saved tasks on the progress day are offered as evidence."""
    frames = {}
    for key in ('curriculum_courses', 'curriculum_tasks', 'curriculum_progress'):
        source = read_source(Path(directory)/(key+'.csv'), SPECS[key])
        if source.frame is None:
            raise ValueError('保存済みの教材・課題・進捗を確認できません。通常進捗を確認してください。')
        frames[key] = source.frame
    courses = frames['curriculum_courses']
    course = courses[courses.course_id.eq(course_id)]
    if len(course) != 1:
        raise ValueError('対象教材を一意に確認できません。')
    tasks = frames['curriculum_tasks']
    tasks = tasks[tasks.course_id.eq(course_id) & tasks.student_id.isin(['', sid])]
    p = frames['curriculum_progress']
    p = p[p.student_id.eq(sid) & p.course_id.eq(course_id)
          & p.is_done.str.lower().eq('true') & ~p.is_skip.str.lower().eq('true')
          & p.done_date.eq(str(progress_day))]
    saved = tasks[tasks.task_id.isin(p.task_id)]
    if saved.task_id.duplicated().any():
        raise ValueError('根拠課題が重複しています。教材マスタを確認してください。')
    return course.iloc[0].course_name, dict(zip(saved.task_id, saved.task_name))


def save_record(directory, operation, row, progress_day):
    """Delegate all persistence to Phase B, including stable retry payloads."""
    if (tuple(operation.get('context', ())) != (row['student_id'], row['source_course_id'], str(progress_day))
            or operation.get('technology') != row['technology_id'] or row['event_type'] != 'record'):
        raise ValueError('対象が変わりました。入力を開き直してください。')
    pending = operation.get('pending')
    if pending:
        comparable = [k for k in events.COLS if k not in ('event_id', 'record_id', 'recorded_at')]
        if any(pending[k] != row[k] for k in comparable):
            raise ValueError('前回の保存結果を専用画面で確認してから、入力を開き直してください。')
        row = pending
    else:
        operation['pending'] = row

    def validate(current):
        validate_context(directory, current)
        config, _ = load_settings(Path(directory)/'tech_map_config'/'display.json')
        _, tasks = context(directory, current['student_id'], current['source_course_id'], progress_day)
        options = candidates(config, MAPPING_DRAFTS, current['source_course_id'], tasks)
        match = next((x for x in options if x['technology_id'] == current['technology_id']), None)
        chosen = json.loads(current['source_task_ids'])
        if (not match or not chosen or not set(chosen) <= set(match['source_task_ids'])
                or current['mapping_version'] != match['mapping_version']
                or current['criteria_version'] != CRITERIA.get(current['technology_id'], {}).get('criteria_version', '')):
            raise ValueError('対応設定または保存済み課題が変わりました。入力を開き直してください。')
    return events.save(Path(directory)/'tech_map_events.csv', row, validate)


def render_entry(st, directory, sid, name, course_id, progress_day):
    operation = st.session_state.get('tech_map_progress_operation')
    expected = (sid, course_id, str(progress_day))
    if not operation or tuple(operation.get('context', ())) != expected:
        st.session_state.pop('tech_map_progress_operation', None)
        return
    st.subheader('TECH MAPへ記録')
    st.write('対象：'+name+' さん')
    st.caption('通常進捗を保存してから利用してください。ここでは別の記録として保存します。未保存の入力は根拠に含みません。')
    if st.button('TECH MAP入力を閉じる', key='tm_progress_close'):
        st.session_state.pop('tech_map_progress_operation', None)
        st.rerun()
    try:
        config, _ = load_settings(Path(directory)/'tech_map_config'/'display.json')
        course_name, task_names = context(directory, sid, course_id, progress_day)
        options = candidates(config, MAPPING_DRAFTS, course_id, task_names)
        if not options:
            st.info('この教材・保存済み課題はTECH MAPとの承認済み対応が未設定、または表示対象外です。TECH MAP専用画面で確認してください。')
            return
        if not task_names:
            st.info('対象日に保存済みの完了課題がありません。先に通常進捗を保存してください。')
            return
        labels = {x['technology_id']: x['display_name'] for x in options}
        if len(options) == 1:
            tech = options[0]['technology_id']
            st.write('対象技術：'+labels[tech])
        else:
            tech = st.selectbox('対象技術', list(labels), format_func=labels.get, key='tm_progress_technology')
        selected = next(x for x in options if x['technology_id'] == tech)
        if operation.get('technology') != tech:
            operation.clear(); operation.update(context=expected, technology=tech, token=events.uuid4().hex)
        token = operation['token']
        summary = events.aggregate(events.load(Path(directory)/'tech_map_events.csv'), sid, tech)
        st.write('現在のTECH MAP記録：'+summary['display_status'])
        if summary['event_date']:
            st.caption(events.date_label(summary['milestone'])+'：'+summary['event_date'])
        flash = st.session_state.pop('tech_map_progress_success', None)
        if flash:
            st.success(flash)
        criteria = CRITERIA.get(tech, {})
        if criteria.get('approval_status') != 'approved':
            st.warning('教育基準は未承認または未設定です。先生が確認した経験として記録してください。')
        existing = {r['milestone'] for r in summary['active_records']}
        available = [m for m in events.EXPERIENCE_MILESTONES if m not in existing]
        if existing:
            st.info('すでに有効な記録がある内容は再登録できません。訂正・無効化はTECH MAP専用画面で行ってください。')
        if not available:
            return
        milestone = st.selectbox('記録内容', ['', *available],
                                format_func=lambda x: events.MILESTONE_LABELS.get(x, '選択してください'), key='tm_progress_milestone_'+token)
        day = st.date_input('経験日', value=progress_day, key='tm_progress_date_'+token)
        st.write('根拠教材：'+course_name+' ／ 通常進捗の対象日：'+str(progress_day))
        tasks = st.multiselect('根拠課題（保存済み完了課題から選択）', selected['source_task_ids'],
                               format_func=task_names.get, key='tm_progress_tasks_'+token)
        note = st.text_area('補足（先生が確認した経験）', height=80, key='tm_progress_note_'+token)
        label = events.MILESTONE_LABELS.get(milestone, '未選択')
        st.info(f'{name} さん ／ {labels[tech]} ／ {label} ／ 経験日：{day}\n\n根拠：{course_name} ／ '+ '、'.join(task_names[x] for x in tasks))
        confirmed = st.checkbox('対象生徒・技術・内容・根拠を確認しました', key='tm_progress_confirm_'+token)
        reasons = []
        if not milestone: reasons.append('記録内容を選択してください')
        if not tasks: reasons.append('根拠課題を選択してください')
        if day > date.today(): reasons.append('未来の経験日は記録できません')
        if not confirmed: reasons.append('保存前の確認にチェックしてください')
        if reasons: st.caption('保存前に確認：'+' ／ '.join(reasons))
        if st.button('TECH MAPにこの内容で保存', disabled=bool(reasons), key='tm_progress_save_'+token):
            row = events.make_event(sid, tech, milestone, day, source_course_id=course_id,
                                    source_task_ids=tasks, note=note,
                                    criteria_version=criteria.get('criteria_version', ''),
                                    mapping_version=selected['mapping_version'])
            save_record(directory, operation, row, progress_day)
            st.session_state['tech_map_progress_operation'] = {'context': expected}
            st.session_state['tech_map_progress_success'] = f'{name} さんの{labels[tech]}を「{label}」としてTECH MAPへ記録しました'
            st.rerun()
    except (ValueError, OSError, UnicodeError) as exc:
        st.error(str(exc))
