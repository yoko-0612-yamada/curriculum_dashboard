"""Scoped certification views and append-only additional exam records."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import pandas as pd

import certification_map
import certification_results
from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from auth_access import AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningTable, read_learning_table
from tech_map import Source


_AREA = AchievementArea.CERTIFICATION_MAP
_TABLES = (LearningTable.STUDENTS, LearningTable.EXAM_RESULTS, LearningTable.CERT_EVENTS)


@dataclass(frozen=True)
class CertificationCard:
    certification_id: str
    category: str
    name: str
    exam_date: str
    event_id: str | None


@dataclass(frozen=True)
class CertificationHistoryEvent:
    event_id: str
    record_id: str
    certification_id: str
    action: str
    exam_date: str
    recorded_at: str
    target_event_id: str


@dataclass(frozen=True)
class CertificationView:
    student_id: str
    display_name: str
    cards: tuple[CertificationCard, ...]
    history: tuple[CertificationHistoryEvent, ...]
    warnings: tuple[str, ...]


_HISTORY_FIELDS = tuple(CertificationHistoryEvent.__dataclass_fields__)


class AchievementCertification:
    def __init__(self, access: AchievementAccess, status_display: Callable):
        self._access = access
        self._status_display = status_display

    def review(self, target: AchievementTarget) -> CertificationView:
        def project(tables: dict[LearningTable, pd.DataFrame]) -> CertificationView:
            students = tables[LearningTable.STUDENTS]
            scratch = tables[LearningTable.EXAM_RESULTS]
            additional = tables[LearningTable.CERT_EVENTS]
            sources = (Source("ok", students), Source("ok", scratch), additional)
            try:
                result = certification_map.review(
                    None, target.student_id, self._status_display, sources=sources,
                )
            except Exception:
                raise AccessDenied("対象の検定情報を安全に確認できません。") from None
            if result["errors"]:
                raise AccessDenied("対象の検定情報を安全に確認できません。")

            cards = tuple(
                CertificationCard(
                    entry["certification_id"], entry["category"], entry["name"], entry["exam_date"],
                    entry["records"][0]["event_id"] if entry["source"] == "additional" else None,
                )
                for entry in result["items"] if entry["passed"]
            )
            history = tuple(
                CertificationHistoryEvent(**{field: row[field] for field in _HISTORY_FIELDS})
                for row in result["additional_history"]
            )
            return CertificationView(
                result["student_id"], result["student_display_name"], cards, history,
                tuple(result["warnings"]),
            )

        return self._access.view(target, _AREA, _TABLES, project)

    def register(
        self, target: AchievementTarget, certification_id: str, exam_date: date | None, *,
        expected_event_id: str | None = None,
    ) -> None:
        """A new attempt after cancellation must quote the last cancelled event."""
        self._change(target, certification_id, exam_date, expected_event_id, "record", Operation.REGISTER)

    def correct(
        self, target: AchievementTarget, certification_id: str, expected_event_id: str, exam_date: date | None,
    ) -> None:
        self._change(target, certification_id, exam_date, expected_event_id, "correction", Operation.CORRECT)

    def cancel(self, target: AchievementTarget, certification_id: str, expected_event_id: str) -> None:
        self._change(target, certification_id, None, expected_event_id, "cancellation", Operation.CANCEL)

    def _change(self, target, certification_id, exam_date, expected_event_id, action, operation):
        if (
            not _valid_id(certification_id)
            or (expected_event_id is not None and not _valid_id(expected_event_id))
            or (action != "record" and expected_event_id is None)
            or (exam_date is not None and (type(exam_date) is not date or exam_date > date.today()))
        ):
            raise AccessDenied("検定または更新対象を確認できません。")

        def plan(reader):
            frame = read_learning_table(
                reader.read, LearningTable.CERT_EVENTS, tuple(certification_results.COLS),
            )
            try:
                heads = certification_results.resolve(frame)
            except ValueError:
                raise AccessDenied("追加検定の履歴を安全に確認できません。") from None

            own = frame.loc[
                frame["student_id"].eq(target.student_id)
                & frame["certification_id"].eq(certification_id)
            ]
            previous = own.iloc[-1].to_dict() if not own.empty else None
            last_event_id = previous["event_id"] if previous else None
            if last_event_id != expected_event_id:
                raise AccessDenied("追加検定の履歴が変わりました。開き直してください。")

            if action == "record":
                if previous and previous["action"] != "cancellation":
                    raise AccessDenied("この検定には保存済みの合格記録があります。")
                source = None
            else:
                if (
                    previous is None or previous["action"] == "cancellation"
                    or heads[previous["record_id"]]["event_id"] != expected_event_id
                ):
                    raise AccessDenied("追加検定の更新対象を確認できません。")
                if action == "correction" and (exam_date.isoformat() if exam_date else "") == previous["exam_date"]:
                    return None
                source = previous

            try:
                event = certification_results.make_record(
                    target.student_id, certification_id, exam_date, source=source, action=action,
                )
                updated = pd.concat(
                    (frame, pd.DataFrame([event], columns=frame.columns)), ignore_index=True,
                )
                certification_results.resolve(updated)
            except ValueError:
                raise AccessDenied("追加検定を安全に保存できません。") from None
            return updated

        self._access.append_event(target, _AREA, operation, plan)
