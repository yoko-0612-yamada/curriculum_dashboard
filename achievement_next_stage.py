"""Scoped NEXT STAGE events for trusted adapters, separate from its current UI.

The read interface returns conversation metadata. Existing response text and
staff notes stay in the ledger, and staff notes are excluded from write input.
"""

from collections.abc import Mapping
from datetime import date, datetime

import pandas as pd

from achievement_access import AchievementArea
from auth_access import AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningChangeUnavailable, LearningTable, read_learning_table
import next_stage


_AREA = AchievementArea.NEXT_STAGE
_LEDGER = LearningTable.NEXT_STAGE
_FIELDS = ("answered_date",) + tuple(
    key for key in next_stage.COLS if key.startswith(("q1_", "q2_", "q3_", "q4_", "q5_"))
)
_COLUMNS = ("response_id", "session_id", "student_id", "answered_date", "recorded_at", "questionnaire_version")
_DENIED = "この会話記録の操作または対象を確認できません。"
_UNAVAILABLE = "会話記録を安全に確認できません。最新の状態を確認してください。"


def _answers(values):
    if (
        not isinstance(values, Mapping)
        or set(values) != set(_FIELDS)
        or any(type(values[field]) is not str for field in _FIELDS)
    ):
        raise AccessDenied(_DENIED)
    answered_date = values["answered_date"]
    try:
        day = date.fromisoformat(answered_date)
    except ValueError:
        raise AccessDenied(_DENIED) from None
    if day.isoformat() != answered_date or day > date.today():
        raise AccessDenied(_DENIED)
    return {field: values[field] for field in _FIELDS}


def _read(reader):
    rows = read_learning_table(reader, _LEDGER, tuple(next_stage.COLS))
    if list(rows.columns) != next_stage.COLS:
        raise LearningChangeUnavailable(_UNAVAILABLE)
    try:
        next_stage.validate_history(rows)
    except (ValueError, TypeError):
        raise LearningChangeUnavailable(_UNAVAILABLE) from None
    return rows


def _metadata(rows):
    records = []
    for row in rows.to_dict("records"):
        if next_stage.is_invalidation(row):
            event = "invalidation"
        elif row["supersedes_response_id"]:
            event = "correction"
        else:
            event = "registration"
        records.append({**{column: row[column] for column in _COLUMNS}, "event": event})
    return pd.DataFrame.from_records(records, columns=(*_COLUMNS, "event"))


def _response(student_id, event_id, answers, source=None, reason=""):
    draft = dict.fromkeys(next_stage.COLS, "")
    draft.update(
        response_id=event_id,
        session_id=event_id if source is None else source["session_id"],
        student_id=student_id,
        recorded_at=datetime.now().astimezone().isoformat(timespec="microseconds"),
        questionnaire_version=next_stage.VERSION,
        schema_version="1",
        **answers,
    )
    if source is not None:
        draft.update(
            supersedes_response_id=source["response_id"],
            correction_reason=reason,
            teacher_memo=source["teacher_memo"],
        )
    return draft


def _existing_response(rows, student_id, response_id):
    match = rows.loc[rows["response_id"].eq(response_id) & rows["student_id"].eq(student_id)]
    if len(match.index) != 1 or next_stage.is_invalidation(match.iloc[0]):
        raise AccessDenied(_DENIED)
    return match.iloc[0]


def _already_saved(rows, draft):
    match = rows.loc[rows["response_id"].eq(draft["response_id"])]
    if match.empty:
        return False
    saved = match.iloc[0]
    # The server stamps each attempt. Replay matches every submitted field and
    # the metadata derived from them, without overwriting the saved timestamp.
    if any(saved[field] != draft[field] for field in next_stage.COLS if field != "recorded_at"):
        raise AccessDenied(_DENIED)
    return True


def _append(rows, draft):
    try:
        next_stage.validate(draft)
        updated = pd.concat([rows, pd.DataFrame.from_records([draft], columns=rows.columns)], ignore_index=True)
        next_stage.validate_history(updated)
    except (ValueError, TypeError):
        raise LearningChangeUnavailable(_UNAVAILABLE) from None
    return updated


def _validate_ids(*ids):
    if not all(map(_valid_id, ids)):
        raise AccessDenied(_DENIED)


def _reason(reason):
    if type(reason) is not str or not reason.strip():
        raise AccessDenied(_DENIED)
    return reason.strip()


class NextStageAccess:
    """Read scoped metadata and append one event under a trusted transaction."""

    def __init__(self, achievement_access, eligible_ids):
        self._access = achievement_access
        self._eligible_ids = eligible_ids

    def conversations(self, target):
        def project(tables):
            rows = _read(tables.__getitem__)
            return _metadata(next_stage.history(rows, target.student_id))

        return self._access.view(target, _AREA, (_LEDGER,), project)

    def revisions(self, target, session_id):
        _validate_ids(session_id)

        def project(tables):
            rows = _read(tables.__getitem__)
            return _metadata(rows.loc[rows["student_id"].eq(target.student_id) & rows["session_id"].eq(session_id)])

        return self._access.view(target, _AREA, (_LEDGER,), project)

    def register(self, target, event_id, answers):
        _validate_ids(event_id)
        values = _answers(answers)

        def plan(reader):
            rows = _read(reader.read)
            draft = _response(target.student_id, event_id, values)
            if _already_saved(rows, draft):
                return None
            eligible = self._eligible_ids(reader.read)
            if (
                type(eligible) is not tuple
                or not all(map(_valid_id, eligible))
                or len(eligible) != len(set(eligible))
                or target.student_id not in eligible
            ):
                raise AccessDenied(_DENIED)
            return _append(rows, draft)

        return self._access.append_event(target, _AREA, Operation.REGISTER, plan)

    def correct(self, target, event_id, source_response_id, answers, *, reason):
        _validate_ids(event_id, source_response_id)
        values = _answers(answers)
        reason = _reason(reason)

        def draft_for(source):
            return _response(target.student_id, event_id, values, source, reason)

        return self._append_revision(target, source_response_id, Operation.CORRECT, draft_for)

    def invalidate(self, target, event_id, source_response_id, *, reason):
        _validate_ids(event_id, source_response_id)
        reason = _reason(reason)

        def draft_for(source):
            return next_stage.make_invalidation(source, reason, event_id)

        return self._append_revision(target, source_response_id, Operation.CANCEL, draft_for)

    def _append_revision(self, target, source_response_id, operation, draft_for):
        def plan(reader):
            rows = _read(reader.read)
            source = _existing_response(rows, target.student_id, source_response_id)
            draft = draft_for(source)
            if _already_saved(rows, draft):
                return None
            current = next_stage.history(rows, target.student_id)
            if not current["response_id"].eq(source_response_id).any():
                raise LearningChangeUnavailable(_UNAVAILABLE)
            return _append(rows, draft)

        return self._access.append_event(target, _AREA, operation, plan)
