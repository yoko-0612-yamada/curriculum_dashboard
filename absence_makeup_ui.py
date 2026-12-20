"""Register or manage a makeup from a saved absence."""

from collections import Counter
from contextlib import nullcontext

import streamlit as st


_PREFIX = "absence_transfer_"
_LINKED_INPUTS = ("change_date", "change_slot", "cancel_confirmed")
_LINKED_FIELDS = ("linked_action", *_LINKED_INPUTS)
_DESTINATION_FIELDS = ("destination_date", "destination_slot", "reviewed")
_SOURCE_FIELDS = ("source_slot", "mode", *_DESTINATION_FIELDS, *_LINKED_FIELDS)


def _reset(*fields):
    for field in fields:
        st.session_state.pop(_PREFIX + field, None)


def _select(label, field, labels, *, reset=(), default=None, select_single=True):
    key = _PREFIX + field
    if st.session_state.get(key) not in labels:
        st.session_state.pop(key, None)
    options = list(labels)
    index = options.index(default) if default in labels else (0 if select_single and len(options) == 1 else None)
    return st.selectbox(
        label,
        options,
        index=index,
        format_func=labels.__getitem__,
        key=key,
        on_change=_reset,
        args=reset,
    )


def _show_review(message, target=None):
    message = message or "記録の状態を確認してください。"
    if message.startswith("要確認"):
        st.warning(message)
    else:
        st.warning(f"要確認｜{message}")
    if target is not None:
        day, slot = target
        st.caption(f"記録上の振替先｜{day:%Y/%m/%d}・{slot}コマ")


def open_absence_makeup_for_student(day, student_id):
    state = st.session_state
    state[_PREFIX + "origin"] = (day, student_id)
    if (
        state.get(_PREFIX + "open")
        and state.get(_PREFIX + "source_date") == day
        and state.get(_PREFIX + "student") == student_id
    ):
        return
    _reset("source_date", "student", "select_student_manually", *_SOURCE_FIELDS)
    state[_PREFIX + "open"] = True
    state[_PREFIX + "requested_source"] = (day, student_id)


def absence_makeup_opened_from(day, student_id):
    state = st.session_state
    return state.get(_PREFIX + "open", False) and state.get(_PREFIX + "origin") == (day, student_id)


def render_absence_makeup(today, load_workspace, *, blocked=False, content=None):
    if not st.toggle("欠席・振替", key=_PREFIX + "open"):
        _reset("snapshot_token", "requested_source", "select_student_manually", "origin")
        return

    with content if content is not None else nullcontext():
        flash = st.session_state.pop(_PREFIX + "flash", "")
        if flash:
            st.success(flash)
        if blocked:
            st.warning("振替を保存するには、カレンダーの月予定一覧の変更を保存または破棄してください。")

        try:
            workspace = load_workspace()
            snapshot_key = _PREFIX + "snapshot_token"
            previous_snapshot = st.session_state.get(snapshot_key)
            stale = previous_snapshot is not None and previous_snapshot != workspace.snapshot_token
            st.session_state[snapshot_key] = workspace.snapshot_token
            if stale:
                _reset("reviewed", *_LINKED_FIELDS)
                st.warning("予定や欠席の記録が更新されました。表示を確認してから、もう一度振替を保存してください。")
            _render_absence_makeup(today, workspace, blocked=blocked, stale=stale)
        except ValueError as exc:
            st.warning(str(exc))
        except OSError:
            st.error("振替の記録を読み込み、または保存できませんでした。予定を開き直して確認してください。")


def _render_absence_makeup(today, workspace, *, blocked, stale):
    min_day = min([today, *workspace.absence_days()])
    source_date_key = _PREFIX + "source_date"
    requested = st.session_state.pop(_PREFIX + "requested_source", None)
    if requested is not None:
        requested_day, student_id = requested
        if min_day <= requested_day <= today:
            st.session_state[source_date_key] = requested_day
        if student_id in workspace.absences(requested_day):
            st.session_state[_PREFIX + "student"] = student_id
        else:
            st.session_state[_PREFIX + "select_student_manually"] = True
            _show_review("選んだ生徒の欠席記録を確認できません。元の授業日と生徒を選び直してください。")

    selected_day = st.session_state.get(source_date_key)
    if selected_day is None or not min_day <= selected_day <= today:
        _reset("student", *_SOURCE_FIELDS)
        st.session_state[source_date_key] = today
    source_day = st.date_input(
        "元の授業日",
        value=None,
        min_value=min_day,
        max_value=today,
        key=source_date_key,
        on_change=_reset,
        args=("student", "select_student_manually", "origin", *_SOURCE_FIELDS),
    )
    students = workspace.absences(source_day)
    if not students:
        st.info("この日の欠席記録はありません。")
        return

    counts = Counter(students.values())
    student_labels = {
        sid: (f"{name}（{sid}）" if counts[name] > 1 else name) if name else sid
        for sid, name in students.items()
    }
    sid = _select(
        "欠席した生徒", "student", student_labels,
        reset=("origin", *_SOURCE_FIELDS),
        select_single=not st.session_state.get(_PREFIX + "select_student_manually", False),
    )
    if sid is None:
        return

    sources = workspace.sources(source_day, sid)
    if not sources:
        _show_review("欠席した元のコマを確認できません。")
        return
    if len(sources) == 1:
        source_slot = next(iter(sources))
        st.caption(f"元のコマ｜{sources[source_slot]}")
    else:
        source_slot = _select(
            "元のコマ", "source_slot", sources, reset=("mode", *_DESTINATION_FIELDS, *_LINKED_FIELDS),
        )
        if source_slot is None:
            return

    status = workspace.status(sid, source_day, source_slot)
    if status.state == "linked" and status.target is not None:
        _render_linked_makeup(
            workspace, sid, source_day, source_slot, status.target,
            disabled=blocked or stale, can_change=getattr(status, "can_change", True),
        )
        return
    if status.state not in ("ready", "review"):
        _show_review(status.message, status.target)
        return
    needs_review = status.state == "review"
    if needs_review:
        _show_review(status.message, status.target)

    existing_label = "既存の予定と結び付ける"
    new_label = "新しい予定を登録"
    mode = st.radio(
        "振替先の登録方法",
        [existing_label, new_label],
        index=0 if needs_review else 1,
        horizontal=True,
        key=_PREFIX + "mode",
        on_change=_reset,
        args=_DESTINATION_FIELDS,
    )
    existing = mode == existing_label
    target_day = st.date_input(
        "振替日",
        value=status.target[0] if existing and status.target is not None else today,
        key=_PREFIX + "destination_date",
        on_change=_reset,
        args=("destination_slot", "reviewed"),
    )
    destinations = workspace.destination_slots(sid, target_day, existing=existing)
    if not destinations:
        st.info("この日に結び付けられる予定はありません。" if existing else "この日に選べるコマはありません。")
        return
    target_slot = _select("振替先のコマ", "destination_slot", destinations, reset=("reviewed",))
    if target_slot is None:
        return

    confirmed = False
    if needs_review and not existing:
        confirmed = st.checkbox(
            "既存の予定を確認し、この欠席の振替が未登録であることを確認しました",
            key=_PREFIX + "reviewed",
        )
    save_disabled = blocked or (needs_review and not existing and not confirmed)
    if st.button(
        "振替を保存",
        type="primary",
        key=_PREFIX + "save",
        disabled=save_disabled,
    ) and not save_disabled and not stale:
        workspace.save(
            sid, source_day, source_slot, target_day, target_slot,
            existing=existing, confirmed_unregistered=confirmed,
        )
        st.session_state[_PREFIX + "flash"] = (
            "既存の予定と結び付けました。" if existing else "振替予定を登録しました。"
        )
        _reset("snapshot_token")
        st.rerun()


def _finish_linked_operation(message):
    st.session_state[_PREFIX + "flash"] = message
    _reset("snapshot_token", "mode", "destination_date", "destination_slot", "reviewed", *_LINKED_FIELDS)
    st.rerun()


def _render_linked_makeup(workspace, sid, source_day, source_slot, target, *, disabled, can_change):
    target_day, target_slot = target
    st.success(f"振替済み｜{target_day:%Y/%m/%d}・{target_slot}コマ")
    actions = ["日程を変更", "振替を取り消す"] if can_change else ["振替を取り消す"]
    if not can_change:
        st.caption("外部受付で登録された予定です。日程の変更は受付元で行ってください。")
    if st.session_state.get(_PREFIX + "linked_action") not in actions:
        _reset("linked_action", *_LINKED_INPUTS)
    action = st.radio(
        "振替先の操作",
        actions,
        index=None,
        horizontal=True,
        key=_PREFIX + "linked_action",
        on_change=_reset,
        args=_LINKED_INPUTS,
    )
    if action == "日程を変更":
        new_day = st.date_input(
            "変更後の振替日",
            value=target_day,
            key=_PREFIX + "change_date",
            on_change=_reset,
            args=("change_slot",),
        )
        slots = workspace.destination_slots(sid, new_day, existing=False)
        if not slots:
            st.info("この日に選べるコマはありません。")
            return
        new_slot = _select("変更後のコマ", "change_slot", slots, default=target_slot)
        if new_slot is None:
            return
        unchanged = (new_day, new_slot) == target
        if unchanged:
            st.caption("現在と同じ日付・コマです。")
        save_disabled = disabled or unchanged
        if st.button(
            "日程変更を保存", type="primary", key=_PREFIX + "change_save", disabled=save_disabled
        ) and not save_disabled:
            workspace.change(sid, source_day, source_slot, new_day, new_slot)
            _finish_linked_operation("振替先の日程を変更しました。")
    elif action == "振替を取り消す":
        confirmed = st.checkbox(
            "振替先の予定を取り消すことを確認しました",
            key=_PREFIX + "cancel_confirmed",
        )
        save_disabled = disabled or not confirmed
        if st.button(
            "振替の取消を保存", type="primary", key=_PREFIX + "cancel_save", disabled=save_disabled
        ) and not save_disabled:
            workspace.cancel(sid, source_day, source_slot)
            _finish_linked_operation("振替を取り消しました。元の欠席から再登録できます。")
