"""Goal planning controls for the existing curriculum and progress screens."""

from collections import Counter
from dataclasses import dataclass
from datetime import date

import pandas as pd
import streamlit as st

from goal_plan import (
    GoalItem, GoalPlan, active_goal, archive_goal, load_goal_state, next_goal_task,
    progress_status, save_goal_plan, save_goal_priority,
)


@dataclass(frozen=True)
class CatalogTask:
    name: str
    group_name: str
    owner: str

    @property
    def label(self):
        return f"{self.name} ｜ {self.group_name}"


def build_goal_catalog(curriculum_tasks, kentei_tasks, courses):
    course_names = dict(zip(courses.get("course_id", ()), courses.get("course_name", ())))
    catalog = {}
    ambiguous = set()
    for kind, tasks, group_column in (
        ("curriculum", curriculum_tasks, "course_id"), ("kentei", kentei_tasks, "grade"),
    ):
        rows = tasks.reindex(columns=[group_column, "task_id", "task_name", "order", "student_id"]).fillna("")
        rows = rows.assign(sort_order=pd.to_numeric(rows["order"], errors="coerce"))
        for group, task_id, name, _, owner, _ in rows.sort_values("sort_order", kind="stable").itertuples(
            index=False, name=None,
        ):
            group, task_id = str(group).strip(), str(task_id).strip()
            if not group or not task_id:
                continue
            key = (kind, group, task_id)
            if key in catalog:
                ambiguous.add(key)
            group_name = str(course_names.get(group, "")).strip() or group
            if kind == "kentei":
                group_name = f"検定 {group.removesuffix('級')}級"
            catalog[key] = CatalogTask(str(name).strip() or task_id, group_name, str(owner).strip())
    return {key: task for key, task in catalog.items() if key not in ambiguous}


def _task_caption(catalog, priorities, key):
    task = catalog.get(key)
    text = task.label if task else f"現在の課題一覧にない課題（{key[2]}）"
    return ("⭐ " if key in priorities else "") + text


def _choice_label(catalog, priorities, choices):
    labels = [_task_caption(catalog, priorities, key) for key in choices]
    counts = Counter(labels)
    labels_by_key = dict(zip(choices, labels))
    return lambda key: (
        f"{labels_by_key[key]}（{key[2]}）"
        if counts[labels_by_key[key]] > 1 else labels_by_key[key]
    )


def render_goal_priority(path, kind, load_catalog):
    if not st.toggle("課題の⭐を設定", key=f"goal_priority_editor_{kind}"):
        return
    try:
        state = load_goal_state(path)
    except (OSError, ValueError):
        st.error("優先課題の設定を読み込めません。")
        return
    catalog = load_catalog()
    choices = [key for key in catalog if key[0] == kind]
    if not choices:
        st.info("優先課題を設定できる登録済み課題がありません。")
        return
    key = st.selectbox(
        "優先度を変更する課題", choices, index=None,
        format_func=_choice_label(catalog, state.priorities, choices),
        key=f"goal_priority_task_{kind}",
    )
    if key is not None:
        prioritized = key in state.priorities
        if st.button("⭐を外す" if prioritized else "⭐を付ける", key=f"goal_priority_save_{kind}"):
            try:
                save_goal_priority(path, state, key, not prioritized)
            except (OSError, ValueError) as error:
                st.error(f"優先課題を保存できませんでした。{error}")
            else:
                st.rerun()


def attendance_goal_task(path, student_id, *, load_catalog, curriculum_progress, kentei_progress):
    """Read the next planned task for an opened attendance row."""
    try:
        state = load_goal_state(path)
    except (OSError, ValueError):
        return None
    plan = active_goal(state, student_id)
    if plan is None:
        return None
    catalog, progress = _student_goal_tasks(
        student_id, load_catalog, curriculum_progress, kentei_progress,
    )
    task = next_goal_task(plan, catalog, progress)
    return _task_caption(catalog, state.priorities, task) if task is not None else None


def render_student_goal(
    path, student_id, student_label, today, *, load_catalog, curriculum_progress,
    kentei_progress, progress_available, count_lessons,
):
    """Return whether a saved goal owns the ordinary next-task hint."""
    try:
        state = load_goal_state(path)
    except (OSError, ValueError):
        st.warning("目標計画を読み込めません。")
        return False
    plan = active_goal(state, student_id)
    opened = st.toggle(
        "目標計画を見る・編集する" if plan else "目標計画を作る",
        key=f"goal_editor_{student_id}",
    )
    if not (plan or opened):
        return False
    if not progress_available:
        st.warning("進捗記録を読み込めないため、目標計画の候補を確認できません。")
        return plan is not None
    catalog, progress = _student_goal_tasks(
        student_id, load_catalog, curriculum_progress, kentei_progress,
    )
    if plan:
        next_task = next_goal_task(plan, catalog.keys(), progress)
        st.text(f"目標　{plan.goal}　期限 {plan.deadline:%Y/%m/%d}")
        if next_task is not None:
            st.text("次の課題　" + _task_caption(catalog, state.priorities, next_task))
        elif any(item.decision == "planned" and item.key not in progress for item in plan.items):
            st.info("計画にある課題が現在の課題一覧で見つかりません。")
        else:
            st.caption("計画に取り組む課題が残っていません。")
    if opened:
        _render_goal_editor(path, state, plan, student_id, student_label, today, catalog, progress, count_lessons)
    return plan is not None


def _student_goal_tasks(student_id, load_catalog, curriculum_progress, kentei_progress):
    catalog = {
        key: task for key, task in load_catalog().items() if task.owner in ("", student_id)
    }
    progress = progress_status(
        student_id, _student_progress_records(curriculum_progress, student_id),
        _student_progress_records(kentei_progress, student_id),
    )
    return catalog, progress


def _student_progress_records(frame, student_id):
    return frame.loc[frame["student_id"].eq(student_id)].to_dict("records")


def _render_goal_editor(path, state, plan, sid, student_label, today, catalog, progress, count_lessons):
    draft_key = f"goal_draft_{sid}"

    def reset_draft():
        for key in (draft_key, f"goal_name_{sid}", f"goal_deadline_{sid}"):
            st.session_state.pop(key, None)

    if st.session_state.pop(f"goal_reset_{sid}", False):
        reset_draft()
    if draft_key not in st.session_state:
        st.session_state[draft_key] = (state, list(plan.items) if plan else [])
    base, items = st.session_state[draft_key]

    st.markdown("#### 目標計画")
    st.text(student_label)
    goal = st.text_input("目標", value=plan.goal if plan else "", key=f"goal_name_{sid}",
                         placeholder="例 3月に検定4級を受ける")
    deadline = st.date_input("期限", value=plan.deadline if plan else None, key=f"goal_deadline_{sid}",
                             min_value=date(2000, 1, 1), max_value=date(9998, 12, 31))
    if deadline is not None:
        try:
            capacity = count_lessons(sid, today, deadline)
        except (OSError, ValueError):
            st.warning("残りの授業回数を確認できません。予定と月の契約回数を確認してください。")
        else:
            st.caption(f"残りの授業　登録済み {capacity.confirmed}回 ／ 見込み {capacity.estimated}回")
            if capacity.unestimated_months:
                st.caption("見込みを算出していない月　" + "、".join(capacity.unestimated_months))

    used = {item.key for item in items}
    pending = [key for key in catalog if key not in progress and key not in used]
    candidates_column, plan_column = st.columns(2, gap="medium")
    with candidates_column:
        st.markdown("##### 課題を選ぶ")
        kind = st.selectbox("課題の種類", ("すべて", "カリキュラム", "検定対策"), key=f"goal_kind_{sid}")
        if kind != "すべて":
            pending = [key for key in pending if key[0] == ("curriculum" if kind == "カリキュラム" else "kentei")]
        groups = {(key[0], key[1]): catalog[key].group_name for key in pending}
        group = st.selectbox(
            "コース・級", [None, *groups],
            format_func=lambda key: groups.get(key, "すべて"), key=f"goal_group_{sid}",
        )
        if group is not None:
            pending = [key for key in pending if key[:2] == group]
        pending.sort(key=lambda key: key not in state.priorities)
        picked = st.multiselect(
            "取り組む、または今回省く課題", pending, format_func=_choice_label(catalog, state.priorities, pending),
            key=f"goal_candidates_{sid}",
        )
        add, omit = st.columns(2)
        if add.button("選んだ課題を追加", disabled=not picked, key=f"goal_add_{sid}"):
            items.extend(GoalItem(key, "planned") for key in picked)
            st.rerun()
        if omit.button("今回は省く", disabled=not picked, key=f"goal_omit_{sid}",
                       help="この目標での省略として計画に保存します。"):
            items.extend(GoalItem(key, "omit") for key in picked)
            st.rerun()

    with plan_column:
        if items:
            st.markdown("##### この子の計画")
            indices_by_key = {item.key: index for index, item in enumerate(items)}
            planned_count = 0
            labels = {}
            for item in items:
                task_label = _task_caption(catalog, state.priorities, item.key)
                if item.decision == "omit":
                    labels[item.key] = f"今回は省く ｜ {task_label}"
                else:
                    planned_count += 1
                    status = progress.get(item.key, "予定" if item.key in catalog else "課題を確認")
                    labels[item.key] = f"{planned_count}. {task_label} ｜ {status}"
                st.text(labels[item.key])
            chosen = st.selectbox(
                "順番の変更・取り消しをする課題", list(indices_by_key), index=None,
                format_func=labels.__getitem__, key=f"goal_edit_item_{sid}",
            )
            if chosen is not None:
                index = indices_by_key[chosen]
                ordered = [i for i, item in enumerate(items) if item.decision == "planned"]
                position = ordered.index(index) if index in ordered else None
                up, down, remove = st.columns(3)
                if up.button("上へ", disabled=position is None or position == 0, key=f"goal_up_{sid}"):
                    previous = ordered[position - 1]
                    items[previous], items[index] = items[index], items[previous]
                    st.rerun()
                if down.button("下へ", disabled=position is None or position == len(ordered) - 1, key=f"goal_down_{sid}"):
                    following = ordered[position + 1]
                    items[following], items[index] = items[index], items[following]
                    st.rerun()
                if remove.button("計画から外す", key=f"goal_remove_{sid}"):
                    items.pop(index)
                    st.rerun()

    if progress and st.toggle("完了・スキップ済みの課題を見る", key=f"goal_actual_history_{sid}"):
        displayed_history = [
            {"状態": status, "課題": _task_caption(catalog, state.priorities, key)}
            for key, status in progress.items()
        ]
        st.dataframe(displayed_history, hide_index=True)

    concurrent_edit = active_goal(base, sid) != plan
    if concurrent_edit:
        st.warning("保存済みの計画が別の画面で更新されています。")
        st.button("保存した計画を読み直す", on_click=reset_draft, key=f"goal_reload_{sid}")

    if st.button("計画を保存", key=f"goal_save_{sid}", type="primary",
                 disabled=concurrent_edit or not goal.strip() or deadline is None):
        try:
            saved = save_goal_plan(path, state, GoalPlan(sid, goal.strip(), deadline, tuple(items)),
                                   catalog.keys(), progress)
        except (OSError, ValueError) as error:
            st.error(f"計画を保存できませんでした。入力は残っています。{error}")
        else:
            st.session_state[draft_key] = (saved, list(items))
            st.session_state[f"goal_saved_{sid}"] = True
            st.rerun()
    if st.session_state.pop(f"goal_saved_{sid}", False):
        st.success("目標計画を保存しました。")

    history = [old for old in state.plans if old.student_id == sid and old.archived]
    if history:
        with st.expander("終了した目標計画"):
            for old in reversed(history):
                st.text(f"{old.goal}　期限 {old.deadline:%Y/%m/%d}")
                for item in old.items:
                    status = "今回は省く" if item.decision == "omit" else progress.get(item.key, "計画")
                    st.text(f"{status} ｜ {_task_caption(catalog, state.priorities, item.key)}")
    if plan and not concurrent_edit and st.button("計画を終了して履歴に残す", key=f"goal_archive_{sid}"):
        try:
            archive_goal(path, state, sid)
        except (OSError, ValueError) as error:
            st.error(f"計画を終了できませんでした。{error}")
        else:
            st.session_state[f"goal_reset_{sid}"] = True
            st.rerun()
