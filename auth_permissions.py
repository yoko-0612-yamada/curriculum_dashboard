"""Pure authorization decisions for a caller-supplied policy and account snapshot."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum


class Role(Enum):
    ADMINISTRATOR = "administrator"
    INSTRUCTOR = "instructor"
    VIEWER = "viewer"


class Operation(Enum):
    READ = "read"
    LIST = "list"
    AGGREGATE = "aggregate"
    REGISTER = "register"
    SAVE = "save"
    CORRECT = "correct"
    CANCEL = "cancel"
    DELETE = "delete"
    AUTO_ASSIGN = "auto_assign"
    REJECT = "reject"
    EXPORT_CSV = "export_csv"
    SKIP_COURSE = "skip_course"
    MANAGE_CURRICULUM = "manage_curriculum"
    MANAGE_EXAM_TASKS = "manage_exam_tasks"
    MANAGE_ACHIEVEMENT_DISPLAY = "manage_achievement_display"
    GENERATE_PDF = "generate_pdf"
    PUBLISH_PDF = "publish_pdf"
    UPDATE_PDF = "update_pdf"
    GET_PDF = "get_pdf"
    MANAGE_PDF_OUTPUT = "manage_pdf_output"
    MANAGE_ACCOUNTS = "manage_accounts"


class StudentScope(Enum):
    ALL_STUDENTS = "all_students"
    SELECTED_STUDENTS = "selected_students"


@dataclass(frozen=True)
class Account:
    account_id: str
    role: Role
    active: bool
    student_scope: StudentScope
    student_ids: frozenset[str] = frozenset()
    allowed_operations: frozenset[Operation] = frozenset()
    denied_operations: frozenset[Operation] = frozenset()


RolePolicy = Mapping[Role, frozenset[Operation]]


def _valid_id(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def _valid_operations(values: object) -> bool:
    return type(values) is frozenset and all(isinstance(value, Operation) for value in values)


def _valid_account(account: object) -> bool:
    return (
        isinstance(account, Account)
        and _valid_id(account.account_id)
        and isinstance(account.role, Role)
        and type(account.active) is bool
        and isinstance(account.student_scope, StudentScope)
        and type(account.student_ids) is frozenset
        and all(_valid_id(student_id) for student_id in account.student_ids)
        and (account.student_scope is StudentScope.SELECTED_STUDENTS or not account.student_ids)
        and _valid_operations(account.allowed_operations)
        and _valid_operations(account.denied_operations)
    )


def _valid_policy(policy: object) -> bool:
    return isinstance(policy, Mapping) and all(
        isinstance(role, Role) and _valid_operations(operations)
        for role, operations in policy.items()
    )


def _allows(account: Account, policy: RolePolicy, operation: Operation) -> bool:
    if not account.active or account.role not in policy:
        return False
    if operation is Operation.MANAGE_ACCOUNTS and account.role is not Role.ADMINISTRATOR:
        return False
    return operation not in account.denied_operations and (
        operation in account.allowed_operations or operation in policy[account.role]
    )


def can_access_students(
    account: Account, policy: RolePolicy, operation: Operation, student_ids: tuple[str, ...],
) -> bool:
    """Allow a student operation only when every explicitly supplied ID is in scope."""
    if (
        not _valid_account(account)
        or not _valid_policy(policy)
        or not isinstance(operation, Operation)
        or operation is Operation.MANAGE_ACCOUNTS
        or type(student_ids) is not tuple
        or not student_ids
        or not all(_valid_id(student_id) for student_id in student_ids)
    ):
        return False
    return _allows(account, policy, operation) and (
        account.student_scope is StudentScope.ALL_STUDENTS
        or all(student_id in account.student_ids for student_id in student_ids)
    )


def can_access_student(account: Account, policy: RolePolicy, operation: Operation, student_id: str) -> bool:
    return can_access_students(account, policy, operation, (student_id,))


def can_disable_account(
    actor_id: str, target_id: str, accounts: tuple[Account, ...], policy: RolePolicy,
) -> bool:
    """Check a proposed disable against a complete roster snapshot.

    A future caller must use the current roster and apply the decision and write atomically.
    """
    if (
        not _valid_id(actor_id) or not _valid_id(target_id)
        or not _valid_policy(policy)
        or type(accounts) is not tuple
        or not all(_valid_account(account) for account in accounts)
    ):
        return False

    by_id = {account.account_id: account for account in accounts}
    if len(by_id) != len(accounts) or actor_id not in by_id or target_id not in by_id:
        return False
    if not by_id[target_id].active or not _allows(by_id[actor_id], policy, Operation.MANAGE_ACCOUNTS):
        return False
    return any(
        candidate.account_id != target_id and _allows(candidate, policy, Operation.MANAGE_ACCOUNTS)
        for candidate in accounts
    )
