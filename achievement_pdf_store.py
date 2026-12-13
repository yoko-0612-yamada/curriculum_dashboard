"""Local storage for PDF publications in an explicitly provided private directory.

The trusted caller supplies a serializer shared by publication, authority and
source changes, and allocates publication IDs that are never reused. This POSIX
adapter uses a single atomic replacement. It does not discover prior exports
or configure a directory. A publication is committed once replacement succeeds.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from achievement_pdf import MAX_PDF_BYTES, PdfKey, PdfUnavailable, StoredPdf, is_pdf_content, valid_pdf_key
from auth_access import AccessDenied
from auth_permissions import _valid_id


_MAGIC = b"LUMAI-AUTHORIZED-PDF/1\n"
_HEADER_LIMIT = 16 * 1024
_HEADER_FIELDS = {"area", "student_id", "publication_id", "source_revision", "digest"}
_UNAVAILABLE = "PDFの保存内容または現在の版を安全に確認できません。"


def _key_name(key):
    if not valid_pdf_key(key):
        raise PdfUnavailable(_UNAVAILABLE)
    identity = json.dumps([key.area.value, key.student_id], separators=(",", ":")).encode("ascii")
    return sha256(identity).hexdigest() + ".publication"


def _header_bytes(metadata):
    return json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def _encode(record):
    if (
        type(record) is not StoredPdf
        or not _valid_id(record.publication_id)
        or not _valid_id(record.source_revision)
        or not is_pdf_content(record.data)
    ):
        raise PdfUnavailable(_UNAVAILABLE)
    name = _key_name(record.key)
    header = _header_bytes({
        "area": record.key.area.value,
        "student_id": record.key.student_id,
        "publication_id": record.publication_id,
        "source_revision": record.source_revision,
        "digest": sha256(record.data).hexdigest(),
    })
    if len(header) > _HEADER_LIMIT:
        raise PdfUnavailable(_UNAVAILABLE)
    return name, _MAGIC + header


def _private_directory(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PdfUnavailable(_UNAVAILABLE)
    return info.st_dev, info.st_ino


def _read(fd, filename, key):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        file_fd = os.open(filename, flags, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(file_fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1
            or info.st_size > len(_MAGIC) + _HEADER_LIMIT + MAX_PDF_BYTES
            or stream.readline(len(_MAGIC) + 1) != _MAGIC
        ):
            raise PdfUnavailable(_UNAVAILABLE)
        header = stream.readline(_HEADER_LIMIT + 1)
        if len(header) > _HEADER_LIMIT or not header.endswith(b"\n"):
            raise PdfUnavailable(_UNAVAILABLE)
        metadata = json.loads(header)
        if (
            type(metadata) is not dict or set(metadata) != _HEADER_FIELDS
            or _header_bytes(metadata) != header
            or metadata["area"] != key.area.value or metadata["student_id"] != key.student_id
            or not _valid_id(metadata["publication_id"]) or not _valid_id(metadata["source_revision"])
        ):
            raise PdfUnavailable(_UNAVAILABLE)
        data = stream.read(MAX_PDF_BYTES + 1)
    if not is_pdf_content(data) or sha256(data).hexdigest() != metadata["digest"]:
        raise PdfUnavailable(_UNAVAILABLE)
    return StoredPdf(key, metadata["publication_id"], metadata["source_revision"], data)


def _remove_staging(fd, filename):
    try:
        os.unlink(filename, dir_fd=fd)
    except OSError:
        # Cleanup failure must not replace the original error.
        pass


def _stage(fd, header, data):
    name = f".pdf-{uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    file_fd = os.open(name, flags, 0o600, dir_fd=fd)
    try:
        with os.fdopen(file_fd, "wb") as stream:
            stream.write(header)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        _remove_staging(fd, name)
        raise
    return name


class LocalPdfStore:
    """Publish under a trusted serializer and retrieve only exact-key records."""

    def __init__(self, root: Path, serialize: Callable[[], AbstractContextManager] | None = None):
        try:
            path = Path(root)
            if not path.is_absolute() or path.is_symlink():
                raise PdfUnavailable(_UNAVAILABLE)
            self._root = path.resolve(strict=True)
            self._root_identity = _private_directory(self._root)
        except (OSError, TypeError, ValueError, NotImplementedError):
            raise PdfUnavailable(_UNAVAILABLE) from None
        self._serialize = serialize

    @contextmanager
    def _directory(self):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self._root, flags)
        try:
            info = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino) != self._root_identity
                or info.st_uid != os.geteuid() or info.st_mode & 0o077
            ):
                raise PdfUnavailable(_UNAVAILABLE)
            yield fd
        finally:
            os.close(fd)

    def read(self, key: PdfKey) -> StoredPdf | None:
        name = _key_name(key)
        try:
            with self._directory() as fd:
                return _read(fd, name, key)
        except (OSError, TypeError, ValueError, NotImplementedError):
            raise PdfUnavailable(_UNAVAILABLE) from None

    def replace(
        self,
        record: StoredPdf,
        expected_publication_id: str | None,
        verify_commit: Callable[[], None],
    ) -> None:
        if not callable(self._serialize) or not callable(verify_commit):
            raise PdfUnavailable(_UNAVAILABLE)
        name, header = _encode(record)
        if (
            (expected_publication_id is not None and not _valid_id(expected_publication_id))
            or expected_publication_id == record.publication_id
        ):
            raise PdfUnavailable(_UNAVAILABLE)
        committed = False
        try:
            with self._directory() as fd:
                staging = _stage(fd, header, record.data)
                try:
                    if _read(fd, staging, record.key) != record:
                        raise PdfUnavailable(_UNAVAILABLE)
                    with self._serialize():
                        current = _read(fd, name, record.key)
                        current_id = None if current is None else current.publication_id
                        if current_id != expected_publication_id:
                            raise PdfUnavailable(_UNAVAILABLE)
                        if verify_commit() is not None:
                            raise PdfUnavailable(_UNAVAILABLE)
                        os.replace(staging, name, src_dir_fd=fd, dst_dir_fd=fd)
                        committed = True
                    if not committed:
                        raise PdfUnavailable(_UNAVAILABLE)
                finally:
                    if not committed:
                        _remove_staging(fd, staging)
        except AccessDenied:
            if not committed:
                raise
        except Exception:
            if not committed:
                raise PdfUnavailable(_UNAVAILABLE) from None
