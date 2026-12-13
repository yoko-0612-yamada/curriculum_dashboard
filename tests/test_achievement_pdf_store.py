"""Synthetic publication envelopes in dedicated temporary directories."""

from contextlib import contextmanager
from dataclasses import replace
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from achievement_access import AchievementArea
from achievement_pdf import PdfKey, PdfUnavailable, StoredPdf
from achievement_pdf_store import LocalPdfStore
from auth_access import AccessDenied


_TECH = AchievementArea.TECH_MAP
_CERT = AchievementArea.CERTIFICATION_MAP


def fixture(key, publication, revision="source-one"):
    return StoredPdf(key, publication, revision, b"%PDF-1.7\n" + publication.encode("ascii") + b"\n%%EOF\n")


def allow():
    pass


@unittest.skipUnless(os.name == "posix", "The isolated local PDF store uses POSIX directory descriptors")
class LocalPdfStoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.key = PdfKey(_TECH, "002")
        self.serializing = False
        self.store = LocalPdfStore(self.root, self.serialize)

    @contextmanager
    def serialize(self):
        self.assertFalse(self.serializing)
        self.serializing = True
        try:
            yield
        finally:
            self.serializing = False

    def assert_no_staging(self):
        self.assertEqual(list(self.root.glob(".pdf-*.tmp")), [])

    def stored(self):
        (path,) = self.root.glob("*.publication")
        return path, path.read_bytes()

    def test_first_publication_and_cas_update(self):
        first = fixture(self.key, "first")
        second = fixture(self.key, "second", "source-two")

        def confirm():
            self.assertTrue(self.serializing)

        self.assertIsNone(self.store.read(self.key))
        self.store.replace(first, None, confirm)
        self.assertEqual(self.store.read(self.key), first)
        self.store.replace(second, "first", confirm)
        self.assertEqual(self.store.read(self.key), second)
        path, _ = self.stored()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assert_no_staging()

    def test_zero_padded_ids_and_map_kinds_have_independent_slots(self):
        records = (
            fixture(self.key, "padded"),
            fixture(PdfKey(_TECH, "2"), "unpadded"),
            fixture(PdfKey(_CERT, "002"), "certificate"),
        )
        for record in records:
            self.store.replace(record, None, allow)
        self.assertEqual(len(list(self.root.glob("*.publication"))), len(records))
        for record in records:
            self.assertEqual(self.store.read(record.key), record)
        self.assertIsNone(self.store.read(PdfKey(_CERT, "2")))

    def test_stale_revision_and_create_conflict_preserve_current_bytes(self):
        first = fixture(self.key, "first")
        second = fixture(self.key, "second")
        self.store.replace(first, None, allow)
        self.store.replace(second, first.publication_id, allow)
        path, before = self.stored()

        def must_not_verify():
            self.fail("A failed compare-and-swap reached final authorization")

        for stale in (None, first.publication_id):
            with self.subTest(expected=stale):
                with self.assertRaises(PdfUnavailable):
                    self.store.replace(fixture(self.key, "third"), stale, must_not_verify)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.store.read(self.key), second)
        self.assert_no_staging()

    def test_revoked_permission_does_not_replace_old_publication(self):
        first = fixture(self.key, "first")
        self.store.replace(first, None, allow)
        path, before = self.stored()

        def revoke():
            self.assertTrue(self.serializing)
            raise AccessDenied("synthetic authorization changed")

        with self.assertRaises(AccessDenied):
            self.store.replace(fixture(self.key, "second"), "first", revoke)
        self.assertEqual(path.read_bytes(), before)
        self.assert_no_staging()

    def test_failed_atomic_replacement_preserves_existing_bytes_and_removes_stage(self):
        self.store.replace(fixture(self.key, "first"), None, allow)
        path, before = self.stored()

        with patch("achievement_pdf_store.os.replace", side_effect=PermissionError("synthetic publish failure")):
            with self.assertRaises(PdfUnavailable):
                self.store.replace(fixture(self.key, "second"), "first", allow)
        self.assertEqual(path.read_bytes(), before)
        self.assert_no_staging()

    def test_failed_flush_preserves_existing_bytes_and_removes_stage(self):
        self.store.replace(fixture(self.key, "first"), None, allow)
        path, before = self.stored()

        with patch("achievement_pdf_store.os.fsync", side_effect=OSError("synthetic file flush failure")):
            with self.assertRaises(PdfUnavailable):
                self.store.replace(fixture(self.key, "second"), "first", allow)
        self.assertEqual(path.read_bytes(), before)
        self.assert_no_staging()

    def test_read_only_store_cannot_publish_or_create_files(self):
        read_only = LocalPdfStore(self.root)
        with self.assertRaises(PdfUnavailable):
            read_only.replace(fixture(self.key, "failed"), None, allow)
        self.assertEqual(list(self.root.iterdir()), [])
        record = fixture(self.key, "first")
        self.store.replace(record, None, allow)
        self.assertEqual(read_only.read(self.key), record)

    def test_existing_envelope_under_another_slot_is_rejected_and_restoration_reads(self):
        owner = fixture(self.key, "expected-owner")
        neighbor = fixture(PdfKey(_TECH, "2"), "other-owner")
        self.store.replace(owner, None, allow)
        owner_path, owner_bytes = self.stored()
        self.store.replace(neighbor, None, allow)
        (neighbor_path,) = set(self.root.glob("*.publication")) - {owner_path}
        neighbor_bytes = neighbor_path.read_bytes()
        neighbor_path.write_bytes(owner_bytes)
        with self.assertRaises(PdfUnavailable):
            self.store.read(neighbor.key)
        with self.assertRaises(PdfUnavailable):
            self.store.replace(fixture(neighbor.key, "new-other"), neighbor.publication_id, allow)
        self.assertEqual(neighbor_path.read_bytes(), owner_bytes)
        self.assert_no_staging()

        neighbor_path.write_bytes(neighbor_bytes)
        self.assertEqual(self.store.read(neighbor.key), neighbor)
        self.assertEqual(self.store.read(owner.key), owner)

    def test_changed_body_digest_and_legacy_files_are_not_returned(self):
        (self.root / "old.pdf").write_bytes(b"%PDF-1.7\nlegacy document\n%%EOF")
        self.assertIsNone(self.store.read(self.key))
        self.store.replace(fixture(self.key, "first"), None, allow)
        path, original = self.stored()
        path.write_bytes(original.replace(b"\nfirst\n", b"\nf1rst\n"))
        with self.assertRaises(PdfUnavailable):
            self.store.read(self.key)
        self.assertTrue((self.root / "old.pdf").is_file())

    def test_rejects_invalid_pdf_body_and_non_string_identifier(self):
        candidate = fixture(self.key, "first")
        for record in (
            replace(candidate, data=b"not a PDF"),
            replace(candidate, data=bytearray(candidate.data)),
            replace(candidate, key=PdfKey(_TECH, 2)),
            replace(candidate, key=PdfKey(AchievementArea.NEXT_STAGE, "002")),
        ):
            with self.subTest(record=record):
                with self.assertRaises(PdfUnavailable):
                    self.store.replace(record, None, allow)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_committed_record_is_kept_if_the_serializer_reports_a_release_failure(self):
        @contextmanager
        def release_failure():
            yield
            raise OSError("synthetic release failure after commit")

        store = LocalPdfStore(self.root, release_failure)
        record = fixture(self.key, "first")
        store.replace(record, None, allow)
        self.assertEqual(store.read(self.key), record)
        self.assert_no_staging()
