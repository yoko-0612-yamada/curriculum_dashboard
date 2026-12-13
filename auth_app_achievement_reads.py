"""Read-only achievement projections for the synthetic dashboard."""

from datetime import date

import pandas as pd

from achievement_access import AchievementAccess, AchievementArea
from achievement_certification import AchievementCertification
from achievement_next_stage import NextStageAccess
from auth_access import AccessDenied
from auth_permissions import Operation, _valid_id
from certification_map import catalog as certification_catalog
from learning_access import LearningTable, read_learning_table
import tech_map_events
from tech_map_catalog import TECHNOLOGY_NAMES


_AREAS = {
    "TECH MAP": AchievementArea.TECH_MAP,
    "CERTIFICATION MAP": AchievementArea.CERTIFICATION_MAP,
    "NEXT STAGE": AchievementArea.NEXT_STAGE,
}
ACHIEVEMENT_PAGES = tuple(_AREAS)
ACHIEVEMENT_READ_TABLES = frozenset({
    LearningTable.STUDENTS, LearningTable.TECH_EVENTS, LearningTable.EXAM_RESULTS,
    LearningTable.CERT_EVENTS, LearningTable.NEXT_STAGE,
})
_CERTIFICATION_ACTIONS = {"record": "新規記録", "correction": "訂正", "cancellation": "取消"}
_CONVERSATION_EVENTS = {"registration": "登録", "correction": "訂正", "invalidation": "無効化"}
_DENIED = "学習成果へのアクセスを確認できません。"


def _roster_ids(reader):
    """Use the synthetic roster as the supplied eligibility set."""
    roster = read_learning_table(reader, LearningTable.STUDENTS, ("student_id",))
    return tuple(student_id for student_id in roster["student_id"].unique() if _valid_id(student_id))


def _achievement(access, read_table):
    return AchievementAccess(access, read_table, lambda reader, _area: _roster_ids(reader))


def achievement_candidates(access, context, read_table, page):
    area = _AREAS.get(page)
    scope = access.student_access(context, Operation.READ)
    if area is None or scope is None:
        raise AccessDenied(_DENIED)
    candidates = _achievement(access, read_table).list_candidates(context, area)
    if access.student_access(context, Operation.READ) != scope:
        raise AccessDenied(_DENIED)
    return tuple(candidate for candidate in candidates if scope.includes(candidate.student_id))


def _tech_map(achievement, target):
    def project(tables):
        rows = tables[LearningTable.TECH_EVENTS]
        active_by_technology = {}
        for event in tech_map_events.resolve(rows).values():
            if event["event_type"] != "invalidation":
                active_by_technology.setdefault(event["technology_id"], []).append(event)

        status = []
        for technology_id, name in TECHNOLOGY_NAMES.items():
            best, _, label = tech_map_events.presentation(active_by_technology.get(technology_id, ()))
            status.append((name, label, best["event_date"] if best else ""))
        history = [
            (
                TECHNOLOGY_NAMES[event.technology_id], tech_map_events.EVENT_LABELS[event.event_type],
                tech_map_events.MILESTONE_LABELS[event.milestone], event.event_date,
            )
            for event in rows.itertuples(index=False)
        ]
        return {
            "学習経験": pd.DataFrame.from_records(status, columns=("技術", "状態", "記録日")),
            "学習経験の履歴": pd.DataFrame.from_records(history, columns=("技術", "操作", "状態", "記録日")),
        }

    return achievement.view(target, AchievementArea.TECH_MAP, (LearningTable.TECH_EVENTS,), project)


def _synthetic_certification_status(students, _day):
    # Eligibility already came from the synthetic roster. Expose no enrollment claim.
    return pd.DataFrame({"状態": "", "状態確認": ""}, index=students.index)


def _certification_map(achievement, target):
    review = AchievementCertification(achievement, _synthetic_certification_status).review(target)
    labels = {entry["certification_id"]: (entry["category"], entry["name"]) for entry in certification_catalog()}
    history = (
        (*labels[event.certification_id], _CERTIFICATION_ACTIONS[event.action], event.exam_date)
        for event in review.history
    )
    return {
        "合格した検定": pd.DataFrame.from_records(
            [(card.category, card.name, card.exam_date) for card in review.cards],
            columns=("検定", "級", "受験日"),
        ),
        "追加検定の履歴": pd.DataFrame.from_records(history, columns=("検定", "級", "操作", "受験日")),
    }


def _next_stage(achievement, target):
    conversations = NextStageAccess(achievement, _roster_ids).conversations(target)
    return {
        "会話記録": pd.DataFrame.from_records(
            [
                (date.fromisoformat(row.answered_date).isoformat(), row.questionnaire_version, _CONVERSATION_EVENTS[row.event])
                for row in conversations.itertuples(index=False)
            ],
            columns=("回答日", "設問版", "記録種別"),
        ),
    }


_VIEWS = {
    AchievementArea.TECH_MAP: _tech_map,
    AchievementArea.CERTIFICATION_MAP: _certification_map,
    AchievementArea.NEXT_STAGE: _next_stage,
}


def achievement_view(access, context, read_table, page, student_id):
    area = _AREAS.get(page)
    if area is None or not access.permits_students(context, Operation.LIST, (student_id,)):
        raise AccessDenied(_DENIED)
    achievement = _achievement(access, read_table)
    target = achievement.select(context, area, student_id)
    result = _VIEWS[area](achievement, target)
    if not access.permits_students(context, Operation.LIST, (student_id,)):
        raise AccessDenied(_DENIED)
    return result
