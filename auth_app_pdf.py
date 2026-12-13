"""PDF publication for the opt-in synthetic dashboard runtime."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea
from achievement_certification import AchievementCertification
from achievement_certification_pdf import certification_pdf_adapter
from achievement_pdf import (
    PdfAccess,
    PdfAdapter,
    PdfDestinationChoice,
    PdfDownload,
    PdfOutputSettings,
    PdfRequest,
    PdfUnavailable,
)
from achievement_pdf_store import LocalPdfStore
from achievement_tech_pdf import make_tech_map_pdf_adapter
from auth_access import AccessContext, AccessDenied
from auth_app_achievement_reads import _roster_ids, _synthetic_certification_status
from auth_permissions import Operation
from auth_sessions import SessionHandle, SessionManager
from learning_access import LearningTable
from tech_map_settings import default_config


_AREAS = {
    "TECH MAP": AchievementArea.TECH_MAP,
    "CERTIFICATION MAP": AchievementArea.CERTIFICATION_MAP,
}
PDF_PAGES = tuple(_AREAS)
_RIGHTS = {
    "issue": (Operation.GENERATE_PDF, Operation.PUBLISH_PDF),
    "update": (Operation.GENERATE_PDF, Operation.UPDATE_PDF),
    "get": (Operation.GET_PDF,),
}
_BROWSE = (Operation.LIST, Operation.READ)
_STATE = "auth05c_pdf_confirmation"
_CHOICE = PdfDestinationChoice("synthetic", "synthetic-1")
_FONT = Path("/Library/Fonts/Arial Unicode.ttf")
_DENIED = "対象生徒のPDF操作を確認できません。"
_STALE = "発行済みの版を確認できません。開き直して確認してください。"


@dataclass(frozen=True)
class PdfConfirmation:
    """The confirmed target and version live in the authorized server session."""

    token: str
    page: str
    action: str
    _request: PdfRequest = field(repr=False)
    _expected_version: str | None = field(repr=False)
    failed: bool = False
    busy: bool = False

    @property
    def student_id(self) -> str:
        return self._request.target.student_id


def _synthetic_tech_status(students: pd.DataFrame, _day) -> pd.DataFrame:
    return pd.DataFrame({"状態": "在籍", "状態確認": ""}, index=students.index)


class SyntheticPdfCoordinator:
    """Bind real PDF adapters to synthetic sources and a private, ephemeral store."""

    def __init__(self, manager: SessionManager, scoped_reader: Callable, *, courses_available: bool = False):
        self._manager = manager
        self._scoped_reader = scoped_reader
        self._courses_available = courses_available
        self._directory = TemporaryDirectory(prefix="lumai-synthetic-pdf-")
        self._store = LocalPdfStore(Path(self._directory.name), serialize=manager.synchronized)

    @staticmethod
    def _permitted(access, context, student_id, operations) -> bool:
        return all(access.permits_students(context, operation, (student_id,)) for operation in operations)

    def operations(
        self, handle: SessionHandle, context: AccessContext, page: str, student_id: str | None,
    ) -> tuple[str, ...]:
        with self._manager.synchronized():
            access = self._manager.access(handle)
            if page not in _AREAS or access.current_context() != context or not self._permitted(
                access, context, student_id, _BROWSE,
            ):
                return ()
            return tuple(
                action for action, rights in _RIGHTS.items() if self._permitted(access, context, student_id, rights)
            )

    def _route(self, handle, context, page, student_id, action, still_active):
        if page not in _AREAS or action not in _RIGHTS or type(context) is not AccessContext:
            raise AccessDenied(_DENIED)
        area = _AREAS[page]
        access = self._manager.access(handle)
        permissions = (*_BROWSE, *_RIGHTS[action])

        def authorize():
            if (
                (still_active is not None and not still_active())
                or access.current_context() != context
                or not self._permitted(access, context, student_id, permissions)
            ):
                raise AccessDenied(_DENIED)

        authorize()
        scoped = self._scoped_reader(access, context, _BROWSE, student_ids=frozenset({student_id}))

        def read_table(table):
            authorize()
            return scoped(table)

        achievement = AchievementAccess(access, read_table, lambda reader, _area: _roster_ids(reader))
        target = achievement.select(context, area, student_id)
        if area is AchievementArea.TECH_MAP:
            def read_courses():
                return read_table(LearningTable.COURSES)

            adapter = make_tech_map_pdf_adapter(
                achievement, default_config, _synthetic_tech_status, font_path=_FONT,
                read_courses=read_courses if self._courses_available else None,
            )
        else:
            certification = AchievementCertification(achievement, _synthetic_certification_status)
            adapter = certification_pdf_adapter(certification, font_path=_FONT)

        def load(source_target):
            with self._manager.synchronized():
                authorize()
                source = adapter.load(source_target)
                authorize()
                return source

        def render(source):
            with self._manager.synchronized():
                authorize()
            return adapter.render(source)

        output = PdfOutputSettings(access, {_CHOICE.destination: self._store}, lambda: _CHOICE)
        return PdfAccess(achievement, {area: PdfAdapter(load, render)}, output), target

    def current(self, handle: SessionHandle) -> PdfConfirmation | None:
        return self._manager.state_get(handle, _STATE)

    def prepare(
        self, handle: SessionHandle, context: AccessContext, page: str, student_id: str,
        action: str, *, still_active: Callable[[], bool] | None = None,
    ) -> PdfConfirmation:
        if action not in ("issue", "update"):
            raise AccessDenied(_DENIED)
        with self._manager.synchronized():
            service, target = self._route(handle, context, page, student_id, action, still_active)
            expected = service.current_publication(target) if action == "update" else None
            if action == "update" and expected is None:
                raise PdfUnavailable(_STALE)
            confirmation = PdfConfirmation(token_urlsafe(24), page, action, service.prepare(target), expected)
            self._manager.state_set(handle, _STATE, confirmation)
            return confirmation

    def discard(self, handle: SessionHandle, token: str) -> None:
        with self._manager.synchronized():
            current = self.current(handle)
            if current is not None and current.token == token:
                self._manager.state_set(handle, _STATE, None)

    def publish(
        self, handle: SessionHandle, token: str, *, retry: bool = False,
        still_active: Callable[[], bool] | None = None,
    ) -> str:
        with self._manager.synchronized():
            current = self.current(handle)
            if current is None or current.token != token or current.busy or current.failed is not retry:
                raise AccessDenied(_DENIED)
            pending = replace(current, busy=True, failed=False)
            self._manager.state_set(handle, _STATE, pending)

        def is_current():
            return (still_active is None or still_active()) and self.current(handle) == pending

        retryable = False
        try:
            request = pending._request
            with self._manager.synchronized():
                service, target = self._route(
                    handle, request.target.context, pending.page, pending.student_id, pending.action, is_current,
                )
                if target != request.target:
                    raise AccessDenied(_DENIED)
            if retry:
                return service.retry(request, pending._expected_version)
            if pending.action == "issue":
                return service.issue(request)
            return service.update(request, pending._expected_version)
        except PdfUnavailable:
            retryable = True
            raise
        finally:
            with self._manager.synchronized():
                try:
                    if self.current(handle) == pending:
                        result = replace(pending, busy=False, failed=True) if retryable else None
                        self._manager.state_set(handle, _STATE, result)
                except AccessDenied:
                    # Logout or expiry already cleared the confirmation.
                    pass

    def get(
        self, handle: SessionHandle, context: AccessContext, page: str, student_id: str,
        *, still_active: Callable[[], bool] | None = None,
    ) -> PdfDownload:
        with self._manager.synchronized():
            service, target = self._route(handle, context, page, student_id, "get", still_active)
            download = service.get(target)
            if still_active is not None and not still_active():
                raise AccessDenied(_DENIED)
            return download
