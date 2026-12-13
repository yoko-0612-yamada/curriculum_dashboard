"""Authorize a day-wide seat plan using trusted server-side adapters.

Keep a draft only for the lifetime of the server-side form and discard it on
logout, account or permission change, or save. Browser inputs should be limited
to the three fields of a seat change. Supply current, eligible student IDs and
plan inputs from a server reader, never from the submitted form.

The transaction must isolate reads and staged replacements from competing seat
writes, commit on normal exit only, and discard writes on exception. An adapter
used with live authentication must coordinate commit with changes in authority.
"""

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import date
from typing import ContextManager, Protocol

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied
from auth_permissions import Operation, _valid_id
from classroom_access import ClassroomTable


_SLOTS = ("1", "2", "3", "4", "5", "6", "7")
_SEATS = ("1", "2", "3", "4", "5")
_SEAT_COLUMNS = ("date", "slot", "seat_no", "student_id", "note")
_DEFAULT_COLUMNS = ("student_id", "default_seat_no", "note")
_RESERVED = "__RESERVED__"
_DENIED = "今日の座席を変更するための対象と権限を確認できません。"
_STALE = "保存済みの配置が変わりました。今日の配置表を開き直してください。"


class _SeatTransaction(Protocol):
    def read(self, table: ClassroomTable) -> pd.DataFrame: ...

    def replace(self, table: ClassroomTable, rows: pd.DataFrame) -> None: ...


@dataclass(frozen=True)
class SeatAssignment:
    date: str
    slot: str
    seat_no: str
    student_id: str
    note: str = ""


@dataclass(frozen=True)
class SeatDraft:
    context: AccessContext
    day: str
    assignments: tuple[SeatAssignment, ...]
    _original: tuple[SeatAssignment, ...] = field(repr=False)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeatPlanInputs:
    """Plan inputs for a day. Name-map keys are eligible for manual placement."""

    today_rows: Sequence[Mapping[str, str]]
    cancel_keys: Set[tuple[str, str]]
    student_names: Mapping[str, str]


_PlanBuilder = Callable[
    [pd.DataFrame, pd.DataFrame, Sequence[Mapping[str, str]], Set[tuple[str, str]], Mapping[str, str], str],
    tuple[Sequence[Mapping[str, str]], Sequence[str]],
]


def _valid_day(day: str) -> bool:
    try:
        return type(day) is str and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def _valid_coordinates(slot: str, seat_no: str) -> bool:
    return type(slot) is str and slot in _SLOTS and type(seat_no) is str and seat_no in _SEATS


def _check_columns(rows: pd.DataFrame, columns: tuple[str, ...]) -> None:
    if not isinstance(rows, pd.DataFrame) or not rows.columns.is_unique or set(rows.columns) != set(columns):
        raise AccessDenied(_DENIED)


def _ordered(assignments: Sequence[SeatAssignment], day: str) -> tuple[SeatAssignment, ...]:
    positions = set()
    students = set()
    for row in assignments:
        if (
            type(row) is not SeatAssignment
            or type(row.date) is not str
            or row.date != day
            or not _valid_coordinates(row.slot, row.seat_no)
            or not _valid_id(row.student_id)
            or type(row.note) is not str
        ):
            raise AccessDenied(_DENIED)
        position = row.slot, row.seat_no
        student = row.slot, row.student_id
        if position in positions or (row.student_id != _RESERVED and student in students):
            raise AccessDenied(_DENIED)
        positions.add(position)
        students.add(student)
    return tuple(sorted(assignments, key=lambda row: (row.slot, row.seat_no)))


def _read_day(rows: pd.DataFrame, day: str) -> tuple[SeatAssignment, ...]:
    _check_columns(rows, _SEAT_COLUMNS)
    matched = rows.loc[rows["date"].eq(day).fillna(False), list(_SEAT_COLUMNS)]
    return _ordered(tuple(SeatAssignment(*row) for row in matched.itertuples(index=False, name=None)), day)


def _as_frame(assignments: tuple[SeatAssignment, ...]) -> pd.DataFrame:
    rows = ((row.date, row.slot, row.seat_no, row.student_id, row.note) for row in assignments)
    return pd.DataFrame(rows, columns=_SEAT_COLUMNS)


def _by_position(assignments: tuple[SeatAssignment, ...]) -> dict[tuple[str, str], SeatAssignment]:
    return {(row.slot, row.seat_no): row for row in assignments}


def _check_changes(draft: SeatDraft, eligible_ids: Set[str]) -> None:
    before = _by_position(draft._original)
    after = _by_position(draft.assignments)
    for position in before.keys() | after.keys():
        old, new = before.get(position), after.get(position)
        if old != new and any(row is not None and row.student_id not in eligible_ids for row in (old, new)):
            raise AccessDenied(_DENIED)


class ClassroomSeating:
    """The shared room/day form requires explicit all-student authority."""

    def __init__(
        self,
        access: AccessControl,
        write_transaction: Callable[[], ContextManager[_SeatTransaction]],
        load_plan_inputs: Callable[[_SeatTransaction, str], SeatPlanInputs],
        build_auto_plan: _PlanBuilder,
    ):
        self._access = access
        self._write_transaction = write_transaction
        self._load_plan_inputs = load_plan_inputs
        self._build_auto_plan = build_auto_plan

    def _require(self, context: AccessContext, operation: Operation) -> None:
        student_access = self._access.student_access(context, operation)
        if student_access is None or not student_access.all_students:
            raise AccessDenied(_DENIED)

    def _require_draft(self, draft: SeatDraft, operation: Operation) -> None:
        if type(draft) is not SeatDraft or not _valid_day(draft.day):
            raise AccessDenied(_DENIED)
        self._require(draft.context, operation)

    def _current_rows(self, transaction: _SeatTransaction, draft: SeatDraft) -> pd.DataFrame:
        rows = transaction.read(ClassroomTable.SEATS)
        if _read_day(rows, draft.day) != draft._original:
            raise AccessDenied(_STALE)
        return rows

    def _inputs(self, transaction: _SeatTransaction, day: str) -> SeatPlanInputs:
        inputs = self._load_plan_inputs(transaction, day)
        if type(inputs) is not SeatPlanInputs or not isinstance(inputs.student_names, Mapping):
            raise AccessDenied(_DENIED)
        if any(not _valid_id(sid) or sid == _RESERVED or type(name) is not str
               for sid, name in inputs.student_names.items()):
            raise AccessDenied(_DENIED)
        return inputs

    def open_day(self, context: AccessContext, day: str) -> SeatDraft:
        self._require(context, Operation.LIST)
        if not _valid_day(day):
            raise AccessDenied(_DENIED)
        with self._write_transaction() as transaction:
            saved = _read_day(transaction.read(ClassroomTable.SEATS), day)
            self._require(context, Operation.LIST)
        return SeatDraft(context, day, saved, saved)

    def auto_assign(self, draft: SeatDraft) -> SeatDraft:
        self._require_draft(draft, Operation.AUTO_ASSIGN)
        with self._write_transaction() as transaction:
            self._current_rows(transaction, draft)
            inputs = self._inputs(transaction, draft.day)
            defaults = transaction.read(ClassroomTable.DEFAULT_SEATS)
            _check_columns(defaults, _DEFAULT_COLUMNS)
            defaults = defaults.loc[defaults["student_id"].isin(inputs.student_names)].copy()
            plan, warnings = self._build_auto_plan(
                defaults, _as_frame(draft.assignments), inputs.today_rows,
                inputs.cancel_keys, inputs.student_names, draft.day,
            )
            rows_by_position = _by_position(draft.assignments)
            new_rows = _ordered(tuple(SeatAssignment(**row) for row in plan), draft.day)
            for row in new_rows:
                position = row.slot, row.seat_no
                occupied = rows_by_position.get(position)
                if row.student_id not in inputs.student_names or (
                    occupied is not None and (occupied.student_id, row.slot) not in inputs.cancel_keys
                ):
                    raise AccessDenied(_DENIED)
                rows_by_position[position] = row
            proposed = replace(
                draft,
                assignments=_ordered(tuple(rows_by_position.values()), draft.day),
                warnings=tuple(warnings),
            )
            _check_changes(proposed, inputs.student_names.keys())
            self._require(draft.context, Operation.AUTO_ASSIGN)
        return proposed

    def change(self, draft: SeatDraft, slot: str, seat_no: str, student_id: str) -> SeatDraft:
        self._require_draft(draft, Operation.SAVE)
        if not _valid_coordinates(slot, seat_no) or type(student_id) is not str or student_id != student_id.strip():
            raise AccessDenied(_DENIED)
        with self._write_transaction() as transaction:
            self._current_rows(transaction, draft)
            inputs = self._inputs(transaction, draft.day)
            rows_by_position = _by_position(draft.assignments)
            occupied = rows_by_position.get((slot, seat_no))
            if occupied is not None:
                if occupied.student_id not in inputs.student_names or (student_id and student_id != occupied.student_id):
                    raise AccessDenied(_DENIED)
            rows_by_position.pop((slot, seat_no), None)
            if student_id:
                if student_id not in inputs.student_names:
                    raise AccessDenied(_DENIED)
                previous = next(
                    (row for row in draft.assignments + draft._original if row.slot == slot and row.student_id == student_id),
                    None,
                )
                if previous is not None:
                    source = slot, previous.seat_no
                    if rows_by_position.get(source) == previous:
                        del rows_by_position[source]
                rows_by_position[(slot, seat_no)] = SeatAssignment(
                    draft.day, slot, seat_no, student_id, previous.note if previous is not None else "",
                )
            proposed = replace(draft, assignments=_ordered(tuple(rows_by_position.values()), draft.day), warnings=())
            _check_changes(proposed, inputs.student_names.keys())
            self._require(draft.context, Operation.SAVE)
        return proposed

    def save(self, draft: SeatDraft) -> None:
        self._require_draft(draft, Operation.SAVE)
        with self._write_transaction() as transaction:
            current = self._current_rows(transaction, draft)
            inputs = self._inputs(transaction, draft.day)
            assignments = _ordered(draft.assignments, draft.day)
            _check_changes(draft, inputs.student_names.keys())
            self._require(draft.context, Operation.SAVE)
            if assignments != draft._original:
                other_days = current.loc[~current["date"].eq(draft.day).fillna(False)].copy()
                rows = pd.concat([other_days, _as_frame(assignments)], ignore_index=True)
                transaction.replace(ClassroomTable.SEATS, rows)
            self._require(draft.context, Operation.SAVE)
