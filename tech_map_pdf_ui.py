"""Phase D UI. Read-only, signature-bound in-memory downloads."""
from datetime import date
from tech_map_pdf import PdfError, eligible_items, prepare_pdf, generate_pdf, safe_filename
from map_word_ui import companion, display

PDF_KEY = 'tech_map_generated_pdf'


def render(st, confirmed, reload_review):
    sig = confirmed['signature']
    cached = st.session_state.get(PDF_KEY)
    sid = confirmed['student_id']
    if cached and (cached['signature'], cached.get('student_id')) != (sig, sid):
        st.session_state.pop(PDF_KEY, None)
    st.subheader('TECH MAP PDF')
    st.write(confirmed['student_display_name'] + ' さんのTECH MAPを作成します。')
    if confirmed['readiness'] == 'BLOCKED' or confirmed['blocking_errors']:
        st.session_state.pop(PDF_KEY, None)
        st.error('確認内容に問題があるためPDFを作成できません。')
        return
    if not eligible_items(confirmed):
        st.session_state.pop(PDF_KEY, None)
        st.info('現在PDFへ掲載できる明示記録がありません。')
        return
    st.caption('表示対象のうち、有効な明示記録がある技術だけを掲載します。')
    acknowledged = confirmed['readiness'] == 'READY'
    if not acknowledged:
        acknowledged = st.checkbox('確認事項と掲載内容を確認したうえでPDFを作成します',
                                    key='tm_pdf_ack_' + sig)
    if not acknowledged:
        st.session_state.pop(PDF_KEY, None)
    if st.button('PDF作成', key='tm_pdf_generate', disabled=not acknowledged, use_container_width=True):
        st.session_state.pop(PDF_KEY, None)
        try:
            latest = reload_review()
            document = prepare_pdf(confirmed, latest, acknowledged=acknowledged, created_on=date.today())
            data = generate_pdf(document)
            filename = safe_filename(document['student_display_name'], document['created_on'])
            word = companion(st, 'tech', document)
            latest = reload_review()
            if (latest['signature'], latest['student_id']) != (sig, sid):
                raise PdfError('生成中に内容が変更されました。再確認してください。')
            st.session_state[PDF_KEY] = dict(signature=sig, student_id=sid, data=data,
                                            filename=filename, word=word)
            st.success('PDFを作成しました。対象と掲載内容を確認してダウンロードしてください。')
        except PdfError as exc:
            st.error(str(exc))
            # A race with any update requires a new Phase C confirmation, not a retry of stale data.
            if 'latest' in locals() and (latest.get('signature'), latest.get('student_id')) != (sig, sid):
                st.session_state.pop('tech_map_confirmed_review', None)
        except Exception:
            st.error('PDFを作成できませんでした。内容を再確認してください。')
    cached = st.session_state.get(PDF_KEY)
    if cached and (cached['signature'], cached.get('student_id')) == (sig, sid) and acknowledged:
        st.download_button('TECH MAP PDFをダウンロード', data=cached['data'],
                           file_name=cached['filename'], mime='application/pdf',
                           key='tm_pdf_download', use_container_width=True)
        display(st, 'tm_word_download', cached.get('word'), cached['filename'])
