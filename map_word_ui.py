"""Attach a Word download to the identity and bytes of a permitted MAP PDF."""
from hashlib import sha256
from pathlib import Path

from map_word import MIME, generate_word


def scope(review, pdf_data):
    return review["student_id"], review["signature"], sha256(pdf_data).digest()


def companion(st, kind, document):
    try:
        return generate_word(kind, document)
    except Exception:
        # Word is optional. A Word error must not replace or suppress a valid PDF.
        st.warning("PDFは作成済みです。Wordを作成できませんでした。")
        return None


def remember(st, key, kind, result, review):
    data = companion(st, kind, result["document"])
    st.session_state[key] = (scope(review, result["data"]), data)


def display(st, key, data, pdf_filename):
    if data is not None:
        st.download_button("Wordをダウンロード", data=data,
                           file_name=Path(pdf_filename).with_suffix(".docx").name,
                           mime=MIME, key=key, use_container_width=True)


def display_current(st, cache_key, button_key, pdf_data, pdf_filename, review):
    cached = st.session_state.get(cache_key)
    if cached and cached[0] == scope(review, pdf_data):
        if cached[1] is None:
            st.warning("PDFは作成済みです。Wordを作成できませんでした。")
        else:
            display(st, button_key, cached[1], pdf_filename)
    else:
        st.session_state.pop(cache_key, None)
        st.caption("Word版も必要な場合は、この画面でPDFを出力・更新してください。")
