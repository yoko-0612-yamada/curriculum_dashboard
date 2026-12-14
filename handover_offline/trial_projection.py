"""Map validated classroom records to the fixed .xlsm template schema."""

from collections import Counter, defaultdict
from datetime import time

from convert import (
    WEEKDAYS, boolean, current_student, lesson_kind, progress, require, slot, week, whole,
)


LIMIT = 20
TOTAL_LIMIT = LIMIT * LIMIT
COURSE = "カリキュラム"
EXAM = "検定対策"
STATES = {"未完": 0, "完了": 2, "スキップ": 3}


def bounded_text(value, max_length, label):
    require(bool(value) and len(value.encode("utf-16-le")) // 2 <= max_length,
            f"完成版Excelで扱える長さ・必須条件を満たしません（{label}）。")
    return value


def order(value):
    number = whole(value, "登録順", optional=True)
    return (number is None, number or 0)


def roster_rows(source, projected_roster, as_of):
    linked = {}
    rows = []
    mapping = []
    for raw, (original, name, grade, start, end, status) in zip(source, projected_roster, strict=True):
        local_id = None
        if status == "在籍" and current_student(start, end, True, as_of):
            local_id = len(rows) + 1
            require(local_id <= LIMIT, "完成版Excelの在籍生徒20人上限を超えています。")
            linked[original] = local_id
            monthly = whole(raw.get("number_of_times", ""), "契約回数")
            require(monthly <= 99, "完成版Excelの月契約回数上限を超えています。")
            rows.append((local_id, bounded_text(name, 24, "生徒名"),
                         bounded_text(grade or "", 14, "学年"), monthly))
        mapping.append({"original_student_id": original, "excel_student_id": local_id,
                        "disposition": "operation" if local_id else "archive_only"})
    return linked, rows, mapping


def excel_time(value):
    parsed = time.fromisoformat(value)
    require(parsed.second == parsed.microsecond == 0 and parsed.tzinfo is None,
            "完成版Excelの授業枠は時分でのみ登録できます。")
    return (parsed.hour * 60 + parsed.minute) / 1440


def slot_rows(tables, students):
    starts_ends = {(row["weekday"], slot(row["slot"])): (row["start"], row["end"])
                   for row in tables["timeslots"]}
    rows = []
    archive = Counter()
    per_student = Counter()
    per_weekday = Counter()
    times = defaultdict(list)
    for row in tables["student_schedule"]:
        student = students.get(row["student_id"])
        if not student:
            archive["not_in_current_roster"] += 1
            continue
        if week(row.get("week_pattern", "")) != "毎週" or lesson_kind(row["session_type"]) != "授業":
            archive["not_an_every_week_lesson"] += 1
            continue
        weekday = WEEKDAYS.index(row["weekday"]) + 1
        raw_start, raw_end = starts_ends[row["weekday"], slot(row["slot"])]
        start, end = excel_time(raw_start), excel_time(raw_end)
        require(not any(start < prior_end and prior_start < end
                        for prior_start, prior_end in times[student, weekday]),
                "同一生徒の同一曜日に重なった授業枠があります。")
        times[student, weekday].append((start, end))
        per_student[student] += 1
        per_weekday[weekday] += 1
        require(per_student[student] <= LIMIT and per_weekday[weekday] <= LIMIT,
                "完成版Excelの生徒別または曜日別の授業枠20件上限を超えています。")
        require(len(rows) < TOTAL_LIMIT, "完成版Excelの授業枠の総容量を超えています。")
        rows.append((len(rows) + 1, student, weekday, start, end))
    return rows, archive


def task_rows(tables):
    courses = {row["course_id"]: row for row in tables["curriculum_courses"]}
    enrolled = []
    archive = Counter()
    for row in tables["curriculum_tasks"]:
        course = courses[row["course_id"]]
        if row["student_id"]:
            archive["student_private_task"] += 1
            continue
        if not boolean(row["is_active"], "課題の状態", True) or not boolean(course["is_active"], "教材の状態", True):
            archive["inactive_task_or_course"] += 1
            continue
        enrolled.append((COURSE, row["course_id"], row["task_id"], course["course_name"],
                         row["task_name"], (0, order(course["course_order"]), row["course_id"],
                                            order(row["order"]), row["task_name"])))
    for row in tables["kentei_tasks"]:
        if row["student_id"]:
            archive["student_private_task"] += 1
            continue
        enrolled.append((EXAM, row["grade"], row["task_id"], row["grade"], row["task_name"],
                         (1, row["grade"], order(row["order"]), row["task_id"], row["task_name"])))
    require(len(enrolled) <= LIMIT, "完成版Excelの共通課題20件上限を超えています。")
    source_key_to_local = {}
    displayed_groups = {}
    rows = []
    mapping = []
    for index, (kind, group_key, task_key, group_name, title, _) in enumerate(
        sorted(enrolled, key=lambda item: item[-1]), 1
    ):
        # The unchanged group operations use the visible kind and group name as their key.
        require(displayed_groups.setdefault((kind, group_name), group_key) == group_key,
                "同名の別コースを完成版Excelの一括割当で区別できません。")
        rows.append((index, kind, bounded_text(group_name, 24, "コース・検定名"),
                     bounded_text(title, 30, "課題名")))
        source_key_to_local[kind, group_key, task_key] = index
        mapping.append({"kind": kind, "original_group_id": group_key,
                        "original_task_id": task_key, "excel_task_id": index})
    return source_key_to_local, rows, mapping, archive


def assignment_rows(tables, students, tasks):
    rows = []
    archive = Counter()
    for kind, table, group_column in (
        (COURSE, "curriculum_progress", "course_id"),
        (EXAM, "kentei_progress", "grade"),
    ):
        for row in tables[table]:
            student = students.get(row["student_id"])
            task = tasks.get((kind, row[group_column], row["task_id"]))
            if student is None or task is None:
                archive["progress_outside_operation_scope"] += 1
                continue
            rows.append((student, task, STATES[progress(row, "課題進捗")], 1))
    require(len(rows) <= TOTAL_LIMIT, "完成版Excelの割当の総容量を超えています。")
    # The Phase 12 validator rejects duplicated source keys before any local IDs exist.
    return sorted(rows), archive


def project_trial(tables, archive_projection, as_of):
    students, roster, student_map = roster_rows(tables["students"], archive_projection["生徒管理"], as_of)
    slots, archived_slots = slot_rows(tables, students)
    tasks, catalog, task_map, archived_tasks = task_rows(tables)
    assignments, archived_progress = assignment_rows(tables, students, tasks)
    mapped = dict(students=roster, slots=slots, tasks=catalog, assignments=assignments)
    report = {
        "student_ids": student_map,
        "task_ids": task_map,
        "operational_counts": {name: len(rows) for name, rows in mapped.items()},
        "archived_slots_by_reason": dict(archived_slots),
        "archived_tasks_by_reason": dict(archived_tasks),
        "archived_progress_by_reason": dict(archived_progress),
        "progress_rule": {
            "assignment_source": "saved_shared_task_progress_only",
            "not_performed": 0, "completed": 2, "skipped": 3,
            "in_progress_and_assignment_removal": "not_in_source_progress_schema",
        },
    }
    return mapped, report
