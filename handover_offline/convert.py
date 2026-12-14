"""Project verified source records onto the phase 1-12C workbook tables."""
from collections import Counter, defaultdict
from datetime import date, datetime, time
import json
import re

from snapshot import ExportError


WEEKDAYS = '月火水木金土日'
KINDS = {'lesson': '授業', '授業': '授業', 'selfstudy': '自習', 'self': '自習', '自習': '自習',
         'absent': '欠席', '欠席': '欠席', 'other': 'その他', 'その他': 'その他'}
ACTIONS = {'add': '予定', '追加': '予定', '振替': '予定', 'cancel': '取消', 'キャンセル': '取消'}
REQUEST_STATES = {'pending': '受付', 'approved': '承認', 'rejected': '却下', 'cancelled': '取消', 'canceled': '取消'}
RESULTS = {'': '合格', '合格': '合格', 'pass': '合格', 'passed': '合格', '不合格': '不合格',
           'fail': '不合格', 'failed': '不合格', '後で登録': '保留', '保留': '保留'}
TECH = {'scratch': 'Scratch', 'python': 'Python', 'unity': 'Unity', 'html': 'HTML', 'css': 'CSS',
        'html_css': 'HTML/CSS', 'javascript': 'JavaScript', 'machine_learning': '機械学習',
        'deep_learning': '深層学習', 'generative_ai': '生成AI'}
MILESTONES = {'experienced': '学んだ', 'intro_completed': '入門クリア', 'learning_completed': '完了'}
CERTIFICATION = {'python_3': 'Pythonプログラミング能力認定試験3級', 'pken_3': 'P検3級', 'pken_2': 'P検2級'}
TRANSFER = re.compile(r'^振替インボックス承認 (TR\d+) / (振替元取消|振替追加|欠席|自習追加)(?: / |$)')


def require(condition, message):
    if not condition:
        raise ExportError(message)


def choice(value, mapping, label):
    require(value in mapping, f'未対応の区分があります（{label}）。')
    return mapping[value]


def key(value, label):
    require(bool(value) and len(value) <= 256, f'空欄または長すぎる識別子があります（{label}）。')
    return value


def unique(items, field_names, label):
    observed = set()
    for row in items:
        entry = tuple(row[f] for f in field_names)
        require(entry not in observed, f'識別子の重複があります（{label}）。')
        observed.add(entry)
    return observed


def day(value, label, optional=False):
    if optional and not value:
        return None
    try:
        parsed = date.fromisoformat(value)
        if value != parsed.isoformat() or parsed < date(1900, 3, 1):
            raise ValueError
        return parsed
    except ValueError as error:
        raise ExportError(f'日付を確認してください（{label}）。') from error


def timestamp(value, label, optional=False, aware=False):
    if optional and not value:
        return None
    try:
        value = datetime.fromisoformat(value)
        if aware and value.utcoffset() is None:
            raise ValueError
        return value
    except ValueError as error:
        raise ExportError(f'記録日時を確認してください（{label}）。') from error


def whole(value, label, *, optional=False, lower=0):
    if optional and not value:
        return None
    require(bool(re.fullmatch(r'[0-9]{1,6}', value)) and int(value) >= lower, f'整数欄を確認してください（{label}）。')
    return int(value)


def boolean(value, label, blank=False):
    return choice(value.lower(), {'true': True, '1': True, 'yes': True, 'false': False, '0': False,
                                  'no': False, '': blank}, label)


def slot(raw, required=True):
    if not required and not raw:
        return ''
    match = re.match(r'^\d+', key(raw, 'コマ'))
    return str(int(match[0])) if match else raw


def week(value):
    aliases = {'':'毎週', '全週':'毎週', '毎月毎週':'毎週', '1・3':'1/3', '1,3':'1/3',
               '第1・第3':'1/3', '第1第3':'1/3', '2・4':'2/4', '2,4':'2/4', '第2・第4':'2/4', '第2第4':'2/4'}
    aliases |= {f'第{i}': str(i) for i in range(1, 6)}
    aliases |= {str(i): str(i) for i in range(1, 6)}
    return choice(value, aliases | {'毎週':'毎週'}, '固定予定の週')


def current_student(start, end, active, on):
    return active if start is end is None else (start is None or start <= on) and (end is None or on <= end)


def lesson_kind(value):
    return choice(value, {'授業':'授業', 'lesson':'授業', '':'授業', '自習':'自習',
                          'selfstudy':'自習', 'self':'自習', '補習・確認':'補習・確認'}, '授業種別')


def count_category(reason, note):
    if reason in {'前月振替', '特典追加'}:
        return reason
    if '回数外' in note or reason in {'自習', '補習・確認', 'その他回数外', '回数外', '月回数外'}:
        return '回数外'
    require(reason in {'','通常','固定','固定予定','時間変更','当日追加','月予定','今月振替','振替追加',
                       '欠席','手入力','追加授業','追加'}, '月予定に未対応の回数区分があります。')
    return '通常'


def students_and_roster(tables, result, as_of):
    unique(tables['students'], ('student_id',), '生徒マスタ')
    indexed = {}
    for row in tables['students']:
        sid = key(row['student_id'], '生徒ID')
        start = day(row.get('join_date', ''), '入会日', True)
        end = day(row.get('leave_date', ''), '最終在籍日', True)
        require(start is None or end is None or start <= end, '在籍期間が逆転しています。')
        flag = boolean(row.get('is_active', ''), '在籍フラグ', True)
        indexed[sid] = (start, end, flag)
        result['生徒管理'].append([sid,key(row['display_name'], '生徒表示名'),row.get('grade'),start,end,'在籍' if flag else '退会'])
        amount = whole(row.get('number_of_times',''), '契約回数', optional=True)
        if amount is not None and current_student(start, end, flag, as_of):
            result['月別契約'].append([as_of.replace(day=1), sid, amount, 1, '有効'])
    for name, rows in tables.items():
        for row in rows:
            if 'student_id' not in row or (not row['student_id'] and name in {'curriculum_tasks','kentei_tasks'}):
                continue
            require(row['student_id'] in indexed, f'生徒マスタと関連付けできない行があります（{name}）。')
    return indexed


def project_attendance(tables, result):
    grouped = {}
    for row in tables['attendance_log']:
        group = day(row['date'], '出席日'), row['student_id']
        kind = choice(row['kind'].lower(), KINDS, '出席種別')
        if group not in grouped:
            grouped[group] = []
        grouped[group].append(kind)
    for (on,sid), kinds in grouped.items():
        require(len(kinds) <= 10 and len(set(kinds)) == 1, '同一日・生徒の出席回数／種別を一意に移せません。')
        result['出席管理'].append([on,sid,kinds[0],len(kinds),1,'有効'])


def project_calendar(tables, state, result, roster, view_date):
    months = set()
    dates = set()
    for raw in state['confirmed_months']:
        first=day(raw+'-01','確定月')
        months.add(first)
        result['確定日・月'].append([first,'月',1,'有効'])
    for raw in state['confirmed_dates']:
        on=day(raw,'確定日')
        dates.add(on)
        result['確定日・月'].append([on,'日',1,'有効'])
    timetable = {}
    for raw in tables['timeslots']:
        index = raw['weekday'], slot(raw['slot'])
        require(index[0] in WEEKDAYS and len(index[0]) == 1 and index not in timetable, 'コマ時刻に重複・不正な曜日があります。')
        try:
            require(time.fromisoformat(raw['start']) < time.fromisoformat(raw['end']), 'コマ時刻が逆転しています。')
        except ValueError as error:
            raise ExportError('時刻を確認してください（コマ時刻表）。') from error
        timetable[index] = True
    fixed = set()
    for raw in tables['student_schedule']:
        sid, weekday, period, style = raw['student_id'], raw['weekday'], slot(raw['slot']), week(raw.get('week_pattern',''))
        require((weekday, period) in timetable, '固定予定に未定義のコマがあります。')
        weeks = range(1,6) if style=='毎週' else tuple(int(v) for v in style.split('/'))
        for week_number in weeks:
            idx = sid, weekday, period, week_number
            require(idx not in fixed, '固定予定が重複しています。')
            fixed.add(idx)
        styles = [style] if '/' not in style else style.split('/')
        for expanded in styles:
            result['固定予定'].append([sid,weekday,expanded,period,lesson_kind(raw['session_type'])])
        if (weekday==WEEKDAYS[view_date.weekday()] and ((view_date.day-1)//7)+1 in weeks
                and current_student(*roster[sid], view_date)):
            result['予定台帳'].append([view_date,sid,period,'固定','予定',lesson_kind(raw['session_type']),'通常',1])
    month_rows = set()
    for raw in tables['monthly_schedule']:
        on, sid, period = day(raw['date'],'月予定日'), raw['student_id'], slot(raw['slot'])
        require((on,sid,period) not in month_rows, '月予定に日付・生徒・コマの重複があります。')
        month_rows.add((on,sid,period))
        result['予定台帳'].append([on,sid,period,'月','予定',lesson_kind(raw['session_type']),count_category(raw['reason'],raw['note']),1])
    requests = {}
    matched = defaultdict(list)
    for row in tables['transfer_inbox']:
        rid = key(row['request_id'], '振替受付ID')
        require(rid not in requests, '受付IDが重複しています。')
        kind = row['request_type'] or '振替追加'
        status = choice(row['status'], REQUEST_STATES, '振替受付状態')
        sid = row['student_id']
        old = day(row['source_date'], '振替元の日付', kind not in {'振替','欠席'})
        old_slot = slot(row['source_slot'], kind in {'振替','欠席'})
        new = day(row['requested_date'], '振替先の日付', kind=='欠席')
        new_slot = slot(row['slot'], kind!='欠席')
        require(kind in {'振替','欠席','振替追加','自習追加'}, '未対応の受付種別があります。')
        require(kind != '振替' or (old,old_slot)!=(new,new_slot), '振替元と先が同一です。')
        timestamp(row['created_at'], '振替受付日時')
        timestamp(row['approved_at'], '振替承認日時', status!='承認')
        requests[rid] = kind, status, sid, old, old_slot, new, new_slot, row['session_type']
        if kind=='振替':
            result['振替受付'].append([rid,sid,old,old_slot,new,new_slot,1,status])
    revisions = Counter()
    for raw in tables['schedule_overrides']:
        on, sid, period = day(raw['date'],'日付例外'),raw['student_id'],slot(raw['slot'])
        operation=choice(raw['action'].lower(), ACTIONS, '日付例外（複数コマの時間変更は要照合）')
        note=raw['note']
        require(not note.startswith(('座席予約連携','月カレンダー手動振替')),
                '座席予約連携または手動振替を一意に関連付けられません。')
        marker=TRANSFER.match(note)
        require(not note.startswith('振替インボックス承認') or marker, '振替連携の識別形式が不明です。')
        rid = side = ''
        if marker:
            associated, label = marker.groups()
            require(associated in requests, '予定例外に対応する振替受付がありません。')
            kind, status, owner, old, old_slot, new, new_slot, session = requests[associated]
            expected = {
                '振替元取消': ('振替', old, old_slot, '取消'),
                '振替追加': (kind if kind in {'振替','振替追加'} else '', new, new_slot, '予定'),
                '自習追加': ('自習追加',new,new_slot,'予定'),
                '欠席': ('欠席',old,old_slot,'取消'),
            }[label]
            require(status=='承認' and owner==sid and (kind,on,period,operation)==expected,
                    '受付の状態・生徒・日付・コマと予定例外が一致しません。')
            if operation=='予定':
                require(lesson_kind(raw['session_type'])==('自習' if kind=='自習追加' else lesson_kind(session)),
                        '振替の授業種別が一致しません。')
            matched[associated].append(label)
            if kind=='振替':
                rid,side=associated, '元' if label=='振替元取消' else '先'
        revisions[on,sid,period] += 1
        revision = revisions[on,sid,period]
        result['予定台帳'].append([on,sid,period,'例外',operation,lesson_kind(raw['session_type']),
                                  count_category('',note),revision,rid,side])
    expected_labels = {'振替':['振替元取消','振替追加'], '欠席':['欠席'], '振替追加':['振替追加'], '自習追加':['自習追加']}
    for rid,(kind,status,*_) in requests.items():
        if status=='承認':
            require(Counter(matched[rid])==Counter(expected_labels[kind]), '承認済み受付の予定例外が欠落または重複しています。')
    active_month_dates={on for (on,sid,_) in month_rows if current_student(*roster[sid], on)}
    entire_month_dates={on for (on,_,_) in month_rows}
    # The daily scheduler chooses the date's monthly layer before filtering by enrollment.
    # A date with only out-of-enrollment rows cannot be represented accurately by the template.
    require(entire_month_dates <= active_month_dates or all(
        d in dates or d.replace(day=1) in months for d in entire_month_dates-active_month_dates),
        '在籍外行だけで月予定を抑止している日があります。')


def project_seats(tables, result):
    unique(tables['default_seats'], ('student_id',), '基本席')
    for row in tables['default_seats']:
        result['基本席'].append([row['student_id'], key(row['default_seat_no'],'基本席')])
    positions = set()
    people = set()
    for row in tables['seat_assignments']:
        on, period = day(row['date'], '座席日'), slot(row['slot'])
        sid, place = row['student_id'], key(row['seat_no'],'席番号')
        require((on,period,sid) not in people and (on,period,place) not in positions, '座席の生徒または席が重複しています。')
        people.add((on,period,sid))
        positions.add((on,period,place))
        result['座席登録'].append([on,sid,period,place,1,'有効'])


def progress(row, label):
    done = boolean(row['is_done'], label)
    skip = boolean(row['is_skip'], label)
    require(not (done and skip), f'完了とスキップが同時に記録されています（{label}）。')
    return 'スキップ' if skip else '完了' if done else '未完'


def project_learning(t, result):
    courses = {item['course_id']: item for item in t['curriculum_courses']}
    unique(t['curriculum_courses'], ('course_id',),'教材')
    names = defaultdict(list)
    for cid,row in courses.items():
        key(cid,'教材ID')
        names[row['genre_id'],row['course_name']].append(cid)
        result['教材・課題'].append([cid,key(row['course_name'],'教材名'),None,None,
                                    whole(row['course_order'],'教材順番',optional=True),None,
                                    '使用' if boolean(row['is_active'],'教材の状態',True) else '休止'])
    tasks = {(item['course_id'],item['task_id']): item for item in t['curriculum_tasks']}
    unique(t['curriculum_tasks'], ('course_id','task_id'),'課題')
    for (cid,tid), row in tasks.items():
        require(cid in courses,'課題の教材が見つかりません。')
        result['教材・課題'].append([cid,courses[cid]['course_name'],key(tid,'課題ID'),key(row['task_name'],'課題名'),
                                    whole(row['order'],'課題順番',optional=True),row['student_id'],
                                    '使用' if boolean(row['is_active'],'課題の状態',True) else '休止'])

    def task_link(row):
        link = row['course_id'], row['task_id']
        require(link in tasks and tasks[link]['student_id'] in {'',row['student_id']},'課題の生徒または教材の紐付けが不正です。')

    unique(t['curriculum_progress'], ('student_id','course_id','task_id'),'課題進捗')
    for row in t['curriculum_progress']:
        task_link(row)
        record = progress(row,'課題進捗')
        on = day(row['done_date'],'課題完了日',True)
        timestamp(row.get('recorded_at',''),'課題の入力日時',True)
        result['カリキュラム'].append([row['student_id'],row['course_id'],row['task_id'],'課題',record,on,1,'有効'])
    for row in t['progress_date_correction_log']:
        task_link(row)
        for field in ('old_done_date','new_done_date'):
            day(row[field],'完了日訂正',True)
        timestamp(row['corrected_at'],'完了日訂正日時')
    completions = Counter()
    course_outcomes = {}
    for row in t['progress_log']:
        note = row['note']
        on = day(row['date'],'学習履歴日')
        cid = row.get('course_id','')
        if note not in {'course_done','course_skip'}:
            require(not cid or cid in courses,'学習履歴の教材IDを照合できません。')
            continue
        if not cid:
            candidates = names[row['curriculum'],row['item']]
            require(len(candidates)==1,'旧コース履歴の教材名を一意に照合できません。')
            cid = candidates[0]
        require(cid in courses,'コース完了・スキップの教材が見つかりません。')
        outcome = 'done' if note=='course_done' else 'skip'
        require(row['status'].lower()==outcome,'コース履歴の操作と状態が一致しません。')
        require(course_outcomes.setdefault((row['student_id'],cid),outcome)==outcome,
                '同じコースに完了とスキップが併存し、ひとつの現在値に統合できません。')
        completions[row['student_id'],cid] += 1
        result['カリキュラム'].append([row['student_id'],cid,None,'コース','完了' if note=='course_done' else 'スキップ',
                                       on,completions[row['student_id'],cid],'有効'])
    return courses, tasks


def project_subcourses(t, result, courses):
    definitions = {item['sub_id']:item for item in t['sub_curricula']}
    unique(t['sub_curricula'],('sub_id',),'サブ教材')
    item_keys = unique(t['sub_curriculum_items'],('sub_id','item_id'),'サブ課題')
    unique(t['student_sub_progress'],('student_id','sub_id'),'サブ課題現在位置')
    for sub,row in definitions.items():
        require(row['main_course_id'] in courses and sub, 'サブ教材の主教材が不明です。')
    for row in t['sub_curriculum_items']:
        require(row['sub_id'] in definitions and row['item_id'],'サブ課題の教材が不明です。')
    for category, field in (('student_sub_progress','current_item_id'),('sub_progress_log','item_id'),('sub_daily_check','item_id')):
        for row in t[category]:
            require(row['sub_id'] in definitions and (not row[field] or (row['sub_id'],row[field]) in item_keys),
                    'サブ課題の紐付けが不明です。')
    for row in t['student_sub_progress']:
        defined = definitions[row['sub_id']]
        if row['current_item_id']:
            result['サブ課題現在位置'].append([row['student_id'],row['sub_id'],defined['sub_name'],
                                               row['current_item_id'],row['is_active'],row['updated_at']])
    revisions = Counter()
    for row in t['sub_progress_log']:
        completed = timestamp(row['completed_at'],'サブ課題完了日時')
        index = row['student_id'],row['sub_id'],key(row['item_id'],'サブ課題ID')
        revisions[index] += 1
        result['カリキュラム'].append([*index,'サブ課題','完了',completed.date(),revisions[index],'有効'])


def project_exams(t,result):
    tasks = {(item['grade'],item['task_id']):item for item in t['kentei_tasks']}
    unique(t['kentei_tasks'],('grade','task_id'),'検定課題')
    for (grade,tid),row in tasks.items():
        result['検定課題'].append([key(grade,'検定級'),key(tid,'検定課題ID'),key(row['task_name'],'検定課題名'),
                                   whole(row['order'],'検定課題順番',optional=True),row['student_id'],'使用'])
    unique(t['kentei_progress'],('student_id','grade','task_id'),'検定進捗')
    for row in t['kentei_progress']:
        sid,grade,tid = row['student_id'],row['grade'],row['task_id']
        require((grade,tid) in tasks and tasks[grade,tid]['student_id'] in {'',sid},'検定課題の紐付けが不正です。')
        result['検定進捗'].append([sid,grade,tid,progress(row,'検定進捗'),day(row['done_date'],'検定課題完了日',True),1,'有効'])
    unique(t['kentei_exam_schedule'],('student_id','exam_date','exam_type','grade'),'検定予定')
    outcomes = {}
    for sequence,row in enumerate(t['kentei_results'],1):
        sid, grade, on = row['student_id'],key(row['grade'],'検定結果の級'),day(row['pass_date'],'受験日',True)
        outcome = choice(row['result'].lower(),RESULTS,'合否')
        index = sid,grade,on
        require(index not in outcomes or (outcome,row['score'])==outcomes[index],
                '同じ生徒・級・受験日の合否が競合しており、履歴と訂正の区別ができません。')
        if index in outcomes:
            continue  # identical current facts are one entry; source rows stay in the history.
        outcomes[index] = outcome,row['score']
        result['検定管理'].append([f'R-{sequence}',sid,'Scratch',grade,on,outcome,row['score'],1,'有効'])
    for sequence,row in enumerate(t['kentei_exam_schedule'],1):
        sid,grade,on = row['student_id'], key(row['grade'],'検定予定の級'),day(row['exam_date'],'検定予定日')
        name = key(row['exam_type'],'検定予定の種別')
        if name in {'Scratch','ジュニア・プログラミング検定','ジュニアプログラミング検定','プログラミング検定'}:
            name = 'Scratch'
        if name=='Scratch' and (sid,grade,on) in outcomes:
            continue  # scheduled source row remains in its own sheet.
        result['検定管理'].append([f'S-{sequence}',sid,name,grade,on,'予定',None,1,'有効'])
    for row in t['kentei_training_status']:
        boolean(row['is_training'],'検定練習中')
        timestamp(row['updated_at'],'検定練習の更新日時',True)


def event_revisions(rows, *, operation, child, parent, record, identity, terminal, check_current):
    """Accept only a single linear chain per source record/session in source order."""
    used = set()
    active = {}
    last_revision = Counter()
    by_scope = {}
    for row in rows:
        ident = key(row[child], 'イベントID')
        group = key(row[record], '記録ID')
        op = row[operation]
        require(ident not in used,'イベントIDが重複しています。')
        context = tuple(row[name] for name in identity)
        previous = active.get(group)
        if op=='record':
            require(not row[parent] and previous is None,'記録イベントの開始点を確認できません。')
        else:
            require(op in {'correction',terminal} and previous is not None
                    and previous[child]==row[parent] and previous[operation]!=terminal
                    and tuple(previous[name] for name in identity)==context,
                    '訂正・取消の参照先、対象、履歴の順序を確認してください。')
            if op==terminal:
                check_current(row,previous)
        if record!='session_id' and op!=terminal:
            require(by_scope.get(context,group)==group, '同じ成果に複数の有効記録があります。')
            by_scope[context]=group
        if op==terminal:
            by_scope.pop(context,None)
        active[group]=row
        used.add(ident)
        last_revision[group]+=1
        yield row,last_revision[group]


def project_achievement(t,result,tasks,courses,as_of):
    tech = event_revisions(t['tech_map_events'],operation='event_type',child='event_id',parent='target_event_id',
                           record='record_id',identity=('student_id','technology_id','milestone'),
                           terminal='invalidation',
                           check_current=lambda a,b: require(all(a[key]==b[key] for key in (
                               'event_date','source_course_id','source_task_ids')), 'TECH MAP無効化の対象が一致しません。'))
    versions={}
    for row,revision in tech:
        ident, student, code, milestone = (row[k] for k in ('record_id','student_id','technology_id','milestone'))
        version = row['criteria_version'],row['mapping_version']
        require(versions.setdefault(ident,version)==version and row['schema_version']=='1','TECH MAPの記録版を確認できません。')
        on=day(row['event_date'],'TECH MAPの日付',milestone=='learning_completed')
        timestamp(row['recorded_at'],'TECH MAPの記録日時',aware=True)
        try:
            task_list=json.loads(row['source_task_ids'])
        except ValueError as error:
            raise ExportError('TECH MAPの根拠課題IDが不正です。') from error
        require(isinstance(task_list,list) and all(isinstance(x,str) and x for x in task_list)
                and len(set(task_list))==len(task_list),'TECH MAPの根拠課題IDが不正です。')
        course=row['source_course_id']
        require((not course or course in courses) and all(
                (course,tid) in tasks and tasks[course,tid]['student_id'] in {'',student} for tid in task_list),
                'TECH MAPの根拠教材・課題と生徒の紐付けが不正です。')
        result['TECH MAP'].append([ident,student,code,choice(code,TECH,'技術ID'),choice(milestone,MILESTONES,'到達区分'),
                                   on,course,', '.join(task_list),row['criteria_version'],revision,
                                   '取消' if row['event_type']=='invalidation' else '有効'])
    cert = event_revisions(t['additional_certification_results'],operation='action',child='event_id',parent='target_event_id',
                           record='record_id',identity=('student_id','certification_id'),terminal='cancellation',
                           check_current=lambda a,b: require(a['exam_date']==b['exam_date'],'検定MAP取消の受験日が一致しません。'))
    for row,revision in cert:
        code=row['certification_id']
        on=day(row['exam_date'],'追加検定の受験日',True)
        require(on is None or on<=as_of,'追加検定に取得日より後の受験日があります。')
        timestamp(row['recorded_at'],'追加検定の登録日時',aware=True)
        result['CERTIFICATION MAP'].append([row['record_id'],row['student_id'],code,choice(code,CERTIFICATION,'追加検定ID'),
                                            on,revision,'取消' if row['action']=='cancellation' else '有効'])
    sessions=[]
    for row in t['next_stage_responses']:
        require(row['questionnaire_version']=='next_stage_v2' and row['schema_version'] in {'1','1/session_invalidation'},
                'NEXT STAGEの未対応の記録版があります。')
        sessions.append(row | {'kind': 'invalidation' if row['schema_version']=='1/session_invalidation'
                                else 'correction' if row['supersedes_response_id'] else 'record'})
    safe = event_revisions(sessions,operation='kind',child='response_id',parent='supersedes_response_id',
                           record='session_id',identity=('student_id',),terminal='invalidation',
                           check_current=lambda a,b: require(a['answered_date']==b['answered_date'],'無効化対象の面談日が一致しません。'))
    for row,revision in safe:
        on=day(row['answered_date'],'面談日')
        timestamp(row['recorded_at'],'面談の記録日時',aware=True)
        result['NEXT STAGE'].append([row['session_id'],row['student_id'],on,'実施',revision,
                                     '取消' if row['kind']=='invalidation' else '有効'])


def project(t, state, as_of, view_date):
    result=defaultdict(list)
    roster=students_and_roster(t,result,as_of)
    project_attendance(t,result)
    project_calendar(t,state,result,roster,view_date)
    project_seats(t,result)
    courses,tasks=project_learning(t,result)
    project_subcourses(t,result,courses)
    project_exams(t,result)
    project_achievement(t,result,tasks,courses,as_of)
    for row in t['schedule_correction_log']:
        day(row['date'],'予定訂正日')
        timestamp(row['corrected_at'],'予定の訂正日時')
    return result
