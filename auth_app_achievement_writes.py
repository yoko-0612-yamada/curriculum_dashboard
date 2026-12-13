"""Synthetic app adapters for the existing append-only achievement writes."""

from datetime import date
import json
from uuid import uuid4

import certification_map
import certification_results
import next_stage
import tech_map_events
from achievement_access import AchievementAccess, AchievementArea
from achievement_certification import AchievementCertification
from achievement_next_stage import NextStageAccess
from achievement_tech_map import TechMapExperience
from auth_access import AccessDenied
from auth_app_achievement_reads import _roster_ids, _synthetic_certification_status
from auth_app_writes import WriteAction, WriteField
from auth_permissions import Operation
from learning_access import LearningTable
from tech_map_catalog import LEGACY_COMPONENTS, TECHNOLOGY_NAMES
from tech_map_settings import default_config


_TECH_AREA = AchievementArea.TECH_MAP
_CERT_AREA = AchievementArea.CERTIFICATION_MAP
_NEXT_AREA = AchievementArea.NEXT_STAGE
_TECH_TABLE = LearningTable.TECH_EVENTS
_CERT_TABLE = LearningTable.CERT_EVENTS
_NEXT_TABLE = LearningTable.NEXT_STAGE
_DATE_DENIED = "記録日を確認してください。"
_TECHNOLOGY_IDS = {
    name: item_id for item_id, name in TECHNOLOGY_NAMES.items() if item_id not in LEGACY_COMPONENTS
}
_MILESTONES = {
    tech_map_events.MILESTONE_LABELS[item]: item for item in tech_map_events.EXPERIENCE_MILESTONES
}
_CERTIFICATIONS = {
    entry["certification_id"]: f'{entry["category"]} {entry["name"]}'
    for entry in certification_map.catalog() if entry["source"] == "additional"
}


def _day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise AccessDenied(_DATE_DENIED) from None
    if parsed.isoformat() != value:
        raise AccessDenied(_DATE_DENIED)
    return parsed


def _optional_day(value: str) -> date | None:
    return _day(value) if value else None


def _target(access, context, read_table, student_id, area, transaction=None):
    achievement = AchievementAccess(access, read_table, lambda reader, _area: _roster_ids(reader), transaction)
    return achievement, achievement.select(context, area, student_id)


def _tech_choices(access, context, read_table, student_id) -> dict[str, str]:
    achievement, target = _target(access, context, read_table, student_id, _TECH_AREA)

    def project(tables):
        heads = tech_map_events.resolve(tables[_TECH_TABLE]).values()
        eligible = (
            row for row in heads
            if row["event_type"] != "invalidation" and row["milestone"] in tech_map_events.EXPERIENCE_MILESTONES
        )
        return {
            row["event_id"]: (
                f'{TECHNOLOGY_NAMES[row["technology_id"]]} '
                f'{tech_map_events.MILESTONE_LABELS[row["milestone"]]} {row["event_date"]}（記録{position}）'
            )
            for position, row in enumerate(eligible, 1)
        }

    return achievement.view(target, _TECH_AREA, (_TECH_TABLE,), project)


def _tech_record(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _TECH_AREA, transaction)
    feature = TechMapExperience(achievement, lambda _reader: default_config())
    return feature.record(
        target, _TECHNOLOGY_IDS[fields["technology"]], _MILESTONES[fields["milestone"]], _day(fields["event_date"]),
    )


def _tech_correct(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _TECH_AREA, transaction)
    feature = TechMapExperience(achievement, lambda _reader: default_config())
    return feature.correct(target, fields["event_id"], _day(fields["event_date"]), reason=fields["reason"])


def _tech_invalidate(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _TECH_AREA, transaction)
    feature = TechMapExperience(achievement, lambda _reader: default_config())
    return feature.invalidate(target, fields["event_id"], reason=fields["reason"])


def _last_certifications(achievement, target) -> dict[str, dict[str, str]]:
    def project(tables):
        rows = tables[_CERT_TABLE]
        certification_results.resolve(rows)
        return {row["certification_id"]: row for row in rows.to_dict("records")}

    return achievement.view(target, _CERT_AREA, (_CERT_TABLE,), project)


def _cert_choices(access, context, read_table, student_id) -> dict[str, str]:
    achievement, target = _target(access, context, read_table, student_id, _CERT_AREA)
    return {
        row["event_id"]: f'{_CERTIFICATIONS[certification_id]}（{row["exam_date"] or "受験日不明"}）'
        for certification_id, row in _last_certifications(achievement, target).items()
        if row["action"] != "cancellation"
    }


def _cert_registry_choices(_access, _context, _read_table, _student_id) -> dict[str, str]:
    return _CERTIFICATIONS


def _cert_record(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _CERT_AREA, transaction)
    certification_id = fields["certification_id"]
    previous = _last_certifications(achievement, target).get(certification_id)
    feature = AchievementCertification(achievement, _synthetic_certification_status)
    return feature.register(
        target, certification_id, _optional_day(fields["exam_date"]),
        expected_event_id=previous["event_id"] if previous else None,
    )


def _current_cert_id(achievement, target, event_id: str) -> str:
    for certification_id, row in _last_certifications(achievement, target).items():
        if row["event_id"] == event_id and row["action"] != "cancellation":
            return certification_id
    raise AccessDenied("更新する追加検定を確認できません。")


def _cert_correct(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _CERT_AREA, transaction)
    event_id = fields["event_id"]
    certification_id = _current_cert_id(achievement, target, event_id)
    feature = AchievementCertification(achievement, _synthetic_certification_status)
    return feature.correct(target, certification_id, event_id, _optional_day(fields["exam_date"]))


def _cert_cancel(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _CERT_AREA, transaction)
    event_id = fields["event_id"]
    certification_id = _current_cert_id(achievement, target, event_id)
    feature = AchievementCertification(achievement, _synthetic_certification_status)
    return feature.cancel(target, certification_id, event_id)


_NO_ANSWER = {
    next_stage.STATUS["not_asked"]: "not_asked",
    next_stage.STATUS["unanswered"]: "unanswered",
}
_ANSWER_IDS = {
    question: {label: answer_id for answer_id, label in definition[2].items()}
    for question, definition in next_stage.QUESTIONS.items()
}
_ANSWER_STATES = {label: key for key, label in next_stage.STATUS.items()}
_NEXT_RESPONSE_FIELDS = tuple(field for field in next_stage.COLS if field.partition("_")[0] in {
    *next_stage.QUESTIONS, *next_stage.FREE,
})


def _next_answers(fields: dict[str, str]) -> dict[str, str]:
    """Build fresh answer input without preloading any recorded response."""
    answers = {"answered_date": _day(fields["answered_date"]).isoformat()}
    for question, choices in _ANSWER_IDS.items():
        choice = fields[f"{question}_choice"]
        if choice in _NO_ANSWER:
            status = _NO_ANSWER[choice]
            values = []
        else:
            status = "answered"
            values = [{"answer_id": choices[choice], "interest_level": None}]
        answers[f"{question}_status"] = status
        answers[f"{question}_answers"] = json.dumps(values)
    for question in next_stage.FREE:
        answers[f"{question}_status"] = _ANSWER_STATES[fields[f"{question}_status"]]
        answers[f"{question}_memo"] = fields[f"{question}_memo"]
    return answers


def _next_choices(access, context, read_table, student_id) -> dict[str, str]:
    achievement, target = _target(access, context, read_table, student_id, _NEXT_AREA)
    feature = NextStageAccess(achievement, _roster_ids)
    return {
        row.response_id: f"{row.answered_date}（会話記録{position}）"
        for position, row in enumerate(feature.conversations(target).itertuples(index=False), 1)
    }


def _next_record(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _NEXT_AREA, transaction)
    feature = NextStageAccess(achievement, _roster_ids)
    return feature.register(target, uuid4().hex, _next_answers(fields))


def _next_correct(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _NEXT_AREA, transaction)
    event_id = fields["event_id"]

    def keep_existing_answers(tables):
        rows = tables[_NEXT_TABLE]
        matches = rows.loc[rows["response_id"].eq(event_id)]
        if len(matches) != 1 or next_stage.is_invalidation(matches.iloc[0]):
            raise AccessDenied("更新する会話記録を確認できません。")
        return matches.iloc[0][list(_NEXT_RESPONSE_FIELDS)].to_dict()

    answers = achievement.view(target, _NEXT_AREA, (_NEXT_TABLE,), keep_existing_answers)
    answers["answered_date"] = _day(fields["answered_date"]).isoformat()
    feature = NextStageAccess(achievement, _roster_ids)
    return feature.correct(target, uuid4().hex, event_id, answers, reason=fields["reason"])


def _next_invalidate(access, context, read_table, transaction, student_id, fields):
    achievement, target = _target(access, context, read_table, student_id, _NEXT_AREA, transaction)
    feature = NextStageAccess(achievement, _roster_ids)
    return feature.invalidate(target, uuid4().hex, fields["event_id"], reason=fields["reason"])


_TECH_DAY = WriteField("event_date", "記録日（YYYY-MM-DD）")
_TECH_REF = WriteField("event_id", "更新する学習経験", choices=_tech_choices)
_CERT_DAY = WriteField("exam_date", "受験日（YYYY-MM-DD・不明なら空欄）")
_CERT_REF = WriteField("event_id", "更新する追加検定", choices=_cert_choices)
_NEXT_REF = WriteField("event_id", "更新する会話記録", choices=_next_choices)
_REASON = WriteField("reason", "理由（必須）")
_NEXT_DAY = WriteField("answered_date", "会話日（YYYY-MM-DD）")
_NEXT_ANSWERS = (
    _NEXT_DAY,
    *(
        WriteField(f"{question}_choice", f"{question.upper()} {definition[1]}", (*_NO_ANSWER, *_ANSWER_IDS[question]))
        for question, definition in next_stage.QUESTIONS.items()
    ),
    *(
        field
        for question, label in next_stage.FREE.items()
        for field in (
            WriteField(
                f"{question}_status", f"{question.upper()} 回答状態",
                (next_stage.STATUS["not_asked"], next_stage.STATUS["unanswered"], next_stage.STATUS["answered"]),
            ),
            WriteField(f"{question}_memo", f"{question.upper()} {label}"),
        )
    ),
)

ACHIEVEMENT_WRITE_ACTIONS = (
    WriteAction(
        "TECH MAP", "tech_record", "学習経験を登録", Operation.REGISTER,
        (WriteField("technology", "技術", tuple(_TECHNOLOGY_IDS)),
         WriteField("milestone", "記録内容", tuple(_MILESTONES)), _TECH_DAY),
        _tech_record, table=_TECH_TABLE,
    ),
    WriteAction(
        "TECH MAP", "tech_correct", "学習経験の日付を訂正", Operation.CORRECT,
        (_TECH_REF, _TECH_DAY, _REASON), _tech_correct, table=_TECH_TABLE,
    ),
    WriteAction(
        "TECH MAP", "tech_invalidate", "学習経験を無効化", Operation.CANCEL,
        (_TECH_REF, _REASON), _tech_invalidate, table=_TECH_TABLE,
    ),
    WriteAction(
        "CERTIFICATION MAP", "cert_register", "追加検定の合格を登録", Operation.REGISTER,
        (WriteField("certification_id", "追加検定", choices=_cert_registry_choices), _CERT_DAY),
        _cert_record, table=_CERT_TABLE,
    ),
    WriteAction(
        "CERTIFICATION MAP", "cert_correct", "追加検定の受験日を訂正", Operation.CORRECT,
        (_CERT_REF, _CERT_DAY), _cert_correct, table=_CERT_TABLE,
    ),
    WriteAction(
        "CERTIFICATION MAP", "cert_cancel", "追加検定の合格を取消", Operation.CANCEL,
        (_CERT_REF,), _cert_cancel, table=_CERT_TABLE,
    ),
    WriteAction(
        "NEXT STAGE", "next_register", "会話記録を登録", Operation.REGISTER,
        _NEXT_ANSWERS, _next_record, table=_NEXT_TABLE,
    ),
    WriteAction(
        "NEXT STAGE", "next_correct", "会話記録の日付を訂正", Operation.CORRECT,
        (_NEXT_REF, _NEXT_DAY, _REASON), _next_correct, table=_NEXT_TABLE,
    ),
    WriteAction(
        "NEXT STAGE", "next_invalidate", "会話記録を無効化", Operation.CANCEL,
        (_NEXT_REF, _REASON), _next_invalidate, table=_NEXT_TABLE,
    ),
)
ACHIEVEMENT_WRITE_TABLES = frozenset({_TECH_TABLE, _CERT_TABLE, _NEXT_TABLE})
