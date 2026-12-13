"""Exercise the actual isolated dashboard, using only synthetic PDF evidence."""

from base64 import b64decode, b64encode
from datetime import date
from hashlib import sha256
from io import BytesIO
import os
import re
import unittest
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader

from achievement_access import AchievementArea
from achievement_pdf import PdfKey
from achievement_pdf_store import _stage
from auth_permissions import Operation, Role
import certification_results
from learning_access import LearningTable
import tech_map_events
from .test_auth_app_isolation import (
    HANDLE,
    IsolatedDashboardFixture,
    PASSWORD_B,
    STUDENT,
    STUDENT_A,
    STUDENT_B,
)


_TECH = AchievementArea.TECH_MAP
_CERT = AchievementArea.CERTIFICATION_MAP
_OWN_DAY = date(2025, 10, 2)
_NEW_DAY = date(2025, 10, 3)
_OTHER_DAY = date(2025, 10, 4)
_PDF_OPERATIONS = frozenset(
    {Operation.GENERATE_PDF, Operation.PUBLISH_PDF, Operation.UPDATE_PDF, Operation.GET_PDF}
)
_PDF_URI = re.compile(r"data:application/pdf;base64,([A-Za-z0-9+/]+={0,2})")


class IsolatedDashboardPdfTests(IsolatedDashboardFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tech_event = tech_map_events.make_event(
            "002", "python", "experienced", _OWN_DAY, note="合成の掲載対象外TECHメモ"
        )
        outside_tech = tech_map_events.make_event("2", "unity", "experienced", _OTHER_DAY)
        self.cert_event = certification_results.make_record("002", "python_3", _OWN_DAY)
        records = {
            LearningTable.TECH_EVENTS: pd.DataFrame(
                [self.tech_event, outside_tech], columns=tech_map_events.COLS
            ),
            LearningTable.CERT_EVENTS: pd.DataFrame(
                [self.cert_event],
                columns=certification_results.COLS,
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [
                    ("002", "2", "合格", _OWN_DAY.isoformat(), "合成の掲載対象外検定メモ", "合成点数"),
                    ("2", "1", "合格", _OTHER_DAY.isoformat(), "合成の対象外検定メモ", ""),
                ],
                columns=("student_id", "grade", "result", "pass_date", "memo", "score"),
            ),
        }
        policy = {
            **self.directory.policy,
            Role.INSTRUCTOR: self.directory.policy[Role.INSTRUCTOR] | _PDF_OPERATIONS | {Operation.CORRECT},
            Role.ADMINISTRATOR: self.directory.policy[Role.ADMINISTRATOR] | _PDF_OPERATIONS,
        }
        self.change_directory(policy=policy, revision="synthetic-pdf-test")
        self.configure_tables(records, enable_writes=True, enable_pdfs=True)

    def _press(self, app, label):
        self.button(app, label).click()
        self.run_app(app)

    def _choose(self, app, page, student_id, expected_name, outside_name):
        self.open_page(app, page)
        picker = app.selectbox(key=STUDENT)
        self.assertIn(expected_name, picker.options)
        self.assertNotIn(outside_name, picker.options)
        picker.set_value(student_id)
        self.run_app(app)

    def _issue(self, app):
        self._press(app, "PDF発行の準備")
        self.assertFalse(app.error)
        self._assert_no_delivery(app)
        self._press(app, "発行を確定")
        self.assertFalse(app.error)
        self.assertIn("PDFを発行しました。", [message.value for message in app.success])
        self._assert_no_delivery(app)

    def _publication(self, area, student_id="002"):
        return self.runtime.pdf._store.read(PdfKey(area, student_id))

    @staticmethod
    def _delivered(app):
        return [
            b64decode(payload, validate=True)
            for iframe in app.get("iframe")
            for payload in _PDF_URI.findall(iframe.proto.srcdoc)
        ]

    def _assert_no_delivery(self, app):
        self.assertFalse(self._delivered(app))
        self.assertFalse(app.get("download_button"))

    def _download(self, app):
        self._press(app, "PDFを取得")
        self.assertFalse(app.error)
        self.assertFalse(app.get("download_button"))
        (data,) = self._delivered(app)
        reader = PdfReader(BytesIO(data), strict=True)
        self.assertGreater(len(reader.pages), 0)
        return data, "\n".join(page.extract_text() for page in reader.pages)

    @staticmethod
    def _delivery_markup_digest(app):
        (markup,) = [
            iframe.proto.srcdoc for iframe in app.get("iframe") if _PDF_URI.search(iframe.proto.srcdoc)
        ]
        return sha256(markup.encode("utf-8")).hexdigest()

    def test_both_maps_publish_and_return_only_the_selected_students_pdf(self):
        app = self.login(self.run_app(self.new_app()))
        for page, area, heading, visible in (
            ("TECH MAP", _TECH, "LEARNING JOURNEY", "Python"),
            ("CERTIFICATION MAP", _CERT, "CERTIFICATION MAP", "Silver"),
        ):
            with self.subTest(page=page):
                self._choose(app, page, "002", STUDENT_A, STUDENT_B)
                self.assertIsNone(self._publication(area))
                self._issue(app)
                payload, text = self._download(app)
                self.assertEqual(payload, self._publication(area).data)
                for included in (heading, STUDENT_A, visible, _OWN_DAY.isoformat()):
                    self.assertIn(included, text)
                for excluded in (STUDENT_B, _OTHER_DAY.isoformat(), "掲載対象外", "合成点数"):
                    self.assertNotIn(excluded, text)
                self.assertIsNone(self._publication(area, "2"))
                self.run_app(app)
                self._assert_no_delivery(app)

        prior_cert = self._publication(_CERT)
        self.start_write(app, "CERTIFICATION MAP", "cert_correct", "002")
        self.submit_write(app, event_id=self.cert_event["event_id"], exam_date=_NEW_DAY.isoformat())
        self.assertFalse(app.error)
        self._choose(app, "CERTIFICATION MAP", "002", STUDENT_A, STUDENT_B)
        self._press(app, "PDF更新の準備")
        self._press(app, "更新を確定")
        self.assertFalse(app.error)
        self.assertIn("PDFを更新しました。", [message.value for message in app.success])
        new_cert = self._publication(_CERT)
        self.assertNotEqual(new_cert.publication_id, prior_cert.publication_id)
        self.assertNotEqual(new_cert.source_revision, prior_cert.source_revision)
        first_delivery, text = self._download(app)
        self.assertEqual(first_delivery, new_cert.data)
        self.assertIn(_NEW_DAY.isoformat(), text)
        first_markup = self._delivery_markup_digest(app)
        second_delivery, _ = self._download(app)
        self.assertEqual(second_delivery, first_delivery)
        self.assertNotEqual(self._delivery_markup_digest(app), first_markup)

        self._press(app, "アカウント切替")
        self.login(app, "Administrator", PASSWORD_B)
        self._choose(app, "CERTIFICATION MAP", "2", STUDENT_B, STUDENT_A)
        self._press(app, "PDFを取得")
        self._assert_no_delivery(app)
        self.assertIsNone(self._publication(_CERT, "2"))
        self._issue(app)
        payload, text = self._download(app)
        self.assertEqual(payload, self._publication(_CERT, "2").data)
        self.assertIn(STUDENT_B, text)
        self.assertIn(_OTHER_DAY.isoformat(), text)
        self.assertNotIn(STUDENT_A, text)
        self.assertNotIn(_OWN_DAY.isoformat(), text)
        self.assertNotEqual(self._publication(_CERT).publication_id, self._publication(_CERT, "2").publication_id)

    def test_record_correction_then_pdf_update_retries_keep_the_old_publication_on_failures(self):
        app = self.login(self.run_app(self.new_app()))
        self._choose(app, "TECH MAP", "002", STUDENT_A, STUDENT_B)
        self._issue(app)
        previous = self._publication(_TECH)
        original_ledger = self.stored_rows(LearningTable.TECH_EVENTS).to_dict("records")
        original_exams = self.stored_rows(LearningTable.EXAM_RESULTS)
        original_certifications = self.stored_rows(LearningTable.CERT_EVENTS)

        self.start_write(app, "TECH MAP", "tech_correct", "002")
        self.submit_write(
            app, event_id=self.tech_event["event_id"], event_date=_NEW_DAY.isoformat(),
            reason="合成日付の訂正",
        )
        self.assertFalse(app.error)
        updated_ledger = self.stored_rows(LearningTable.TECH_EVENTS)
        self.assertEqual(updated_ledger.to_dict("records")[:-1], original_ledger)
        self.assertEqual(updated_ledger.iloc[-1]["event_date"], _NEW_DAY.isoformat())

        self._choose(app, "TECH MAP", "002", STUDENT_A, STUDENT_B)
        self._press(app, "PDFを取得")
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_TECH), previous)
        self._press(app, "PDF更新の準備")
        with patch("achievement_tech_pdf.generate_pdf", side_effect=OSError("synthetic PDF render failure")) as render:
            self._press(app, "更新を確定")
        render.assert_called_once()
        self.assertTrue(app.error)
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_TECH), previous)

        old_replace = os.replace
        failed_replacements = []

        def fail_pdf_replace(source, destination, **kwargs):
            if (
                isinstance(source, str) and source.startswith(".pdf-") and source.endswith(".tmp")
                and isinstance(destination, str) and destination.endswith(".publication")
                and kwargs.get("src_dir_fd") == kwargs.get("dst_dir_fd") is not None
            ):
                failed_replacements.append(destination)
                raise PermissionError("synthetic atomic publication failure")
            return old_replace(source, destination, **kwargs)

        with patch("achievement_pdf_store.os.replace", side_effect=fail_pdf_replace):
            self._press(app, "同じPDF操作を再試行")
        self.assertEqual(len(failed_replacements), 1)
        self.assertTrue(app.error)
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_TECH), previous)
        self.assertEqual(list(self.runtime.pdf._store._root.glob(".pdf-*.tmp")), [])

        self._press(app, "同じPDF操作を再試行")
        self.assertFalse(app.error)
        self.assertIn("PDFを更新しました。", [message.value for message in app.success])
        current = self._publication(_TECH)
        self.assertNotEqual(current.publication_id, previous.publication_id)
        self.assertNotEqual(current.source_revision, previous.source_revision)
        payload, text = self._download(app)
        self.assertEqual(payload, current.data)
        self.assertIn(_NEW_DAY.isoformat(), text)
        self.assertNotIn(_OWN_DAY.isoformat(), text)
        self.assertNotIn(STUDENT_B, text)
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.TECH_EVENTS), updated_ledger)
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.EXAM_RESULTS), original_exams)
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.CERT_EVENTS), original_certifications)

    def test_update_and_get_permissions_are_distinct_and_revoked_get_returns_no_bytes(self):
        app = self.login(self.run_app(self.new_app()))
        self._choose(app, "CERTIFICATION MAP", "002", STUDENT_A, STUDENT_B)
        self._issue(app)
        initial = self._publication(_CERT)
        no_generate = {Operation.READ, Operation.LIST, Operation.GET_PDF, Operation.PUBLISH_PDF, Operation.UPDATE_PDF}
        self.change_directory(
            revision="synthetic-pdf-no-generation",
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset(no_generate)},
        )
        self.run_app(app)
        self.assert_login_visible(app)
        self.login(app)
        self._choose(app, "CERTIFICATION MAP", "002", STUDENT_A, STUDENT_B)
        labels = {button.label for button in app.button}
        self.assertNotIn("PDF発行の準備", labels)
        self.assertNotIn("PDF更新の準備", labels)
        payload, _ = self._download(app)
        self.assertEqual(payload, initial.data)
        self.run_app(app)
        self._assert_no_delivery(app)

        store = self.runtime.pdf._store
        original_read = store.read
        observed = []

        def revoke_on_read(key):
            record = original_read(key)
            if record and key == initial.key and not observed:
                observed.append(key)
                self.change_directory(
                    revision="synthetic-pdf-get-revoked-during-read",
                    policy={**self.directory.policy, Role.INSTRUCTOR: frozenset(no_generate - {Operation.GET_PDF})},
                )
            return record

        with patch.object(store, "read", side_effect=revoke_on_read):
            self._press(app, "PDFを取得")
        self.assertEqual(observed, [initial.key])
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_CERT), initial)

        self.change_directory(
            revision="synthetic-pdf-get-restored",
            policy={**self.directory.policy, Role.INSTRUCTOR: frozenset(no_generate)},
        )
        self.run_app(app)
        self.assert_login_visible(app)
        self.login(app)
        self._choose(app, "CERTIFICATION MAP", "002", STUDENT_A, STUDENT_B)
        prepared_payload = []

        def revoke_at_delivery(data):
            prepared_payload.append(data == initial.data)
            encoded = b64encode(data)
            self.change_directory(
                revision="synthetic-pdf-get-revoked-at-delivery",
                policy={**self.directory.policy, Role.INSTRUCTOR: frozenset(no_generate - {Operation.GET_PDF})},
            )
            return encoded

        with patch("auth_app_pdf_delivery.b64encode", side_effect=revoke_at_delivery):
            self._press(app, "PDFを取得")
        self.assertEqual(prepared_payload, [True])
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_CERT), initial)

    def test_revocation_after_staging_an_update_preserves_old_pdf_and_ledger(self):
        app = self.login(self.run_app(self.new_app()))
        self._choose(app, "CERTIFICATION MAP", "002", STUDENT_A, STUDENT_B)
        self._issue(app)
        saved = self._publication(_CERT)
        history = self.stored_rows(LearningTable.CERT_EVENTS)
        results = self.stored_rows(LearningTable.EXAM_RESULTS)
        self._press(app, "PDF更新の準備")
        handle = app.session_state[HANDLE]
        staged = []

        def logout_after_staging(fd, header, data):
            staging_name = _stage(fd, header, data)
            staged.append(staging_name)
            self.runtime.manager.logout(handle)
            return staging_name

        with patch("achievement_pdf_store._stage", side_effect=logout_after_staging):
            self._press(app, "更新を確定")
        self.assertEqual(len(staged), 1)
        self._assert_no_delivery(app)
        self.assertEqual(self._publication(_CERT), saved)
        self.assertEqual(list(self.runtime.pdf._store._root.glob(".pdf-*.tmp")), [])
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.CERT_EVENTS), history)
        pd.testing.assert_frame_equal(self.stored_rows(LearningTable.EXAM_RESULTS), results)

    def test_unfinished_publication_cannot_follow_a_logout_or_expired_session(self):
        app = self.login(self.run_app(self.new_app()))
        self._choose(app, "TECH MAP", "002", STUDENT_A, STUDENT_B)
        self._press(app, "PDF発行の準備")
        self._press(app, "ログアウト")
        self.assert_login_visible(app)
        self.assertIsNone(self._publication(_TECH))
        self._assert_no_delivery(app)

        self.login(app)
        self._choose(app, "TECH MAP", "002", STUDENT_A, STUDENT_B)
        self.assertNotIn("発行を確定", {button.label for button in app.button})
        self._press(app, "PDF発行の準備")
        self.time += 601
        self._press(app, "発行を確定")
        self._assert_no_delivery(app)
        self.assertIsNone(self._publication(_TECH))
