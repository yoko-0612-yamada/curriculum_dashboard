"""The attendance entry point for registering a makeup from a saved absence."""

from collections import Counter

import streamlit as st


_PREFIX = "absence_transfer_"


def _reset(*fields):
    for field in fields:
        st.session_state.pop(_PREFIX + field, None)


def _select(label, field, labels, *, reset=()):
    key = _PREFIX + field
    if st.session_state.get(key) not in labels:
        st.session_state.pop(key, None)
    return st.selectbox(
        label,
        list(labels),
        index=0 if len(labels) == 1 else None,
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


def render_absence_makeup(today, load_workspace, *, blocked=False):
    if not st.toggle("欠席・振替", key=_PREFIX + "open"):
        _reset("snapshot_token")
        return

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
            _reset("reviewed")
            st.warning("予定や欠席の記録が更新されました。表示を確認してから、もう一度振替を保存してください。")
        _render_absence_makeup(today, workspace, blocked=blocked, stale=stale)
    except ValueError as exc:
        st.warning(str(exc))
    except OSError:
        st.error("振替の記録を読み込み、または保存できませんでした。予定を開き直して確認してください。")


def _render_absence_makeup(today, workspace, *, blocked, stale):
    destination_fields = ("destination_date", "destination_slot", "reviewed")
    source_fields = ("source_slot", "mode", *destination_fields)
    min_day = min([today, *workspace.absence_days()])
    selected_day = st.session_state.get(_PREFIX + "source_date", today)
    if not min_day <= selected_day <= today:
        _reset("source_date", "student", *source_fields)
    source_day = st.date_input(
        "元の授業日",
        value=today,
        min_value=min_day,
        max_value=today,
        key=_PREFIX + "source_date",
        on_change=_reset,
        args=("student", *source_fields),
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
    sid = _select("欠席した生徒", "student", student_labels, reset=source_fields)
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
            "元のコマ", "source_slot", sources, reset=("mode", *destination_fields)
        )
        if source_slot is None:
            return

    status = workspace.status(sid, source_day, source_slot)
    if status.state == "linked" and status.target is not None:
        target_day, target_slot = status.target
        st.success(f"振替済み｜{target_day:%Y/%m/%d}・{target_slot}コマ")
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
        args=destination_fields,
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
