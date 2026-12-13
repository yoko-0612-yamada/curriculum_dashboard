"""Server-held drafts and atomic, in-memory writes for the synthetic dashboard."""

from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import Enum
from secrets import token_urlsafe

import pandas as pd

from auth_access import AccessContext, AccessDenied
from auth_permissions import Operation
from auth_sessions import SessionHandle
from classroom_access import ClassroomTable
from learning_access import LearningTable


_DRAFT_KEY = "auth05c_write_draft"
_DENIED = "対象・権限または記録の状態を確認できません。"
_READ_PERMISSIONS = (Operation.LIST, Operation.READ)
_WRITE_PERMISSIONS = {
    Operation.REGISTER, Operation.SAVE, Operation.CORRECT, Operation.CANCEL,
    Operation.DELETE, Operation.REJECT, Operation.SKIP_COURSE,
}


@dataclass(frozen=True)
class WriteField:
    name: str
    label: str
    options: tuple[str, ...] = ()
    choices: Callable | None = None


@dataclass(frozen=True)
class WriteAction:
    page: str
    key: str
    label: str
    operation: Operation
    fields: tuple[WriteField, ...]
    execute: Callable
    table: Enum
    shared: bool = False
    capability: Operation | None = None
    additional_permissions: tuple[Operation, ...] = ()


@dataclass(frozen=True)
class WriteDraft:
    token: str
    action_key: str
    student_id: str | None
    context: AccessContext
    data_revision: int


class StaleWrite(AccessDenied):
    """The form was opened on a different snapshot."""


def _owners(rows: pd.DataFrame, student_id: str) -> pd.Series:
    return rows["student_id"].map(lambda value: type(value) is str and value == student_id).astype(bool)


def _same_records(left: pd.DataFrame, right: pd.DataFrame) -> bool:
    left = left.reset_index(drop=True).astype(object)
    right = right.reset_index(drop=True).astype(object)
    return left.equals(right) and left.map(type).equals(right.map(type))


class _StagedWrite:
    def __init__(self, tables, action: WriteAction, student_id: str | None):
        self._tables = tables
        self._action = action
        self._student_id = student_id
        self.replacement: pd.DataFrame | None = None
        self.failed = False

    def read(self, table: Enum) -> pd.DataFrame:
        key = ClassroomTable.STUDENTS if table is LearningTable.STUDENTS else table
        rows = self.replacement if key is self._action.table and self.replacement is not None else self._tables.get(key)
        if rows is None or not rows.columns.is_unique:
            self.failed = True
            raise AccessDenied(_DENIED)
        return rows.copy(deep=True)

    def replace(self, table: Enum, rows: pd.DataFrame) -> None:
        if self.failed or table is not self._action.table or self.replacement is not None or type(rows) is not pd.DataFrame:
            self.failed = True
            raise AccessDenied(_DENIED)
        self.failed = True
        before = self.read(table)
        if not before.columns.equals(rows.columns):
            raise AccessDenied(_DENIED)

        if "student_id" in rows.columns:
            # Shared edits may affect only explicitly shared rows. Protect every
            # other row even when this account can see all students.
            target = "" if self._action.shared else self._student_id
            if target is None or not _same_records(
                before.loc[~_owners(before, target)], rows.loc[~_owners(rows, target)],
            ):
                raise AccessDenied(_DENIED)
        elif not self._action.shared or table is not LearningTable.COURSES:
            raise AccessDenied(_DENIED)
        self.replacement = rows.copy(deep=True)
        self.failed = False


class SyntheticWriteCoordinator:
    def __init__(self, manager, tables, scoped_reader, actions, *, enabled: bool):
        self._manager = manager
        self._tables = tables
        self._scoped_reader = scoped_reader
        self._actions = {action.key: action for action in actions}
        self._revision = 0
        self.enabled = enabled is True
        if len(self._actions) != len(actions) or any(
            action.operation not in _WRITE_PERMISSIONS
            or len({field.name for field in action.fields}) != len(action.fields)
            for action in actions
        ):
            raise ValueError("隔離用の保存操作が不正です。")

    @staticmethod
    def _scopes(access, context, action):
        permissions = (*_READ_PERMISSIONS, action.operation, *action.additional_permissions)
        if action.capability is not None:
            permissions += (action.capability,)
        return tuple(access.student_access(context, operation) for operation in permissions)

    def available(self, access, context: AccessContext, page: str) -> tuple[WriteAction, ...]:
        if not self.enabled:
            return ()
        result = []
        for action in self._actions.values():
            if action.page != page or action.table not in self._tables:
                continue
            scopes = self._scopes(access, context, action)
            if all(scope is not None and (
                scope.all_students if action.shared else (scope.all_students or scope.student_ids)
            ) for scope in scopes):
                result.append(action)
        return tuple(result)

    def _authorize(self, handle, context, action, student_id):
        access = self._manager.access(handle)
        if (
            not self.enabled or type(context) is not AccessContext
            or action.table not in self._tables or access.current_context() != context
        ):
            raise AccessDenied(_DENIED)
        scopes = self._scopes(access, context, action)
        if action.shared:
            if student_id is not None or any(scope is None or not scope.all_students for scope in scopes):
                raise AccessDenied(_DENIED)
        elif (
            type(student_id) is not str or student_id == "__RESERVED__"
            or any(scope is None or not scope.includes(student_id) for scope in scopes)
            or self._roster_count(student_id) != 1
        ):
            raise AccessDenied(_DENIED)
        return access

    def _roster_count(self, student_id):
        roster = self._tables[ClassroomTable.STUDENTS]
        if not roster.columns.is_unique or "student_id" not in roster:
            raise AccessDenied(_DENIED)
        return int(_owners(roster, student_id).sum())

    def eligible_students(self, access, context, action, names):
        scopes = self._scopes(access, context, action)
        return {
            student_id: name for student_id, name in names.items()
            if all(scope is not None and scope.includes(student_id) for scope in scopes)
            and self._roster_count(student_id) == 1
        }

    def current_draft(self, handle: SessionHandle) -> WriteDraft | None:
        return self._manager.state_get(handle, _DRAFT_KEY)

    def discard(self, handle: SessionHandle, token: str) -> None:
        with self._manager.synchronized():
            current = self.current_draft(handle)
            if current is not None and current.token == token:
                self._manager.state_set(handle, _DRAFT_KEY, None)

    def begin(self, handle: SessionHandle, context: AccessContext, action_key: str, student_id: str | None) -> None:
        with self._manager.synchronized():
            action = self._actions.get(action_key)
            if action is None:
                raise AccessDenied(_DENIED)
            self._authorize(handle, context, action, student_id)
            draft = WriteDraft(token_urlsafe(24), action.key, student_id, context, self._revision)
            self._manager.state_set(handle, _DRAFT_KEY, draft)

    def _reader(self, access, draft: WriteDraft):
        ids = None if draft.student_id is None else frozenset({draft.student_id})
        return self._scoped_reader(access, draft.context, _READ_PERMISSIONS, student_ids=ids)

    @staticmethod
    def _options(access, draft, field, reader):
        if field.choices is not None:
            return field.choices(access, draft.context, reader, draft.student_id)
        if field.options:
            return {option: option for option in field.options}
        return None

    def field_options(self, handle, draft: WriteDraft, action: WriteAction):
        with self._manager.synchronized():
            if self.current_draft(handle) != draft or self._actions.get(draft.action_key) is not action:
                raise AccessDenied(_DENIED)
            if draft.data_revision != self._revision:
                raise StaleWrite(_DENIED)
            access = self._authorize(handle, draft.context, action, draft.student_id)
            reader = self._reader(access, draft)
            return {field.name: self._options(access, draft, field, reader) for field in action.fields}

    def submit(self, handle: SessionHandle, token: str, fields: dict[str, str]) -> tuple[bool, str | None]:
        with self._manager.synchronized():
            draft = self.current_draft(handle)
            if draft is None or draft.token != token:
                raise AccessDenied(_DENIED)
            self._manager.state_set(handle, _DRAFT_KEY, None)
            action = self._actions[draft.action_key]
            if draft.data_revision != self._revision:
                raise StaleWrite(_DENIED)
            access = self._authorize(handle, draft.context, action, draft.student_id)
            reader = self._reader(access, draft)
            if set(fields) != {field.name for field in action.fields}:
                raise AccessDenied(_DENIED)
            try:
                for field in action.fields:
                    value = fields[field.name]
                    options = self._options(access, draft, field, reader)
                    if type(value) is not str or len(value) > 2000 or (options is not None and value not in options):
                        raise AccessDenied(_DENIED)
                with self._manager.transaction(handle, lambda: self._stage(handle, draft, action)) as transaction:
                    receipt = action.execute(
                        access, draft.context, reader, lambda: nullcontext(transaction), draft.student_id, fields,
                    )
                    self._authorize(handle, draft.context, action, draft.student_id)
                return self._revision != draft.data_revision, receipt if type(receipt) is str else None
            except AccessDenied:
                raise
            except Exception:
                raise AccessDenied(_DENIED) from None

    @contextmanager
    def _stage(self, handle, draft, action):
        transaction = _StagedWrite(self._tables, action, draft.student_id)
        yield transaction
        # SessionManager revalidates the handle before this context can apply.
        self._authorize(handle, draft.context, action, draft.student_id)
        if draft.data_revision != self._revision:
            raise StaleWrite(_DENIED)
        if transaction.failed:
            raise AccessDenied(_DENIED)
        if transaction.replacement is not None and not _same_records(self._tables[action.table], transaction.replacement):
            self._tables[action.table] = transaction.replacement
            self._revision += 1
