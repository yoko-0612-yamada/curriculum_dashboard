"""Generate TECH MAP PDFs from synthetic, authorized records only."""

from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader

from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from achievement_pdf import PdfAccess, PdfDestinationChoice, PdfKey, PdfOutputSettings, PdfUnavailable, StoredPdf
from achievement_tech_pdf import make_tech_map_pdf_adapter
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable
import tech_map_events as events
from tech_map_pdf import NOTICES, PdfError, STAMP_NOTICE, SUBTITLE
from tech_map_settings import default_config
from .test_classroom_access import SyntheticTables, make_frame


AREA = AchievementArea.TECH_MAP
LEDGER = LearningTable.TECH_EVENTS
FONT = Path("C:/Windows/Fonts/msgothic.ttc" if sys.platform == "win32" else "/Library/Fonts/Arial Unicode.ttf")
EXPERIENCE_DAY = "2026-01-02"
HIDDEN_DAY = "2026-02-09"
OUTSIDE_DAY = "2026-07-19"


class SyntheticPdfStore:
    def __init__(self):
        self.records = {}

    def read(self, key):
        return self.records.get(key)

    def replace(self, record, expected_publication_id, verify_commit):
        current = self.records.get(record.key)
        current_id = current.publication_id if current else None
        if current_id != expected_publication_id:
            raise PdfUnavailable("Synthetic revision changed")
        verify_commit()
        self.records[record.key] = record


class AchievementTechPdfTests(unittest.TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("staff-a", "session-a")
        account = Account("staff-a", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002"}))
        operations = frozenset({Operation.READ, Operation.GENERATE_PDF, Operation.PUBLISH_PDF, Operation.UPDATE_PDF, Operation.GET_PDF})
        authority = PermissionSnapshot(account, {Role.INSTRUCTOR: operations}, "permissions-a")
        self.access = AccessControl(lambda: self.subject, lambda _account_id: authority)
        self.eligible = ("002", "2")
        self.config = default_config()
        next(row for row in self.config["technologies"] if row["technology_id"] == "scratch")["include"] = False
        self.own = events.make_event(
            "002", "python", "experienced", EXPERIENCE_DAY, source_course_id="C-OWN", source_task_ids=("T-OWN",),
            note="internal learner memo", criteria_version="python_criteria_draft_v1",
        )
        self.stamp = events.make_event("002", "python", events.COMPLETION, None, note="internal stamp memo")
        self.hidden = events.make_event("002", "scratch", "intro_completed", HIDDEN_DAY, note="hidden memo")
        self.outside = events.make_event("2", "unity", "experienced", OUTSIDE_DAY, note="outside learner memo")
        self.data = SyntheticTables({
            LearningTable.STUDENTS: make_frame(("student_id", "display_name", "note"), [
                ("002", "ひかり（架空）", "internal roster memo"), ("2", "そら（架空）", "outside roster memo"),
            ]),
            LearningTable.COURSES: make_frame(("course_id", "is_active", "course_name"), [
                ("C-OWN", "true", "private course name"), ("C-OTHER", "true", "outside course name"),
            ]),
            LEDGER: pd.DataFrame([self.own, self.stamp, self.hidden, self.outside], columns=events.COLS),
        })
        self.display_reads = 0
        self.status_students = []
        self.achievement = AchievementAccess(self.access, self.data.read_table, self.candidate_ids)
        self.context = self.access.current_context()
        self.target = self.achievement.select(self.context, AREA, "002")
        self.adapter = make_tech_map_pdf_adapter(
            self.achievement, self.display_settings, self.status_display, font_path=FONT,
            read_courses=lambda: self.data.read_table(LearningTable.COURSES),
        )

    def candidate_ids(self, reader, area):
        self.assertIs(area, AREA)
        return tuple(reader(LearningTable.STUDENTS).loc[lambda rows: rows["student_id"].isin(self.eligible), "student_id"])

    def display_settings(self):
        self.display_reads += 1
        return self.config

    def status_display(self, students, day):
        self.assertIsInstance(day, date)
        self.status_students.append(tuple(students["student_id"]))
        return pd.DataFrame({"状態": ["在籍"], "状態確認": [""]}, index=students.index)

    def test_teacher_issue_and_get_render_exact_student_with_existing_pdf_design(self):
        store = SyntheticPdfStore()
        outside_key = PdfKey(AREA, "2")
        outside_pdf = StoredPdf(outside_key, "outside-publication", "outside-revision", b"%PDF-1.4\n%%EOF")
        store.records[outside_key] = outside_pdf
        output = PdfOutputSettings(self.access, {"demo": store}, lambda: PdfDestinationChoice("demo", "destination-a"))
        service = PdfAccess(self.achievement, {AREA: self.adapter}, output)

        request = service.prepare(self.target)
        self.assertEqual(request.target.student_id, "002")
        self.assertIsNone(store.read(PdfKey(AREA, "002")))
        publication = service.issue(request)
        download = service.get(self.target)
        stored = store.read(PdfKey(AREA, "002"))
        self.assertEqual(stored.publication_id, publication)
        self.assertEqual(stored.source_revision, request.source_revision)
        self.assertEqual(stored.data, download.data)

        reader = PdfReader(BytesIO(download.data))
        self.assertEqual(len(reader.pages), 1)
        page = reader.pages[0]
        self.assertAlmostEqual(float(page.mediabox.width), 595.276, places=2)
        self.assertAlmostEqual(float(page.mediabox.height), 841.89, places=2)
        text = page.extract_text()
        self.assertEqual(text.splitlines()[0], "LEARNING JOURNEY")
        for visible in ("ひかり（架空）", "Python", "学んだ", "完了", "経験日", EXPERIENCE_DAY, SUBTITLE, STAMP_NOTICE, *NOTICES):
            self.assertIn(visible, text)
        for withheld in ("そら（架空）", "Scratch", "Unity", HIDDEN_DAY, OUTSIDE_DAY, "完了日：", "T-OWN", "002", "internal learner memo"):
            self.assertNotIn(withheld, text)
        fonts = page["/Resources"]["/Font"].get_object()
        self.assertTrue(any("/FontFile2" in font.get_object().get("/FontDescriptor", {}) for font in fonts.values()))

        with patch("achievement_tech_pdf.generate_pdf", side_effect=PdfError("Synthetic render failure")):
            with self.assertRaises(PdfUnavailable):
                service.update(request, publication)
        self.assertEqual(store.read(PdfKey(AREA, "002")), stored)
        self.assertEqual(store.read(outside_key), outside_pdf)
        self.assertTrue(self.status_students)
        self.assertTrue(all(students == ("002",) for students in self.status_students))

    def test_printable_projection_does_not_carry_raw_history_roster_or_free_text(self):
        source = self.adapter.load(self.target)
        self.assertEqual(source.key, PdfKey(AREA, "002"))
        self.assertRegex(source.revision, r"^[0-9a-f]{64}$")
        self.assertEqual([row["technology_id"] for row in source.document["items"]], ["python"])
        self.assertEqual(source.document["items"][0]["completion_event_date"], "")
        for value in (
            "student_id", "active_records", "hidden_items", "recorded_at", "recorded_by", "proof", self.own["event_id"],
            "internal learner memo", "internal roster memo", "outside learner memo", "private course name", "T-OWN", "C-OWN",
        ):
            self.assertNotIn(value, repr(source.document))
        with patch("achievement_tech_pdf.generate_pdf", return_value=b"synthetic rendered bytes") as renderer:
            self.assertEqual(self.adapter.render(source), b"synthetic rendered bytes")
        renderer.assert_called_once_with(source.document, font_path=FONT)

    def test_revision_stays_stable_when_unrelated_roster_events_and_course_change(self):
        before = self.adapter.load(self.target)
        self.data.tables[LearningTable.STUDENTS].loc[1, "display_name"] = "改名した別の架空生徒"
        self.data.tables[LearningTable.COURSES].loc[1, "is_active"] = "false"
        other = events.make_event("2", "scratch", "experienced", OUTSIDE_DAY)
        rows = self.data.tables[LEDGER]
        self.data.tables[LEDGER] = pd.concat([rows, pd.DataFrame([other], columns=events.COLS)], ignore_index=True)
        after = self.adapter.load(self.target)
        self.assertEqual(before.revision, after.revision)
        self.assertEqual(before.document, after.document)

    def test_revision_changes_only_for_current_student_and_their_relevant_source_changes(self):
        prior = self.adapter.load(self.target).revision
        correction = events.make_event(
            "002", "python", "experienced", "2026-01-03", source=self.own, event_type="correction", reason="date correction",
            source_course_id="C-OWN", source_task_ids=("T-OWN",),
        )
        rows = self.data.tables[LEDGER]
        self.data.tables[LEDGER] = pd.concat([rows, pd.DataFrame([correction], columns=events.COLS)], ignore_index=True)
        corrected = self.adapter.load(self.target)
        self.assertNotEqual(prior, corrected.revision)
        self.assertEqual(corrected.document["items"][0]["milestone_event_date"], "2026-01-03")
        self.data.tables[LearningTable.COURSES].loc[0, "is_active"] = "false"
        changed_evidence = self.adapter.load(self.target)
        self.assertNotEqual(corrected.revision, changed_evidence.revision)
        next(row for row in self.config["technologies"] if row["technology_id"] == "python")["display_name"] = "パイソン"
        renamed = self.adapter.load(self.target)
        self.assertNotEqual(changed_evidence.revision, renamed.revision)
        self.assertEqual(renamed.document["items"][0]["technology_display_name"], "パイソン")

    def test_display_read_failure_or_no_published_items_blocks_source(self):
        config = deepcopy(self.config)
        before = self.data.read_table(LEDGER)
        self.config = {"config_version": "invalid"}
        with self.assertRaises(AccessDenied):
            self.adapter.load(self.target)
        self.config = config
        next(row for row in self.config["technologies"] if row["technology_id"] == "python")["include"] = False
        with self.assertRaises(AccessDenied):
            self.adapter.load(self.target)
        pd.testing.assert_frame_equal(self.data.read_table(LEDGER), before)

    def test_disallowed_student_and_removed_candidate_never_project_a_document(self):
        with self.assertRaises(AccessDenied):
            self.adapter.load(AchievementTarget(self.context, AREA, "2"))
        self.eligible = ("2",)
        with self.assertRaises(AccessDenied):
            self.adapter.load(self.target)
        self.assertEqual(self.display_reads, 0)

    def test_renderer_requires_a_server_supplied_absolute_font(self):
        with self.assertRaises(ValueError):
            make_tech_map_pdf_adapter(self.achievement, self.display_settings, self.status_display, font_path="font.ttf")
