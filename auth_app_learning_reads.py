"""Synthetic dashboard views over the existing read-only learning boundary."""

from collections.abc import Callable
from datetime import date

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied
from auth_permissions import Operation
from learning_access import LearningAccess, LearningTable


_PAGE_TABLES = {
    "カリキュラム": (
        ("教材・コース", LearningTable.COURSES),
        ("カリキュラム課題", LearningTable.CURRICULUM_TASKS),
        ("課題進捗", LearningTable.TASK_PROGRESS),
        ("コース履歴", LearningTable.COURSE_HISTORY),
    ),
    "検定": (
        ("検定課題", LearningTable.EXAM_TASKS),
        ("検定課題進捗", LearningTable.EXAM_PROGRESS),
        ("検定結果", LearningTable.EXAM_RESULTS),
    ),
}
LEARNING_READ_TABLES = frozenset(table for views in _PAGE_TABLES.values() for _, table in views)
_CONFIRMATION_TABLES = {"課題進捗": LearningTable.TASK_PROGRESS, "検定結果": LearningTable.EXAM_RESULTS}
LEARNING_CONFIRMATION_VIEWS = tuple(_CONFIRMATION_TABLES)
_MIXED_TASKS = frozenset({LearningTable.CURRICULUM_TASKS, LearningTable.EXAM_TASKS})
_FLAGS = {
    "true": "true", "1": "true", "yes": "true", "on": "true",
    "false": "false", "0": "false", "no": "false", "off": "false", "": "",
}
_COURSE_STATES = {"done": "完了", "skip": "スキップ"}
_EXAM_RESULTS = {
    "": "合格", "合格": "合格", "pass": "合格", "passed": "合格",
    "不合格": "不合格", "fail": "不合格", "failed": "不合格", "保留": "保留", "後で登録": "保留",
}
_GRADES = frozenset({"1", "2", "3", "4"})
_DENIED = "学習データの閲覧権限を確認できません。"


def _display_day(value: str) -> str:
    try:
        return date.fromisoformat(value.strip().replace("/", "-")).isoformat()
    except ValueError:
        return ""


def _display_rows(table: LearningTable, rows: pd.DataFrame) -> pd.DataFrame:
    # Titles are displayable shared definitions. An individual task's title
    # may contain free-form text, so only its identifiers and state are shown.
    if table in _MIXED_TASKS:
        rows.loc[rows["student_id"].ne(""), "task_name"] = ""
    if table is LearningTable.COURSE_HISTORY:
        rows = rows.drop(columns=["curriculum", "item"])
        rows["status"] = rows["status"].str.strip().str.lower().map(_COURSE_STATES).fillna("未確認")
    if table is LearningTable.EXAM_RESULTS:
        rows = rows.drop(columns="score")
        rows["result"] = rows["result"].str.strip().str.lower().map(_EXAM_RESULTS).fillna("未確認")
    if "grade" in rows:
        rows["grade"] = rows["grade"].where(rows["grade"].isin(_GRADES), "")
    for column in rows.columns:
        if column in {"is_active", "is_done", "is_skip"}:
            rows[column] = rows[column].str.strip().str.lower().map(_FLAGS).fillna("")
        elif column in {"date", "done_date", "pass_date"}:
            rows[column] = rows[column].map(_display_day)
        elif column in {"order", "course_order"}:
            rows[column] = rows[column].where(rows[column].str.fullmatch(r"[0-9]+(?:\.0+)?"), "")
    return rows.reset_index(drop=True)


def learning_view(
    access: AccessControl,
    context: AccessContext,
    read_table: Callable[[LearningTable], pd.DataFrame],
    page: str,
    student_id: str | None = None,
) -> dict[str, pd.DataFrame]:
    """Return allowed catalogs and, when selected, records for one exact ID."""
    views = _PAGE_TABLES.get(page)
    scope = access.student_access(context, Operation.LIST)
    if (
        views is None or scope is None or not (scope.all_students or scope.student_ids)
        or (student_id is not None and (
            not scope.includes(student_id)
            or not access.permits_students(context, Operation.READ, (student_id,))
        ))
    ):
        raise AccessDenied(_DENIED)

    learning = LearningAccess(access, read_table)
    result = {}
    for label, table in views:
        if table is LearningTable.COURSES:
            rows = learning.list_rows(context, table)
        elif student_id is not None:
            rows = learning.read_student(context, table, student_id)
        elif table in _MIXED_TASKS:
            rows = learning.list_rows(context, table)
            rows = rows.loc[rows["student_id"].eq("")].copy()
        else:
            continue
        result[label] = _display_rows(table, rows)
    return result


def learning_confirmation(
    access: AccessControl,
    context: AccessContext,
    read_table: Callable[[LearningTable], pd.DataFrame],
    view: str,
    student_ids: tuple[str, ...],
) -> pd.DataFrame:
    table = _CONFIRMATION_TABLES.get(view)
    if table is None or not access.permits_students(context, Operation.LIST, student_ids):
        raise AccessDenied(_DENIED)
    rows = LearningAccess(access, read_table).read_students(context, table, student_ids)
    return _display_rows(table, rows)
