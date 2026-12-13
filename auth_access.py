"""Fresh authorization at a feature boundary, using only trusted server adapters.

A session generation is a server-side marker, not a credential. The identity
adapter must issue a new generation at login or account switch and return
None on logout. The permissions adapter must read the latest account, policy,
and revision together, and advance the revision on each change, including
reversals. Store the AccessContext server-side when a view or form is opened.

This module stores no session data or query results. A caller that keeps
server-side form or display state must discard it when the context is absent
or has changed. Any future result cache must isolate the context, operation,
and exact student IDs and invalidate results when the context changes.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypeVar

from auth_permissions import (
    Account,
    Operation,
    RolePolicy,
    StudentScope,
    _allows,
    _valid_account,
    _valid_id,
    _valid_policy,
    can_access_students,
)


@dataclass(frozen=True)
class AuthenticatedSubject:
    account_id: str
    session_generation: str


@dataclass(frozen=True)
class PermissionSnapshot:
    account: Account
    policy: RolePolicy
    revision: str


@dataclass(frozen=True)
class AccessContext:
    """A server-side binding for a page or form, never a grant on its own."""

    subject: AuthenticatedSubject
    revision: str


class AccessDenied(PermissionError):
    """An operation was not authorized in the current context."""


@dataclass(frozen=True)
class StudentAccess:
    """Scope for one server-side operation, valid only for the current check."""

    all_students: bool
    student_ids: frozenset[str]

    def includes(self, student_id: str) -> bool:
        return _valid_id(student_id) and (self.all_students or student_id in self.student_ids)


_READ_OPERATIONS = frozenset({Operation.READ, Operation.LIST, Operation.AGGREGATE, Operation.GET_PDF})
Result = TypeVar("Result")


class AccessControl:
    def __init__(
        self,
        current_subject: Callable[[], AuthenticatedSubject | None],
        load_permissions: Callable[[str], PermissionSnapshot | None],
    ):
        self._current_subject = current_subject
        self._load_permissions = load_permissions

    def _resolve(self) -> tuple[AccessContext, Account, RolePolicy] | None:
        try:
            subject = self._current_subject()
            if (
                type(subject) is not AuthenticatedSubject
                or not _valid_id(subject.account_id)
                or not _valid_id(subject.session_generation)
            ):
                return None

            snapshot = self._load_permissions(subject.account_id)
            if (
                type(snapshot) is not PermissionSnapshot
                or not _valid_account(snapshot.account)
                or not snapshot.account.active
                or snapshot.account.account_id != subject.account_id
                or not _valid_id(snapshot.revision)
                or not isinstance(snapshot.policy, Mapping)
            ):
                return None
            policy = dict(snapshot.policy)
            if not _valid_policy(policy) or snapshot.account.role not in policy:
                return None

            current = self._current_subject()
            if type(current) is not AuthenticatedSubject or current != subject:
                return None
        except Exception:
            # A failed adapter lookup never falls back to an earlier decision.
            return None
        return AccessContext(subject, snapshot.revision), snapshot.account, policy

    def current_context(self) -> AccessContext | None:
        resolved = self._resolve()
        return resolved[0] if resolved is not None else None

    def student_access(self, context: AccessContext, operation: Operation) -> StudentAccess | None:
        """Resolve a checked scope before reading rows, including an empty roster."""
        if type(context) is not AccessContext or not isinstance(operation, Operation):
            return None
        if operation is Operation.MANAGE_ACCOUNTS:
            return None
        resolved = self._resolve()
        if resolved is None:
            return None
        current, account, policy = resolved
        if context != current or not _allows(account, policy, operation):
            return None
        return StudentAccess(account.student_scope is StudentScope.ALL_STUDENTS, account.student_ids)

    def permits_students(
        self,
        context: AccessContext,
        operation: Operation,
        student_ids: tuple[str, ...],
    ) -> bool:
        """Check a specific operation and all of its targets against current authority.

        Future mutation callers must coordinate this check with the durable write.
        """
        if type(context) is not AccessContext:
            return False
        resolved = self._resolve()
        if resolved is None:
            return False
        current, account, policy = resolved
        return context == current and can_access_students(account, policy, operation, student_ids)

    def read_students(
        self,
        context: AccessContext,
        operation: Operation,
        student_ids: tuple[str, ...],
        reader: Callable[[tuple[str, ...]], Result],
    ) -> Result:
        """Call a trusted reader for authorized IDs and return only materialized data.

        The reader is responsible for limiting its result to the supplied IDs.
        """
        if (
            not isinstance(operation, Operation)
            or operation not in _READ_OPERATIONS
            or not self.permits_students(context, operation, student_ids)
        ):
            raise AccessDenied("アクセス権限を確認できません。")
        result = reader(student_ids)
        if not self.permits_students(context, operation, student_ids):
            raise AccessDenied("アクセス権限を確認できません。")
        return result
