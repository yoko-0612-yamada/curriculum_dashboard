"""Server boundary for learning records and shared catalogs.

Readers are trusted adapters that return the latest uncached literal CSV
values. They must preserve text identifiers, including leading zeros and
strings such as "NA". The write adapter must serialize reads, authority
changes and the durable commit together, stage writes until normal exit, and
roll back on failure. A legacy dashboard CSV writer alone is not an adapter.
No application, account, session store or data directory is selected here.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied, StudentAccess
from auth_permissions import Operation, _valid_id


class LearningTable(Enum):
    STUDENTS = "students"
    COURSES = "curriculum_courses"
    CURRICULUM_TASKS = "curriculum_tasks"
    TASK_PROGRESS = "curriculum_progress"
    COURSE_HISTORY = "progress_log"
    SUB_ASSIGNMENTS = "student_sub_progress"
    SUB_CURRICULA = "sub_curricula"
    SUB_ITEMS = "sub_curriculum_items"
    SUB_HISTORY = "sub_progress_log"
    EXAM_TASKS = "kentei_tasks"
    EXAM_PROGRESS = "kentei_progress"
    EXAM_RESULTS = "kentei_results"
    EXAM_TRAINING = "kentei_training_status"
    TECH_EVENTS = "tech_map_events"
    CERT_EVENTS = "additional_certification_results"
    NEXT_STAGE = "next_stage_responses"


class LearningChangeUnavailable(AccessDenied):
    """The requested workflow cannot be completed safely by this adapter."""


class LearningTransaction(Protocol):
    def read(self, table: LearningTable) -> pd.DataFrame: ...

    def replace(self, table: LearningTable, rows: pd.DataFrame) -> None: ...


@dataclass(frozen=True)
class LearningReader:
    read: Callable[[LearningTable], pd.DataFrame]


LearningPlan = Callable[[LearningReader], tuple[LearningTable, pd.DataFrame] | None]


# Free-form notes are deliberately excluded from returned rows. The only
# inspection of a note on read is an exact match against course event markers.
_VIEW_FIELDS = {
    LearningTable.STUDENTS: ("student_id", "display_name"),
    LearningTable.COURSES: ("course_id", "genre_id", "genre_name", "course_name", "course_order", "is_active"),
    LearningTable.CURRICULUM_TASKS: ("course_id", "task_id", "task_name", "order", "is_active", "student_id"),
    LearningTable.TASK_PROGRESS: ("student_id", "course_id", "task_id", "is_done", "is_skip", "done_date"),
    LearningTable.COURSE_HISTORY: ("date", "student_id", "course_id", "curriculum", "item", "status"),
    LearningTable.SUB_ASSIGNMENTS: ("student_id", "sub_id", "current_item_id", "is_active", "updated_at"),
    LearningTable.SUB_CURRICULA: ("sub_id", "sub_name", "main_course_id", "is_active"),
    LearningTable.SUB_ITEMS: ("sub_id", "item_id", "item_name", "order", "is_active"),
    LearningTable.SUB_HISTORY: ("student_id", "sub_id", "item_id", "completed_at"),
    LearningTable.EXAM_TASKS: ("grade", "task_id", "task_name", "order", "student_id"),
    LearningTable.EXAM_PROGRESS: ("student_id", "grade", "task_id", "is_done", "is_skip", "done_date"),
    LearningTable.EXAM_RESULTS: ("student_id", "grade", "result", "score", "pass_date"),
}
_MIXED_CATALOGS = {LearningTable.CURRICULUM_TASKS, LearningTable.EXAM_TASKS}
_EVENT_LEDGERS = {LearningTable.TECH_EVENTS, LearningTable.CERT_EVENTS, LearningTable.NEXT_STAGE}
_PERSONAL_WRITES = {
    LearningTable.CURRICULUM_TASKS, LearningTable.TASK_PROGRESS, LearningTable.COURSE_HISTORY,
    LearningTable.SUB_ASSIGNMENTS, LearningTable.EXAM_TASKS, LearningTable.EXAM_RESULTS,
} | _EVENT_LEDGERS
_SHARED_WRITES = {
    Operation.MANAGE_CURRICULUM: {LearningTable.COURSES, LearningTable.CURRICULUM_TASKS},
    Operation.MANAGE_EXAM_TASKS: {LearningTable.EXAM_TASKS},
}
_WRITE_OPERATIONS = {
    Operation.REGISTER, Operation.SAVE, Operation.CORRECT, Operation.CANCEL,
    Operation.DELETE, Operation.SKIP_COURSE,
}
_DENIED = "この操作または対象生徒へのアクセス権限を確認できません。"


def read_learning_table(
    reader: Callable[[LearningTable], pd.DataFrame],
    table: LearningTable,
    columns: tuple[str, ...],
) -> pd.DataFrame:
    """Return a copy of a complete table without normalizing any identifier."""
    try:
        frame = reader(table)
        if (
            not isinstance(frame, pd.DataFrame)
            or not frame.columns.is_unique
            or not set(columns).issubset(frame.columns)
            or any(not frame[column].map(lambda value: type(value) is str).all() for column in columns)
        ):
            raise ValueError("Invalid table")
        return frame.copy()
    except Exception:
        raise LearningChangeUnavailable("学習データを安全に読み込めません。") from None


class LearningAccess:
    def __init__(
        self,
        access: AccessControl,
        read_table: Callable[[LearningTable], pd.DataFrame],
        write_transaction: Callable[[], AbstractContextManager[LearningTransaction]] | None = None,
    ):
        self._access = access
        self._read_table = read_table
        self._write_transaction = write_transaction

    def _scope(self, context: AccessContext, operation: Operation) -> StudentAccess:
        scope = self._access.student_access(context, operation)
        if scope is None:
            raise AccessDenied(_DENIED)
        return scope

    def _require_students(
        self, context: AccessContext, operation: Operation, student_ids: tuple[str, ...],
    ) -> None:
        if not self._access.permits_students(context, operation, student_ids):
            raise AccessDenied(_DENIED)

    def _projection(
        self,
        table: LearningTable,
        scope: StudentAccess,
        targets: frozenset[str] | None = None,
    ) -> pd.DataFrame:
        if not isinstance(table, LearningTable) or table not in _VIEW_FIELDS:
            raise AccessDenied(_DENIED)
        columns = _VIEW_FIELDS[table]
        required = columns
        if table is LearningTable.COURSE_HISTORY:
            required = tuple(column for column in columns if column != "course_id") + ("note",)
        rows = read_learning_table(self._read_table, table, required)
        if table is LearningTable.COURSE_HISTORY:
            rows = rows.loc[rows["note"].isin({"course_done", "course_skip"})]
            if "course_id" not in rows.columns:
                rows = rows.assign(course_id="")
            elif not rows["course_id"].map(lambda value: type(value) is str).all():
                raise LearningChangeUnavailable("コース履歴のIDを安全に読み込めません。")
        if "student_id" in columns:
            ids = rows["student_id"]
            allowed = ids.map(scope.includes).astype(bool)
            if targets is not None:
                allowed &= ids.isin(targets)
            if table in _MIXED_CATALOGS and (scope.all_students or scope.student_ids):
                allowed |= ids.eq("")
            rows = rows.loc[allowed]
        elif not scope.all_students and not scope.student_ids:
            rows = rows.iloc[0:0]
        # Materialize a new frame so hidden indexes, categories and attrs are absent.
        return pd.DataFrame.from_records(rows[list(columns)].itertuples(index=False, name=None), columns=columns)

    def list_rows(self, context: AccessContext, table: LearningTable) -> pd.DataFrame:
        result = self._projection(table, self._scope(context, Operation.LIST))
        self._scope(context, Operation.LIST)
        return result

    def read_students(
        self, context: AccessContext, table: LearningTable, student_ids: tuple[str, ...],
    ) -> pd.DataFrame:
        self._require_students(context, Operation.READ, student_ids)
        result = self._projection(table, self._scope(context, Operation.READ), frozenset(student_ids))
        self._require_students(context, Operation.READ, student_ids)
        return result

    def read_student(self, context: AccessContext, table: LearningTable, student_id: str) -> pd.DataFrame:
        return self.read_students(context, table, (student_id,))

    def search_rows(self, context: AccessContext, table: LearningTable, query: str) -> pd.DataFrame:
        if type(query) is not str:
            raise AccessDenied(_DENIED)
        rows = self._projection(table, self._scope(context, Operation.LIST))
        matched = pd.Series(False, index=rows.index, dtype=bool)
        for column in rows.columns:
            matched |= rows[column].astype("string").str.contains(query, case=False, regex=False, na=False)
        result = rows.loc[matched].reset_index(drop=True)
        self._scope(context, Operation.LIST)
        return result

    def count_rows(self, context: AccessContext, table: LearningTable) -> int:
        count = len(self._projection(table, self._scope(context, Operation.AGGREGATE)))
        self._scope(context, Operation.AGGREGATE)
        return count

    def _transaction(self) -> AbstractContextManager[LearningTransaction]:
        if self._write_transaction is None:
            raise LearningChangeUnavailable("安全な保存経路が接続されていません。")
        return self._write_transaction()

    @staticmethod
    def _keep_other_rows(
        transaction: LearningTransaction,
        table: LearningTable,
        updated: pd.DataFrame,
        student_ids: tuple[str, ...],
    ) -> None:
        before = read_learning_table(transaction.read, table, ("student_id",))
        allow_shared_row = table in _MIXED_CATALOGS

        def valid_owner(value):
            return _valid_id(value) or (allow_shared_row and type(value) is str and not value)

        if (
            not isinstance(updated, pd.DataFrame)
            or list(updated.columns) != list(before.columns)
            or not before["student_id"].map(valid_owner).all()
            or not updated["student_id"].map(valid_owner).all()
        ):
            raise LearningChangeUnavailable("保存先の列と対象生徒を照合できません。")
        old_other = before.loc[~before["student_id"].isin(student_ids)].reset_index(drop=True)
        new_other = updated.loc[~updated["student_id"].isin(student_ids)].reset_index(drop=True)
        if table in _EVENT_LEDGERS:
            # The first append may infer string dtypes from a header-only frame.
            old_other, new_other = old_other.astype(object), new_other.astype(object)
        if not old_other.equals(new_other):
            raise LearningChangeUnavailable("対象外の行が変わる更新は保存できません。")
        if table in _EVENT_LEDGERS and (
            len(updated) != len(before) + 1
            or not before.reset_index(drop=True).astype(object).equals(
                updated.iloc[:-1].reset_index(drop=True).astype(object)
            )
        ):
            raise LearningChangeUnavailable("既存の成果履歴が変わる更新は保存できません。")

    def write_students(
        self,
        context: AccessContext,
        operation: Operation,
        student_ids: tuple[str, ...],
        plan: LearningPlan,
        *,
        capability: Operation | None = None,
        verify_before_commit: Callable[[LearningReader], None] | None = None,
    ) -> None:
        """Run a trusted server plan whose effects are limited to the explicit IDs."""
        if not isinstance(operation, Operation) or operation not in _WRITE_OPERATIONS:
            raise AccessDenied(_DENIED)
        if capability is not None and (not isinstance(capability, Operation) or capability not in _SHARED_WRITES):
            raise AccessDenied(_DENIED)

        def authorize():
            self._require_students(context, operation, student_ids)
            if capability is not None:
                self._require_students(context, capability, student_ids)

        authorize()
        try:
            with self._transaction() as transaction:
                roster = read_learning_table(transaction.read, LearningTable.STUDENTS, ("student_id",))
                if any(int(roster["student_id"].eq(student_id).sum()) != 1 for student_id in set(student_ids)):
                    raise AccessDenied(_DENIED)
                reader = LearningReader(transaction.read)
                change = plan(reader)
                authorize()
                if change is not None:
                    table, updated = change
                    if table is LearningTable.EXAM_TASKS and capability is not Operation.MANAGE_EXAM_TASKS:
                        raise AccessDenied(_DENIED)
                    if table not in _PERSONAL_WRITES or (
                        capability is not None and table not in _SHARED_WRITES[capability]
                    ):
                        raise LearningChangeUnavailable("この保存先は個別更新に対応していません。")
                    self._keep_other_rows(transaction, table, updated, student_ids)
                    authorize()
                    transaction.replace(table, updated)
                    if verify_before_commit is not None:
                        verify_before_commit(reader)
                    authorize()
        except AccessDenied:
            raise
        except Exception:
            raise LearningChangeUnavailable("学習データを安全に保存できませんでした。") from None

    def write_shared(
        self,
        context: AccessContext,
        capability: Operation,
        operation: Operation,
        plan: LearningPlan,
        *,
        also_require: Operation | None = None,
    ) -> None:
        """Require explicit whole-class scope and separate catalog authority."""
        if (
            not isinstance(capability, Operation) or capability not in _SHARED_WRITES
            or not isinstance(operation, Operation) or operation not in _WRITE_OPERATIONS
            or (also_require is not None
                and (not isinstance(also_require, Operation) or also_require not in _WRITE_OPERATIONS))
        ):
            raise AccessDenied(_DENIED)

        def authorize():
            for permission in (capability, operation, also_require):
                if permission is not None and not self._scope(context, permission).all_students:
                    raise AccessDenied(_DENIED)

        authorize()
        try:
            with self._transaction() as transaction:
                change = plan(LearningReader(transaction.read))
                authorize()
                if change is not None:
                    table, updated = change
                    if table not in _SHARED_WRITES[capability]:
                        raise LearningChangeUnavailable("この保存先は共有マスタの更新に対応していません。")
                    transaction.replace(table, updated)
                    authorize()
        except AccessDenied:
            raise
        except Exception:
            raise LearningChangeUnavailable("共有マスタを安全に保存できませんでした。") from None
