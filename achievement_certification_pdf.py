"""Build certification PDF bytes from the scoped achievement view."""

from pathlib import Path

import certification_map
import certification_map_pdf
from achievement_access import AchievementArea, AchievementTarget
from achievement_certification import AchievementCertification, CertificationCard, CertificationView
from achievement_pdf import PdfAdapter, PdfKey, PdfSource
from auth_access import AccessDenied
from auth_permissions import _valid_id


_AREA = AchievementArea.CERTIFICATION_MAP
_DENIED = "対象の検定PDFを安全に確認できません。"


def _revision(document: dict) -> str:
    return certification_map.fingerprint(
        {"output_version": certification_map_pdf.OUTPUT_VERSION, "document": document}
    )


def certification_pdf_adapter(
    certification: AchievementCertification, *, font_path: str | Path,
) -> PdfAdapter:
    """The trusted server supplies an explicit, local PDF font."""
    font = Path(font_path)
    if not font.is_absolute():
        raise ValueError("検定PDFのフォントはサーバー上の絶対パスで指定してください。")

    def load(target: AchievementTarget) -> PdfSource:
        if (
            type(target) is not AchievementTarget
            or target.area is not _AREA
            or not _valid_id(target.student_id)
        ):
            raise AccessDenied(_DENIED)
        view = certification.review(target)
        if (
            type(view) is not CertificationView
            or view.student_id != target.student_id
            or not _valid_id(view.display_name)
        ):
            raise AccessDenied(_DENIED)

        try:
            definitions = certification_map.catalog()
            known = {definition["certification_id"] for definition in definitions}
            passed = {}
            for card in view.cards:
                if (
                    type(card) is not CertificationCard
                    or card.certification_id not in known
                    or card.certification_id in passed
                    or type(card.exam_date) is not str
                    or certification_map.exam_day(card.exam_date) != card.exam_date
                ):
                    raise ValueError("Invalid certification card")
                passed[card.certification_id] = card.exam_date
            document = {
                "student_id": target.student_id,
                "student_display_name": view.display_name,
                "errors": [],
                "items": [
                    dict(
                        definition,
                        passed=definition["certification_id"] in passed,
                        exam_date=passed.get(definition["certification_id"], ""),
                    )
                    for definition in definitions
                ],
            }
            revision = _revision(document)
        except (TypeError, ValueError, KeyError):
            raise AccessDenied(_DENIED) from None
        return PdfSource(PdfKey(_AREA, target.student_id), revision, document)

    def render(source: PdfSource) -> bytes:
        if (
            type(source) is not PdfSource
            or type(source.key) is not PdfKey
            or source.key.area is not _AREA
            or type(source.document) is not dict
            or source.document.get("student_id") != source.key.student_id
            or _revision(source.document) != source.revision
        ):
            raise AccessDenied(_DENIED)
        return certification_map_pdf.generate_pdf(source.document, font_path=font)

    return PdfAdapter(load, render)
