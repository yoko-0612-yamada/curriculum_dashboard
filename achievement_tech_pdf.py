"""Provide TECH MAP's printable projection to the isolated PDF service."""

from collections.abc import Callable
from copy import deepcopy
from datetime import date
from pathlib import Path

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea, AchievementTarget
from achievement_pdf import PdfAdapter, PdfKey, PdfSource
from auth_access import AccessDenied
from learning_access import LearningTable
from tech_map_pdf import generate_pdf, prepare_pdf
from tech_map_review import build_review, signature


_AREA = AchievementArea.TECH_MAP
_OUTPUT_VERSION = "tech_map_pdf_1"
_DENIED = "対象生徒のTECH MAP掲載内容を確認できません。"


def _student_snapshot(students: pd.DataFrame, student_id: str, status_display: Callable, day: date) -> dict:
    if len(students) != 1 or not students["student_id"].eq(student_id).all() or "display_name" not in students:
        raise AccessDenied(_DENIED)
    name = students["display_name"].iloc[0]
    if type(name) is not str or not name.strip():
        raise AccessDenied(_DENIED)
    statuses = status_display(students.copy(), day)
    if not isinstance(statuses, pd.DataFrame) or len(statuses) != 1 or not {"状態", "状態確認"}.issubset(statuses.columns):
        raise AccessDenied(_DENIED)
    state, warning = statuses[["状態", "状態確認"]].iloc[0]
    if type(state) is not str or not state or type(warning) is not str:
        raise AccessDenied(_DENIED)
    return {"name": name.strip(), "state": state, "warning": warning, "master_known": True}


def _source_courses(read_courses: Callable[[], pd.DataFrame] | None, history: pd.DataFrame) -> pd.DataFrame | None:
    if read_courses is None:
        return None
    course_ids = set(history["source_course_id"]) - {""}
    if not course_ids:
        return None
    courses = read_courses()
    if not isinstance(courses, pd.DataFrame) or not courses.columns.is_unique or "course_id" not in courses:
        raise AccessDenied(_DENIED)
    columns = [column for column in ("course_id", "is_active") if column in courses]
    if any(not courses[column].map(lambda value: type(value) is str).all() for column in columns):
        raise AccessDenied(_DENIED)
    return courses.loc[courses["course_id"].isin(course_ids), columns].copy()


def make_tech_map_pdf_adapter(
    achievement: AchievementAccess,
    read_display: Callable[[], dict],
    status_display: Callable[[pd.DataFrame, date], pd.DataFrame],
    *,
    font_path: str | Path,
    read_courses: Callable[[], pd.DataFrame] | None = None,
) -> PdfAdapter:
    """Use trusted snapshot callbacks and an explicitly configured local font.

    Readers must refer to the same consistent snapshot when the PDF service
    checks or commits a publication. The PDF service binds teacher confirmation
    to the returned revision. The adapter has no record, progress, or file write
    callback and never accepts a destination or font from a user request.
    """
    font = Path(font_path)
    if not font.is_absolute():
        raise ValueError("TECH MAPのPDF用フォントは絶対パスで指定してください。")

    def load(target: AchievementTarget) -> PdfSource:
        def project(sources):
            day = date.today()
            student_id = target.student_id
            student = _student_snapshot(sources[LearningTable.STUDENTS], student_id, status_display, day)
            history = sources[LearningTable.TECH_EVENTS]
            if not history["student_id"].eq(student_id).all():
                raise AccessDenied(_DENIED)
            config = deepcopy(read_display())
            courses = _source_courses(read_courses, history)
            review = build_review(student_id, student, config, history, courses)
            document = prepare_pdf(review, review, acknowledged=True, created_on=day)
            revision = signature((_OUTPUT_VERSION, review["signature"]))
            return PdfSource(PdfKey(_AREA, student_id), revision, document)

        return achievement.view(target, _AREA, (LearningTable.STUDENTS, LearningTable.TECH_EVENTS), project)

    def render(source: PdfSource) -> bytes:
        if type(source) is not PdfSource or source.key.area is not _AREA:
            raise AccessDenied(_DENIED)
        return generate_pdf(source.document, font_path=font)

    return PdfAdapter(load, render)
