"""Exam task and Scratch history changes through an explicit learning adapter."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import pandas as pd

from auth_access import AccessContext
from auth_permissions import Operation, _valid_id
from kentei_task_order import plan_kentei_task_insertion
from learning_access import (
    LearningAccess, LearningChangeUnavailable, LearningTable, read_learning_table,
)


_TASK_COLUMNS = ("grade", "task_id", "task_name", "order", "student_id")
_RESULT_COLUMNS = ("student_id", "grade", "result", "score", "pass_date", "memo")
_TASK_GRADES = frozenset({"1", "2", "3", "4"})
_PASS = frozenset({"", "合格", "pass", "passed"})
_FAIL = frozenset({"不合格", "fail", "failed"})
_TRAINING_ON = frozenset({"true", "1", "yes", "on", "検定練習中"})
_TRAINING_OFF = frozenset({"", "false", "0", "no", "off"})


@dataclass(frozen=True)
class ExamTask:
    grade: str
    task_id: str
    task_name: str
    order: str
    student_id: str


@dataclass(frozen=True)
class ScratchResult:
    student_id: str
    grade: str
    result: str
    score: str
    pass_date: str
    memo: str


def _student_id(value: str) -> bool:
    return _valid_id(value) and value != "__RESERVED__"


def _append(frame: pd.DataFrame, values: dict[str, str]) -> pd.DataFrame:
    new_row = {column: values.get(column, "") for column in frame.columns}
    return pd.concat((frame, pd.DataFrame([new_row], columns=frame.columns)), ignore_index=True)


def _matches(frame: pd.DataFrame, row: ExamTask | ScratchResult, columns: tuple[str, ...]) -> pd.Series:
    mask = pd.Series(True, index=frame.index, dtype=bool)
    for column in columns:
        mask &= frame[column].eq(getattr(row, column))
    return mask


def _order(value: str) -> int:
    try:
        number = Decimal(value.strip())
    except InvalidOperation as error:
        raise LearningChangeUnavailable("検定課題の順番を確認できません。") from error
    if not number.is_finite() or not 1 <= number <= 2**53 - 1 or number != number.to_integral_value():
        raise LearningChangeUnavailable("検定課題の順番を確認できません。")
    return int(number)


def _same_result_status(value: str, outcome: str) -> bool:
    return value.strip().lower() in (_PASS if outcome in _PASS else _FAIL)


def _same_exam_day(value: str, target: date) -> bool:
    parsed = pd.to_datetime(value.strip(), errors="coerce")
    return pd.notna(parsed) and parsed.date() == target


def _day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise LearningChangeUnavailable("受験日を確認できません。") from error
    if parsed.isoformat() != value:
        raise LearningChangeUnavailable("受験日を確認できません。")
    return parsed


class LearningExams:
    def __init__(
        self,
        learning: LearningAccess,
        can_register_result: Callable[[pd.Series, date], bool] | None = None,
    ):
        # The trusted adapter supplies the school's existing enrollment rule.
        self._learning = learning
        self._can_register_result = can_register_result

    @staticmethod
    def _rows(transaction, table, columns):
        return read_learning_table(transaction.read, table, columns).reset_index(drop=True)

    @staticmethod
    def _require_task_grade(grade):
        if type(grade) is not str or grade not in _TASK_GRADES:
            raise LearningChangeUnavailable("検定課題の級が不正です。")

    @staticmethod
    def _require_owner_id(student_id):
        if student_id != "" and not _student_id(student_id):
            raise LearningChangeUnavailable("課題の対象生徒を確認できません。")

    @staticmethod
    def _ensure_new_task_ids(transaction, grade, task_ids):
        progress = LearningExams._rows(
            transaction, LearningTable.EXAM_PROGRESS, ("grade", "task_id", "student_id"),
        )
        if (progress["grade"].str.strip().eq(grade) & progress["task_id"].str.strip().isin(task_ids)).any():
            raise LearningChangeUnavailable("登録する課題IDと既存進捗が競合しています。")

    def _write_task(self, context, operation, student_id, plan):
        if student_id == "":
            self._learning.write_shared(context, Operation.MANAGE_EXAM_TASKS, operation, plan)
        else:
            self._learning.write_students(
                context, operation, (student_id,), plan, capability=Operation.MANAGE_EXAM_TASKS,
            )

    def add_task(
        self, context: AccessContext, grade: str, task_name: str, *,
        student_id: str = "", task_id: str = "", order: int | None = None,
    ) -> None:
        self._require_task_grade(grade)
        self._require_owner_id(student_id)
        if not _valid_id(task_name) or (task_id != "" and not _valid_id(task_id)):
            raise LearningChangeUnavailable("検定課題名または課題IDが不正です。")
        if student_id and task_id:
            raise LearningChangeUnavailable("個別課題のIDはサーバーで発行します。")
        if order is not None and (type(order) is not int or not 1 <= order <= 2**53 - 1):
            raise LearningChangeUnavailable("検定課題の順番を確認できません。")

        def plan(transaction):
            table = LearningTable.EXAM_TASKS
            rows = self._rows(transaction, table, _TASK_COLUMNS)
            same_grade = rows.loc[rows["grade"].str.strip().eq(grade)]
            identifier = task_id
            visible_grade = same_grade
            if student_id:
                identifier = f"k{grade}_private_{uuid4().hex}"
                visible_grade = same_grade.loc[same_grade["student_id"].isin(("", student_id))]
            elif not identifier:
                numbered = rows["task_id"].str.strip().str.extract(rf"^k{grade}_([0-9]+)$", expand=False).dropna()
                identifier = f"k{grade}_{max(map(int, numbered), default=0) + 1:03d}"
            if same_grade["task_id"].str.strip().eq(identifier).any():
                raise LearningChangeUnavailable("検定課題IDが既存課題と重複しています。")
            self._ensure_new_task_ids(transaction, grade, (identifier,))
            position = order if order is not None else max(map(_order, visible_grade["order"]), default=0) + 1
            if position > 2**53 - 1:
                raise LearningChangeUnavailable("検定課題の順番を確認できません。")
            return table, _append(rows, dict(
                grade=grade, task_id=identifier, task_name=task_name, order=str(position), student_id=student_id,
            ))

        self._write_task(context, Operation.REGISTER, student_id, plan)

    def insert_tasks(
        self, context: AccessContext, grade: str, start_order: int, student_id: str, task_names: str,
    ) -> None:
        self._require_task_grade(grade)
        self._require_owner_id(student_id)
        if type(start_order) is not int or type(task_names) is not str:
            raise LearningChangeUnavailable("挿入する検定課題の順番または課題名が不正です。")

        def plan(transaction):
            if student_id:
                students = self._rows(transaction, LearningTable.STUDENTS, ("student_id",))
                if students["student_id"].eq(student_id).sum() != 1:
                    raise LearningChangeUnavailable("課題の対象生徒を確認できません。")
            table = LearningTable.EXAM_TASKS
            rows = self._rows(transaction, table, _TASK_COLUMNS)
            same_grade = rows.loc[rows["grade"].str.strip().eq(grade), "student_id"]
            if not same_grade.map(lambda owner: owner == "" or _student_id(owner)).all():
                raise LearningChangeUnavailable("既存課題の対象生徒を確認できません。")
            try:
                updated = plan_kentei_task_insertion(rows, grade, start_order, student_id, task_names)
            except ValueError as error:
                raise LearningChangeUnavailable(str(error)) from error
            self._ensure_new_task_ids(transaction, grade, updated["task_id"].iloc[len(rows):])
            return table, updated

        self._learning.write_shared(
            context, Operation.MANAGE_EXAM_TASKS, Operation.REGISTER, plan, also_require=Operation.CORRECT,
        )

    def edit_task(self, context: AccessContext, previous: ExamTask, updated: ExamTask) -> None:
        if (
            type(previous) is not ExamTask or type(updated) is not ExamTask
            or any(type(getattr(row, column)) is not str
                   for row in (previous, updated) for column in _TASK_COLUMNS)
        ):
            raise LearningChangeUnavailable("検定課題を特定できません。")
        self._require_task_grade(previous.grade)
        self._require_owner_id(previous.student_id)
        if (
            (previous.grade, previous.task_id, previous.student_id)
            != (updated.grade, updated.task_id, updated.student_id)
            or not _valid_id(updated.task_id) or not _valid_id(updated.task_name)
        ):
            raise LearningChangeUnavailable("級・課題ID・対象生徒を変更する編集は実行できません。")
        _order(updated.order)

        def plan(transaction):
            table = LearningTable.EXAM_TASKS
            rows = self._rows(transaction, table, _TASK_COLUMNS)
            key = rows["grade"].str.strip().eq(previous.grade) & rows["task_id"].str.strip().eq(previous.task_id)
            match = key & _matches(rows, previous, _TASK_COLUMNS)
            if key.sum() != 1 or match.sum() != 1:
                raise LearningChangeUnavailable("課題を一意に照合できません。最新情報を取得してください。")
            if previous == updated:
                return None
            rows.loc[match, ["task_name", "order"]] = [updated.task_name, updated.order]
            return table, rows

        self._write_task(context, Operation.CORRECT, previous.student_id, plan)

    @staticmethod
    def _validate_result(result: ScratchResult, *, previous: ScratchResult | None = None) -> date | None:
        if (
            type(result) is not ScratchResult
            or any(type(getattr(result, column)) is not str for column in _RESULT_COLUMNS)
            or not _student_id(result.student_id) or not _valid_id(result.grade)
            or (result.result not in {"合格", "不合格"}
                and (previous is None or previous.result != result.result
                     or result.result.strip().lower() not in (_PASS | _FAIL)))
        ):
            raise LearningChangeUnavailable("検定の結果または対象生徒を確認できません。")
        if previous is not None and result.pass_date == previous.pass_date:
            legacy_day = pd.to_datetime(result.pass_date.strip(), errors="coerce")
            return None if pd.isna(legacy_day) else legacy_day.date()
        return _day(result.pass_date)

    @staticmethod
    def _reject_duplicate(rows, updated, day):
        same_attempt = rows.loc[
            rows["student_id"].eq(updated.student_id) & rows["grade"].str.strip().eq(updated.grade)
        ]
        same_outcome = same_attempt["result"].map(
            lambda value: _same_result_status(value, updated.result.strip().lower())
        )
        if same_attempt.loc[same_outcome, "pass_date"].map(lambda value: _same_exam_day(value, day)).any():
            raise LearningChangeUnavailable("同じ受験日の同じ結果は登録済みです。")

    def _check_result_registration(self, transaction, result, day):
        students = self._rows(transaction, LearningTable.STUDENTS, ("student_id",))
        student = students.loc[students["student_id"].eq(result.student_id)]
        if len(student) != 1 or self._can_register_result is None:
            raise LearningChangeUnavailable("対象日の新規結果登録可否を確認できません。")
        try:
            allowed = self._can_register_result(student.iloc[0].copy(), day) is True
        except Exception:
            allowed = False
        if not allowed:
            raise LearningChangeUnavailable("対象日の新規結果登録可否を確認できません。")

        if result.result == "合格":
            training = self._rows(
                transaction, LearningTable.EXAM_TRAINING, ("student_id", "is_training", "grade"),
            )
            candidates = training.loc[training["student_id"].eq(result.student_id)]
            if len(candidates) > 1:
                raise LearningChangeUnavailable("検定練習中設定を安全に照合できません。")
            if not candidates.empty:
                candidate = candidates.iloc[0]
                flag = candidate["is_training"].strip().lower()
                needs_update = flag in _TRAINING_ON and candidate["grade"].strip() in {"", result.grade}
                if needs_update or flag not in (_TRAINING_ON | _TRAINING_OFF):
                    raise LearningChangeUnavailable("検定練習中設定を同時に安全に更新できないため、登録を保留しました。")

    def register_result(self, context: AccessContext, result: ScratchResult) -> None:
        day = self._validate_result(result)
        if day is None:
            raise LearningChangeUnavailable("受験日を確認できません。")

        def plan(transaction):
            table = LearningTable.EXAM_RESULTS
            rows = self._rows(transaction, table, _RESULT_COLUMNS)
            self._reject_duplicate(rows, result, day)
            self._check_result_registration(transaction, result, day)
            return table, _append(rows, vars(result))

        self._learning.write_students(context, Operation.REGISTER, (result.student_id,), plan)

    def correct_result(self, context: AccessContext, previous: ScratchResult, updated: ScratchResult) -> None:
        if (
            type(previous) is not ScratchResult
            or any(type(getattr(previous, column)) is not str for column in _RESULT_COLUMNS)
        ):
            raise LearningChangeUnavailable("訂正する検定結果を確認できません。")
        day = self._validate_result(updated, previous=previous)
        if (previous.student_id, previous.grade) != (updated.student_id, updated.grade):
            raise LearningChangeUnavailable("別の生徒または級への結果移動は実行できません。")

        def plan(transaction):
            table = LearningTable.EXAM_RESULTS
            rows = self._rows(transaction, table, _RESULT_COLUMNS)
            match = _matches(rows, previous, _RESULT_COLUMNS)
            if match.sum() != 1:
                raise LearningChangeUnavailable("受験履歴を一意に照合できません。最新情報を取得してください。")
            if previous == updated:
                return None
            if (previous.result, previous.pass_date) != (updated.result, updated.pass_date):
                if day is None:
                    raise LearningChangeUnavailable("結果を変更するときは受験日を確認してください。")
                self._reject_duplicate(rows.loc[~match], updated, day)
            edits = _RESULT_COLUMNS[2:]
            rows.loc[match, list(edits)] = [getattr(updated, column) for column in edits]
            return table, rows

        self._learning.write_students(context, Operation.CORRECT, (previous.student_id,), plan)

    def cancel_result(self, context: AccessContext, previous: ScratchResult) -> None:
        raise LearningChangeUnavailable("受験履歴と関連進捗を安全に保持できる取消経路が未接続です。")
