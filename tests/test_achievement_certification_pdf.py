"""Generate and parse real certification PDFs with synthetic records and a local font."""

from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from pypdf import PdfReader

import certification_map
import certification_map_pdf
import certification_results
import tech_map_pdf
from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from achievement_certification import AchievementCertification
from achievement_certification_pdf import certification_pdf_adapter
from achievement_pdf import PdfKey
from auth_access import AccessControl, AccessDenied, AuthenticatedSubject, PermissionSnapshot
from auth_permissions import Account, Operation, Role, StudentScope
from learning_access import LearningTable


AREA = AchievementArea.CERTIFICATION_MAP
FONT = Path("/Library/Fonts/Arial Unicode.ttf")


class CertificationPdfAdapterTests(unittest.TestCase):
    def setUp(self):
        self.subject = AuthenticatedSubject("teacher-a", "session-a")
        self.account = Account("teacher-a", Role.INSTRUCTOR, True, StudentScope.ALL_STUDENTS)
        self.access = AccessControl(
            lambda: self.subject,
            lambda account_id: PermissionSnapshot(
                self.account, {Role.INSTRUCTOR: frozenset({Operation.READ, Operation.LIST})}, "r1",
            ),
        )
        self.candidates = ("002", "2")
        self.tables = {
            LearningTable.STUDENTS: pd.DataFrame(
                [("002", "架空 花子", "true"), ("2", "架空 太郎", "true")],
                columns=("student_id", "display_name", "is_active"),
            ),
            LearningTable.EXAM_RESULTS: pd.DataFrame(
                [
                    ("002", "2", "合格", "2025/11/03", "同じ生徒の非表示メモ", "非表示の点数"),
                    ("002", "3", "不合格", "2025-11-06", "掲載しない不合格", ""),
                    ("2", "1", "合格", "2025-11-04", "別の生徒の自由記述", ""),
                ],
                columns=("student_id", "grade", "result", "pass_date", "memo", "score"),
            ),
            LearningTable.CERT_EVENTS: pd.DataFrame(
                [
                    certification_results.make_record("002", "python_3", None),
                    certification_results.make_record("2", "pken_2", date(2025, 11, 5)),
                ],
                columns=certification_results.COLS,
            ),
        }
        self.achievement = AchievementAccess(
            self.access, self.read_table, lambda reader, area: self.candidates,
        )
        self.certification = AchievementCertification(self.achievement, self.status_display)
        self.adapter = certification_pdf_adapter(self.certification, font_path=FONT)

    def read_table(self, table):
        return self.tables[table].copy(deep=True)

    @staticmethod
    def status_display(frame, day):
        return pd.DataFrame({"状態": "在籍", "状態確認": ""}, index=frame.index)

    def target(self, sid="002"):
        return self.achievement.select(self.access.current_context(), AREA, sid)

    @staticmethod
    def text(data):
        return "\n".join(page.extract_text() for page in PdfReader(BytesIO(data), strict=True).pages)

    def test_real_pdf_prints_only_authorized_passes_name_and_known_exam_day(self):
        source = self.adapter.load(self.target())
        self.assertEqual(source.key, PdfKey(AREA, "002"))
        data = self.adapter.render(source)
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))
        text = self.text(data)
        for included in ("CERTIFICATION MAP", "架空 花子", "Silver", "Python", "受験日：2025-11-03"):
            with self.subTest(included=included):
                self.assertIn(included, text)
        for excluded in ("Gold", "Bronze"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, text)
        for excluded in (
            "架空 太郎", "不合格", "2025-11-04", "2025-11-05",
            "非表示メモ", "非表示の点数", "別の生徒の自由記述",
        ):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, text)
                self.assertNotIn(excluded, repr(source.document))
        self.assertEqual(text.count("受験日："), 1)

    def test_empty_passes_keep_name_and_guidance_without_inference(self):
        for table in (LearningTable.EXAM_RESULTS, LearningTable.CERT_EVENTS):
            frame = self.tables[table]
            self.tables[table] = frame.loc[frame["student_id"].ne("002")]
        text = self.text(self.adapter.render(self.adapter.load(self.target())))
        self.assertIn("架空 花子", text)
        self.assertIn(certification_map_pdf.EMPTY_MESSAGE, text)
        for excluded in ("受験日：", "Silver", "Gold", "Python", "架空 太郎"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, text)

    def test_leading_zero_names_are_distinct_even_for_same_display_name(self):
        self.tables[LearningTable.STUDENTS].loc[:, "display_name"] = "架空 同名"
        first = self.adapter.load(self.target("002"))
        second = self.adapter.load(self.target("2"))
        self.assertEqual((first.key.student_id, second.key.student_id), ("002", "2"))
        self.assertNotEqual(first.revision, second.revision)
        first_text = self.text(self.adapter.render(first))
        second_text = self.text(self.adapter.render(second))
        self.assertIn("Silver", first_text)
        self.assertNotIn("Silver", second_text)
        self.assertIn("Gold", second_text)
        self.assertNotIn("Gold", first_text)

    def test_only_current_pdf_evidence_changes_the_source_revision(self):
        target = self.target()
        original = self.adapter.load(target)
        scratch = self.tables[LearningTable.EXAM_RESULTS]
        scratch.loc[scratch["student_id"].eq("2"), "pass_date"] = "2025-10-01"
        scratch.loc[scratch["student_id"].eq("002"), "memo"] = "変更後の非掲載自由文"
        scratch.loc[scratch["student_id"].eq("002"), "score"] = "最新の非掲載点数"
        self.assertEqual(self.adapter.load(target).revision, original.revision)

        passed = scratch["student_id"].eq("002") & scratch["result"].eq("合格")
        scratch.loc[passed, "pass_date"] = "2025-11-02"
        after_exam_date = self.adapter.load(target)
        self.assertNotEqual(after_exam_date.revision, original.revision)
        self.assertIn("受験日：2025-11-02", self.text(self.adapter.render(after_exam_date)))

        self.tables[LearningTable.STUDENTS].loc[0, "display_name"] = "架空 新名"
        renamed = self.adapter.load(target)
        self.assertNotEqual(renamed.revision, after_exam_date.revision)
        self.assertIn("架空 新名", self.text(self.adapter.render(renamed)))

    def test_template_and_catalog_changes_invalidate_previous_revision(self):
        target = self.target()
        original = self.adapter.load(target)
        with patch.object(certification_map_pdf, "OUTPUT_VERSION", "synthetic-new-version"):
            self.assertNotEqual(self.adapter.load(target).revision, original.revision)
            with self.assertRaises(AccessDenied):
                self.adapter.render(original)
        new_definition = dict(
            certification_map.CATALOG[-1], certification_id="synthetic_new_exam", order=99,
        )
        with patch.object(certification_map, "CATALOG", (*certification_map.CATALOG, new_definition)):
            self.assertNotEqual(self.adapter.load(target).revision, original.revision)

    def test_catalog_labels_are_not_taken_from_student_content(self):
        target = self.target()
        view = self.certification.review(target)
        fake = replace(view.cards[0], name="合成・勝手なラベル", category="合成・別分類")
        with patch.object(self.certification, "review", return_value=replace(view, cards=(fake, *view.cards[1:]))):
            text = self.text(self.adapter.render(self.adapter.load(target)))
        self.assertNotIn("勝手なラベル", text)
        self.assertNotIn("別分類", text)
        self.assertIn("Silver", text)

    def test_cross_area_and_no_longer_in_scope_targets_do_not_produce_sources(self):
        target = self.target()
        wrong_area = AchievementTarget(target.context, AchievementArea.TECH_MAP, target.student_id)
        with patch.object(self.certification, "review", wraps=self.certification.review) as review:
            with self.assertRaises(AccessDenied):
                self.adapter.load(wrong_area)
            review.assert_not_called()
        self.candidates = ("2",)
        with self.assertRaises(AccessDenied):
            self.adapter.load(target)
        self.candidates = ("002", "2")
        self.account = replace(
            self.account, student_scope=StudentScope.SELECTED_STUDENTS, student_ids=frozenset({"2"}),
        )
        with self.assertRaises(AccessDenied):
            self.adapter.load(target)

    def test_uses_explicit_font_and_never_calls_file_based_sources_or_output(self):
        with (
            patch.object(certification_map, "read_sources", side_effect=AssertionError("no file sources")),
            patch.object(certification_results, "load", side_effect=AssertionError("no file ledger")),
            patch("certification_map_output.output_root", side_effect=AssertionError("no output settings")),
            patch.object(tech_map_pdf, "_font_path", wraps=tech_map_pdf._font_path) as font,
        ):
            self.adapter.render(self.adapter.load(self.target()))
        font.assert_called_once_with(FONT)
        with self.assertRaises(ValueError):
            certification_pdf_adapter(self.certification, font_path="")

    def test_source_key_and_document_revision_must_stay_consistent(self):
        source = self.adapter.load(self.target())
        changed_name = dict(source.document, student_display_name="架空 別名")
        for invalid in (
            replace(source, key=PdfKey(AREA, "2")),
            replace(source, document=changed_name),
        ):
            with self.assertRaises(AccessDenied):
                self.adapter.render(invalid)
