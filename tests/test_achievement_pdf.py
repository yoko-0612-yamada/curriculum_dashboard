"""Exercise the isolated PDF permissions and publication lifecycle."""

from contextlib import contextmanager
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea
from achievement_pdf import (
    PdfAccess, PdfAdapter, PdfDestinationChoice, PdfKey, PdfOutputSettings, PdfSource, PdfUnavailable, StoredPdf,
)
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable


TECH = AchievementArea.TECH_MAP
CERT = AchievementArea.CERTIFICATION_MAP


class _MemoryStore:
    def __init__(self):
        self.records = {}
        self.after_read = None
        self.before_commit = None
        self.error = None

    def read(self, key):
        result = self.records.get(key)
        if self.after_read is not None:
            self.after_read()
        return result

    def replace(self, record, expected_publication_id, verify_commit):
        old = self.records.get(record.key)
        if (old.publication_id if old else None) != expected_publication_id:
            raise PdfUnavailable("Synthetic version conflict")
        if self.before_commit is not None:
            self.before_commit()
        verify_commit()
        if self.error is not None:
            raise self.error
        self.records[record.key] = record


class _ChoiceTransaction:
    def __init__(self, state):
        self.state = state
        self.value = state.choice

    def read(self):
        return self.value

    def replace(self, destination):
        self.value = PdfDestinationChoice(destination, "selected-b")
        if self.state.after_stage is not None:
            self.state.after_stage()
        return self.value.revision


class _Choices:
    def __init__(self):
        self.choice = PdfDestinationChoice("first", "selected-a")
        self.after_stage = None

    def read(self):
        return self.choice

    @contextmanager
    def transaction(self):
        transaction = _ChoiceTransaction(self)
        yield transaction
        self.choice = transaction.value


class PdfAccessTests(TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("synthetic-account", "synthetic-session")
        self.account = Account(
            "synthetic-account", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "2"}),
        )
        self.permissions = PermissionSnapshot(
            self.account, {Role.INSTRUCTOR: frozenset(Operation)}, "permissions-a",
        )
        self.auth = AccessControl(lambda: self.subject, lambda _account: self.permissions)
        self.roster = pd.DataFrame(
            [("002", "Synthetic A"), ("2", "Synthetic B"), ("NA", "Synthetic C")],
            columns=("student_id", "display_name"),
        )
        self.eligible = ("002", "2", "NA")
        self.achievement = AchievementAccess(
            self.auth, self.read_students, lambda _reader, _area: self.eligible,
        )
        self.first_store, self.second_store = _MemoryStore(), _MemoryStore()
        self.choices = _Choices()
        self.output = PdfOutputSettings(
            self.auth, {"first": self.first_store, "second": self.second_store},
            self.choices.read, self.choices.transaction,
        )
        self.source_revisions = {}
        self.load = Mock(side_effect=self.load_source)
        self.render = Mock(side_effect=self.render_source)
        adapter = PdfAdapter(self.load, self.render)
        self.pdf = PdfAccess(self.achievement, {TECH: adapter, CERT: adapter}, self.output)

    def read_students(self, table):
        self.assertIs(table, LearningTable.STUDENTS)
        return self.roster.copy(deep=True)

    def load_source(self, target):
        key = PdfKey(target.area, target.student_id)
        return PdfSource(key, self.source_revisions.get(key, "source-a"), {})

    @staticmethod
    def render_source(source):
        return f"%PDF-1.4\n{source.key.area.value}/{source.key.student_id}/{source.revision}\n%%EOF\n".encode()

    def target(self, area=TECH, student_id="002"):
        return self.achievement.select(self.auth.current_context(), area, student_id)

    def allow(self, *rights, all_students=False):
        account = self.account
        if all_students:
            account = replace(account, student_scope=StudentScope.ALL_STUDENTS, student_ids=frozenset())
        revision = self.permissions.revision + "-new"
        self.permissions = PermissionSnapshot(account, {Role.INSTRUCTOR: frozenset(rights)}, revision)

    def test_prepare_exposes_a_confirmation_without_pdf_bytes_or_generation_permission(self):
        self.allow(Operation.READ)
        request = self.pdf.prepare(self.target())
        self.assertEqual(request.source_revision, "source-a")
        self.assertFalse(hasattr(request, "data"))
        self.render.assert_not_called()
        self.assertEqual(self.first_store.records, {})

    def test_read_generation_and_issue_rights_are_distinct(self):
        for rights in ((Operation.READ,), (Operation.READ, Operation.GENERATE_PDF), (Operation.READ, Operation.PUBLISH_PDF)):
            self.allow(*rights)
            target = self.target()
            request = self.pdf.prepare(target)
            with self.subTest(rights=rights):
                with self.assertRaises(AccessDenied):
                    self.pdf.issue(request)
                with self.assertRaises(AccessDenied):
                    self.pdf.get(target)
        self.render.assert_not_called()

    def test_publication_does_not_grant_retrieval_and_retrieval_does_not_grant_writes(self):
        self.allow(Operation.READ, Operation.GENERATE_PDF, Operation.PUBLISH_PDF)
        target = self.target()
        receipt = self.pdf.issue(self.pdf.prepare(target))
        self.assertIsInstance(receipt, str)
        with self.assertRaises(AccessDenied):
            self.pdf.get(target)
        self.allow(Operation.READ, Operation.GET_PDF)
        target = self.target()
        self.assertEqual(self.pdf.get(target).filename, "tech-map.pdf")
        with self.assertRaises(AccessDenied):
            self.pdf.update(self.pdf.prepare(target), receipt)

    def test_first_publication_update_and_retry_require_the_correct_approval(self):
        target = self.target()
        receipt = self.pdf.issue(self.pdf.prepare(target))
        self.allow(Operation.READ, Operation.GENERATE_PDF, Operation.UPDATE_PDF)
        target = self.target()
        request = self.pdf.prepare(target)
        with self.assertRaises(AccessDenied):
            self.pdf.retry(request, None)
        self.assertEqual(self.pdf.current_publication(target), receipt)
        replacement = self.pdf.retry(request, receipt)
        self.assertNotEqual(receipt, replacement)
        with self.assertRaises(PdfUnavailable):
            self.pdf.retry(request, receipt)
        self.allow(Operation.READ, Operation.GENERATE_PDF, Operation.PUBLISH_PDF)
        with self.assertRaises(AccessDenied):
            self.pdf.update(self.pdf.prepare(self.target()), replacement)

    def test_map_and_literal_id_are_bound_to_the_stored_product(self):
        for area in (TECH, CERT):
            for sid in ("002", "2"):
                target = self.target(area, sid)
                self.pdf.issue(self.pdf.prepare(target))
                download = self.pdf.get(target)
                self.assertEqual(download.data, self.render_source(self.load_source(target)))
                self.assertEqual(download.filename, "tech-map.pdf" if area is TECH else "certification-map.pdf")
        self.assertEqual(len(self.first_store.records), 4)
        with self.assertRaises(AccessDenied):
            self.target(TECH, "NA")

    def test_unrelated_area_cannot_use_pdf_or_rendering_permissions(self):
        with self.assertRaises(AccessDenied):
            self.pdf.prepare(self.target(AchievementArea.NEXT_STAGE))
        self.render.assert_not_called()

    def test_provider_source_and_stored_product_must_match_the_exact_owner(self):
        target = self.target()
        key = PdfKey(TECH, "002")
        wrong_source = self.load_source(self.target(TECH, "2"))
        self.load.return_value = wrong_source
        self.load.side_effect = None
        with self.assertRaises(PdfUnavailable):
            self.pdf.prepare(target)
        self.load.side_effect = self.load_source
        self.first_store.records[key] = StoredPdf(
            wrong_source.key, "wrong-owner", wrong_source.revision, self.render_source(wrong_source),
        )
        with self.assertRaises(PdfUnavailable):
            self.pdf.get(target)
        self.render.assert_not_called()

    def test_stale_source_prevents_rendering_and_withholds_old_bytes(self):
        target = self.target()
        request = self.pdf.prepare(target)
        receipt = self.pdf.issue(request)
        before = self.first_store.records.copy()
        self.source_revisions[PdfKey(TECH, "002")] = "source-b"
        with self.assertRaises(PdfUnavailable):
            self.pdf.update(request, receipt)
        with self.assertRaises(PdfUnavailable):
            self.pdf.get(target)
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(self.first_store.records, before)

    def test_generation_or_replacement_failure_leaves_publication_unchanged(self):
        target = self.target()
        receipt = self.pdf.issue(self.pdf.prepare(target))
        request = self.pdf.prepare(target)
        before = self.first_store.records.copy()
        self.render.side_effect = RuntimeError("Synthetic rendering failure")
        with self.assertRaises(PdfUnavailable):
            self.pdf.update(request, receipt)
        self.render.side_effect = self.render_source
        self.first_store.error = OSError("Synthetic commit failure")
        with self.assertRaises(PdfUnavailable):
            self.pdf.update(request, receipt)
        self.assertEqual(self.first_store.records, before)

    def test_candidate_loss_source_change_or_revocation_at_commit_preserves_old_pdf(self):
        target = self.target()
        receipt = self.pdf.issue(self.pdf.prepare(target))
        request = self.pdf.prepare(target)
        before = self.first_store.records.copy()
        subject, permissions, roster = self.subject, self.permissions, self.eligible
        state_changes = (
            lambda: setattr(self, "eligible", ("2",)),
            lambda: self.source_revisions.update({PdfKey(TECH, "002"): "source-c"}),
            lambda: setattr(self, "subject", None),
            lambda: setattr(self, "permissions", replace(self.permissions, account=replace(self.account, active=False))),
            lambda: setattr(self, "permissions", replace(self.permissions, revision="revoked")),
        )
        for state_change in state_changes:
            self.subject, self.permissions, self.eligible = subject, permissions, roster
            self.source_revisions.clear()
            self.first_store.before_commit = state_change
            with self.subTest(state_change=state_change), self.assertRaises(AccessDenied):
                self.pdf.update(request, receipt)
            self.assertEqual(self.first_store.records, before)

    def test_retrieval_rechecks_permissions_and_current_source_before_returning(self):
        target = self.target()
        self.pdf.issue(self.pdf.prepare(target))
        self.first_store.after_read = lambda: setattr(self, "subject", None)
        with self.assertRaises(AccessDenied):
            self.pdf.get(target)
        self.subject = AuthenticatedSubject("synthetic-account", "synthetic-session")
        self.first_store.after_read = lambda: self.source_revisions.update({PdfKey(TECH, "002"): "source-d"})
        with self.assertRaises(PdfUnavailable):
            self.pdf.get(target)

    def test_shared_destination_permission_is_separate_and_requires_all_students(self):
        rights = (Operation.READ, Operation.SAVE, Operation.MANAGE_PDF_OUTPUT)
        self.allow(*rights)
        with self.assertRaises(AccessDenied):
            self.output.read(self.auth.current_context())
        with self.assertRaises(AccessDenied):
            self.output.change(self.auth.current_context(), "selected-a", "second")
        self.allow(Operation.READ, Operation.SAVE, all_students=True)
        with self.assertRaises(AccessDenied):
            self.output.change(self.auth.current_context(), "selected-a", "second")
        self.assertEqual(self.choices.choice.destination, "first")

    def test_only_configured_destination_choices_and_current_version_can_be_saved(self):
        self.allow(Operation.READ, Operation.SAVE, Operation.MANAGE_PDF_OUTPUT, all_students=True)
        context = self.auth.current_context()
        for version, destination in (("selected-a", "unconfigured"), ("unknown-version", "second")):
            with self.subTest(destination=destination), self.assertRaises(PdfUnavailable):
                self.output.change(context, version, destination)
        self.assertEqual(self.output.read(context), PdfDestinationChoice("first", "selected-a"))
        self.assertEqual(self.output.change(context, "selected-a", "second"), PdfDestinationChoice("second", "selected-b"))

    def test_destination_change_invalidates_a_confirmation_without_moving_old_pdf(self):
        target = self.target()
        request = self.pdf.prepare(target)
        receipt = self.pdf.issue(request)
        before = self.first_store.records.copy()
        self.choices.choice = PdfDestinationChoice("second", "selected-b")
        with self.assertRaises(PdfUnavailable):
            self.pdf.update(request, receipt)
        self.assertEqual(self.first_store.records, before)
        self.assertEqual(self.second_store.records, {})

    def test_shared_configuration_stage_aborts_on_authority_change(self):
        self.allow(Operation.READ, Operation.SAVE, Operation.MANAGE_PDF_OUTPUT, all_students=True)
        context = self.auth.current_context()
        self.choices.after_stage = lambda: setattr(self, "permissions", replace(self.permissions, revision="revoked"))
        with self.assertRaises(AccessDenied):
            self.output.change(context, "selected-a", "second")
        self.assertEqual(self.choices.choice, PdfDestinationChoice("first", "selected-a"))
