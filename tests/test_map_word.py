"""Synthetic PDF and DOCX agreement and download scoping."""
from datetime import date
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from pypdf import PdfReader

import certification_map as certification
import certification_map_pdf as cert_pdf
from map_word import NS, generate_word
from map_word_ui import display_current, remember
import tech_map_pdf as tech_pdf


def inspect_docx(data):
    with ZipFile(BytesIO(data)) as doc:
        body = ET.fromstring(doc.read("word/document.xml"))
        text = " ".join(t.text or "" for t in body.findall(".//w:t", NS))
        cards = [node.get("descr") for node in body.findall(".//wp:inline/wp:docPr", NS)]
        assert not body.findall(".//wp:anchor", NS)
        assert sum(n.startswith("word/media/card") for n in doc.namelist()) == len(cards)
        assert not any(n.startswith("docProps/") for n in doc.namelist())
        assert not any(b'TargetMode="External"' in doc.read(n) for n in doc.namelist() if n.endswith(".rels"))
        assert "LUMAI_" not in text and "お名前" not in text
    return text, cards


def read_pdf(data):
    return "".join("".join(p.extract_text().split()) for p in PdfReader(BytesIO(data)).pages)


class WordRenderTests(TestCase):
    def test_tech_statuses_and_independent_dates_match_pdf(self):
        document = dict(student_display_name="合成 <青>&", created_on="2026-12-14", notices=tech_pdf.NOTICES, items=[
            dict(technology_id="python", technology_display_name="Python", description="文字でプログラムを作る",
                 category="つくって動かす", icon_key="python", display_order=1, display_status="学んだ",
                 milestone_event_date="2026-10-02", stamp_status="完了", completion_event_date="2026-11-18"),
            dict(technology_id="html_css", technology_display_name="HTML / CSS", category="Webをつくる",
                 icon_key="html_css", display_order=2, display_status="", milestone_event_date="",
                 component_lines=["HTML：学んだ", "経験日：2026-09-20", "CSS：完了"]),
        ])
        pdf = read_pdf(tech_pdf.generate_pdf(document))
        text, cards = inspect_docx(generate_word("tech", document))
        self.assertEqual(len(cards), 2)
        for term in ("合成 <青>&", "2026-12-14"):
            self.assertIn(term, text)
            self.assertIn(term.replace(" ", ""), pdf)
        for term in ("Python", "学んだ", "2026-10-02", "完了日：2026-11-18"):
            self.assertIn(term, cards[0])
            self.assertIn(term, pdf)
        for term in document["items"][1]["component_lines"]:
            self.assertIn(term, cards[1])
            self.assertIn(term, pdf)
        self.assertNotIn("完了", cards[1].split("HTML：学んだ")[0])

    def certification_review(self, passed):
        return dict(student_id="002", student_display_name="合成 検定", errors=[],
                    items=[dict(item, passed=item["certification_id"] in passed,
                                exam_date=passed.get(item["certification_id"], ""))
                           for item in certification.catalog()])

    def test_certification_only_passes_and_actual_exam_dates(self):
        review = self.certification_review({"scratch_silver": "2026-10-04", "pken_2": ""})
        document = cert_pdf.prepare_pdf(review, created_on=date(2026, 12, 14))
        pdf = read_pdf(cert_pdf.render_pdf(document))
        text, cards = inspect_docx(generate_word("certification", document))
        self.assertIn("2026-12-14", text)
        self.assertIn("2026-12-14", pdf)
        self.assertEqual(len(cards), 2)
        for term in ("Silver（2級）", "合格", "受験日：2026-10-04"):
            self.assertIn(term, cards[0])
            self.assertIn(term, pdf)
        self.assertIn("P検", cards[1])
        self.assertNotIn("受験日：", cards[1])
        self.assertNotIn("Bronze", "".join(cards))

    def test_empty_certification_has_no_sample_cards_or_notices(self):
        document = cert_pdf.prepare_pdf(self.certification_review({}), created_on=date(2026, 12, 14))
        data = generate_word("certification", document)
        text, cards = inspect_docx(data)
        self.assertIn(cert_pdf.EMPTY_MESSAGE, text)
        self.assertEqual(cards, [])
        with ZipFile(BytesIO(data)) as docx:
            self.assertNotIn("合格証明書", docx.read("word/footer1.xml").decode())


class DownloadBindingTests(TestCase):
    def test_same_signature_and_pdf_only_available_for_original_exact_id(self):
        class Sink:
            def __init__(self):
                self.session_state = {}
                self.downloads = []

            def download_button(self, label, **kwargs):
                self.downloads.append((label, kwargs))

            def caption(self, value):
                pass

        app = Sink()
        owner = dict(student_id="002", signature="identical")
        other = dict(student_id="2", signature="identical")
        pdf = b"synthetic PDF"
        result = dict(data=pdf, document={})
        with patch("map_word_ui.generate_word", return_value=b"synthetic DOCX"):
            remember(app, "cache", "certification", result, owner)
            display_current(app, "cache", "word", pdf, "合成.pdf", owner)
            self.assertEqual(app.downloads[0][1]["file_name"], "合成.docx")
            display_current(app, "cache", "word", pdf, "別人.pdf", other)
            self.assertEqual(len(app.downloads), 1)
            self.assertNotIn("cache", app.session_state)
            remember(app, "cache", "certification", result, owner)
            display_current(app, "cache", "word", pdf + b"new", "合成.pdf", owner)
            self.assertEqual(len(app.downloads), 1)
