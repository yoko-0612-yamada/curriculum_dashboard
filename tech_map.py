"""Read-only evidence with a separate global presentation-settings editor. No assessment."""
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
import pandas as pd

from tech_map_settings import default_config
from tech_map_catalog import effective_technologies

# Deliberately unassigned: formal course-to-technology mapping is not approved.
TECHNOLOGIES = tuple(dict(technology_id=r['technology_id'], technology_name=r['display_name'],
                         display_order=r['display_order'], course_ids=())
                     for r in effective_technologies(default_config()))
SPECS = {
    'students': ['student_id','display_name'],
    'curriculum_courses': ['course_id','course_name','genre_id','is_active'],
    'curriculum_tasks': ['course_id','task_id','task_name','order','student_id'],
    'curriculum_progress': ['student_id','course_id','task_id','is_done','is_skip','done_date'],
    'progress_log': ['date','student_id','curriculum','item','status','note'],
    'kentei_tasks': ['grade','task_id','task_name'],
    'kentei_progress': ['student_id','grade','task_id','is_done','is_skip','done_date'],
    'kentei_results': ['student_id','grade','pass_date'],
    'sub_curricula': ['sub_id','sub_name','main_course_id','is_active'],
    'sub_curriculum_items': ['sub_id','item_id','item_name','is_active'],
    'student_sub_progress': ['student_id','sub_id','current_item_id','is_active'],
    'sub_progress_log': ['student_id','sub_id','item_id','completed_at'],
}
PRIMARY = ('curriculum_courses','curriculum_tasks','curriculum_progress','progress_log')
LOAD_LABELS = {'missing':'未作成','empty':'正常0件','ok':'正常読込','error':'読込失敗'}


@dataclass
class Source:
    state: str
    frame: pd.DataFrame | None = None
    error: str = ''
    candidate_frame: pd.DataFrame | None = None


def read_source(path, required, *, include_candidate_frame=False):
    """Never create files. A missing source is not an empty successful read."""
    path=Path(path)
    try:
        if not path.exists(): return Source('missing')
        # Both parses of the student master must see the same CSV rows.
        content = path.read_bytes() if include_candidate_frame else None

        def read_csv(encoding, **options):
            csv_input = BytesIO(content) if content is not None else path
            return pd.read_csv(csv_input, encoding=encoding, **options)

        encoding = 'utf-8'
        try:
            frame = read_csv(encoding, dtype=str, keep_default_na=False)
        except UnicodeDecodeError:
            encoding = 'cp932'
            frame = read_csv(encoding, dtype=str, keep_default_na=False)
        if not isinstance(frame.index,pd.RangeIndex):
            raise ValueError('CSV行の列数がヘッダーと一致しません')
        absent=set(required)-set(frame.columns)
        if absent: raise ValueError('必須列不足：'+', '.join(sorted(absent)))
        candidate_frame = None
        if include_candidate_frame:
            candidate_frame = read_csv(encoding)
            if not candidate_frame.index.equals(frame.index):
                raise ValueError('生徒候補の判定行と生徒マスタが一致しません')
        return Source('empty' if frame.empty else 'ok', frame, candidate_frame=candidate_frame)
    except Exception as exc:
        return Source('error',error=f'{type(exc).__name__}: {exc}')


def read_sources(directory, *, include_candidate_frame=False):
    return {
        name: read_source(
            Path(directory) / (name + '.csv'), cols,
            include_candidate_frame=include_candidate_frame and name == 'students',
        )
        for name, cols in SPECS.items()
    }


def normalized(frame):
    out=frame.fillna('').astype(str).copy()
    return out.apply(lambda col:col.str.strip())


def student_options(sources, status_display, today, *,
                    excluded_student_ids=(), student_candidate_mask=None):
    """Collect master and evidence IDs, then apply any candidate exclusions."""
    entries={}
    excluded=set(excluded_student_ids)
    master=sources['students']
    if master.frame is not None:
        students=normalized(master.frame)
        if student_candidate_mask is not None:
            candidate_frame = master.candidate_frame if master.candidate_frame is not None else students
            included = student_candidate_mask(candidate_frame)
            # Keep the text IDs while filtering with the management CSV interpretation.
            eligible_ids = set(students.loc[included, 'student_id'])
            excluded.update(set(students['student_id']) - eligible_ids)
        statuses=status_display(students,today)
        for idx,row in students.iterrows():
            sid=row['student_id']
            if not sid: continue
            state=statuses.loc[idx,'状態']
            warning=statuses.loc[idx,'状態確認']
            if students.student_id.eq(sid).sum()>1:
                state='要確認'; warning='生徒ID重複'
            entries[sid]=dict(name=row['display_name'] or sid,state=state,warning=warning)
    for source in sources.values():
        if source.frame is None or 'student_id' not in source.frame: continue
        for sid in normalized(source.frame).student_id:
            if sid and sid not in entries:
                entries[sid]=dict(name=sid,state='マスタ未登録／履歴のみ／確認不能',warning='生徒マスタと対応を確認してください')
    # Filter last: history must not reintroduce a student excluded by the sidebar.
    return {sid:entry for sid,entry in entries.items() if sid not in excluded}


def extract_facts(sources, sid, resolve_history_ids, active_task_mask):
    """No assessments. Retain source rows and separate unresolved evidence."""
    unavailable=[name for name in PRIMARY if sources[name].frame is None]
    if unavailable: raise ValueError('必要データを確認できません：'+', '.join(unavailable))
    courses=normalized(sources['curriculum_courses'].frame)
    tasks=normalized(sources['curriculum_tasks'].frame)
    progress=normalized(sources['curriculum_progress'].frame)
    log=normalized(sources['progress_log'].frame)
    progress=progress[progress.student_id.eq(sid)].copy()
    log=log[log.student_id.eq(sid)].copy()
    # CSV data-row numbers (not physical text lines, which may include quoted newlines).
    progress['_source_row']=progress.index+1
    log['_source_row']=log.index+1
    if 'course_id' not in log: log['course_id']=''
    original_ids=log.course_id.copy()
    log=resolve_history_ids(log,courses)
    log['_resolution']=['ID指定' if original_ids.loc[i] else
                        ('旧名称から一意に解決' if r.course_id else '未解決')
                        for i,r in log.iterrows()]
    course_events=log[log.note.isin(['course_done','course_skip'])].copy()
    unresolved=course_events[course_events.course_id.eq('')].copy()
    other_logs=log[~log.note.isin(['course_done','course_skip'])].copy()
    orphan_progress=progress[progress.course_id.eq('')].copy()
    global_issues=[]
    if not unresolved.empty: global_issues.append('course_id未解決の教材履歴があります。教材へ推測で割り当てていません。')
    if not orphan_progress.empty: global_issues.append('course_idが空の課題記録があります。教材別集計から分離しています。')
    if courses.course_id.eq('').any(): global_issues.append('教材マスタにcourse_idが空の行があります。')
    if tasks.course_id.eq('').any(): global_issues.append('課題マスタにcourse_idが空の行があります。')
    course_ids=sorted((set(courses.course_id)|set(progress.course_id)|set(course_events.course_id))-{''})
    facts=[]
    for cid in course_ids:
        master=courses[courses.course_id.eq(cid)]
        ct=tasks[tasks.course_id.eq(cid)]
        eligible=ct[ct.student_id.eq('')|ct.student_id.eq(sid)]
        active=eligible[active_task_mask(eligible)]
        cp=progress[progress.course_id.eq(cid)]
        events=course_events[course_events.course_id.eq(cid)]
        issues=[]
        if master.empty: issues.append('教材マスタ欠落（保存済み記録は保持）')
        if len(master)>1: issues.append('教材マスタのcourse_id重複')
        if eligible.task_id.duplicated().any(): issues.append('対象課題のtask_id重複：課題総数を確定できません')
        if eligible.task_id.eq('').any(): issues.append('課題マスタのtask_idが空です')
        if cp.task_id.duplicated().any(): issues.append('同じtask_idの記録が複数あります：最終行で決めず全行を表示')
        completed=set(); skipped=set(); completion_dates=[]
        def parse_day(value,label):
            if not value: return None
            parsed=pd.to_datetime(value,errors='coerce')
            if pd.isna(parsed): issues.append(label+'：不正な日付 '+value); return None
            return parsed.date().isoformat()
        for _,r in cp.iterrows():
            tid=r.task_id
            if not tid: issues.append('課題記録のtask_idが空です')
            for flag in ['is_done','is_skip']:
                if r[flag].lower() not in ('','true','false'): issues.append(tid+'：'+flag+'の値を確認してください')
            done=r.is_done.lower()=='true'; skip=r.is_skip.lower()=='true'
            if done and tid: completed.add(tid)
            if skip and tid: skipped.add(tid)
            day=parse_day(r.done_date,tid+'の完了日')
            if done and day: completion_dates.append(day)
            if done and not r.done_date: issues.append(tid+'：完了日未記録')
            if not done and r.done_date: issues.append(tid+'：未完了状態に完了日があります')
            if tid not in set(ct.task_id): issues.append(tid+'：現在の課題マスタに存在しません（削除・構成変更等を確認）')
            elif tid not in set(eligible.task_id): issues.append(tid+'：現在は別生徒向け課題です（過去の割当を確認）')
        if completed & skipped: issues.append('同じ課題に完了とskipの記録があります：'+', '.join(sorted(completed&skipped)))
        done_rows=[]; skip_rows=[]
        for _,r in events.iterrows():
            parse_day(r.date,'教材履歴の日付')
            if not r.date: issues.append('教材履歴の日付未記録')
            expected='done' if r.note=='course_done' else 'skip'
            if r.status.lower()!=expected:
                issues.append('教材履歴のstatusとnoteが不一致'); continue
            (done_rows if expected=='done' else skip_rows).append(r.to_dict())
        if done_rows and skip_rows: issues.append('教材完了登録と教材スキップ記録が両方あります')
        pending=set(active.task_id)-completed-skipped-{''}
        if done_rows and pending:
            issues.append('教材完了登録あり／現在の対象課題に未完了・未skipあり（明示完了と課題完了は別。誤りとは断定しません）')
        flags=master.is_active.str.lower() if not master.empty else pd.Series(dtype=str)
        if any(v not in ('','true','1','yes','false','0','no') for v in flags): issues.append('教材のis_active値を確認してください')
        current_active=None if len(master)!=1 else bool(flags.replace('','true').isin(['true','1','yes']).iloc[0])
        has_records=bool(len(cp) or len(events))
        has_done=bool(completed or done_rows); has_skip=bool(skipped or skip_rows)
        record_label=('完了記録＋skip記録あり' if has_done and has_skip else '完了記録あり' if has_done else
                      'skip記録あり（完了記録なし）' if has_skip else '記録あり（完了・skip記録なし）' if has_records else '記録なし（未経験とは判定しません）')
        facts.append(dict(course_id=cid,course_name=' / '.join(master.course_name) if len(master) else 'マスタ未登録',
            current_active=current_active, active_task_count=None if eligible.task_id.duplicated().any() or master.empty else len(set(active.task_id)-{''}),
            completed_task_ids=sorted(completed), completed_task_count=len(completed),
            skipped_task_ids=sorted(skipped), skipped_task_count=len(skipped),
            has_course_done=bool(done_rows), course_done_dates=[r['date'] for r in done_rows],
            has_course_skip=bool(skip_rows), course_skip_dates=[r['date'] for r in skip_rows],
            first_completion_date=min(completion_dates,default=''),last_completion_date=max(completion_dates,default=''),
            has_individual_tasks=bool(eligible.student_id.eq(sid).any()),
            record_label=record_label,has_records=has_records, internal_status='unassessed',
            unresolved_flags=sorted(set(issues)),
            history_resolution=sorted(set(events['_resolution'])),
            sources={'curriculum_progress':cp.to_dict('records'),'progress_log':events.to_dict('records')}))
    return dict(student_id=sid,internal_status='unassessed',courses=facts,issues=global_issues,
                unresolved_history=unresolved.to_dict('records'),unassigned_progress=orphan_progress.to_dict('records'),
                other_history=other_logs.to_dict('records'))


def group_technologies(facts, mapping=TECHNOLOGIES):
    by_id={r['course_id']:r for r in facts['courses']}; assigned=set(); groups=[]
    for technology in sorted(mapping,key=lambda r:r['display_order']):
        ids=list(dict.fromkeys(technology['course_ids']))
        assigned.update(ids)
        groups.append(dict(**technology,courses=[by_id[c] for c in ids if c in by_id],
                           missing_course_ids=[c for c in ids if c not in by_id],internal_status='unassessed'))
    return groups,[r for r in facts['courses'] if r['course_id'] not in assigned]


def render(st,directory,status_display,resolve_history_ids,active_task_mask,*,
           excluded_student_ids=(),student_candidate_mask=None):
    st.subheader('TECH MAP確認')
    main=st.container()
    feedback=main.container()
    details=st.container()
    from tech_map_settings import render_settings
    from tech_map_criteria import CRITERIA, MAPPING_DRAFTS, candidate_courses
    with details:
        st.subheader('詳細・管理')
        with st.expander('TECH MAP表示設定（全生徒共通）'):
            display_config=render_settings(st,Path(directory)/'tech_map_config'/'display.json',feedback=feedback)
    sources = read_sources(directory, include_candidate_frame=student_candidate_mask is not None)
    with details:
        with st.expander('Scratch／Pythonの教育基準・mapping（未承認）'):
            st.caption('この欄は教育基準案の確認用です。自動判定・mapping承認は行いません。')
            for key,criteria in CRITERIA.items():
                st.write(key+' ／ '+criteria['criteria_version']+' ／ 教育基準案・未承認')
                st.write('体験した：'+'、'.join(criteria['experienced']))
                st.write('入門クリア候補：'+'、'.join(criteria['intro_completed']))
                st.caption('mapping：未設定・未承認 ／ '+MAPPING_DRAFTS[key]['mapping_version'])
            master=sources['curriculum_courses']
            if master.frame is None:
                st.warning('教材マスタを確認できないため、候補調査はできません。')
            else:
                candidates=candidate_courses(master.frame)
                if candidates:
                    st.dataframe(pd.DataFrame(candidates),hide_index=True)
                    st.warning('名称からの候補です。教材本文・課題内容を確認するまで正式mappingにしません。')
                else:st.info('Scratch／Pythonの名称候補を確認できません。教材本文・課題内容と対応IDの確認が必要です。')
        with st.expander('データ読込状態'):
            st.dataframe(pd.DataFrame([{'ファイル':k+'.csv','状態':LOAD_LABELS[v.state],'確認事項':v.error} for k,v in sources.items()]),hide_index=True)
    for name,source in sources.items():
        if source.frame is None:
            feedback.warning(f'{name}.csv：{LOAD_LABELS[source.state]}。記録なしとして扱いません。')
    # Include event-only students without guessing an absent master identity.
    import tech_map_events as events
    try:
        event_frame=events.load(Path(directory)/'tech_map_events.csv')
        option_sources=dict(sources,tech_map_events=Source('ok',event_frame))
    except (ValueError,OSError,UnicodeError): option_sources=sources
    entries=student_options(option_sources,status_display,date.today(),
                            excluded_student_ids=excluded_student_ids,
                            student_candidate_mask=student_candidate_mask)
    with main:
        previous=st.session_state.get('tech_map_student')
        if previous not in entries:
            for key in ('tech_map_student','tech_map_confirmed_review','tech_map_generated_pdf',
                        'tech_map_event_operation','tech_map_event_success'):
                st.session_state.pop(key,None)
            if previous: st.info('選択していた生徒が候補から外れました。対象を選び、再確認してください。')
        if not entries:
            st.info('現在の条件に合う生徒がいません。サイドバーの生徒候補設定と読込状態を確認してください。')
            return
        ids=sorted(entries,key=lambda x:(entries[x]['state']!='在籍',entries[x]['name'],x))
        if st.session_state.get('tech_map_student') not in ids: st.session_state['tech_map_student']=ids[0]
        duplicate_names={v['name'] for v in entries.values() if sum(x['name']==v['name'] for x in entries.values())>1}
        sid=st.selectbox('確認する生徒',ids,format_func=lambda x:entries[x]['name']+(f"（{x}）" if entries[x]['name'] in duplicate_names else '')+' ／ '+entries[x]['state'],key='tech_map_student')
        if entries[sid]['warning']: st.warning(entries[sid]['warning'])
        from tech_map_review import render as render_review
        render_review(st,directory,sid,status_display,details=details)
    from tech_map_events_ui import render as render_events
    with details:
        with st.expander('記録の追加・履歴・訂正・無効化',expanded=bool(st.session_state.get('tech_map_event_operation'))):
            render_events(st,directory,sid,entries[sid]['name'],display_config,sources,feedback=feedback)
    with details:
        with st.expander('既存進捗事実（参考情報）'):
            st.subheader('既存学習記録の事実確認')
            st.write('既存進捗からのTECH MAP状態：未判定（自動判定しません）')
            st.caption('完了・skip数は残存する記録のtask ID数です。現在の有効課題数とは対象範囲が異なり、進捗率にはしません。')
            try: facts=extract_facts(sources,sid,resolve_history_ids,active_task_mask)
            except ValueError as exc:
                feedback.error(str(exc)+'。通常教材の事実集計を停止しました。')
                facts=None
            def show_course(row):
                st.markdown(f"**{row['course_name']}（{row['course_id']}）**")
                state='確認不能' if row['current_active'] is None else 'active' if row['current_active'] else 'inactive'
                st.write('現在の教材状態：'+state+' ／ '+row['record_label'])
                st.write(f"現在の有効課題数：{row['active_task_count'] if row['active_task_count'] is not None else '確認不能'} ／ 完了課題数：{row['completed_task_count']} ／ skip課題数：{row['skipped_task_count']}")
                st.write('完了task ID：'+(', '.join(row['completed_task_ids']) or 'なし'))
                st.write('skip task ID：'+(', '.join(row['skipped_task_ids']) or 'なし'))
                st.write('教材完了登録：'+('あり／'+', '.join(row['course_done_dates']) if row['has_course_done'] else 'なし'))
                st.write('教材スキップ記録：'+('あり／'+', '.join(row['course_skip_dates']) if row['has_course_skip'] else 'なし'))
                st.caption('教材完了登録は先生が明示登録した記録です。TECH MAPの修了判定ではありません。')
                st.write(f"最古の課題完了日：{row['first_completion_date'] or '未記録'} ／ 最新：{row['last_completion_date'] or '未記録'} ／ 個別課題：{'あり' if row['has_individual_tasks'] else 'なし'}")
                if row['history_resolution']: st.caption('教材履歴の対応：'+'、'.join(row['history_resolution']))
                for issue in row['unresolved_flags']: st.warning('要確認：'+issue)
                with st.expander('根拠の記録：'+row['course_id']):
                    for name,records in row['sources'].items():
                        st.caption(name+'.csv（_source_rowはデータ行番号）')
                        if records: st.dataframe(pd.DataFrame(records),hide_index=True)
                        else: st.write('該当行なし')
            if facts is not None:
                for issue in facts['issues']: st.warning('要確認：'+issue)
                for key,label in [('unresolved_history','教材ID未解決の履歴'),('unassigned_progress','教材IDが空の課題記録'),('other_history','course done／skip以外の履歴（自動解釈しません）')]:
                    if facts[key]:
                        with st.expander(label): st.dataframe(pd.DataFrame(facts[key]),hide_index=True)
                st.caption('技術mappingは試験用の枠のみです。正式な教材割当は未設定です。')
                if display_config is None:
                    st.warning('表示設定を適用できません。技術別表示は停止し、教材の事実だけ表示します。')
                    groups,unmapped=[],facts['courses']
                else:
                    mapping=[dict(technology_id=item['technology_id'],technology_name=item['display_name'],
                                  display_order=item['display_order'],course_ids=())
                             for item in effective_technologies(display_config) if item['include']]
                    groups,unmapped=group_technologies(facts,mapping)
                    hidden=[item['display_name'] for item in display_config['technologies'] if not item['include']]
                    if hidden:
                        with st.expander('表示対象外の技術（記録は削除しません）'):st.write('、'.join(hidden))
                for group in groups:
                    with st.expander(group['technology_name']+' ／ TECH MAP状態：未判定'):
                        if not group['course_ids']: st.info('関連教材は未設定です。')
                        if group['missing_course_ids']: st.warning('対応教材を確認できません：'+', '.join(group['missing_course_ids']))
                        for row in group['courses']: show_course(row)
                with st.expander(f'TECH MAP未設定教材（{len(unmapped)}件）'):
                    for row in unmapped: show_course(row)
            with st.expander('検定・サブ課題：補助根拠候補（技術へ統合しません）'):
                st.caption('保存された値を表示します。練習の完了を合格としたり、補助記録からTECH MAP状態を決めたりしません。')
                for name in SPECS:
                    if not name.startswith(('kentei_','sub_','student_sub_')): continue
                    source=sources[name]
                    st.write(name+'.csv：'+LOAD_LABELS[source.state])
                    if source.frame is None: continue
                    frame=normalized(source.frame)
                    if 'student_id' in frame:
                        mask=frame.student_id.eq(sid)
                        if name=='kentei_tasks': mask=mask|frame.student_id.eq('')
                        frame=frame[mask]
                    if frame.empty: st.caption('該当記録なし')
                    else: st.dataframe(frame,hide_index=True)
