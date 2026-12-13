"""Scoped, single-table learning record changes for a trusted transaction adapter.

This interface does not connect the current dashboard, enrollment workflow,
Phase 1-05 MAP notices, or sub-task history and daily synchronization.
"""

from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from auth_access import AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningChangeUnavailable, LearningTable, read_learning_table


_PROGRESS_KEY = ("student_id", "course_id", "task_id")
_PROGRESS_COLUMNS = (*_PROGRESS_KEY, "is_done", "is_skip", "done_date", "recorded_at", "note")
_COURSE_COLUMNS = ("course_id", "genre_id", "course_name", "is_active")
_COURSE_HISTORY_COLUMNS = ("date", "student_id", "course_id", "curriculum", "item", "status", "note")
_SUB_ASSIGNMENT_COLUMNS = ("student_id", "sub_id", "current_item_id", "is_active", "updated_at", "note")
_TASK_STATES = {"not_started", "done", "skip"}
_COURSE_MARKERS = {"done": "course_done", "skip": "course_skip"}
_RECORD_OPERATIONS = {Operation.REGISTER, Operation.CORRECT}
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}
_DENIED = "この学習記録の操作または対象を確認できません。"
_UNAVAILABLE = "関連する学習記録を安全に更新できないため、この操作は実行できません。"


@dataclass(frozen=True)
class TaskStatusChange:
    student_id: str
    course_id: str
    task_id: str
    status: str


def _flag(value, *, default=False):
    if type(value) is not str:
        raise LearningChangeUnavailable(_UNAVAILABLE)
    value = value.strip().lower()
    if not value:
        return default
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise LearningChangeUnavailable(_UNAVAILABLE)


def _read(tx, table, columns):
    return read_learning_table(tx.read, table, columns).reset_index(drop=True)


def _require_unique(rows, mask):
    matches = rows.loc[mask]
    if len(matches.index) != 1:
        raise AccessDenied(_DENIED)
    return matches.iloc[0]


def _match_key(rows, fields, values):
    result = pd.Series(True, index=rows.index, dtype=bool)
    for field, value in zip(fields, values):
        result &= rows[field].eq(value).fillna(False)
    return result


def _validate_record_data(rows, keys):
    for field in keys:
        if not rows[field].map(_valid_id).all():
            raise LearningChangeUnavailable(_UNAVAILABLE)


def _active_course(courses, course_id):
    row = _require_unique(courses, courses["course_id"].eq(course_id))
    if type(row["is_active"]) is not str:
        raise LearningChangeUnavailable(_UNAVAILABLE)
    if row["is_active"].strip().lower() not in {"", "true", "1", "yes"}:
        raise AccessDenied(_DENIED)
    return row


def _require_task(courses, tasks, change):
    _active_course(courses, change.course_id)
    task = _require_unique(tasks, tasks["task_id"].eq(change.task_id))
    if (
        type(task["student_id"]) is not str
        or task["student_id"] not in {"", change.student_id}
        or task["course_id"] != change.course_id
        or not _flag(task["is_active"], default=True)
    ):
        raise AccessDenied(_DENIED)


def _existing_task_state(row):
    done = _flag(row["is_done"])
    skip = _flag(row["is_skip"])
    done_date = row["done_date"]
    recorded_at = row["recorded_at"]
    if type(done_date) is not str or type(recorded_at) is not str:
        raise LearningChangeUnavailable(_UNAVAILABLE)
    if (done and skip) or (not done and (done_date or recorded_at)):
        raise LearningChangeUnavailable(_UNAVAILABLE)
    if done:
        return "done"
    return "skip" if skip else "not_started"


def _course_history_matches(rows, courses, course_id, student_id):
    """Resolve only uniquely matching legacy labels, without modifying existing rows."""
    owned = rows.loc[
        rows["student_id"].eq(student_id) & rows["note"].isin(_COURSE_MARKERS.values())
    ]
    indices = []
    for index, row in owned.iterrows():
        linked_course = row["course_id"]
        if linked_course == "":
            matches = courses.loc[
                courses["genre_id"].eq(row["curriculum"]) & courses["course_name"].eq(row["item"]),
                "course_id",
            ]
            if len(matches.index) != 1 or not _valid_id(matches.iloc[0]):
                raise LearningChangeUnavailable(_UNAVAILABLE)
            linked_course = matches.iloc[0]
        if linked_course == course_id:
            if _COURSE_MARKERS.get(row["status"]) != row["note"]:
                raise LearningChangeUnavailable(_UNAVAILABLE)
            indices.append(index)
    if len(indices) > 1:
        raise LearningChangeUnavailable(_UNAVAILABLE)
    return rows.loc[indices]


class LearningRecords:
    """Write supported records without changing related tables or the old UI."""

    def __init__(self, learning_access):
        self._learning_access = learning_access

    def submit(self, context, table, action, **fields):
        if not isinstance(table, LearningTable) or type(action) is not str:
            raise AccessDenied(_DENIED)
        handlers = {
            (LearningTable.TASK_PROGRESS, "save"): self.save_task_status,
            (LearningTable.COURSE_HISTORY, "save"): self.save_course_status,
            (LearningTable.COURSE_HISTORY, "cancel_skip"): self.cancel_course_skip,
            (LearningTable.SUB_ASSIGNMENTS, "assign"): self.assign_sub_task,
        }
        handler = handlers.get((table, action))
        if handler is None:
            raise LearningChangeUnavailable(_UNAVAILABLE)
        return handler(context, **fields)

    def save_task_status(self, context, changes: tuple[TaskStatusChange, ...], *, operation: Operation):
        """Register or correct a batch in one commit after validating every record."""
        if (
            not isinstance(operation, Operation) or operation not in _RECORD_OPERATIONS
            or type(changes) is not tuple or not changes
        ):
            raise AccessDenied(_DENIED)
        keys = []
        for change in changes:
            if type(change) is not TaskStatusChange:
                raise AccessDenied(_DENIED)
            key = (change.student_id, change.course_id, change.task_id)
            if not all(map(_valid_id, key)) or type(change.status) is not str or change.status not in _TASK_STATES:
                raise AccessDenied(_DENIED)
            keys.append(key)
        if len(set(keys)) != len(keys):
            raise AccessDenied(_DENIED)

        def plan(tx):
            courses = _read(tx, LearningTable.COURSES, _COURSE_COLUMNS)
            tasks = _read(tx, LearningTable.CURRICULUM_TASKS, ("course_id", "task_id", "student_id", "is_active"))
            progress = _read(tx, LearningTable.TASK_PROGRESS, _PROGRESS_COLUMNS)
            _validate_record_data(progress, _PROGRESS_KEY)
            clock = datetime.now()
            changed = False
            for change, key in zip(changes, keys):
                _require_task(courses, tasks, change)
                target = progress.loc[_match_key(progress, _PROGRESS_KEY, key)]
                if len(target.index) > 1:
                    raise LearningChangeUnavailable(_UNAVAILABLE)
                if target.empty:
                    if operation is not Operation.REGISTER:
                        raise AccessDenied(_DENIED)
                else:
                    old_status = _existing_task_state(target.iloc[0])
                    if change.status == old_status:
                        continue
                    if operation is not Operation.CORRECT:
                        raise AccessDenied(_DENIED)
                    if old_status == "done":
                        raise LearningChangeUnavailable(_UNAVAILABLE)
                completed = change.status == "done"
                state = dict(
                    is_done="true" if completed else "false",
                    is_skip="true" if change.status == "skip" else "false",
                    done_date=clock.date().isoformat() if completed else "",
                    recorded_at=clock.strftime("%Y-%m-%d %H:%M:%S") if completed else "",
                )
                if target.empty:
                    record = dict(zip(_PROGRESS_KEY, key), note="", **state)
                    progress = pd.concat([progress, pd.DataFrame([record])], ignore_index=True)
                else:
                    progress.loc[target.index[0], list(state)] = list(state.values())
                changed = True
            return (LearningTable.TASK_PROGRESS, progress) if changed else None

        ids = tuple(dict.fromkeys(change.student_id for change in changes))
        return self._learning_access.write_students(context, operation, ids, plan)

    def save_course_status(self, context, student_id: str, course_id: str, status: str):
        """Keep course-level state separate from individual task progress."""
        if not _valid_id(student_id) or not _valid_id(course_id) or type(status) is not str or status not in _COURSE_MARKERS:
            raise AccessDenied(_DENIED)
        operation = Operation.REGISTER if status == "done" else Operation.SKIP_COURSE

        def plan(tx):
            courses = _read(tx, LearningTable.COURSES, _COURSE_COLUMNS)
            course = _active_course(courses, course_id)
            if not all(_valid_id(course[field]) for field in ("genre_id", "course_name")):
                raise LearningChangeUnavailable(_UNAVAILABLE)
            rows = _read(tx, LearningTable.COURSE_HISTORY, _COURSE_HISTORY_COLUMNS)
            _validate_record_data(rows, ("student_id",))
            target = _course_history_matches(rows, courses, course_id, student_id)
            if not target.empty:
                if target.iloc[0]["status"] == status:
                    return None
                raise LearningChangeUnavailable(_UNAVAILABLE)
            record = {
                "date": datetime.now().date().isoformat(),
                "student_id": student_id,
                "course_id": course_id,
                "curriculum": course["genre_id"],
                "item": course["course_name"],
                "status": status,
                "note": _COURSE_MARKERS[status],
            }
            return LearningTable.COURSE_HISTORY, pd.concat([rows, pd.DataFrame([record])], ignore_index=True)

        return self._learning_access.write_students(context, operation, (student_id,), plan)

    def cancel_course_skip(self, context, student_id: str, course_id: str):
        """Remove a single, explicitly linked skip without touching MAP evidence."""
        if not _valid_id(student_id) or not _valid_id(course_id):
            raise AccessDenied(_DENIED)

        def plan(tx):
            courses = _read(tx, LearningTable.COURSES, _COURSE_COLUMNS)
            rows = _read(tx, LearningTable.COURSE_HISTORY, _COURSE_HISTORY_COLUMNS)
            _validate_record_data(rows, ("student_id",))
            target = _course_history_matches(rows, courses, course_id, student_id)
            if target.empty:
                return None
            row = target.iloc[0]
            if row["course_id"] != course_id or row["status"] != "skip":
                raise LearningChangeUnavailable(_UNAVAILABLE)
            return LearningTable.COURSE_HISTORY, rows.drop(target.index).reset_index(drop=True)

        return self._learning_access.write_students(context, Operation.CANCEL, (student_id,), plan)

    def assign_sub_task(
        self, context, student_id: str, sub_id: str, item_id: str, *, is_active: bool, operation: Operation,
    ):
        """Add a manual assignment or change its activation without moving a saved position."""
        if (
            not all(map(_valid_id, (student_id, sub_id, item_id))) or type(is_active) is not bool
            or not isinstance(operation, Operation) or operation not in _RECORD_OPERATIONS
        ):
            raise AccessDenied(_DENIED)

        def plan(tx):
            assignments = _read(tx, LearningTable.SUB_ASSIGNMENTS, _SUB_ASSIGNMENT_COLUMNS)
            _validate_record_data(assignments, ("student_id",))
            target = assignments.loc[assignments["student_id"].eq(student_id)]
            if len(target.index) > 1:
                raise LearningChangeUnavailable(_UNAVAILABLE)
            if operation is Operation.REGISTER and not target.empty:
                raise AccessDenied(_DENIED)
            if operation is Operation.CORRECT and target.empty:
                raise AccessDenied(_DENIED)
            if not target.empty:
                old = target.iloc[0]
                if old["sub_id"] != sub_id or old["current_item_id"] != item_id:
                    raise LearningChangeUnavailable(_UNAVAILABLE)
                if _flag(old["is_active"]) == is_active:
                    return None

            masters = _read(tx, LearningTable.SUB_CURRICULA, ("sub_id", "main_course_id", "is_active"))
            master = _require_unique(masters, masters["sub_id"].eq(sub_id))
            items = _read(tx, LearningTable.SUB_ITEMS, ("sub_id", "item_id", "is_active"))
            item = _require_unique(items, items["sub_id"].eq(sub_id) & items["item_id"].eq(item_id))
            if is_active and (not _flag(master["is_active"]) or not _flag(item["is_active"])):
                raise AccessDenied(_DENIED)
            if is_active and master["main_course_id"] != "":
                raise LearningChangeUnavailable(_UNAVAILABLE)

            active = "true" if is_active else "false"
            updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if target.empty:
                record = {
                    "student_id": student_id, "sub_id": sub_id, "current_item_id": item_id,
                    "is_active": active, "updated_at": updated, "note": "",
                }
                assignments = pd.concat([assignments, pd.DataFrame([record])], ignore_index=True)
            else:
                assignments.loc[target.index[0], ["is_active", "updated_at"]] = [active, updated]
            return LearningTable.SUB_ASSIGNMENTS, assignments

        return self._learning_access.write_students(context, operation, (student_id,), plan)
