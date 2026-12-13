"""Expose supported learning mutations to the isolated synthetic app."""

from dataclasses import fields as record_fields, replace
from datetime import date
import re

from auth_app_writes import WriteAction, WriteField
from auth_permissions import Operation
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable, read_learning_table
from learning_catalog import LearningCatalog
from learning_exams import ExamTask, LearningExams, ScratchResult
from learning_records import LearningRecords, TaskStatusChange


_COURSE = WriteField("course_id", "コースID")
_TASK = WriteField("task_id", "課題ID")
_TASK_NAME = WriteField("task_name", "課題名")
_ACTIVE = WriteField("activity", "有効状態", ("有効", "無効"))
_TASK_STATUSES = {"完了": "done", "スキップ": "skip", "未着手": "not_started"}
_TASK_STATUS = WriteField("status", "進捗", tuple(_TASK_STATUSES))
_GRADE = WriteField("grade", "級", ("1", "2", "3", "4"))
_DAY = WriteField("pass_date", "受験日（YYYY-MM-DD）")
_OUTCOMES = ("合格", "不合格")
_RESULT = WriteField("result", "合否", _OUTCOMES)
_ORDER = WriteField("order", "順番")


def _active(fields):
    return {"有効": True, "無効": False}[fields["activity"]]


def _add_course(service, context, student_id, fields, transaction):
    service.add_course(
        context,
        genre_id=fields["genre_id"], genre_name=fields["genre_name"],
        course_name=fields["course_name"], is_active=_active(fields),
    )


def _save_course(service, context, student_id, fields, transaction):
    service.edit_course(context, fields["course_id"], is_active=_active(fields))


def _add_shared_task(service, context, student_id, fields, transaction):
    service.add_shared_task(context, fields["course_id"], task_name=fields["task_name"], is_active=_active(fields))


def _save_shared_task(service, context, student_id, fields, transaction):
    service.edit_shared_task(context, fields["course_id"], fields["task_id"], is_active=_active(fields))


def _add_student_task(service, context, student_id, fields, transaction):
    service.add_student_task(
        context, student_id, fields["course_id"], task_name=fields["task_name"], is_active=_active(fields),
    )


def _save_student_task(service, context, student_id, fields, transaction):
    service.edit_student_task(context, student_id, fields["course_id"], fields["task_id"], is_active=_active(fields))


def _save_progress(service, context, student_id, fields, transaction, *, operation):
    change = TaskStatusChange(student_id, fields["course_id"], fields["task_id"], _TASK_STATUSES[fields["status"]])
    service.save_task_status(context, (change,), operation=operation)


def _finish_course(service, context, student_id, fields, transaction):
    service.save_course_status(context, student_id, fields["course_id"], "done")


def _skip_course(service, context, student_id, fields, transaction):
    service.save_course_status(context, student_id, fields["course_id"], "skip")


def _cancel_skip(service, context, student_id, fields, transaction):
    service.cancel_course_skip(context, student_id, fields["course_id"])


def _add_exam_task(service, context, student_id, fields, transaction):
    service.add_task(context, fields["grade"], fields["task_name"], student_id=student_id or "")


def _insert_exam_task(service, context, student_id, fields, transaction):
    names = fields["task_name"].splitlines()
    if not re.fullmatch(r"[1-9][0-9]{0,15}", fields["order"]) or len(names) != 1:
        raise LearningChangeUnavailable("挿入する順番と1件の課題名を確認してください。")
    # The common transaction also refuses shifts to any personal rows.
    service.insert_tasks(context, fields["grade"], int(fields["order"]), "", names[0])


def _read_record(transaction, table, row_type, find):
    columns = tuple(field.name for field in record_fields(row_type))
    with transaction() as source:
        rows = read_learning_table(source.read, table, columns)
        matches = rows.loc[find(rows), list(columns)]
        if len(matches) != 1:
            raise LearningChangeUnavailable("更新する既存記録を一意に確認できません。")
        return row_type(**matches.iloc[0].to_dict())


def _correct_exam_task(service, context, student_id, fields, transaction):
    def find(rows):
        return (
            rows["student_id"].eq(student_id or "")
            & rows["grade"].eq(fields["grade"])
            & rows["task_id"].eq(fields["task_id"])
        )

    previous = _read_record(transaction, LearningTable.EXAM_TASKS, ExamTask, find)
    service.edit_task(context, previous, replace(previous, task_name=fields["task_name"], order=fields["order"]))


def _iso_day(value):
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("ISO date required")
    return date.fromisoformat(value)


def _may_register_exam_result(student, day):
    """Check explicit enrollment data in the synthetic roster only."""
    if not {"join_date", "leave_date"}.issubset(student.index):
        return False
    start, end = student["join_date"], student["leave_date"]
    if type(start) is not str or type(end) is not str:
        return False
    if start == "" and end == "":
        active = student.get("is_active")
        return type(active) is str and active.strip().lower() in {"true", "1", "yes"}
    try:
        start = None if start == "" else _iso_day(start)
        end = None if end == "" else _iso_day(end)
    except (TypeError, ValueError):
        return False
    return (start is None or start <= day) and (end is None or day <= end)


def _add_exam_result(service, context, student_id, fields, transaction):
    service.register_result(context, ScratchResult(student_id, fields["grade"], fields["result"], "", fields["pass_date"], ""))


def _date_key(value):
    try:
        return _iso_day(value.strip().replace("/", "-")).isoformat()
    except ValueError:
        return ""


def _correct_exam_result(service, context, student_id, fields, transaction):
    try:
        previous_day = _iso_day(fields["previous_day"]).isoformat()
        updated_day = _iso_day(fields["pass_date"]).isoformat()
    except ValueError:
        raise LearningChangeUnavailable("受験日を確認してください。") from None
    previous_values = {"", "合格", "pass", "passed"} if fields["previous_result"] == "合格" else {"不合格", "fail", "failed"}

    def find(rows):
        return (
            rows["student_id"].eq(student_id)
            & rows["grade"].eq(fields["grade"])
            & rows["pass_date"].map(_date_key).eq(previous_day)
            & rows["result"].str.strip().str.lower().isin(previous_values)
        )

    previous = _read_record(transaction, LearningTable.EXAM_RESULTS, ScratchResult, find)
    result = previous.result if fields["previous_result"] == fields["result"] else fields["result"]
    pass_date = previous.pass_date if previous_day == updated_day else updated_day
    service.correct_result(context, previous, replace(previous, result=result, pass_date=pass_date))


def _through(service_type, handler, **kwargs):
    def execute(access, context, read_table, transaction, student_id, fields):
        learning = LearningAccess(access, read_table, transaction)
        service = (
            LearningExams(learning, _may_register_exam_result)
            if service_type is LearningExams
            else service_type(learning)
        )
        return handler(service, context, student_id, fields, transaction, **kwargs)

    return execute


LEARNING_WRITE_ACTIONS = (
    WriteAction(
        "進捗", "course_register", "共有コースを登録", Operation.REGISTER,
        (WriteField("genre_id", "分類ID"), WriteField("genre_name", "分類名"), WriteField("course_name", "コース名"), _ACTIVE),
        _through(LearningCatalog, _add_course),
        table=LearningTable.COURSES, shared=True, capability=Operation.MANAGE_CURRICULUM,
    ),
    WriteAction(
        "進捗", "course_save", "共有コースの有効状態を保存", Operation.SAVE, (_COURSE, _ACTIVE),
        _through(LearningCatalog, _save_course),
        table=LearningTable.COURSES, shared=True, capability=Operation.MANAGE_CURRICULUM,
    ),
    WriteAction(
        "進捗", "shared_curriculum_task_register", "共有カリキュラム課題を登録", Operation.REGISTER,
        (_COURSE, _TASK_NAME, _ACTIVE), _through(LearningCatalog, _add_shared_task),
        table=LearningTable.CURRICULUM_TASKS, shared=True, capability=Operation.MANAGE_CURRICULUM,
    ),
    WriteAction(
        "進捗", "shared_curriculum_task_save", "共有課題の有効状態を保存", Operation.SAVE,
        (_COURSE, _TASK, _ACTIVE), _through(LearningCatalog, _save_shared_task),
        table=LearningTable.CURRICULUM_TASKS, shared=True, capability=Operation.MANAGE_CURRICULUM,
    ),
    WriteAction(
        "進捗", "student_curriculum_task_register", "個別カリキュラム課題を登録", Operation.REGISTER,
        (_COURSE, _TASK_NAME, _ACTIVE), _through(LearningCatalog, _add_student_task),
        table=LearningTable.CURRICULUM_TASKS,
    ),
    WriteAction(
        "進捗", "student_curriculum_task_save", "個別課題の有効状態を保存", Operation.SAVE,
        (_COURSE, _TASK, _ACTIVE), _through(LearningCatalog, _save_student_task),
        table=LearningTable.CURRICULUM_TASKS,
    ),
    WriteAction(
        "進捗", "task_progress_register", "課題進捗を登録", Operation.REGISTER, (_COURSE, _TASK, _TASK_STATUS),
        _through(LearningRecords, _save_progress, operation=Operation.REGISTER), table=LearningTable.TASK_PROGRESS,
    ),
    WriteAction(
        "進捗", "task_progress_correct", "課題進捗を訂正", Operation.CORRECT, (_COURSE, _TASK, _TASK_STATUS),
        _through(LearningRecords, _save_progress, operation=Operation.CORRECT), table=LearningTable.TASK_PROGRESS,
    ),
    WriteAction(
        "進捗", "course_complete", "コース完了を登録", Operation.REGISTER, (_COURSE,),
        _through(LearningRecords, _finish_course), table=LearningTable.COURSE_HISTORY,
    ),
    WriteAction(
        "進捗", "course_skip", "コースのスキップを登録", Operation.SKIP_COURSE, (_COURSE,),
        _through(LearningRecords, _skip_course), table=LearningTable.COURSE_HISTORY,
    ),
    WriteAction(
        "進捗", "course_skip_cancel", "コースのスキップを取消", Operation.CANCEL, (_COURSE,),
        _through(LearningRecords, _cancel_skip), table=LearningTable.COURSE_HISTORY,
    ),
    WriteAction(
        "検定", "shared_exam_task_register", "共有検定課題を登録", Operation.REGISTER, (_GRADE, _TASK_NAME),
        _through(LearningExams, _add_exam_task),
        table=LearningTable.EXAM_TASKS, shared=True, capability=Operation.MANAGE_EXAM_TASKS,
    ),
    WriteAction(
        "検定", "exam_task_insert", "共有検定課題を途中に1件挿入", Operation.REGISTER, (_GRADE, _TASK_NAME, _ORDER),
        _through(LearningExams, _insert_exam_task),
        table=LearningTable.EXAM_TASKS, shared=True, capability=Operation.MANAGE_EXAM_TASKS,
        additional_permissions=(Operation.CORRECT,),
    ),
    WriteAction(
        "検定", "shared_exam_task_correct", "共有検定課題を訂正", Operation.CORRECT, (_GRADE, _TASK, _TASK_NAME, _ORDER),
        _through(LearningExams, _correct_exam_task),
        table=LearningTable.EXAM_TASKS, shared=True, capability=Operation.MANAGE_EXAM_TASKS,
    ),
    WriteAction(
        "検定", "student_exam_task_register", "個別検定課題を登録", Operation.REGISTER, (_GRADE, _TASK_NAME),
        _through(LearningExams, _add_exam_task),
        table=LearningTable.EXAM_TASKS, capability=Operation.MANAGE_EXAM_TASKS,
    ),
    WriteAction(
        "検定", "student_exam_task_correct", "個別検定課題を訂正", Operation.CORRECT, (_GRADE, _TASK, _TASK_NAME, _ORDER),
        _through(LearningExams, _correct_exam_task),
        table=LearningTable.EXAM_TASKS, capability=Operation.MANAGE_EXAM_TASKS,
    ),
    WriteAction(
        "検定", "exam_result_register", "検定の合否を登録", Operation.REGISTER, (_GRADE, _DAY, _RESULT),
        _through(LearningExams, _add_exam_result), table=LearningTable.EXAM_RESULTS,
    ),
    WriteAction(
        "検定", "exam_result_correct", "検定の合否・受験日を訂正", Operation.CORRECT,
        (_GRADE, WriteField("previous_day", "訂正前の受験日（YYYY-MM-DD）"),
         WriteField("previous_result", "訂正前の合否", _OUTCOMES), _DAY, _RESULT),
        _through(LearningExams, _correct_exam_result), table=LearningTable.EXAM_RESULTS,
    ),
)
LEARNING_WRITE_TABLES = frozenset(action.table for action in LEARNING_WRITE_ACTIONS)
LEARNING_WRITE_SOURCE_TABLES = frozenset({LearningTable.EXAM_TRAINING})
