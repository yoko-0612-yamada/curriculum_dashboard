"""Goal decisions and task priority, separate from the task and progress masters."""

import json
import os
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from classroom_csv import classroom_file_signature, write_csv_batch

TaskKey = tuple[Literal["curriculum", "kentei"], str, str]
FileSignature = tuple[int, int, int, int] | None


@dataclass(frozen=True)
class GoalItem:
    key: TaskKey
    decision: Literal["planned", "omit"] = "planned"


@dataclass(frozen=True)
class GoalPlan:
    student_id: str
    goal: str
    deadline: date
    items: tuple[GoalItem, ...] = ()
    saved_at: str = ""
    archived: bool = False


@dataclass(frozen=True)
class GoalState:
    priorities: frozenset[TaskKey] = frozenset()
    plans: tuple[GoalPlan, ...] = ()
    signature: FileSignature = None


@dataclass(frozen=True)
class LessonCapacity:
    confirmed: int
    estimated: int
    unestimated_months: tuple[str, ...] = ()


def _text(value):
    return "" if value is None else str(value).strip()


def _task_key(values) -> TaskKey:
    if (
        not isinstance(values, (list, tuple))
        or len(values) != 3
        or values[0] not in ("curriculum", "kentei")
        or any(not isinstance(value, str) or not value or value != value.strip() for value in values)
    ):
        raise ValueError("課題の識別情報が正しくありません。")
    return tuple(values)


def _date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError("日付を YYYY-MM-DD で指定してください。")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日付を YYYY-MM-DD で指定してください。")
    return parsed


def _validate_plan(plan):
    if (
        not isinstance(plan.student_id, str)
        or not plan.student_id
        or plan.student_id != plan.student_id.strip()
        or not isinstance(plan.goal, str)
        or not plan.goal.strip()
        or type(plan.deadline) is not date
    ):
        raise ValueError("生徒、目標、期限を指定してください。")
    seen = set()
    for item in plan.items:
        key = _task_key(item.key)
        if item.decision not in ("planned", "omit") or key in seen:
            raise ValueError("同じ課題を計画に重複登録できません。")
        seen.add(key)


def _decode_plan(row):
    plan = GoalPlan(
        row["student_id"], row["goal"], _date(row["deadline"]),
        tuple(GoalItem(_task_key(item["key"]), item["decision"]) for item in row["items"]),
        row["saved_at"], row.get("archived", False),
    )
    _validate_plan(plan)
    if not isinstance(plan.saved_at, str) or not plan.saved_at or type(plan.archived) is not bool:
        raise ValueError("保存日時または終了状態が正しくありません。")
    return plan


def load_goal_state(path) -> GoalState:
    """Read one coherent snapshot. Missing state is the initial empty state."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("目標計画の保存先を確認してください。")
    signature = classroom_file_signature(path)
    if signature is None:
        return GoalState()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["version"] != 1 or not isinstance(raw["plans"], list) or not isinstance(raw["priorities"], list):
            raise ValueError("目標計画の形式が正しくありません。")
        priorities = frozenset(_task_key(key) for key in raw["priorities"])
        plans = tuple(_decode_plan(row) for row in raw["plans"])
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("目標計画を読み込めません。保存済みの内容を確認してください。") from exc
    if classroom_file_signature(path) != signature:
        raise OSError("目標計画の読込中に別の変更がありました。もう一度開いてください。")
    return GoalState(priorities, plans, signature)


def _publish(path, old_state, priorities, plans):
    content = {
        "version": 1,
        "priorities": sorted(priorities),
        "plans": [
            {
                "student_id": plan.student_id,
                "goal": plan.goal,
                "deadline": plan.deadline.isoformat(),
                "items": [{"key": item.key, "decision": item.decision} for item in plan.items],
                "saved_at": plan.saved_at,
                "archived": plan.archived,
            }
            for plan in plans
        ],
    }
    path = Path(path)
    lock = path.with_suffix(".json.lock")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise OSError("目標計画は別の保存処理中です。もう一度お試しください。") from exc
    try:
        os.close(descriptor)
        write_csv_batch((), json_writes=[(path, content)], expected_signatures=[(path, old_state.signature)])
        return load_goal_state(path)
    finally:
        lock.unlink(missing_ok=True)


def _unchanged_state(path, state):
    current = load_goal_state(path)
    if current.signature != state.signature:
        raise OSError("目標計画が変更されました。最新の内容を確認してください。")
    return current


def save_goal_priority(path, state, key, prioritized: bool) -> GoalState:
    key = _task_key(key)
    priorities = state.priorities | {key} if prioritized else state.priorities - {key}
    if priorities == state.priorities:
        return _unchanged_state(path, state)
    return _publish(path, state, priorities, state.plans)


def active_goal(state, student_id) -> GoalPlan | None:
    latest = next((plan for plan in reversed(state.plans) if plan.student_id == student_id), None)
    return latest if latest is not None and not latest.archived else None


def save_goal_plan(path, state, plan, available_keys, progress) -> GoalState:
    """Append the edited plan; prior versions and progress history are retained."""
    _validate_plan(plan)
    previous = active_goal(state, plan.student_id)
    existing = {item.key for item in previous.items} if previous else set()
    available = set(available_keys)
    for item in plan.items:
        if item.key not in existing and (item.key not in available or item.key in progress):
            raise ValueError("追加した課題の候補が変わりました。現在の進捗と課題一覧を確認してください。")
    if previous and (plan.goal.strip(), plan.deadline, plan.items) == (previous.goal, previous.deadline, previous.items):
        return _unchanged_state(path, state)
    saved = GoalPlan(
        plan.student_id, plan.goal.strip(), plan.deadline, plan.items, datetime.now(timezone.utc).isoformat(),
    )
    return _publish(path, state, state.priorities, (*state.plans, saved))


def archive_goal(path, state, student_id) -> GoalState:
    previous = active_goal(state, student_id)
    if previous is None:
        return _unchanged_state(path, state)
    archived = replace(previous, saved_at=datetime.now(timezone.utc).isoformat(), archived=True)
    return _publish(path, state, state.priorities, (*state.plans, archived))


def _true(value):
    return _text(value).lower() in ("true", "1", "yes")


def _same_student(row, student_id):
    value = row.get("student_id")
    return isinstance(value, str) and value.strip() == student_id


def progress_status(student_id, curriculum_records, kentei_records) -> dict[TaskKey, str]:
    """Return terminal outcomes only, following the latest row for each exact key."""
    terminal = {}
    for kind, field, records in (("curriculum", "course_id", curriculum_records), ("kentei", "grade", kentei_records)):
        for row in records:
            if not _same_student(row, student_id):
                continue
            key = kind, _text(row.get(field)), _text(row.get("task_id"))
            if not key[1] or not key[2]:
                continue
            if _true(row.get("is_done")):
                terminal[key] = "完了"
            elif _true(row.get("is_skip")):
                terminal[key] = "スキップ"
            else:
                terminal.pop(key, None)
    return terminal


def next_goal_task(plan, available_keys, progress) -> TaskKey | None:
    if plan is None:
        return None
    available = set(available_keys)
    return next(
        (item.key for item in plan.items if item.decision == "planned" and item.key in available and item.key not in progress),
        None,
    )


def _contract_count(value):
    try:
        number = float(value)
        return int(number) if number.is_integer() and number >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def remaining_lessons(student_id, start, deadline, rows, *, confirmed_months=(), confirmed_dates=(),
                      monthly_contract=None, normalize_slot=str) -> LessonCapacity:
    """Count saved effective teaching slots; estimate only whole unconfirmed months.

    The bounds are inclusive. Callers pass effective rows after applying schedule
    changes and enrollment. Known saved lessons are not counted again in the
    estimate. Partial months with unconfirmed dates remain explicitly unestimated.
    """
    start = _date(start)
    deadline = _date(deadline)
    if deadline < start:
        return LessonCapacity(0, 0)
    occurrences = set()
    cancel_labels = {"キャンセル", "取消", "取消済み", "キャンセル済み"}
    for row in rows:
        if not _same_student(row, student_id) or _text(row.get("session_type")).lower() not in ("", "lesson", "授業"):
            continue
        if (any(_text(row.get(name)) in cancel_labels for name in ("action", "status", "reason", "override_status"))
                or any(_true(row.get(name)) for name in ("cancelled", "is_cancelled"))):
            continue
        day = _date(row.get("date") or "")
        slot = _text(normalize_slot(row.get("slot") if row.get("slot") is not None else ""))
        if start <= day <= deadline and slot:
            occurrences.add((day, slot))

    dates = {_date(value) for value in confirmed_dates}
    months = set(confirmed_months)
    contract = _contract_count(monthly_contract)
    known = {}
    for day, _ in occurrences:
        key = day.strftime("%Y-%m")
        known[key] = known.get(key, 0) + 1
    estimated = 0
    unestimated = []
    month = start.replace(day=1)
    while month <= deadline:
        key = month.strftime("%Y-%m")
        last_day = month.replace(day=monthrange(month.year, month.month)[1])
        first = max(start, month)
        last = min(deadline, last_day)
        if key not in months and any(
            first + timedelta(days=offset) not in dates for offset in range((last - first).days + 1)
        ):
            if first == month and last == last_day and contract is not None:
                estimated += max(0, contract - known.get(key, 0))
            else:
                unestimated.append(key)
        if last_day >= deadline:
            break
        month = last_day + timedelta(days=1)
    return LessonCapacity(len(occurrences), estimated, tuple(unestimated))
