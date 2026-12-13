"""Synthetic-only bridge at the dashboard entry point.

The host test process explicitly installs an in-memory fixture. An environment
flag alone never creates accounts or selects a data directory. Once a script
enters this boundary, the same script path cannot use the legacy branch in
that process, including through another browser session.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
from secrets import token_urlsafe
from threading import RLock
from time import monotonic

import pandas as pd

from auth_access import AccessContext, AccessDenied
from auth_login import LocalAuthentication, LoginDirectory
from auth_permissions import Operation
from auth_sessions import SessionHandle, SessionManager, SessionPolicy
from classroom_access import ClassroomAccess, ClassroomTable


MODE_ENV = "LUMAI_AUTH_05C_01_ISOLATED"
_LATCH = "auth05c_isolated"
_BINDING = "auth05c_binding"
_HANDLE = "auth05c_handle"
_CONTEXT = "auth05c_context"
_NOTICE = "auth05c_notice"
_LOGIN_NAME = "auth05c_login_name"
_PASSWORD = "auth05c_password"
_PAGE = "auth05c_page"
_STUDENT = "auth05c_student"
_PAGES = ("出席", "進捗", "座席", "カレンダー", "確認", "管理")
_TABLES = frozenset({ClassroomTable.STUDENTS, ClassroomTable.ATTENDANCE})
_ANONYMOUS_KEYS = frozenset({_LATCH, _BINDING, _NOTICE, _LOGIN_NAME, _PASSWORD})
_MODE_ERROR = "合成データ専用の認証を開始できません。"
_LOGIN_ERROR = "ログインできません。入力とアカウント状態を確認してください。"
_EXPIRED = "セッションが無効になりました。ログインし直してください。"
_PAGE_DENIED = "この画面は隔離認証に未接続です。"


class SyntheticDashboardRuntime:
    """Hold explicit, synthetic inputs in memory for this path alone."""

    def __init__(
        self,
        directory: LoginDirectory | None,
        policy: SessionPolicy,
        tables: Mapping[ClassroomTable, pd.DataFrame],
        *,
        clock=monotonic,
    ):
        if set(tables) != _TABLES or any(type(frame) is not pd.DataFrame for frame in tables.values()):
            raise ValueError("出席と生徒の合成データが必要です。")
        self._directory = directory
        self._tables = {table: frame.copy(deep=True) for table, frame in tables.items()}
        authentication = LocalAuthentication(lambda: self._directory, lambda: None)
        self.manager = SessionManager(authentication, policy, clock=clock)

    def replace_directory(self, directory: LoginDirectory | None) -> None:
        with self.manager.synchronized():
            self._directory = directory

    def read_table(self, table: ClassroomTable) -> pd.DataFrame:
        if not isinstance(table, ClassroomTable) or table not in _TABLES:
            raise AccessDenied("このデータは合成データ専用の経路に未接続です。")
        return self._tables[table].copy(deep=True)


@dataclass(frozen=True)
class _Binding:
    runtime: SyntheticDashboardRuntime
    identifier: str


_binding: _Binding | None = None
_registry_lock = RLock()
_isolated_scripts: set[Path] = set()


@contextmanager
def use_synthetic_runtime(runtime: SyntheticDashboardRuntime):
    """Install a synthetic fixture from the trusted test process."""
    if type(runtime) is not SyntheticDashboardRuntime:
        raise ValueError(_MODE_ERROR)
    global _binding
    with _registry_lock:
        if _binding is not None:
            raise RuntimeError(_MODE_ERROR)
        _binding = _Binding(runtime, token_urlsafe(24))
    try:
        yield
    finally:
        with _registry_lock:
            _binding = None


def requires_isolated_mode(script: str, mode: str | None, session_latch: object) -> bool:
    path = Path(script).resolve()
    with _registry_lock:
        if mode is not None or session_latch is True or _binding is not None:
            _isolated_scripts.add(path)
        return path in _isolated_scripts


def _installed() -> _Binding | None:
    with _registry_lock:
        return _binding


def _reset(state, binding: _Binding | None = None, notice: str = "") -> None:
    for key in tuple(state):
        del state[key]
    state[_LATCH] = True
    if binding is not None:
        state[_BINDING] = binding.identifier
    if notice:
        state[_NOTICE] = notice


def _reject_mode(st, binding: _Binding | None) -> None:
    state = st.session_state
    if binding is not None and state.get(_BINDING) == binding.identifier:
        binding.runtime.manager.logout(state.get(_HANDLE))
    _reset(state)
    st.error(_MODE_ERROR)


def _authenticate(st, binding: _Binding) -> None:
    state = st.session_state
    if (
        os.environ.get(MODE_ENV) != "synthetic" or _installed() is not binding
        or state.get(_BINDING) != binding.identifier or state.get(_HANDLE) is not None
    ):
        return
    name, password = state.get(_LOGIN_NAME), state.get(_PASSWORD)
    _reset(state, binding)
    if type(name) is str and type(password) is str:
        manager = binding.runtime.manager
        ticket = manager.begin_login(name, password)
        if ticket is not None:
            handle = None
            try:
                handle = manager.issue(ticket)
                context = manager.access(handle).current_context()
            except AccessDenied:
                context = None
            if context is not None:
                state[_HANDLE] = handle
                state[_CONTEXT] = context
                return
            if handle is not None:
                manager.logout(handle)
    state[_NOTICE] = _LOGIN_ERROR


def _leave(st, binding: _Binding, handle: SessionHandle) -> None:
    state = st.session_state
    if _installed() is not binding or state.get(_BINDING) != binding.identifier or state.get(_HANDLE) != handle:
        return
    binding.runtime.manager.logout(handle)
    _reset(state, binding)


def _render_login(st, binding: _Binding) -> None:
    state = st.session_state
    for key in tuple(state):
        if key not in _ANONYMOUS_KEYS:
            del state[key]
    notice = state.pop(_NOTICE, None)
    if notice:
        st.error(notice)
    with st.form("auth05c_login", clear_on_submit=True):
        st.text_input("ログイン名", key=_LOGIN_NAME)
        st.text_input("パスワード", key=_PASSWORD, type="password")
        st.form_submit_button("ログイン", on_click=_authenticate, args=(st, binding))


def _render_attendance(st, access, context: AccessContext, runtime: SyntheticDashboardRuntime) -> None:
    try:
        if access.student_access(context, Operation.READ) is None:
            raise AccessDenied
        classroom = ClassroomAccess(access, runtime.read_table)
        students = classroom.list_rows(context, ClassroomTable.STUDENTS)
        names = dict(zip(students["student_id"], students["display_name"]))
        if not names:
            st.info("表示できる生徒はいません。")
            return

        state = st.session_state
        previous = state.get(_STUDENT)
        if previous is not None and (type(previous) is not str or previous not in names):
            del state[_STUDENT]
        selected = st.selectbox("生徒", tuple(names), index=None, format_func=names.get, key=_STUDENT)
        if selected is not None:
            rows = classroom.read_student(context, ClassroomTable.ATTENDANCE, selected)
            st.dataframe(rows, hide_index=True)
        st.caption("出席の保存・訂正は隔離認証に未接続です。")
    except AccessDenied:
        st.error("出席記録へのアクセスを確認できません。")


def render_isolated_dashboard(st, mode: str | None) -> None:
    binding = _installed()
    if mode != "synthetic" or binding is None:
        _reject_mode(st, binding)
        return

    state = st.session_state
    if state.get(_BINDING) != binding.identifier:
        _reset(state, binding)
    state[_LATCH] = True
    st.title("教室運営ツール")
    st.caption("合成データ専用")

    manager = binding.runtime.manager
    with manager.synchronized():
        handle = state.get(_HANDLE)
        if handle is None:
            _render_login(st, binding)
            return

        access = manager.access(handle)
        context = access.current_context()
        if context is None or type(state.get(_CONTEXT)) is not AccessContext or state[_CONTEXT] != context:
            manager.logout(handle)
            _reset(state, binding, _EXPIRED)
            _render_login(st, binding)
            return

        st.button("ログアウト", on_click=_leave, args=(st, binding, handle))
        st.button("アカウント切替", on_click=_leave, args=(st, binding, handle))
        if _PAGE in state and state[_PAGE] not in _PAGES:
            del state[_PAGE]
        page = st.radio("画面", _PAGES, horizontal=True, key=_PAGE)
        if page == "出席":
            _render_attendance(st, access, context, binding.runtime)
        else:
            st.info(_PAGE_DENIED)
