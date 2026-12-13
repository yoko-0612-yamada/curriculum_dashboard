"""Isolated server-side permission checks for achievement PDFs.

Source adapters, destinations and locks are supplied by the server. A writable
destination must serialize changes to the source, output choice, candidates
and authorization with the commit check and atomic replacement. Neither
document payloads nor renderer outputs cross this boundary before publication.
"""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
import re
from typing import Protocol
from uuid import uuid4

from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from auth_access import AccessContext, AccessControl, AccessDenied
from auth_permissions import Operation, _valid_id


_NAMES = {
    AchievementArea.TECH_MAP: "tech-map.pdf",
    AchievementArea.CERTIFICATION_MAP: "certification-map.pdf",
}
MAX_PDF_BYTES = 32 * 1024 * 1024
_DENIED = "このPDF操作または対象生徒へのアクセス権限を確認できません。"
_UNAVAILABLE = "PDFを安全に取得または保存できません。"
_STALE = "対象の記録・出力先・公開版が変わりました。開き直して確認してください。"


class PdfUnavailable(AccessDenied):
    """The PDF, source or destination could not be confirmed safely."""


@dataclass(frozen=True)
class PdfKey:
    area: AchievementArea
    student_id: str


@dataclass(frozen=True)
class PdfSource:
    key: PdfKey
    revision: str
    document: dict = field(repr=False)


@dataclass(frozen=True)
class PdfAdapter:
    load: Callable[[AchievementTarget], PdfSource]
    render: Callable[[PdfSource], bytes]


@dataclass(frozen=True)
class StoredPdf:
    key: PdfKey
    publication_id: str
    source_revision: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class PdfDownload:
    filename: str
    data: bytes = field(repr=False)


class PdfStore(Protocol):
    def read(self, key: PdfKey) -> StoredPdf | None: ...

    def replace(
        self, record: StoredPdf, expected_publication_id: str | None, verify_commit: Callable[[], None],
    ) -> None: ...


@dataclass(frozen=True)
class PdfDestinationChoice:
    destination: str
    revision: str


class PdfSettingsTransaction(Protocol):
    def read(self) -> PdfDestinationChoice: ...

    def replace(self, destination: str) -> str: ...


@dataclass(frozen=True)
class _DestinationBinding:
    choice: PdfDestinationChoice
    store: PdfStore = field(repr=False, compare=False)


@dataclass(frozen=True)
class PdfRequest:
    """Server-held confirmation of the reviewed source and destination version."""

    target: AchievementTarget
    source_revision: str
    destination: PdfDestinationChoice


def is_pdf_content(data: bytes) -> bool:
    return (
        type(data) is bytes and 0 < len(data) <= MAX_PDF_BYTES
        and data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    )


def valid_pdf_key(key: PdfKey) -> bool:
    return (
        type(key) is PdfKey and isinstance(key.area, AchievementArea)
        and key.area in _NAMES and _valid_id(key.student_id)
    )


def _destination_id(value: str) -> bool:
    return type(value) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value) is not None


class PdfOutputSettings:
    """Manage a shared destination by server-defined alias, never by a supplied path."""

    def __init__(
        self,
        access: AccessControl,
        stores: Mapping[str, PdfStore],
        read_choice: Callable[[], PdfDestinationChoice],
        write_transaction: Callable[[], AbstractContextManager[PdfSettingsTransaction]] | None = None,
    ):
        self._access = access
        self._stores = dict(stores)
        self._read_choice = read_choice
        self._write_transaction = write_transaction

    def _require(self, context: AccessContext, operation: Operation) -> None:
        for permission in (Operation.MANAGE_PDF_OUTPUT, operation):
            scope = self._access.student_access(context, permission)
            if scope is None or not scope.all_students:
                raise AccessDenied(_DENIED)

    def _binding(self, reader: Callable[[], PdfDestinationChoice]) -> _DestinationBinding:
        try:
            choice = reader()
            if (
                type(choice) is not PdfDestinationChoice
                or not _destination_id(choice.destination) or not _valid_id(choice.revision)
            ):
                raise ValueError("Invalid PDF destination")
            store = self._stores[choice.destination]
            return _DestinationBinding(choice, store)
        except Exception:
            raise PdfUnavailable(_UNAVAILABLE) from None

    def read(self, context: AccessContext) -> PdfDestinationChoice:
        self._require(context, Operation.READ)
        value = self._binding(self._read_choice).choice
        self._require(context, Operation.READ)
        return value

    def change(
        self, context: AccessContext, expected_revision: str, destination: str,
    ) -> PdfDestinationChoice:
        self._require(context, Operation.SAVE)
        if (
            not _destination_id(destination) or destination not in self._stores
            or not _valid_id(expected_revision) or self._write_transaction is None
        ):
            raise PdfUnavailable(_UNAVAILABLE)
        try:
            with self._write_transaction() as transaction:
                current = self._binding(transaction.read).choice
                if current.revision != expected_revision:
                    raise PdfUnavailable(_STALE)
                if current.destination != destination:
                    self._require(context, Operation.SAVE)
                    revision = transaction.replace(destination)
                    if not _valid_id(revision) or revision == expected_revision:
                        raise PdfUnavailable(_UNAVAILABLE)
                    current = PdfDestinationChoice(destination, revision)
                self._require(context, Operation.SAVE)
        except AccessDenied:
            raise
        except Exception:
            raise PdfUnavailable(_UNAVAILABLE) from None
        return current

    def _for_publication(self) -> _DestinationBinding:
        return self._binding(self._read_choice)


class PdfAccess:
    def __init__(
        self,
        achievement: AchievementAccess,
        adapters: Mapping[AchievementArea, PdfAdapter],
        output: PdfOutputSettings,
    ):
        self._achievement = achievement
        self._adapters = dict(adapters)
        self._output = output

    @staticmethod
    def _key(target: AchievementTarget) -> PdfKey:
        if type(target) is not AchievementTarget:
            raise AccessDenied(_DENIED)
        key = PdfKey(target.area, target.student_id)
        if not valid_pdf_key(key):
            raise AccessDenied(_DENIED)
        return key

    def _require(self, target: AchievementTarget, *operations: Operation) -> None:
        for operation in operations:
            self._achievement.require_operation(target, operation)

    def _source(self, target: AchievementTarget, key: PdfKey) -> PdfSource:
        try:
            source = self._adapters[key.area].load(target)
            if type(source) is not PdfSource or not valid_pdf_key(source.key) or source.key != key or not _valid_id(source.revision):
                raise ValueError("Cannot bind PDF source to the requested student")
            return source
        except AccessDenied:
            raise
        except Exception:
            raise PdfUnavailable(_UNAVAILABLE) from None

    @staticmethod
    def _lookup(binding: _DestinationBinding, key: PdfKey) -> StoredPdf | None:
        try:
            record = binding.store.read(key)
            if record is None:
                return None
            if (
                type(record) is not StoredPdf or record.key != key
                or not _valid_id(record.publication_id) or not _valid_id(record.source_revision)
                or not is_pdf_content(record.data)
            ):
                raise ValueError("Invalid PDF binding")
            return record
        except AccessDenied:
            raise
        except Exception:
            raise PdfUnavailable(_UNAVAILABLE) from None

    def _confirm_destination(self, original: _DestinationBinding) -> None:
        current = self._output._for_publication()
        if current.choice != original.choice or current.store is not original.store:
            raise PdfUnavailable(_STALE)

    def prepare(self, target: AchievementTarget) -> PdfRequest:
        """Return a confirmation handle, without generating or remembering output bytes."""
        key = self._key(target)
        self._require(target, Operation.READ)
        binding = self._output._for_publication()
        source = self._source(target, key)
        self._confirm_destination(binding)
        self._require(target, Operation.READ)
        return PdfRequest(target, source.revision, binding.choice)

    def issue(self, request: PdfRequest) -> str:
        return self._publish(request, Operation.PUBLISH_PDF, None)

    def update(self, request: PdfRequest, expected_publication_id: str) -> str:
        if not _valid_id(expected_publication_id):
            raise PdfUnavailable(_STALE)
        return self._publish(request, Operation.UPDATE_PDF, expected_publication_id)

    def retry(self, request: PdfRequest, expected_publication_id: str | None) -> str:
        """Retry the same transition and permissions; an ambiguous commit never overwrites."""
        if expected_publication_id is None:
            return self.issue(request)
        return self.update(request, expected_publication_id)

    def current_publication(self, target: AchievementTarget) -> str | None:
        """Fetch the version needed to confirm an update without returning PDF bytes."""
        key = self._key(target)
        self._require(target, Operation.READ, Operation.UPDATE_PDF)
        binding = self._output._for_publication()
        previous = self._lookup(binding, key)
        self._confirm_destination(binding)
        self._require(target, Operation.READ, Operation.UPDATE_PDF)
        return previous.publication_id if previous else None

    def _publish(self, request: PdfRequest, operation: Operation, expected_publication_id: str | None) -> str:
        if (
            type(request) is not PdfRequest or type(request.destination) is not PdfDestinationChoice
            or not _valid_id(request.source_revision)
        ):
            raise AccessDenied(_DENIED)
        target = request.target
        key = self._key(target)
        required = (Operation.READ, Operation.GENERATE_PDF, operation)
        self._require(target, *required)
        binding = self._output._for_publication()
        if binding.choice != request.destination:
            raise PdfUnavailable(_STALE)
        previous = self._lookup(binding, key)
        if (previous.publication_id if previous else None) != expected_publication_id:
            raise PdfUnavailable(_STALE)

        def verify_source():
            self._require(target, *required)
            self._confirm_destination(binding)
            source = self._source(target, key)
            if source.revision != request.source_revision:
                raise PdfUnavailable(_STALE)
            self._confirm_destination(binding)
            self._require(target, *required)
            return source

        def verify_commit():
            verify_source()

        try:
            source = verify_source()
            data = self._adapters[key.area].render(source)
            if not is_pdf_content(data):
                raise PdfUnavailable(_UNAVAILABLE)
            record = StoredPdf(key, uuid4().hex, request.source_revision, data)
            # The store invokes this check after staging and immediately before
            # commit under the same synchronization as authority/source updates.
            binding.store.replace(record, expected_publication_id, verify_commit)
        except AccessDenied:
            raise
        except Exception:
            raise PdfUnavailable(_UNAVAILABLE) from None
        return record.publication_id

    def get(self, target: AchievementTarget) -> PdfDownload:
        key = self._key(target)
        required = (Operation.READ, Operation.GET_PDF)
        self._require(target, *required)
        binding = self._output._for_publication()
        record = self._lookup(binding, key)
        if record is None:
            raise PdfUnavailable(_UNAVAILABLE)
        if self._lookup(binding, key) != record:
            raise PdfUnavailable(_STALE)
        if record.source_revision != self._source(target, key).revision:
            raise PdfUnavailable(_UNAVAILABLE)
        self._confirm_destination(binding)
        self._require(target, *required)
        return PdfDownload(_NAMES[key.area], record.data)
