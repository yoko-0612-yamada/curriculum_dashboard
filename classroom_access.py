"""Scoped classroom records for an explicitly wired server adapter.

No dashboard, file path, authentication setting, or user session is selected
here. The adapter supplies fresh, uncached tables with exact text student IDs.
A write transaction must serialize data, identity and policy changes with the
commit, stage replacements until normal exit, and discard them on exception.
Legacy dashboard CSV writers are not an adapter for this contract.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import re
from typing import Protocol
from uuid import uuid4

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied, StudentAccess
from auth_permissions import Operation, _valid_id


class ClassroomTable(Enum):
    STUDENTS = "students"
    ATTENDANCE = "attendance"
    DEFAULT_SEATS = "default_seats"
    SEATS = "seats"
    MONTHLY_SCHEDULE = "monthly_schedule"
    SCHEDULE_OVERRIDES = "schedule_overrides"
    TRANSFERS = "transfers"


# Project structured fields only. Free-form records can refer to other students.
_VISIBLE_COLUMNS = {
    ClassroomTable.STUDENTS: ("student_id", "display_name"),
    ClassroomTable.ATTENDANCE: ("date", "student_id", "kind"),
    ClassroomTable.DEFAULT_SEATS: ("student_id", "default_seat_no"),
    ClassroomTable.SEATS: ("date", "slot", "seat_no", "student_id"),
    ClassroomTable.MONTHLY_SCHEDULE: ("date", "student_id", "slot", "session_type"),
    ClassroomTable.SCHEDULE_OVERRIDES: ("student_id", "date", "slot", "action", "start", "end", "session_type"),
    ClassroomTable.TRANSFERS: (
        "request_id", "created_at", "request_type", "student_id", "source_date",
        "source_slot", "requested_date", "slot", "session_type", "status", "approved_at",
    ),
}
_TRANSFER_COLUMNS = (*_VISIBLE_COLUMNS[ClassroomTable.TRANSFERS], "note")
_SEATS = {"1", "2", "3", "4", "5"}
_LESSON_KINDS = {"lesson", "self", "selfstudy", "授業", "自習", "出席"}
_DENIED_MESSAGE = "この操作または対象生徒へのアクセス権限を確認できません。"


class ClassroomUnavailable(AccessDenied):
    """The requested operation has no safe implementation in this adapter."""


class ClassroomWrite(Protocol):
    def read(self, table: ClassroomTable) -> pd.DataFrame: ...

    def replace(self, table: ClassroomTable, rows: pd.DataFrame) -> None: ...


@dataclass(frozen=True)
class TransferRequest:
    request_type: str
    source_date: date | None = None
    source_slot: str = ""
    requested_date: date | None = None
    slot: str = ""
    session_type: str = ""
    note: str = ""


def _table(reader: Callable, table: ClassroomTable, columns: tuple[str, ...]) -> pd.DataFrame:
    try:
        rows = reader(table)
        if not isinstance(rows, pd.DataFrame) or not rows.columns.is_unique or not set(columns).issubset(rows.columns):
            raise ValueError("Invalid table")
    except Exception:
        raise ClassroomUnavailable("対象データを安全に読み込めません。") from None
    return rows


def _slot(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[1-9][0-9]*", value) is not None


def _transfer_is_valid(request: TransferRequest) -> bool:
    if type(request) is not TransferRequest or not all(type(value) is str for value in (
        request.request_type, request.source_slot, request.slot, request.session_type, request.note,
    )):
        return False
    if request.request_type not in {"振替", "振替追加", "自習追加", "欠席"}:
        return False
    if request.request_type in {"振替", "欠席"}:
        if type(request.source_date) is not date or not _slot(request.source_slot):
            return False
    elif request.source_date is not None or request.source_slot != "":
        return False
    if request.request_type == "欠席":
        return request.requested_date is None and request.slot == "" and request.session_type == ""
    return (
        type(request.requested_date) is date and _slot(request.slot)
        and request.session_type in {"授業", "自習"}
        and (request.request_type != "自習追加" or request.session_type == "自習")
    )


class ClassroomAccess:
    def __init__(
        self,
        access: AccessControl,
        read_table: Callable[[ClassroomTable], pd.DataFrame],
        write_transaction: Callable[[], AbstractContextManager[ClassroomWrite]] | None = None,
    ):
        self._access = access
        self._read_table = read_table
        self._write_transaction = write_transaction

    def _scope(self, context: AccessContext, operation: Operation) -> StudentAccess:
        scope = self._access.student_access(context, operation)
        if scope is None:
            raise AccessDenied(_DENIED_MESSAGE)
        return scope

    def _require_student(self, context: AccessContext, operation: Operation, student_id: str) -> None:
        if not _valid_id(student_id) or student_id == "__RESERVED__":
            raise AccessDenied(_DENIED_MESSAGE)
        if not self._access.permits_students(context, operation, (student_id,)):
            raise AccessDenied(_DENIED_MESSAGE)

    def _project(
        self,
        table: ClassroomTable,
        scope: StudentAccess,
        *,
        student_id: str | None = None,
    ) -> pd.DataFrame:
        if not isinstance(table, ClassroomTable):
            raise AccessDenied(_DENIED_MESSAGE)
        columns = _VISIBLE_COLUMNS[table]
        rows = _table(self._read_table, table, columns)
        ids = rows["student_id"]
        allowed = ids.map(lambda value: scope.includes(value) and value != "__RESERVED__").astype(bool)
        if student_id is not None:
            allowed &= ids.eq(student_id)
        selected = rows.loc[allowed, list(columns)]
        # Rebuild the result so source indexes, attributes and category metadata stay private.
        return pd.DataFrame.from_records(
            (tuple(value if type(value) is str else "" for value in row)
             for row in selected.itertuples(index=False, name=None)),
            columns=columns,
        )

    def list_rows(self, context: AccessContext, table: ClassroomTable) -> pd.DataFrame:
        rows = self._project(table, self._scope(context, Operation.LIST))
        self._scope(context, Operation.LIST)
        return rows

    def read_student(self, context: AccessContext, table: ClassroomTable, student_id: str) -> pd.DataFrame:
        self._require_student(context, Operation.READ, student_id)
        rows = self._project(table, self._scope(context, Operation.READ), student_id=student_id)
        self._require_student(context, Operation.READ, student_id)
        return rows

    def search_students(self, context: AccessContext, query: str) -> pd.DataFrame:
        if type(query) is not str:
            raise AccessDenied(_DENIED_MESSAGE)
        rows = self._project(ClassroomTable.STUDENTS, self._scope(context, Operation.LIST))
        names = rows["display_name"].astype("string")
        match = names.str.contains(query, case=False, regex=False, na=False) | rows["student_id"].str.contains(
            query, case=False, regex=False, na=False
        )
        result = rows.loc[match].reset_index(drop=True)
        self._scope(context, Operation.LIST)
        return result

    def count_rows(self, context: AccessContext, table: ClassroomTable) -> int:
        count = len(self._project(table, self._scope(context, Operation.AGGREGATE)))
        self._scope(context, Operation.AGGREGATE)
        return count

    def export_csv(self, context: AccessContext, table: ClassroomTable) -> str:
        self._scope(context, Operation.EXPORT_CSV)
        rows = self._project(table, self._scope(context, Operation.LIST))
        csv_text = rows.to_csv(index=False, lineterminator="\n")
        self._scope(context, Operation.LIST)
        self._scope(context, Operation.EXPORT_CSV)
        return csv_text

    def submit(self, context: AccessContext, table: ClassroomTable, action: str, **fields: object) -> str | None:
        """Dispatch supported record writes and explicitly deny unsupported workflows."""
        if not isinstance(table, ClassroomTable) or type(action) is not str:
            raise AccessDenied(_DENIED_MESSAGE)
        handlers = {
            (ClassroomTable.ATTENDANCE, "save"): self.save_attendance,
            (ClassroomTable.DEFAULT_SEATS, "save"): self.save_default_seat,
            (ClassroomTable.TRANSFERS, "register"): self.register_transfer,
            (ClassroomTable.TRANSFERS, "reject"): self.reject_transfer,
        }
        handler = handlers.get((table, action))
        if handler is None:
            raise ClassroomUnavailable("安全に確定できる保存経路がないため、この操作は実行できません。")
        return handler(context, **fields)

    def _transaction(self, context: AccessContext) -> AbstractContextManager[ClassroomWrite]:
        current = self._access.current_context()
        if current is None or type(context) is not AccessContext or current != context:
            raise AccessDenied(_DENIED_MESSAGE)
        if self._write_transaction is None:
            raise ClassroomUnavailable("安全な保存経路が接続されていません。")
        return self._write_transaction()

    @staticmethod
    def _write_rows(transaction: ClassroomWrite, table: ClassroomTable, columns: tuple[str, ...]) -> pd.DataFrame:
        rows = _table(transaction.read, table, columns)
        if not rows["student_id"].map(_valid_id).all():
            raise ClassroomUnavailable("対象データの生徒IDを安全に照合できません。")
        return rows.copy()

    @staticmethod
    def _check_roster(transaction: ClassroomWrite, student_id: str) -> None:
        roster = _table(transaction.read, ClassroomTable.STUDENTS, ("student_id",))
        if int(roster["student_id"].eq(student_id).sum()) != 1:
            raise AccessDenied(_DENIED_MESSAGE)

    def _replace(
        self,
        transaction: ClassroomWrite,
        context: AccessContext,
        operation: Operation,
        student_id: str,
        table: ClassroomTable,
        rows: pd.DataFrame,
    ) -> None:
        self._require_student(context, operation, student_id)
        try:
            transaction.replace(table, rows)
        except Exception:
            raise ClassroomUnavailable("保存を準備できませんでした。") from None
        self._require_student(context, operation, student_id)

    def save_attendance(
        self, context: AccessContext, student_id: str, day: date, kind: str, memo: str = "", count: int = 1,
    ) -> None:
        if (
            not _valid_id(student_id) or type(day) is not date or type(kind) is not str
            or type(memo) is not str or type(count) is not int or not 1 <= count <= 10
        ):
            raise AccessDenied(_DENIED_MESSAGE)
        if kind not in {"lesson", "self"}:
            raise ClassroomUnavailable("予定・座席と連動する出席処理はこの経路では保存できません。")
        table = ClassroomTable.ATTENDANCE
        with self._transaction(context) as transaction:
            rows = self._write_rows(transaction, table, ("date", "student_id", "kind", "memo"))
            day_text = day.isoformat()
            target = rows["student_id"].eq(student_id) & rows["date"].eq(day_text)
            operation = Operation.CORRECT if target.any() else Operation.REGISTER
            self._require_student(context, operation, student_id)
            self._check_roster(transaction, student_id)
            if not rows.loc[target, "kind"].isin(_LESSON_KINDS).all():
                raise ClassroomUnavailable("連動した訂正が必要な記録はこの経路では保存できません。")
            record = {"date": day_text, "student_id": student_id, "kind": kind, "memo": memo}
            updated = pd.concat([rows.loc[~target], pd.DataFrame([record] * count)], ignore_index=True)
            self._replace(transaction, context, operation, student_id, table, updated)

    def save_default_seat(
        self, context: AccessContext, student_id: str, seat_no: str, note: str = "",
    ) -> None:
        if not _valid_id(student_id) or type(seat_no) is not str or type(note) is not str:
            raise AccessDenied(_DENIED_MESSAGE)
        if seat_no and seat_no not in _SEATS:
            raise AccessDenied(_DENIED_MESSAGE)
        table = ClassroomTable.DEFAULT_SEATS
        with self._transaction(context) as transaction:
            rows = self._write_rows(transaction, table, ("student_id", "default_seat_no", "note"))
            target = rows["student_id"].eq(student_id)
            if not seat_no:
                operation = Operation.DELETE
            else:
                operation = Operation.SAVE if target.any() else Operation.REGISTER
            self._require_student(context, operation, student_id)
            self._check_roster(transaction, student_id)
            updated = rows.loc[~target]
            if seat_no:
                record = {"student_id": student_id, "default_seat_no": seat_no, "note": note}
                updated = pd.concat([updated, pd.DataFrame([record])], ignore_index=True)
            if seat_no or target.any():
                self._replace(transaction, context, operation, student_id, table, updated)

    def register_transfer(self, context: AccessContext, student_id: str, request: TransferRequest) -> str:
        self._require_student(context, Operation.REGISTER, student_id)
        if not _transfer_is_valid(request):
            raise AccessDenied(_DENIED_MESSAGE)
        table = ClassroomTable.TRANSFERS
        with self._transaction(context) as transaction:
            self._check_roster(transaction, student_id)
            rows = self._write_rows(transaction, table, _TRANSFER_COLUMNS)
            request_id = f"TR-{uuid4().hex}"
            if rows["request_id"].eq(request_id).any():
                raise ClassroomUnavailable("受付番号を発行できません。")
            record = {
                "request_id": request_id, "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "request_type": request.request_type, "student_id": student_id,
                "source_date": request.source_date.isoformat() if request.source_date is not None else "",
                "source_slot": request.source_slot,
                "requested_date": request.requested_date.isoformat() if request.requested_date is not None else "",
                "slot": request.slot, "session_type": request.session_type, "note": request.note,
                "status": "pending", "approved_at": "",
            }
            updated = pd.concat([rows, pd.DataFrame([record])], ignore_index=True)
            self._replace(transaction, context, Operation.REGISTER, student_id, table, updated)
        return request_id

    def reject_transfer(self, context: AccessContext, request_id: str) -> None:
        self._scope(context, Operation.REJECT)
        if not _valid_id(request_id):
            raise AccessDenied(_DENIED_MESSAGE)
        table = ClassroomTable.TRANSFERS
        with self._transaction(context) as transaction:
            rows = self._write_rows(transaction, table, _TRANSFER_COLUMNS)
            target = rows["request_id"].eq(request_id)
            if int(target.sum()) != 1:
                raise AccessDenied(_DENIED_MESSAGE)
            record = rows.loc[target].iloc[0]
            self._require_student(context, Operation.REJECT, record["student_id"])
            if record["status"] != "pending":
                raise AccessDenied(_DENIED_MESSAGE)
            rows.loc[target, ["status", "approved_at"]] = ["rejected", ""]
            self._replace(transaction, context, Operation.REJECT, record["student_id"], table, rows)

