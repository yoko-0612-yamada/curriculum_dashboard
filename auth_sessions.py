"""Isolated server-side login handoff and session state.

The session manager, directory writer, and protected data adapters must share
the synchronization boundary. The local lock coordinates one process only.
Live cookie handling, cross-process storage, and existing UI state are outside
this module. All lifetimes and concurrency limits are supplied by the caller.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import isfinite
import secrets
from threading import RLock
from time import monotonic
from typing import TypeVar

from auth_access import AccessControl, AccessDenied, AuthenticatedSubject
from auth_login import LocalAuthentication, VerifiedLogin
from auth_permissions import _valid_id


_DENIED = "有効なログイン状態を確認できません。"
Result = TypeVar("Result")


@dataclass(frozen=True)
class SessionPolicy:
    login_timeout: float
    idle_timeout: float
    absolute_timeout: float
    max_sessions_per_account: int

    def __post_init__(self):
        durations = (self.login_timeout, self.idle_timeout, self.absolute_timeout)
        if (
            any(type(value) not in (int, float) or not isfinite(value) or value <= 0 for value in durations)
            or type(self.max_sessions_per_account) is not int or self.max_sessions_per_account < 1
        ):
            raise ValueError("有効なセッション設定が必要です。")


@dataclass(frozen=True)
class LoginTicket:
    """Opaque, single-use reference to a verified login, kept on the server."""

    token: str = field(repr=False)


@dataclass(frozen=True)
class SessionHandle:
    """Opaque session identifier. Its value must stay out of logs."""

    token: str = field(repr=False)


@dataclass(frozen=True)
class _PendingLogin:
    login: VerifiedLogin
    deadline: float
    replacing: SessionHandle | None


@dataclass
class _Session:
    login: VerifiedLogin
    started_at: float
    idle_deadline: float
    state: dict[str, object] = field(default_factory=dict, repr=False)


class SessionManager:
    def __init__(
        self,
        authentication: LocalAuthentication,
        policy: SessionPolicy,
        *,
        clock: Callable[[], float] = monotonic,
    ):
        if type(policy) is not SessionPolicy or not callable(clock):
            raise ValueError("有効なセッション設定が必要です。")
        self._authentication = authentication
        self._policy = policy
        self._clock = clock
        self._last_time = None
        self._lock = RLock()
        self._tickets: dict[LoginTicket, _PendingLogin] = {}
        self._sessions: dict[SessionHandle, _Session] = {}

    @contextmanager
    def synchronized(self):
        """Use for the trusted directory writer and protected commit adapters."""
        with self._lock:
            yield

    def _now(self) -> float:
        try:
            value = self._clock()
            if (
                type(value) not in (int, float) or not isfinite(value)
                or (self._last_time is not None and value < self._last_time)
            ):
                raise ValueError
        except Exception:
            raise AccessDenied(_DENIED) from None
        self._last_time = value
        return value

    def _matches_authority(self, login: VerifiedLogin) -> bool:
        authority = self._authentication.login_authority(login.subject.account_id)
        return (
            authority is not None and authority.permissions.revision == login.directory_revision
            and authority.password == login.password
        )

    def _discard(self, handle: SessionHandle) -> None:
        session = self._sessions.pop(handle, None)
        if session is not None:
            session.state.clear()
        for ticket, pending in tuple(self._tickets.items()):
            if pending.replacing == handle:
                del self._tickets[ticket]

    def _active(self, handle: SessionHandle, now: float) -> _Session | None:
        if type(handle) is not SessionHandle or not _valid_id(handle.token):
            return None
        session = self._sessions.get(handle)
        if session is None:
            return None
        deadline = min(session.idle_deadline, session.started_at + self._policy.absolute_timeout)
        if now >= deadline or not self._matches_authority(session.login) or self._now() >= deadline:
            self._discard(handle)
            return None
        return session

    def _require_active(self, handle: SessionHandle) -> _Session:
        session = self._active(handle, self._now())
        if session is None:
            raise AccessDenied(_DENIED)
        return session

    def _prune(self, now: float) -> None:
        for ticket, pending in tuple(self._tickets.items()):
            if now >= pending.deadline:
                del self._tickets[ticket]
        for handle in tuple(self._sessions):
            self._active(handle, now)

    def _new_session(self, login: VerifiedLogin, now: float, *, started_at: float) -> SessionHandle:
        handle = SessionHandle(secrets.token_urlsafe(32))
        idle_deadline = now + self._policy.idle_timeout
        absolute_deadline = started_at + self._policy.absolute_timeout
        if (
            handle in self._sessions or not all(map(isfinite, (idle_deadline, absolute_deadline)))
            or min(idle_deadline, absolute_deadline) <= now
        ):
            raise AccessDenied(_DENIED)
        self._sessions[handle] = _Session(login, started_at, idle_deadline)
        return handle

    def begin_login(
        self, login_name: str, password: str, *, replacing: SessionHandle | None = None,
    ) -> LoginTicket | None:
        """Verify credentials once before allocating an expiring server-only ticket."""
        login = self._authentication.verify_login(login_name, password)
        if login is None:
            return None
        try:
            with self._lock:
                now = self._now()
                self._prune(now)
                if replacing is not None and self._active(replacing, now) is None:
                    return None
                if not self._matches_authority(login):
                    return None
                ticket = LoginTicket(secrets.token_urlsafe(32))
                deadline = now + self._policy.login_timeout
                if ticket in self._tickets or not isfinite(deadline) or self._now() >= deadline:
                    return None
                self._tickets[ticket] = _PendingLogin(login, deadline, replacing)
                return ticket
        except (AccessDenied, OSError):
            return None

    def issue(self, ticket: LoginTicket) -> SessionHandle:
        """Consume a ticket and check the same credentials and directory at issuance."""
        if type(ticket) is not LoginTicket or not _valid_id(ticket.token):
            raise AccessDenied(_DENIED)
        with self._lock:
            now = self._now()
            pending = self._tickets.pop(ticket, None)
            if pending is None or now >= pending.deadline:
                raise AccessDenied(_DENIED)
            self._prune(now)
            previous = pending.replacing
            if previous is not None and self._active(previous, now) is None:
                raise AccessDenied(_DENIED)
            account_id = pending.login.subject.account_id
            count = sum(
                handle != previous and record.login.subject.account_id == account_id
                for handle, record in self._sessions.items()
            )
            if count >= self._policy.max_sessions_per_account or not self._matches_authority(pending.login):
                raise AccessDenied(_DENIED)
            now = self._now()
            if now >= pending.deadline or (previous is not None and self._active(previous, now) is None):
                raise AccessDenied(_DENIED)
            handle = self._new_session(pending.login, now, started_at=now)
            if previous is not None:
                self._discard(previous)
            return handle

    def resolve(self, handle: SessionHandle) -> AuthenticatedSubject | None:
        with self._lock:
            try:
                session = self._active(handle, self._now())
                return session.login.subject if session is not None else None
            except AccessDenied:
                return None

    def renew(self, handle: SessionHandle) -> SessionHandle:
        """Rotate the identifier and subject generation within the original lifetime."""
        with self._lock:
            now = self._now()
            session = self._active(handle, now)
            if session is None:
                raise AccessDenied(_DENIED)
            subject = replace(session.login.subject, session_generation=secrets.token_urlsafe(24))
            login = replace(session.login, subject=subject)
            now = self._now()
            if now >= min(session.idle_deadline, session.started_at + self._policy.absolute_timeout):
                self._discard(handle)
                raise AccessDenied(_DENIED)
            renewed = self._new_session(login, now, started_at=session.started_at)
            self._discard(handle)
            return renewed

    def logout(self, handle: SessionHandle) -> None:
        if type(handle) is SessionHandle and _valid_id(handle.token):
            with self._lock:
                self._discard(handle)

    def access(self, handle: SessionHandle) -> AccessControl:
        return AccessControl(lambda: self.resolve(handle), self._authentication.permission_snapshot)

    @contextmanager
    def transaction(
        self, handle: SessionHandle, factory: Callable[[], AbstractContextManager[Result]],
    ):
        """Leave a trusted staging transaction normally only for the same live session."""
        if not callable(factory):
            raise AccessDenied(_DENIED)
        with self._lock:
            original = self._require_active(handle)
            with factory() as transaction:
                yield transaction
                if self._require_active(handle) is not original:
                    raise AccessDenied(_DENIED)

    def state_get(self, handle: SessionHandle, key: str) -> object:
        """Read only the live handle's isolated server state."""
        if not _valid_id(key):
            raise AccessDenied(_DENIED)
        with self._lock:
            session = self._require_active(handle)
            value = deepcopy(session.state.get(key))
            if self._require_active(handle) is not session:
                raise AccessDenied(_DENIED)
            return value

    def state_set(self, handle: SessionHandle, key: str, value: object) -> None:
        if not _valid_id(key):
            raise AccessDenied(_DENIED)
        with self._lock:
            session = self._require_active(handle)
            copied = deepcopy(value)
            if self._require_active(handle) is not session:
                raise AccessDenied(_DENIED)
            session.state[key] = copied
