"""Bind the isolated classroom forms to single-student write handlers."""

from contextlib import nullcontext
from datetime import date
from functools import partial
import re

import pandas as pd

from auth_access import AccessDenied
from auth_app_writes import WriteAction, WriteField
from auth_permissions import Operation
from classroom_access import ClassroomAccess, ClassroomTable, TransferRequest


_DENIED = "選択した操作で保存できる記録を確認できません。"
_ATTENDANCE_COLUMNS = {"date", "student_id", "kind", "memo"}
_DEFAULT_SEAT_COLUMNS = {"student_id", "default_seat_no", "note"}
_TRANSFER_COLUMNS = {
    "request_id", "created_at", "request_type", "student_id", "source_date",
    "source_slot", "requested_date", "slot", "session_type", "status", "approved_at", "note",
}
_KINDS = {"授業": "lesson", "自習": "self"}
_SEATS = ("1", "2", "3", "4", "5")
_TRANSFER_TYPES = ("振替", "振替追加", "自習追加", "欠席")


def _day(value: str, *, optional: bool = False) -> date | None:
    if optional and value == "":
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise AccessDenied(_DENIED) from None
    if parsed.isoformat() != value:
        raise AccessDenied(_DENIED)
    return parsed


def _require_student(access, context, operation, student_id) -> None:
    if student_id == "__RESERVED__" or not access.permits_students(context, operation, (student_id,)):
        raise AccessDenied(_DENIED)


def _student_rows(tx, table, columns, student_id) -> pd.DataFrame:
    rows = tx.read(table)
    if not isinstance(rows, pd.DataFrame) or not rows.columns.is_unique or set(rows.columns) != columns:
        raise AccessDenied(_DENIED)
    return rows.loc[rows["student_id"].eq(student_id)]


def _expect_count(rows: pd.DataFrame, operation: Operation) -> None:
    expected = 0 if operation is Operation.REGISTER else 1
    if len(rows) != expected:
        raise AccessDenied(_DENIED)


def _write_attendance(access, context, read_table, transaction, student_id, fields, *, operation):
    _require_student(access, context, operation, student_id)
    day = _day(fields["day"])
    kind = _KINDS.get(fields["kind"])
    if kind is None:
        raise AccessDenied(_DENIED)

    with transaction() as tx:
        rows = _student_rows(tx, ClassroomTable.ATTENDANCE, _ATTENDANCE_COLUMNS, student_id)
        matching = rows.loc[rows["date"].eq(day.isoformat())]
        _expect_count(matching, operation)
        # Part of the record can refer to another student. Preserve the note
        # internally without returning it to the editor.
        memo = "" if matching.empty else matching["memo"].iat[0]
        classroom = ClassroomAccess(access, read_table, lambda: nullcontext(tx))
        classroom.save_attendance(context, student_id, day, kind, memo)


def _write_default_seat(access, context, read_table, transaction, student_id, fields, *, operation):
    _require_student(access, context, operation, student_id)
    seat_no = "" if operation is Operation.DELETE else fields["seat_no"]
    if operation is not Operation.DELETE and seat_no not in _SEATS:
        raise AccessDenied(_DENIED)

    with transaction() as tx:
        matching = _student_rows(tx, ClassroomTable.DEFAULT_SEATS, _DEFAULT_SEAT_COLUMNS, student_id)
        _expect_count(matching, operation)
        note = "" if matching.empty else matching["note"].iat[0]
        if type(note) is not str or (operation is Operation.DELETE and note):
            raise AccessDenied(_DENIED)
        classroom = ClassroomAccess(access, read_table, lambda: nullcontext(tx))
        classroom.save_default_seat(context, student_id, seat_no, note)


def _register_transfer(access, context, read_table, transaction, student_id, fields):
    _require_student(access, context, Operation.REGISTER, student_id)
    request = TransferRequest(
        request_type=fields["request_type"],
        source_date=_day(fields["source_date"], optional=True),
        source_slot=fields["source_slot"],
        requested_date=_day(fields["requested_date"], optional=True),
        slot=fields["slot"],
        session_type=fields["session_type"],
    )
    with transaction() as tx:
        rows = _student_rows(tx, ClassroomTable.TRANSFERS, _TRANSFER_COLUMNS, student_id)
        duplicate = rows["status"].eq("pending") & rows["request_type"].eq(request.request_type)
        for field in ("source_date", "source_slot", "requested_date", "slot", "session_type"):
            duplicate &= rows[field].eq(fields[field])
        if duplicate.any():
            raise AccessDenied(_DENIED)
        classroom = ClassroomAccess(access, read_table, lambda: nullcontext(tx))
        classroom.register_transfer(context, student_id, request)


def _reject_transfer(access, context, read_table, transaction, student_id, fields):
    _require_student(access, context, Operation.REJECT, student_id)
    kind = fields["request_type"]
    day = _day(fields["day"])
    slot = fields["slot"]
    if kind not in _TRANSFER_TYPES or re.fullmatch(r"[1-9][0-9]*", slot) is None:
        raise AccessDenied(_DENIED)
    date_field, slot_field = ("source_date", "source_slot") if kind == "欠席" else ("requested_date", "slot")
    with transaction() as tx:
        rows = _student_rows(tx, ClassroomTable.TRANSFERS, _TRANSFER_COLUMNS, student_id)
        matching = rows.loc[
            rows["request_type"].eq(kind) & rows["status"].eq("pending")
            & rows[date_field].eq(day.isoformat()) & rows[slot_field].eq(slot)
        ]
        _expect_count(matching, Operation.REJECT)
        classroom = ClassroomAccess(access, read_table, lambda: nullcontext(tx))
        classroom.reject_transfer(context, matching["request_id"].iat[0])


_ATTENDANCE_FIELDS = (WriteField("day", "出席日（YYYY-MM-DD）"), WriteField("kind", "出席区分", tuple(_KINDS)))
_SEAT_FIELDS = (WriteField("seat_no", "基本席番号", _SEATS),)
_TRANSFER_KIND = WriteField("request_type", "申請区分", _TRANSFER_TYPES)
CLASSROOM_WRITE_ACTIONS = (
    WriteAction(
        "出席", "attendance_register", "出席記録を登録", Operation.REGISTER, _ATTENDANCE_FIELDS,
        partial(_write_attendance, operation=Operation.REGISTER), table=ClassroomTable.ATTENDANCE,
    ),
    WriteAction(
        "出席", "attendance_correct", "出席記録を訂正", Operation.CORRECT, _ATTENDANCE_FIELDS,
        partial(_write_attendance, operation=Operation.CORRECT), table=ClassroomTable.ATTENDANCE,
    ),
    WriteAction(
        "座席", "default_seat_register", "基本席設定を登録", Operation.REGISTER, _SEAT_FIELDS,
        partial(_write_default_seat, operation=Operation.REGISTER), table=ClassroomTable.DEFAULT_SEATS,
    ),
    WriteAction(
        "座席", "default_seat_save", "基本席設定を変更", Operation.SAVE, _SEAT_FIELDS,
        partial(_write_default_seat, operation=Operation.SAVE), table=ClassroomTable.DEFAULT_SEATS,
    ),
    WriteAction(
        "座席", "default_seat_delete", "メモのない基本席設定を削除", Operation.DELETE, (),
        partial(_write_default_seat, operation=Operation.DELETE), table=ClassroomTable.DEFAULT_SEATS,
    ),
    WriteAction(
        "振替", "transfer_register", "振替等の申請を登録", Operation.REGISTER,
        (
            _TRANSFER_KIND, WriteField("source_date", "変更元日（必要な場合）"),
            WriteField("source_slot", "変更元コマ（必要な場合）"),
            WriteField("requested_date", "希望日（必要な場合）"),
            WriteField("slot", "希望コマ（必要な場合）"),
            WriteField("session_type", "授業区分（欠席は空欄）"),
        ),
        _register_transfer, table=ClassroomTable.TRANSFERS,
    ),
    WriteAction(
        "振替", "transfer_reject", "受付中の申請を却下", Operation.REJECT,
        (
            _TRANSFER_KIND, WriteField("day", "対象日（欠席は変更元日、その他は希望日）"),
            WriteField("slot", "対象コマ（欠席は変更元コマ、その他は希望コマ）"),
        ),
        _reject_transfer, table=ClassroomTable.TRANSFERS,
    ),
)
CLASSROOM_WRITE_TABLES = frozenset(action.table for action in CLASSROOM_WRITE_ACTIONS)
