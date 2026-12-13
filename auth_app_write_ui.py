"""Render and dispatch the isolated, server-authorized write forms."""

from auth_access import AccessDenied
from auth_app_writes import StaleWrite


_ACTION = "auth05c_write_action"
_STUDENT = "auth05c_write_student"
_NOTICE = "auth05c_write_notice"
_DENIED = "記録を確定できませんでした。対象・権限・入力内容を確認してください。"
_STALE = "別の変更が確定しました。対象を選び直して入力してください。"


def _field_key(draft, field):
    return f"auth05c_field_{draft.token}_{field.name}"


def render_write_forms(st, writer, access, handle, context, page, read_names, still_active):
    state = st.session_state
    notice = state.pop(_NOTICE, None)
    if notice:
        kind, message = notice
        if kind == "success":
            st.success(message)
        else:
            st.error(message)

    current = writer.current_draft(handle)
    actions = {action.key: action for action in writer.available(access, context, page)}
    if not actions:
        if current is not None:
            writer.discard(handle, current.token)
        return

    with st.expander("記録操作"):
        if state.get(_ACTION) not in actions:
            state.pop(_ACTION, None)
        key = st.selectbox("記録操作を選択", tuple(actions), format_func=lambda value: actions[value].label, key=_ACTION)
        action = actions[key]
        chosen = None
        if not action.shared:
            names = writer.eligible_students(access, context, action, read_names())
            if state.get(_STUDENT) not in names:
                state.pop(_STUDENT, None)
            chosen = st.selectbox("記録する生徒", tuple(names), index=None, format_func=names.get, key=_STUDENT)
        if current is not None and (current.action_key != key or current.student_id != chosen):
            writer.discard(handle, current.token)
            current = None

        def matches():
            return (
                still_active() and state.get(_ACTION) == key
                and (action.shared or state.get(_STUDENT) == chosen)
            )

        def begin():
            try:
                if not matches():
                    raise AccessDenied
                writer.begin(handle, context, key, chosen)
            except AccessDenied:
                state[_NOTICE] = ("error", _DENIED)

        if current is None:
            st.button("入力を開始", on_click=begin, disabled=not action.shared and chosen is None)
            return

        def discard(token):
            try:
                writer.discard(handle, token)
            except AccessDenied:
                return

        def confirm(draft):
            try:
                if not matches():
                    discard(draft.token)
                    raise AccessDenied
                fields = {field.name: state.get(_field_key(draft, field)) for field in action.fields}
                changed, receipt = writer.submit(handle, draft.token, fields)
            except StaleWrite:
                state[_NOTICE] = ("error", _STALE)
            except AccessDenied:
                state[_NOTICE] = ("error", _DENIED)
            else:
                message = "記録を確定しました。" if changed else "記録の変更はありませんでした。"
                if changed and receipt:
                    message += f" 記録番号 {receipt}"
                state[_NOTICE] = ("success", message)

        st.button("入力を破棄", on_click=discard, args=(current.token,))
        try:
            options = writer.field_options(handle, current, action)
        except StaleWrite:
            writer.discard(handle, current.token)
            st.error(_STALE)
            return
        except AccessDenied:
            writer.discard(handle, current.token)
            st.error(_DENIED)
            return
        with st.form(f"auth05c_write_{current.token}"):
            unavailable = False
            for field in action.fields:
                choices = options[field.name]
                field_key = _field_key(current, field)
                if choices is None:
                    st.text_input(field.label, max_chars=2000, key=field_key)
                elif choices:
                    st.selectbox(
                        field.label, tuple(choices), index=None if field.choices is not None else 0,
                        format_func=choices.get, key=field_key,
                    )
                else:
                    st.info(f"{field.label}に利用できる記録がありません。")
                    unavailable = True
            st.form_submit_button("この内容で確定", on_click=confirm, args=(current,), disabled=unavailable)
