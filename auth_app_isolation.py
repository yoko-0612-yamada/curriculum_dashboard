"""Synthetic-only bridge at the dashboard entry point.

The host test process explicitly installs an in-memory fixture. An environment
flag alone never creates accounts or selects a data directory. Once a script
enters this boundary, the same script path cannot use the legacy branch in
that process, including through another browser session.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from enum import Enum
import os
from pathlib import Path
from secrets import token_urlsafe
from threading import RLock
from time import monotonic

import pandas as pd

from auth_access import AccessContext, AccessControl, AccessDenied, StudentAccess
from auth_app_achievement_reads import ACHIEVEMENT_PAGES, ACHIEVEMENT_READ_TABLES, achievement_candidates, achievement_view
from auth_app_achievement_writes import ACHIEVEMENT_WRITE_ACTIONS, ACHIEVEMENT_WRITE_TABLES
from auth_app_classroom_reads import CLASSROOM_VIEW_TABLES, classroom_view
from auth_app_classroom_writes import CLASSROOM_WRITE_ACTIONS, CLASSROOM_WRITE_TABLES
from auth_app_learning_reads import LEARNING_CONFIRMATION_VIEWS, LEARNING_READ_TABLES, learning_confirmation, learning_view
from auth_app_learning_writes import LEARNING_WRITE_ACTIONS, LEARNING_WRITE_SOURCE_TABLES, LEARNING_WRITE_TABLES
from auth_app_pdf import SyntheticPdfCoordinator
from auth_app_pdf_ui import render_pdf_panel
from auth_app_write_ui import render_write_forms
from auth_app_writes import SyntheticWriteCoordinator
from auth_login import LocalAuthentication, LoginDirectory
from auth_permissions import Operation
from auth_sessions import SessionHandle, SessionManager, SessionPolicy
from classroom_access import ClassroomAccess, ClassroomTable
from learning_access import LearningTable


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
_QUERY = "auth05c_query"
_CONFIRMATION_VIEW = "auth05c_confirmation_view"
_CLASSROOM_PAGES = ("座席", "カレンダー", "振替")
_LEARNING_PAGES = {"進捗": "カリキュラム", "検定": "検定"}
_PAGES = ("出席", "進捗", "座席", "カレンダー", "確認", "振替", "検定", *ACHIEVEMENT_PAGES, "管理")
_BASE_TABLES = frozenset({ClassroomTable.STUDENTS, ClassroomTable.ATTENDANCE})
_READ_TABLES = _BASE_TABLES | CLASSROOM_VIEW_TABLES | LEARNING_READ_TABLES | ACHIEVEMENT_READ_TABLES
_WRITE_TABLES = CLASSROOM_WRITE_TABLES | LEARNING_WRITE_TABLES | ACHIEVEMENT_WRITE_TABLES | LEARNING_WRITE_SOURCE_TABLES
_TABLES = (_READ_TABLES | _WRITE_TABLES) - {LearningTable.STUDENTS}
_WRITE_ACTIONS = (*CLASSROOM_WRITE_ACTIONS, *LEARNING_WRITE_ACTIONS, *ACHIEVEMENT_WRITE_ACTIONS)
_MIXED_TABLES = {LearningTable.CURRICULUM_TASKS, LearningTable.EXAM_TASKS}
_VIEW_PERMISSIONS = (Operation.LIST, Operation.READ)
_READ_OPERATIONS = {*_VIEW_PERMISSIONS, Operation.AGGREGATE}
_ATTENDANCE_KINDS = {
    "lesson", "授業", "出席", "self", "selfstudy", "自習", "absence", "欠席", "cancel", "キャンセル",
}
_ANONYMOUS_KEYS = frozenset({_LATCH, _BINDING, _NOTICE, _LOGIN_NAME, _PASSWORD})
_MODE_ERROR = "合成データ専用の認証を開始できません。"
_LOGIN_ERROR = "ログインできません。入力とアカウント状態を確認してください。"
_EXPIRED = "セッションが無効になりました。ログインし直してください。"
_PAGE_DENIED = "この画面は隔離認証に未接続です。"
_READ_DENIED = "許可されたデータを安全に確認できません。"


class SyntheticDashboardRuntime:
    """Hold explicit, synthetic inputs in memory for this path alone."""

    def __init__(
        self,
        directory: LoginDirectory | None,
        policy: SessionPolicy,
        tables: Mapping[Enum, pd.DataFrame],
        *,
        clock=monotonic,
        enable_writes: bool = False,
        enable_pdfs: bool = False,
    ):
        if not _BASE_TABLES <= set(tables) <= _TABLES or any(type(frame) is not pd.DataFrame for frame in tables.values()):
            raise ValueError("出席と生徒の合成データが必要です。")
        self._directory = directory
        self._tables = {table: frame.copy(deep=True) for table, frame in tables.items()}
        authentication = LocalAuthentication(lambda: self._directory, lambda: None)
        self.manager = SessionManager(authentication, policy, clock=clock)
        self.writer = SyntheticWriteCoordinator(
            self.manager, self._tables, self.scoped_reader, _WRITE_ACTIONS, enabled=enable_writes,
        )
        self.pdf = (
            SyntheticPdfCoordinator(
                self.manager, self.scoped_reader, courses_available=LearningTable.COURSES in self._tables,
            )
            if enable_pdfs is True else None
        )

    def replace_directory(self, directory: LoginDirectory | None) -> None:
        with self.manager.synchronized():
            self._directory = directory

    def read_table(
        self, table: Enum, *, scopes: tuple[StudentAccess, ...],
        student_ids: frozenset[str] | None = None, shared_only: bool = False,
    ) -> pd.DataFrame:
        # Use one authoritative roster for all features and filter at the source adapter.
        storage_key = ClassroomTable.STUDENTS if table is LearningTable.STUDENTS else table
        rows = self._tables.get(storage_key)
        if table not in _READ_TABLES or not scopes or rows is None or not rows.columns.is_unique:
            raise AccessDenied(_READ_DENIED)
        if table is LearningTable.COURSES:
            return rows.copy(deep=True).reset_index(drop=True)
        if "student_id" not in rows:
            raise AccessDenied(_READ_DENIED)

        def includes(value):
            if type(value) is not str or value == "__RESERVED__":
                return False
            if value == "" and table in _MIXED_TABLES:
                return True
            return (
                not shared_only and (student_ids is None or value in student_ids)
                and all(scope.includes(value) for scope in scopes)
            )

        allowed = rows["student_id"].map(includes).astype(bool)
        return rows.loc[allowed].copy(deep=True).reset_index(drop=True)

    def scoped_reader(
        self, access: AccessControl, context: AccessContext, operations: tuple[Operation, ...],
        *, student_ids: frozenset[str] | None = None, shared_only: bool = False,
    ):
        if not operations or not set(operations) <= _READ_OPERATIONS:
            raise AccessDenied(_READ_DENIED)

        def read(table: Enum) -> pd.DataFrame:
            scopes = tuple(access.student_access(context, operation) for operation in operations)
            if any(scope is None for scope in scopes):
                raise AccessDenied(_READ_DENIED)
            if student_ids and any(not scope.includes(student_id) for scope in scopes for student_id in student_ids):
                raise AccessDenied(_READ_DENIED)
            return self.read_table(table, scopes=scopes, student_ids=student_ids, shared_only=shared_only)

        return read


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


def _choose_student(st, names: dict[str, str]) -> str | None:
    state = st.session_state
    previous = state.get(_STUDENT)
    if previous is not None and (type(previous) is not str or previous not in names):
        del state[_STUDENT]
    if not names:
        st.info("表示できる生徒はいません。")
        return None
    return st.selectbox("生徒", tuple(names), index=None, format_func=names.get, key=_STUDENT)


def _student_names(access, context, read_table) -> dict[str, str]:
    students = ClassroomAccess(access, read_table).list_rows(context, ClassroomTable.STUDENTS)
    return dict(zip(students["student_id"], students["display_name"]))


def _attendance_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return ""
    return value if parsed.isoformat() == value else ""


def _read_attendance(st, access, context, runtime, read_table) -> None:
    selected = _choose_student(st, _student_names(access, context, read_table))
    if selected is not None:
        exact_reader = runtime.scoped_reader(access, context, _VIEW_PERMISSIONS, student_ids=frozenset({selected}))
        rows = ClassroomAccess(access, exact_reader).read_student(context, ClassroomTable.ATTENDANCE, selected)
        rows["date"] = rows["date"].map(_attendance_date)
        rows["kind"] = rows["kind"].where(rows["kind"].isin(_ATTENDANCE_KINDS), "")
        st.dataframe(rows, hide_index=True)


def _read_confirmation(st, access, context, runtime, read_table) -> None:
    view = st.radio("確認する記録", ("生徒・出席", *LEARNING_CONFIRMATION_VIEWS), key=_CONFIRMATION_VIEW)
    query = st.text_input("生徒を検索", key=_QUERY)
    students = ClassroomAccess(access, read_table).search_students(context, query)
    matched = frozenset(students["student_id"])
    aggregate_scope = access.student_access(context, Operation.AGGREGATE)
    may_count = aggregate_scope is not None and all(aggregate_scope.includes(sid) for sid in matched)
    if view in LEARNING_CONFIRMATION_VIEWS:
        rows = None
        if matched:
            matched_reader = runtime.scoped_reader(access, context, _VIEW_PERMISSIONS, student_ids=matched)
            rows = learning_confirmation(access, context, matched_reader, view, tuple(sorted(matched)))
        if may_count:
            st.metric("検索範囲の生徒数", len(matched))
            st.metric(f"検索範囲の{view}記録数", len(rows) if rows is not None else 0)
        if rows is None:
            st.info("表示できる記録はありません。")
        else:
            st.dataframe(rows, hide_index=True)
        return

    if may_count:
        count_reader = runtime.scoped_reader(
            access, context, (*_VIEW_PERMISSIONS, Operation.AGGREGATE), student_ids=matched,
        )
        attendance_count = ClassroomAccess(access, count_reader).count_rows(
            context, ClassroomTable.ATTENDANCE,
        ) if matched else 0
        st.metric("検索範囲の生徒数", len(matched))
        st.metric("検索範囲の出席記録数", attendance_count)
    st.dataframe(students, hide_index=True)


def _show_tables(st, tables: dict[str, pd.DataFrame]) -> None:
    for label, rows in tables.items():
        st.subheader(label)
        st.dataframe(rows, hide_index=True)


def _render_reads(st, access, context, runtime, page: str) -> str | None:
    if page == "管理":
        st.info(_PAGE_DENIED)
        return None
    if runtime.pdf is None:
        if runtime.writer.enabled:
            st.caption("合成データで接続した操作を「記録操作」から行えます。PDF出力と自動同期は未接続です。")
        else:
            st.caption("保存・訂正・取消・削除・PDF出力などは隔離認証に未接続です。")
    read_table = runtime.scoped_reader(access, context, _VIEW_PERMISSIONS)
    try:
        if page == "出席":
            _read_attendance(st, access, context, runtime, read_table)
        elif page == "確認":
            _read_confirmation(st, access, context, runtime, read_table)
        elif page in _CLASSROOM_PAGES:
            _show_tables(st, classroom_view(access, context, read_table, page))
        elif page in _LEARNING_PAGES:
            selected = None
            if access.student_access(context, Operation.READ) is not None:
                selected = _choose_student(st, _student_names(access, context, read_table))
            learning_reader = (
                runtime.scoped_reader(access, context, _VIEW_PERMISSIONS, student_ids=frozenset({selected}))
                if selected is not None
                else runtime.scoped_reader(access, context, (Operation.LIST,), shared_only=True)
            )
            _show_tables(st, learning_view(access, context, learning_reader, _LEARNING_PAGES[page], selected))
        elif page in ACHIEVEMENT_PAGES:
            candidates = achievement_candidates(access, context, read_table, page)
            selected = _choose_student(st, {candidate.student_id: candidate.display_name for candidate in candidates})
            if selected is not None:
                exact_reader = runtime.scoped_reader(
                    access, context, _VIEW_PERMISSIONS, student_ids=frozenset({selected}),
                )
                _show_tables(st, achievement_view(access, context, exact_reader, page, selected))
                return selected
    except AccessDenied:
        st.error(_READ_DENIED)
    return None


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
        runtime = binding.runtime
        selected = _render_reads(st, access, context, runtime, page)

        def still_active():
            return (
                _installed() is binding and os.environ.get(MODE_ENV) == "synthetic"
                and state.get(_HANDLE) == handle and state.get(_CONTEXT) == context and state.get(_PAGE) == page
            )

        if runtime.writer.enabled:
            reader = runtime.scoped_reader(access, context, _VIEW_PERMISSIONS)
            try:
                render_write_forms(
                    st, runtime.writer, access, handle, context, page,
                    lambda: _student_names(access, context, reader), still_active,
                )
            except AccessDenied:
                st.error(_READ_DENIED)
        if runtime.pdf is not None:
            try:
                render_pdf_panel(
                    st, runtime.pdf, handle, context, page, selected,
                    lambda: still_active() and state.get(_STUDENT) == selected,
                )
            except AccessDenied:
                st.error(_READ_DENIED)
