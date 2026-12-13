"""Individual local authentication for an explicitly configured server adapter.

The server loads a complete directory of pre-hashed credentials and a role
policy. Login names are exact, case-sensitive lookup keys. Authorization uses
the separately assigned account ID, which the adapter must never recycle.
A successful result is handed to a trusted caller. The verified version can be
checked again by a session manager before accepting that result.

A directory transaction must serialize identity and directory changes with
commit, advance its revision on every change, stage changes until normal exit,
and discard them on failure. Readers must expose only committed snapshots.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
import hashlib
from hmac import compare_digest
import secrets
from types import MappingProxyType
from typing import Protocol

from auth_access import AccessContext, AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import (
    Account,
    Operation,
    RolePolicy,
    _allows,
    _valid_account,
    _valid_id,
    _valid_policy,
    can_disable_account,
)


_VERSION = "scrypt-v1"
_SALT_BYTES = 16
_DIGEST_BYTES = 32
_MAX_PASSWORD_BYTES = 1024
_N = 2**15
_R = 8
_P = 3
_MAX_MEMORY = 64 * 1024 * 1024
_STOP_DENIED = "アカウントを安全に停止できません。"


@dataclass(frozen=True)
class PasswordDigest:
    """Versioned verifier material for a trusted credential store."""

    version: str
    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)


@dataclass(frozen=True)
class LoginRecord:
    login_name: str = field(repr=False)
    account: Account
    password: PasswordDigest = field(repr=False)


@dataclass(frozen=True)
class LoginDirectory:
    records: tuple[LoginRecord, ...] = field(repr=False)
    policy: RolePolicy = field(repr=False)
    revision: str


@dataclass(frozen=True)
class VerifiedLogin:
    """Server-only authentication result tied to the observed directory."""

    subject: AuthenticatedSubject
    directory_revision: str
    password: PasswordDigest = field(repr=False)


@dataclass(frozen=True)
class LoginAuthority:
    permissions: PermissionSnapshot
    password: PasswordDigest = field(repr=False)


class LoginDirectoryWrite(Protocol):
    def read(self) -> LoginDirectory: ...

    def replace(self, directory: LoginDirectory) -> None: ...


# This only equalizes the credential work on the no-match path. It is never
# associated with an account and cannot produce a successful authentication.
_DUMMY = PasswordDigest(_VERSION, bytes(_SALT_BYTES), bytes(_DIGEST_BYTES))


def _password_bytes(password: str) -> bytes | None:
    if type(password) is not str or not 1 <= len(password) <= _MAX_PASSWORD_BYTES:
        return None
    try:
        material = password.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return material if len(material) <= _MAX_PASSWORD_BYTES else None


def _valid_login_name(value: str) -> bool:
    return _valid_id(value) and len(value) <= 128 and value.isprintable()


def _valid_digest(value: PasswordDigest) -> bool:
    return (
        type(value) is PasswordDigest
        and type(value.version) is str and value.version == _VERSION
        and type(value.salt) is bytes and len(value.salt) == _SALT_BYTES
        and type(value.digest) is bytes and len(value.digest) == _DIGEST_BYTES
    )


def _derive(material: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(
        material, salt=salt, n=_N, r=_R, p=_P, maxmem=_MAX_MEMORY, dklen=_DIGEST_BYTES,
    )


def hash_password(password: str) -> PasswordDigest:
    """Prepare verifier material without keeping the submitted password."""
    material = _password_bytes(password)
    if material is None:
        raise ValueError("パスワードを安全に処理できません。")
    try:
        salt = secrets.token_bytes(_SALT_BYTES)
        return PasswordDigest(_VERSION, salt, _derive(material, salt))
    except Exception:
        raise ValueError("パスワードを安全に処理できません。") from None


def _validated_directory(value: LoginDirectory) -> LoginDirectory | None:
    if (
        type(value) is not LoginDirectory or not _valid_id(value.revision)
        or type(value.records) is not tuple or not value.records
        or not _valid_policy(value.policy)
    ):
        return None
    policy = MappingProxyType(dict(value.policy))
    if not _valid_policy(policy):
        return None
    login_names = set()
    account_ids = set()
    for record in value.records:
        if (
            type(record) is not LoginRecord or not _valid_login_name(record.login_name)
            or type(record.account) is not Account or not _valid_account(record.account)
            or record.account.role not in policy or not _valid_digest(record.password)
            or record.login_name in login_names or record.account.account_id in account_ids
        ):
            return None
        login_names.add(record.login_name)
        account_ids.add(record.account.account_id)
    if not any(_allows(record.account, policy, Operation.MANAGE_ACCOUNTS) for record in value.records):
        return None
    return LoginDirectory(value.records, policy, value.revision)


def _eligible(record: LoginRecord, policy: RolePolicy) -> bool:
    return record.account.active and any(_allows(record.account, policy, operation) for operation in Operation)


def _by_login(directory: LoginDirectory | None, login_name: str) -> LoginRecord | None:
    if directory is None:
        return None
    return next(
        (record for record in directory.records
         if record.login_name == login_name and _eligible(record, directory.policy)),
        None,
    )


class LocalAuthentication:
    def __init__(
        self,
        read_directory: Callable[[], LoginDirectory | None],
        current_subject: Callable[[], AuthenticatedSubject | None],
        write_transaction: Callable[[], AbstractContextManager[LoginDirectoryWrite]] | None = None,
    ):
        self._read_directory = read_directory
        self._write_transaction = write_transaction
        self.access = AccessControl(current_subject, self.permission_snapshot)

    def _directory(self) -> LoginDirectory | None:
        try:
            return _validated_directory(self._read_directory())
        except Exception:
            return None

    def authenticate(self, login_name: str, password: str) -> AuthenticatedSubject | None:
        result = self.verify_login(login_name, password)
        return result.subject if result is not None else None

    def verify_login(self, login_name: str, password: str) -> VerifiedLogin | None:
        material = _password_bytes(password)
        if not _valid_login_name(login_name) or material is None:
            return None
        try:
            directory = self._directory()
            record = _by_login(directory, login_name)
            verifier = record.password if record is not None else _DUMMY
            matched = compare_digest(_derive(material, verifier.salt), verifier.digest)
            if not matched or record is None:
                return None
            subject = AuthenticatedSubject(record.account.account_id, secrets.token_urlsafe(24))
            latest = self._directory()
            if directory != latest or _by_login(latest, login_name) != record:
                return None
            return VerifiedLogin(subject, latest.revision, record.password)
        except Exception:
            return None

    def permission_snapshot(self, account_id: str) -> PermissionSnapshot | None:
        authority = self.login_authority(account_id)
        return authority.permissions if authority is not None else None

    def login_authority(self, account_id: str) -> LoginAuthority | None:
        if not _valid_id(account_id):
            return None
        directory = self._directory()
        if directory is None:
            return None
        record = next((record for record in directory.records if record.account.account_id == account_id), None)
        if record is None or not _eligible(record, directory.policy):
            return None
        return LoginAuthority(PermissionSnapshot(record.account, directory.policy, directory.revision), record.password)

    def _require_current(self, context: AccessContext) -> None:
        if type(context) is not AccessContext or self.access.current_context() != context:
            raise AccessDenied(_STOP_DENIED)

    def stop_account(self, context: AccessContext, target_account_id: str) -> None:
        """Stop one account only if another effective administrator will remain."""
        if not _valid_id(target_account_id) or self._write_transaction is None:
            raise AccessDenied(_STOP_DENIED)
        self._require_current(context)
        try:
            with self._write_transaction() as transaction:
                directory = _validated_directory(transaction.read())
                if directory is None or directory.revision != context.revision:
                    raise AccessDenied(_STOP_DENIED)
                accounts = tuple(record.account for record in directory.records)
                if not can_disable_account(context.subject.account_id, target_account_id, accounts, directory.policy):
                    raise AccessDenied(_STOP_DENIED)

                records = tuple(
                    replace(record, account=replace(record.account, active=False))
                    if record.account.account_id == target_account_id else record
                    for record in directory.records
                )
                revision = secrets.token_urlsafe(24)
                if revision == directory.revision:
                    raise AccessDenied(_STOP_DENIED)
                updated = replace(directory, records=records, revision=revision)
                self._require_current(context)
                transaction.replace(updated)
                self._require_current(context)
        except AccessDenied:
            raise
        except Exception:
            raise AccessDenied(_STOP_DENIED) from None
