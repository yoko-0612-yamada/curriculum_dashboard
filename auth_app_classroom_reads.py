"""Student-scoped classroom views for the synthetic dashboard."""

from collections.abc import Callable
from datetime import date
from enum import Enum
import re

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied, StudentAccess
from auth_permissions import Operation
from classroom_access import ClassroomAccess, ClassroomTable


class ExamScheduleTable(Enum):
    SCHEDULE = "exam_schedule"


_VIEWS = {
    "座席": (
        ("基本席の記録", ClassroomTable.DEFAULT_SEATS, ("student_id", "default_seat_no")),
        ("保存済みの座席記録", ClassroomTable.SEATS, ("student_id", "date", "slot", "seat_no")),
    ),
    "カレンダー": (
        ("保存済みの月予定", ClassroomTable.MONTHLY_SCHEDULE, ("student_id", "date", "slot", "session_type")),
        ("日別の予定変更", ClassroomTable.SCHEDULE_OVERRIDES,
         ("student_id", "date", "slot", "action", "start", "end", "session_type")),
        ("検定予定", ExamScheduleTable.SCHEDULE, ("student_id", "exam_date", "grade")),
    ),
    "振替": (
        ("振替の受付・予定", ClassroomTable.TRANSFERS,
         ("student_id", "request_type", "source_date", "source_slot", "requested_date", "slot", "session_type", "status")),
    ),
}

CLASSROOM_VIEW_TABLES = frozenset(table for sections in _VIEWS.values() for _, table, _ in sections)

_DENIED = "教室運営の閲覧権限または対象データを確認できません。"
_SESSION_TYPES = {"授業": "授業", "自習": "自習", "lesson": "授業", "self": "自習"}
_OVERRIDE_ACTIONS = {
    "追加": "追加", "振替": "追加", "add": "追加",
    "キャンセル": "キャンセル", "cancel": "キャンセル",
    "時間変更": "時間変更", "move": "時間変更", "time_change": "時間変更",
}
_REQUEST_TYPES = frozenset({"振替", "振替追加", "自習追加", "欠席"})
_TRANSFER_STATUSES = {
    "pending": "受付中",
    "approved": "承認済み",
    "rejected": "却下",
    "cancelled": "取消済み",
    "canceled": "取消済み",
}


def _date(value: object) -> str:
    if type(value) is str:
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    return ""


_DATE_FIELDS = frozenset({"date", "exam_date", "source_date", "requested_date"})
_PATTERNS = {
    "seat_no": r"[1-5]",
    "default_seat_no": r"[1-5]",
    "slot": r"[1-9][0-9]?",
    "source_slot": r"[1-9][0-9]?",
    "start": r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]",
    "end": r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]",
    "grade": r"準?[1-9][0-9]?級?",
}
_CODES = {
    "session_type": _SESSION_TYPES,
    "action": _OVERRIDE_ACTIONS,
    "request_type": {kind: kind for kind in _REQUEST_TYPES},
    "status": _TRANSFER_STATUSES,
}


def _structured_value(field: str, value: object) -> str:
    if type(value) is not str:
        return ""
    if field in _DATE_FIELDS:
        return _date(value)
    if field in _CODES:
        return _CODES[field].get(value, "")
    return value if re.fullmatch(_PATTERNS[field], value) is not None else ""


def _scope(access: AccessControl, context: AccessContext) -> StudentAccess:
    listing = access.student_access(context, Operation.LIST)
    if listing is None or access.student_access(context, Operation.READ) != listing:
        raise AccessDenied(_DENIED)
    return listing


def _read_exam_schedule(
    read_table: Callable[[ClassroomTable | ExamScheduleTable], pd.DataFrame],
    scope: StudentAccess,
    columns: tuple[str, ...],
) -> pd.DataFrame:
    try:
        rows = read_table(ExamScheduleTable.SCHEDULE)
        if not isinstance(rows, pd.DataFrame) or not rows.columns.is_unique or not set(columns).issubset(rows.columns):
            raise ValueError
    except Exception:
        raise AccessDenied(_DENIED) from None
    allowed = rows["student_id"].map(lambda student_id: scope.includes(student_id) and student_id != "__RESERVED__")
    return rows.loc[allowed.astype(bool), list(columns)]


def classroom_view(
    access: AccessControl,
    context: AccessContext,
    read_table: Callable[[ClassroomTable | ExamScheduleTable], pd.DataFrame],
    page: str,
) -> dict[str, pd.DataFrame]:
    """Return individual records without a shared room plan or inferred totals."""
    if type(page) is not str or page not in _VIEWS:
        raise AccessDenied(_DENIED)

    classroom = ClassroomAccess(access, read_table)
    result = {}
    for label, table, columns in _VIEWS[page]:
        scope = _scope(access, context)
        if table is ExamScheduleTable.SCHEDULE:
            rows = _read_exam_schedule(read_table, scope, columns)
        else:
            rows = classroom.list_rows(context, table)
        # Rebuild each view to omit free text, source index and metadata.
        result[label] = pd.DataFrame.from_records(
            (tuple(value if field == "student_id" else _structured_value(field, value)
                   for field, value in zip(columns, row))
             for row in rows.loc[:, list(columns)].itertuples(index=False, name=None)),
            columns=columns,
        )
        if _scope(access, context) != scope:
            raise AccessDenied(_DENIED)
    return result
