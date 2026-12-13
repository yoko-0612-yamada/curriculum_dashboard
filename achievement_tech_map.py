"""Isolated TECH MAP experience and shared visibility operations."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
import json
from typing import Protocol

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from auth_access import AccessContext, AccessControl, AccessDenied
from auth_permissions import Operation, _valid_id
from learning_access import LearningReader, LearningTable, read_learning_table
from tech_map_catalog import LEGACY_COMPONENTS, TECHNOLOGY_NAMES
from tech_map_criteria import CRITERIA, MAPPING_DRAFTS
import tech_map_events as events
from tech_map_settings import validate as validate_display_config


_TECH_MAP = AchievementArea.TECH_MAP
_TECH_EVENTS = LearningTable.TECH_EVENTS
_HISTORY_FIELDS = (
    "event_id", "record_id", "event_type", "milestone", "event_date", "recorded_at",
    "target_event_id", "criteria_version", "mapping_version",
)
_EXPERIENCE_DENIED = "学習経験の対象または内容を確認できません。"
_DISPLAY_DENIED = "TECH MAPの共通表示を操作する権限を確認できません。"
_DISPLAY_STALE = "TECH MAPの共通表示設定が変わりました。設定を開き直してください。"


def _check_evidence(reader: LearningReader, student_id: str, course_id: str, task_ids: tuple[str, ...]) -> None:
    if not course_id:
        return
    courses = read_learning_table(reader.read, LearningTable.COURSES, ("course_id",))
    if courses["course_id"].eq(course_id).sum() != 1:
        raise AccessDenied(_EXPERIENCE_DENIED)
    if task_ids:
        tasks = read_learning_table(reader.read, LearningTable.CURRICULUM_TASKS, ("course_id", "task_id", "student_id"))
        relevant = tasks.loc[tasks["course_id"].eq(course_id) & tasks["task_id"].isin(task_ids)]
        if len(relevant) != len(task_ids) or not relevant["task_id"].is_unique or not relevant["student_id"].isin(("", student_id)).all():
            raise AccessDenied(_EXPERIENCE_DENIED)


def _experience_fields(event_date: date, course_id: str, task_ids: tuple[str, ...], note: str) -> None:
    if (
        type(event_date) is not date or event_date > date.today()
        or type(course_id) is not str or (course_id and not _valid_id(course_id))
        or type(task_ids) is not tuple or any(not _valid_id(task_id) for task_id in task_ids)
        or len(set(task_ids)) != len(task_ids) or (task_ids and not course_id)
        or type(note) is not str
    ):
        raise AccessDenied(_EXPERIENCE_DENIED)


class TechMapExperience:
    """Append only explicit experience events using a trusted transaction adapter.

    The display reader must use the same transaction snapshot as the roster,
    evidence, and event readers. Publication and automatic progress mappings
    are separate workflows and cannot write through this interface.
    """

    def __init__(
        self,
        achievement: AchievementAccess,
        read_display: Callable[[Callable[[LearningTable], pd.DataFrame]], dict],
    ):
        self._achievement = achievement
        self._read_display = read_display

    def view(self, target: AchievementTarget, technology_id: str) -> dict:
        if type(technology_id) is not str or technology_id not in TECHNOLOGY_NAMES:
            raise AccessDenied(_EXPERIENCE_DENIED)

        def project(sources):
            rows = sources[_TECH_EVENTS]
            own = rows.loc[rows["student_id"].eq(target.student_id)].copy()
            summary = events.aggregate(own, target.student_id, technology_id)
            matching = own.loc[own["technology_id"].eq(technology_id), list(_HISTORY_FIELDS)]
            return {
                "student_id": target.student_id,
                "technology_id": technology_id,
                "current_milestone": summary["milestone"],
                "display_status": summary["display_status"],
                "history": tuple(matching.to_dict("records")),
            }

        return self._achievement.view(target, _TECH_MAP, (_TECH_EVENTS,), project)

    def record(
        self, target: AchievementTarget, technology_id: str, milestone: str, event_date: date,
        *, source_course_id: str = "", source_task_ids: tuple[str, ...] = (), note: str = "",
    ) -> str:
        if (
            type(technology_id) is not str or technology_id not in TECHNOLOGY_NAMES
            or technology_id in LEGACY_COMPONENTS
            or type(milestone) is not str or milestone not in events.EXPERIENCE_MILESTONES
        ):
            raise AccessDenied(_EXPERIENCE_DENIED)
        _experience_fields(event_date, source_course_id, source_task_ids, note)

        def make(reader, heads):
            _check_evidence(reader, target.student_id, source_course_id, source_task_ids)
            criteria = CRITERIA.get(technology_id, {})
            mapping = MAPPING_DRAFTS.get(technology_id, {})
            mapping_version = mapping.get("mapping_version", "") if mapping.get("approval_status") == "approved" else ""
            return events.make_event(
                target.student_id, technology_id, milestone, event_date,
                note=note, source_course_id=source_course_id, source_task_ids=source_task_ids,
                criteria_version=criteria.get("criteria_version", ""), mapping_version=mapping_version,
            )

        return self._append(target, Operation.REGISTER, make)

    def correct(
        self, target: AchievementTarget, target_event_id: str, event_date: date, *, reason: str,
        source_course_id: str | None = None, source_task_ids: tuple[str, ...] | None = None,
        note: str | None = None,
    ) -> str:
        self._check_target_event(target_event_id, reason)

        def make(reader, heads):
            previous = self._latest(target, heads, target_event_id)
            course = previous["source_course_id"] if source_course_id is None else source_course_id
            task_ids = tuple(json.loads(previous["source_task_ids"])) if source_task_ids is None else source_task_ids
            updated_note = previous["note"] if note is None else note
            _experience_fields(event_date, course, task_ids, updated_note)
            _check_evidence(reader, target.student_id, course, task_ids)
            return events.make_event(
                target.student_id, previous["technology_id"], previous["milestone"], event_date,
                source=previous, event_type="correction", note=updated_note, reason=reason,
                source_course_id=course, source_task_ids=task_ids,
            )

        return self._append(target, Operation.CORRECT, make)

    def invalidate(self, target: AchievementTarget, target_event_id: str, *, reason: str) -> str:
        self._check_target_event(target_event_id, reason)

        def make(reader, heads):
            previous = self._latest(target, heads, target_event_id)
            event_date = date.fromisoformat(previous["event_date"])
            if event_date > date.today():
                raise AccessDenied(_EXPERIENCE_DENIED)
            return events.make_event(
                target.student_id, previous["technology_id"], previous["milestone"], event_date,
                source=previous, event_type="invalidation", reason=reason,
            )

        return self._append(target, Operation.CANCEL, make)

    @staticmethod
    def _check_target_event(target_event_id: str, reason: str) -> None:
        if not _valid_id(target_event_id) or type(reason) is not str or not reason.strip():
            raise AccessDenied(_EXPERIENCE_DENIED)

    @staticmethod
    def _latest(target: AchievementTarget, heads: dict, target_event_id: str) -> dict:
        for row in heads.values():
            if (
                row["student_id"] == target.student_id and row["event_id"] == target_event_id
                and row["event_type"] != "invalidation" and row["milestone"] in events.EXPERIENCE_MILESTONES
            ):
                return row
        raise AccessDenied(_EXPERIENCE_DENIED)

    def _append(self, target: AchievementTarget, operation: Operation, make: Callable) -> str:
        event_id = ""

        def plan(reader):
            nonlocal event_id
            try:
                validate_display_config(self._read_display(reader.read))
                old = read_learning_table(reader.read, _TECH_EVENTS, tuple(events.COLS))
                row = make(reader, events.resolve(old))
                new = pd.concat([old, pd.DataFrame([row], columns=events.COLS)], ignore_index=True)
                events.resolve(new)
            except (KeyError, TypeError, ValueError):
                raise AccessDenied(_EXPERIENCE_DENIED) from None
            event_id = row["event_id"]
            return new

        self._achievement.append_event(target, _TECH_MAP, operation, plan)
        return event_id


@dataclass(frozen=True)
class TechMapDisplaySnapshot:
    config: dict
    revision: str


class _DisplayWrite(Protocol):
    def read(self) -> TechMapDisplaySnapshot: ...

    def replace(self, config: dict) -> str: ...


def _checked_snapshot(reader: Callable[[], TechMapDisplaySnapshot]) -> TechMapDisplaySnapshot:
    snapshot = reader()
    if type(snapshot) is not TechMapDisplaySnapshot or not _valid_id(snapshot.revision):
        raise AccessDenied(_DISPLAY_DENIED)
    config = deepcopy(snapshot.config)
    validate_display_config(config)
    return TechMapDisplaySnapshot(config, snapshot.revision)


class TechMapDisplaySettings:
    """Edit visibility only using a separate whole-class transaction.

    The transaction serializes identity, authority, and configuration with
    commit. Replacement stages the config and returns its revision. An error
    before normal context exit must discard the staged update.
    """

    def __init__(
        self, access: AccessControl, read_display: Callable[[], TechMapDisplaySnapshot],
        write_transaction: Callable[[], AbstractContextManager[_DisplayWrite]] | None = None,
    ):
        self._access = access
        self._read_display = read_display
        self._write_transaction = write_transaction

    def _require(self, context: AccessContext, operation: Operation) -> None:
        for permission in (Operation.MANAGE_ACHIEVEMENT_DISPLAY, operation):
            scope = self._access.student_access(context, permission)
            if scope is None or not scope.all_students:
                raise AccessDenied(_DISPLAY_DENIED)

    def read(self, context: AccessContext) -> TechMapDisplaySnapshot:
        self._require(context, Operation.READ)
        try:
            snapshot = _checked_snapshot(self._read_display)
        except Exception:
            raise AccessDenied(_DISPLAY_DENIED) from None
        self._require(context, Operation.READ)
        return snapshot

    def save_visibility(
        self, context: AccessContext, expected_revision: str, visibility: Mapping[str, bool],
    ) -> TechMapDisplaySnapshot:
        self._require(context, Operation.SAVE)
        if self._write_transaction is None or not _valid_id(expected_revision) or not isinstance(visibility, Mapping):
            raise AccessDenied(_DISPLAY_DENIED)
        try:
            changes = dict(visibility)
            if any(type(tech) is not str or type(shown) is not bool for tech, shown in changes.items()):
                raise AccessDenied(_DISPLAY_DENIED)
            with self._write_transaction() as transaction:
                snapshot = _checked_snapshot(transaction.read)
                if snapshot.revision != expected_revision:
                    raise AccessDenied(_DISPLAY_STALE)
                config = snapshot.config
                by_technology = {row["technology_id"]: row for row in config["technologies"]}
                if not changes.keys() <= by_technology.keys():
                    raise AccessDenied(_DISPLAY_DENIED)
                if any(by_technology[tech]["include"] != shown for tech, shown in changes.items()):
                    for tech, shown in changes.items():
                        by_technology[tech]["include"] = shown
                    config["config_version"] += 1
                    validate_display_config(config)
                    self._require(context, Operation.SAVE)
                    revision = transaction.replace(deepcopy(config))
                    if not _valid_id(revision) or revision == expected_revision:
                        raise AccessDenied(_DISPLAY_DENIED)
                    snapshot = TechMapDisplaySnapshot(config, revision)
                self._require(context, Operation.SAVE)
        except AccessDenied:
            raise
        except Exception:
            raise AccessDenied(_DISPLAY_DENIED) from None
        return snapshot
