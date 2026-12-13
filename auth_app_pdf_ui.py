"""Run isolated PDF commands against the current authenticated selection."""

from auth_access import AccessDenied
from auth_app_pdf_delivery import render_pdf_delivery


_UNAVAILABLE = "PDFを安全に処理できませんでした。対象と権限を確認してください。"
_LABELS = {
    "issue": ("PDF発行の準備", "発行を確定", "PDFを発行しました。"),
    "update": ("PDF更新の準備", "更新を確定", "PDFを更新しました。"),
}


def render_pdf_panel(st, coordinator, handle, context, page, student_id, still_active):
    draft = coordinator.current(handle)
    if draft is not None and (draft.page, draft.student_id) != (page, student_id):
        coordinator.discard(handle, draft.token)
        draft = None
    if student_id is None or not still_active():
        return

    operations = coordinator.operations(handle, context, page, student_id)
    if draft is not None and draft.action not in operations:
        coordinator.discard(handle, draft.token)
        draft = None
    if not operations:
        return

    with st.expander("PDF"):
        if draft is not None:
            draft = _render_confirmation(st, coordinator, handle, draft, still_active)

        if draft is None:
            for action, labels in _LABELS.items():
                if action in operations and st.button(labels[0], key=f"auth05c_pdf_{action}"):
                    try:
                        if not still_active():
                            raise AccessDenied
                        draft = coordinator.prepare(handle, context, page, student_id, action, still_active=still_active)
                    except AccessDenied:
                        st.error(_UNAVAILABLE)
                    else:
                        _render_confirmation(st, coordinator, handle, draft, still_active)
                    break

        if "get" in operations and st.button("PDFを取得", key="auth05c_pdf_get"):
            def verify_delivery():
                if not still_active() or "get" not in coordinator.operations(handle, context, page, student_id):
                    raise AccessDenied

            try:
                download = coordinator.get(handle, context, page, student_id, still_active=still_active)
                render_pdf_delivery(st, download, verify_delivery)
            except AccessDenied:
                st.error(_UNAVAILABLE)


def _publish(st, coordinator, handle, draft, still_active, *, retry):
    try:
        coordinator.publish(handle, draft.token, retry=retry, still_active=still_active)
    except AccessDenied:
        st.error(_UNAVAILABLE)
    else:
        st.success(_LABELS[draft.action][2])
    return coordinator.current(handle)


def _render_confirmation(st, coordinator, handle, draft, still_active):
    if st.button("PDFの確認を破棄", key=f"auth05c_pdf_discard_{draft.token}"):
        coordinator.discard(handle, draft.token)
        return None
    if not draft.failed and st.button(_LABELS[draft.action][1], key=f"auth05c_pdf_confirm_{draft.token}"):
        draft = _publish(st, coordinator, handle, draft, still_active, retry=False)
    if draft is not None and draft.failed and st.button("同じPDF操作を再試行", key=f"auth05c_pdf_retry_{draft.token}"):
        draft = _publish(st, coordinator, handle, draft, still_active, retry=True)
    return draft
