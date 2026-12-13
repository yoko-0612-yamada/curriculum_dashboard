"""Server-side selection and access for the three achievement views.

Candidate adapters are trusted, feature-specific implementations of the current
candidate rules. They must use the supplied reader, including during a write
transaction. Writers have the same serialization contract as LearningAccess:
authority, eligibility and record changes must be ordered with the commit.
No adapter to the current app, files, settings or PDF output is configured here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TypeVar

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningAccess, LearningChangeUnavailable, LearningReader, LearningTable, read_learning_table


class AchievementArea(Enum):
    TECH_MAP = "tech_map"
    CERTIFICATION_MAP = "certification_map"
    NEXT_STAGE = "next_stage"


@dataclass(frozen=True)
class AchievementTarget:
    """Server-held selection tied to one subject, area and exact student ID."""

    context: AccessContext
    area: AchievementArea
    student_id: str


@dataclass(frozen=True)
class AchievementCandidate:
    student_id: str
    display_name: str


class AchievementUnavailable(AccessDenied):
    """The target or current achievement data cannot be confirmed."""


_LEDGERS = {
    AchievementArea.TECH_MAP: LearningTable.TECH_EVENTS,
    AchievementArea.CERTIFICATION_MAP: LearningTable.CERT_EVENTS,
    AchievementArea.NEXT_STAGE: LearningTable.NEXT_STAGE,
}
_VIEW_TABLES = {
    AchievementArea.TECH_MAP: {LearningTable.STUDENTS, LearningTable.TECH_EVENTS},
    AchievementArea.CERTIFICATION_MAP: {LearningTable.STUDENTS, LearningTable.EXAM_RESULTS, LearningTable.CERT_EVENTS},
    AchievementArea.NEXT_STAGE: {LearningTable.NEXT_STAGE},
}
_EVENT_OPERATIONS = {Operation.REGISTER, Operation.CORRECT, Operation.CANCEL}
_DENIED = "この操作または対象生徒を確認できません。"
_UNAVAILABLE = "学習成果を安全に読み込み・保存できません。"

TableReader = Callable[[LearningTable], pd.DataFrame]
CandidateReader = Callable[[TableReader, AchievementArea], tuple[str, ...]]
Result = TypeVar("Result")


class AchievementAccess:
    def __init__(
        self,
        access_control: AccessControl,
        read_table: TableReader,
        candidate_ids: CandidateReader,
        write_transaction=None,
    ):
        self._access = access_control
        self._read_table = read_table
        self._candidate_ids = candidate_ids
        self._learning = LearningAccess(access_control, read_table, write_transaction)

    @staticmethod
    def _check_area(area: AchievementArea) -> None:
        if not isinstance(area, AchievementArea):
            raise AccessDenied(_DENIED)

    def _candidate_roster(self, reader: TableReader, area: AchievementArea) -> pd.DataFrame:
        try:
            students = read_learning_table(reader, LearningTable.STUDENTS, ("student_id", "display_name"))
            ids = self._candidate_ids(reader, area)
            if type(ids) is not tuple or not all(map(_valid_id, ids)) or len(ids) != len(set(ids)):
                raise ValueError("Invalid candidate IDs")
            matches = students.loc[students["student_id"].isin(ids)]
            unique = ~matches["student_id"].duplicated(keep=False)
            named = matches["display_name"].str.strip().ne("")
            return matches.loc[unique & named, ["student_id", "display_name"]]
        except Exception:
            raise AchievementUnavailable(_UNAVAILABLE) from None

    def _scoped_candidates(self, context, area, operation, query="") -> tuple[AchievementCandidate, ...]:
        self._check_area(area)
        scope = self._access.student_access(context, operation)
        if scope is None or type(query) is not str:
            raise AccessDenied(_DENIED)
        query = query.casefold()
        roster = self._candidate_roster(self._read_table, area)
        result = tuple(
            AchievementCandidate(student_id, name)
            for student_id, name in roster.itertuples(index=False, name=None)
            if scope.includes(student_id) and (query in student_id.casefold() or query in name.casefold())
        )
        if self._access.student_access(context, operation) != scope:
            raise AccessDenied(_DENIED)
        return result

    def list_candidates(self, context: AccessContext, area: AchievementArea, query: str = "") -> tuple[AchievementCandidate, ...]:
        return self._scoped_candidates(context, area, Operation.LIST, query)

    def count_candidates(self, context: AccessContext, area: AchievementArea) -> int:
        return len(self._scoped_candidates(context, area, Operation.AGGREGATE))

    def _check_target(
        self, target: AchievementTarget, area: AchievementArea, operation: Operation, reader: TableReader,
    ) -> None:
        self._check_area(area)
        if type(target) is not AchievementTarget or target.area is not area or not _valid_id(target.student_id):
            raise AccessDenied(_DENIED)
        ids = (target.student_id,)
        if not self._access.permits_students(target.context, operation, ids):
            raise AccessDenied(_DENIED)
        candidates = self._candidate_roster(reader, area)
        if not candidates["student_id"].eq(target.student_id).any():
            raise AccessDenied(_DENIED)
        if not self._access.permits_students(target.context, operation, ids):
            raise AccessDenied(_DENIED)

    def select(self, context: AccessContext, area: AchievementArea, student_id: str) -> AchievementTarget:
        target = AchievementTarget(context, area, student_id)
        self._check_target(target, area, Operation.READ, self._read_table)
        return target

    def require_operation(self, target: AchievementTarget, operation: Operation) -> None:
        """Revalidate a server-held target for a separate downstream operation."""
        if type(target) is not AchievementTarget:
            raise AccessDenied(_DENIED)
        self._check_target(target, target.area, operation, self._read_table)

    def view(
        self,
        target: AchievementTarget,
        area: AchievementArea,
        tables: tuple[LearningTable, ...],
        project: Callable[[dict[LearningTable, pd.DataFrame]], Result],
    ) -> Result:
        """Give a trusted feature projection only rows of the selected student."""
        self._check_target(target, area, Operation.READ, self._read_table)
        if type(tables) is not tuple or not tables or any(
            not isinstance(table, LearningTable) or table not in _VIEW_TABLES[area] for table in tables
        ):
            raise AccessDenied(_DENIED)
        try:
            frames = {}
            for table in tables:
                rows = read_learning_table(self._read_table, table, ("student_id",))
                own = rows.loc[rows["student_id"].eq(target.student_id)]
                frames[table] = pd.DataFrame.from_records(
                    own.itertuples(index=False, name=None), columns=own.columns,
                )
            result = project(frames)
        except AccessDenied:
            raise
        except Exception:
            raise AchievementUnavailable(_UNAVAILABLE) from None
        self._check_target(target, area, Operation.READ, self._read_table)
        return result

    def append_event(
        self,
        target: AchievementTarget,
        area: AchievementArea,
        operation: Operation,
        plan: Callable[[LearningReader], pd.DataFrame | None],
    ) -> None:
        """Stage one new event for a bound target and keep every existing row."""
        if not isinstance(operation, Operation) or operation not in _EVENT_OPERATIONS:
            raise AccessDenied(_DENIED)
        self._check_target(target, area, operation, self._read_table)

        def verify_target(reader):
            self._check_target(target, area, operation, reader.read)

        def guarded_plan(reader):
            verify_target(reader)
            updated = plan(reader)
            verify_target(reader)
            if updated is None:
                return None
            if (
                not isinstance(updated, pd.DataFrame) or updated.empty or not updated.columns.is_unique
                or "student_id" not in updated.columns
                or not _valid_id(updated["student_id"].iloc[-1])
                or updated["student_id"].iloc[-1] != target.student_id
            ):
                raise AchievementUnavailable(_UNAVAILABLE)
            return _LEDGERS[area], updated

        try:
            self._learning.write_students(
                target.context, operation, (target.student_id,), guarded_plan,
                verify_before_commit=verify_target,
            )
        except LearningChangeUnavailable:
            raise AchievementUnavailable(_UNAVAILABLE) from None
