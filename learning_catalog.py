"""Manage single curriculum definitions through the explicitly wired learning adapter.

IDs for new definitions are issued here. Existing IDs, owners, orders, and all
history stay in place. The status toggle is available even when a definition
has history. Changes that might require checking or migrating other references
have no write path through this adapter.
"""

from decimal import Decimal, InvalidOperation
from uuid import uuid4

import pandas as pd

from auth_access import AccessContext, AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningAccess, LearningChangeUnavailable, LearningTable, read_learning_table


_COURSE_FIELDS = ("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active")
_TASK_FIELDS = ("course_id", "task_id", "task_name", "order", "is_active", "student_id")
_COURSE_HISTORY_FIELDS = ("curriculum", "item", "note")
_DENIED = "カリキュラム定義の変更対象を確認できません。"
_UNAVAILABLE = "履歴との紐付けを現在の接続範囲で確認できないため、この変更はできません。"


def _label(value: str, *, required: bool = True) -> bool:
    return type(value) is str and value == value.strip() and (bool(value) or not required)


def _flag(value: bool) -> str:
    if type(value) is not bool:
        raise AccessDenied(_DENIED)
    return "true" if value else "false"


def _next_order(values: pd.Series) -> str:
    last = 0
    for raw in values:
        try:
            value = Decimal(raw)
        except InvalidOperation:
            continue
        if value.is_finite() and value == value.to_integral_value() and value > last:
            last = int(value)
    return str(last + 1)


def _append(rows: pd.DataFrame, values: dict[str, str]) -> pd.DataFrame:
    # Existing extra columns are retained. New rows need safe empty values for them.
    new_row = {column: values.get(column, "") for column in rows.columns}
    addition = pd.DataFrame([new_row], columns=rows.columns)
    try:
        addition = addition.astype(rows.dtypes)
    except (TypeError, ValueError):
        raise LearningChangeUnavailable("新規行に必要な項目を安全に初期化できません。") from None
    if addition.iloc[0].to_dict() != new_row:
        raise LearningChangeUnavailable("新規行に必要な項目を安全に初期化できません。")
    return pd.concat([rows, addition], ignore_index=True)


def _course_rows(reader) -> pd.DataFrame:
    return read_learning_table(reader, LearningTable.COURSES, _COURSE_FIELDS)


def _task_rows(reader) -> pd.DataFrame:
    return read_learning_table(reader, LearningTable.CURRICULUM_TASKS, _TASK_FIELDS)


class LearningCatalog:
    def __init__(self, learning: LearningAccess):
        self._learning = learning

    def add_course(
        self, context: AccessContext, *, genre_id: str, genre_name: str, course_name: str, is_active: bool = True,
    ) -> str:
        if not _valid_id(genre_id) or not _label(genre_name, required=False) or not _label(course_name):
            raise AccessDenied(_DENIED)
        active = _flag(is_active)
        course_id = f"C-{uuid4().hex}"

        def plan(tx):
            courses = _course_rows(tx.read)
            history = read_learning_table(tx.read, LearningTable.COURSE_HISTORY, _COURSE_HISTORY_FIELDS)
            same_course = courses["genre_id"].str.strip().eq(genre_id) & courses["course_name"].str.strip().eq(course_name)
            same_history = (
                history["note"].str.strip().isin(("course_done", "course_skip"))
                & history["curriculum"].str.strip().eq(genre_id)
                & history["item"].str.strip().eq(course_name)
            )
            if courses["course_id"].eq(course_id).any() or same_course.any() or same_history.any():
                raise LearningChangeUnavailable(_UNAVAILABLE)
            values = {
                "course_id": course_id, "genre_id": genre_id, "genre_name": genre_name,
                "course_name": course_name, "course_order": _next_order(courses["course_order"]), "is_active": active,
            }
            return LearningTable.COURSES, _append(courses, values)

        self._learning.write_shared(context, Operation.MANAGE_CURRICULUM, Operation.REGISTER, plan)
        return course_id

    def edit_course(
        self, context: AccessContext, course_id: str, *, is_active: bool | None = None,
        genre_name: str | None = None, genre_id: str | None = None, course_name: str | None = None,
        course_order: str | None = None,
    ) -> None:
        if any(value is not None for value in (genre_id, course_name, course_order)):
            raise LearningChangeUnavailable(_UNAVAILABLE)
        if not _valid_id(course_id) or (genre_name is not None and not _label(genre_name, required=False)):
            raise AccessDenied(_DENIED)
        active = _flag(is_active) if is_active is not None else None

        def plan(tx):
            courses = _course_rows(tx.read)
            match = courses["course_id"].eq(course_id)
            if match.sum() != 1:
                raise AccessDenied(_DENIED)
            if active is not None:
                courses.loc[match, "is_active"] = active
            if genre_name is not None:
                courses.loc[match, "genre_name"] = genre_name
            if active is None and genre_name is None:
                return None
            return LearningTable.COURSES, courses

        self._learning.write_shared(context, Operation.MANAGE_CURRICULUM, Operation.SAVE, plan)

    def add_shared_task(
        self, context: AccessContext, course_id: str, *, task_name: str, is_active: bool = True,
    ) -> str:
        return self._add_task(context, course_id, "", task_name, is_active)

    def add_student_task(
        self, context: AccessContext, student_id: str, course_id: str, *, task_name: str, is_active: bool = True,
    ) -> str:
        if not _valid_id(student_id):
            raise AccessDenied(_DENIED)
        return self._add_task(context, course_id, student_id, task_name, is_active)

    def _add_task(
        self, context: AccessContext, course_id: str, owner: str, task_name: str, is_active: bool,
    ) -> str:
        if not _valid_id(course_id) or not _label(task_name):
            raise AccessDenied(_DENIED)
        active = _flag(is_active)
        task_id = f"T-{uuid4().hex}"

        def plan(tx):
            courses = _course_rows(tx.read)
            tasks = _task_rows(tx.read)
            if courses["course_id"].eq(course_id).sum() != 1 or tasks["task_id"].eq(task_id).any():
                raise AccessDenied(_DENIED)
            same_course = tasks["course_id"].eq(course_id)
            if owner:
                same_course &= tasks["student_id"].isin(("", owner))
            values = {
                "course_id": course_id, "task_id": task_id, "task_name": task_name,
                "order": _next_order(tasks.loc[same_course, "order"]), "is_active": active, "student_id": owner,
            }
            return LearningTable.CURRICULUM_TASKS, _append(tasks, values)

        self._write_task(context, owner, Operation.REGISTER, plan)
        return task_id

    def edit_shared_task(
        self, context: AccessContext, course_id: str, task_id: str, *, is_active: bool,
        task_name: str | None = None, new_course_id: str | None = None,
        new_student_id: str | None = None, order: str | None = None,
    ) -> None:
        if any(value is not None for value in (task_name, new_course_id, new_student_id, order)):
            raise LearningChangeUnavailable(_UNAVAILABLE)
        self._edit_task(context, course_id, task_id, "", is_active)

    def edit_student_task(
        self, context: AccessContext, student_id: str, course_id: str, task_id: str, *, is_active: bool,
        task_name: str | None = None, new_course_id: str | None = None,
        new_student_id: str | None = None, order: str | None = None,
    ) -> None:
        if any(value is not None for value in (task_name, new_course_id, new_student_id, order)):
            raise LearningChangeUnavailable(_UNAVAILABLE)
        if not _valid_id(student_id):
            raise AccessDenied(_DENIED)
        self._edit_task(context, course_id, task_id, student_id, is_active)

    def _edit_task(
        self, context: AccessContext, course_id: str, task_id: str, owner: str, is_active: bool,
    ) -> None:
        if not _valid_id(course_id) or not _valid_id(task_id):
            raise AccessDenied(_DENIED)
        active = _flag(is_active)

        def plan(tx):
            tasks = _task_rows(tx.read)
            task = tasks["task_id"].eq(task_id)
            match = task & tasks["course_id"].eq(course_id) & tasks["student_id"].eq(owner)
            if task.sum() != 1 or match.sum() != 1:
                raise AccessDenied(_DENIED)
            if tasks.loc[match, "is_active"].eq(active).all():
                return None
            tasks.loc[match, "is_active"] = active
            return LearningTable.CURRICULUM_TASKS, tasks

        self._write_task(context, owner, Operation.SAVE, plan)

    def _write_task(self, context, owner, operation, plan) -> None:
        if owner:
            self._learning.write_students(context, operation, (owner,), plan)
        else:
            self._learning.write_shared(context, Operation.MANAGE_CURRICULUM, operation, plan)

    def delete_course(self, context: AccessContext, course_id: str) -> None:
        raise LearningChangeUnavailable(_UNAVAILABLE)

    def delete_shared_task(self, context: AccessContext, course_id: str, task_id: str) -> None:
        raise LearningChangeUnavailable(_UNAVAILABLE)

    def delete_student_task(self, context: AccessContext, student_id: str, course_id: str, task_id: str) -> None:
        raise LearningChangeUnavailable(_UNAVAILABLE)
