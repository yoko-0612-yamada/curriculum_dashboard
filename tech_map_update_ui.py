"""Optional single-student update entrance; no PDF work until the explicit final button."""
from datetime import date
from pathlib import Path
import tech_map_events as events
from tech_map_progress import context, candidates
from tech_map_criteria import MAPPING_DRAFTS
from tech_map_settings import load as load_settings
from tech_map_review import load_review, MESSAGES
from tech_map_update import load_output, save_output, complete_and_update, current_pdf, pdf_path


def render(st, directory, sid, name, course_id, day, status_display):
    key = 'tech_map_update_context'
    if st.session_state.get(key) != (sid, course_id, str(day)):
        return
    st.subheader('個別MAPを更新')
    st.write(name+' さん')
    st.caption('先生が教材・課題の一区切りを確認した「完了スタンプ」です。入門クリアの認定ではありません。通常進捗は保存しません。')
    if st.button('MAP更新を閉じる', key='tm_update_close'):
        st.session_state.pop(key, None); st.rerun()
    try:
        root = load_output(directory)
        if root is None:
            st.info('初回のみ、このツールを動かしているPC上の保存先を設定します。iPad内の保存先ではありません。')
            destination = st.text_input('PC上のMAP保存フォルダ（絶対パス）', key='tm_output_directory')
            if st.button('このPCの保存先を設定', key='tm_output_save', disabled=not destination.strip()):
                save_output(directory, destination); st.rerun()
            return
        config, _ = load_settings(Path(directory)/'tech_map_config'/'display.json')
        course_name, saved_tasks = context(directory, sid, course_id, day)
        options = candidates(config, MAPPING_DRAFTS, course_id, saved_tasks)
        included = [r for r in sorted(config['technologies'], key=lambda r:r['display_order']) if r['include']]
        labels = {r['technology_id']:r['display_name'] for r in included}
        if not labels: st.info('表示対象の技術がありません。'); return
        if len(options) == 1:
            tech = options[0]['technology_id']; st.write('MAPに載せる技術：'+labels[tech])
        else:
            choices = [r['technology_id'] for r in options] if options else list(labels)
            tech = st.selectbox('MAPに載せる技術', ['', *choices],
                                format_func=lambda x: labels.get(x, '選択してください'),
                                key='tm_update_technology_'+sid+'_'+course_id)
            if not options: st.caption('確定した対応先がないため、先生が技術を1つ指定します。正式mappingは変更しません。')
        review = load_review(directory, sid, status_display)
        if review['student_display_name'] != name:
            st.error('生徒表示が変わっています。進捗画面で生徒を選び直してください。'); return
        if review['readiness'] == 'BLOCKED':
            for code in review['blocking_errors']: st.error(MESSAGES.get(code, 'データを確認してください。'))
            return
        downloaded = current_pdf(root, review)
        if downloaded:
            st.download_button('更新済みMAPを開く・ダウンロード', data=downloaded,
                               file_name='TECH_MAP.pdf', mime='application/pdf', key='tm_update_download')
        elif pdf_path(root, sid).exists():
            st.info('保存済みPDFは現在の記録と一致しません。再更新が必要です。')
        if not tech: return
        item = next(r for r in review['items'] if r['technology_id'] == tech)
        stamp = item.get('completion_stamp')
        st.write('対象：'+name+' さん ／ '+labels[tech])
        st.caption('対象教材：'+course_name+' ／ 確認日：'+str(day))
        st.caption('未保存の進捗は根拠に含めません。課題完了数からスタンプを判定しません。')
        if stamp: st.info('完了スタンプは記録済みです。記録を増やさずPDFだけ更新できます。')
        with st.expander('掲載内容・確認事項'):
            for row in review['items']:
                if row['record_status'] == 'explicit_record': st.write(row['technology_display_name']+' ／ '+row['display_status'])
            for code in review['warning_codes']: st.caption(MESSAGES.get(code, code))
            st.caption('保存先：'+str(root))
        flash = st.session_state.get('tm_update_result')
        if flash and flash['pdf_updated']:
            st.session_state.pop('tm_update_result', None)
        if flash and flash['sid'] == sid:
            if flash['pdf_updated']: st.success(name+' さんのMAPを更新しました')
            else:
                st.warning('完了の記録は保存しました。PDFは更新できていません。前のPDFがある場合は残しています。')
                st.caption(flash['error'])
        retry = bool(stamp)
        label = '完了スタンプを付けてMAPを更新'
        if retry:
            label = ('MAP更新を再試行' if flash and flash['sid'] == sid and not flash['pdf_updated']
                     else 'MAPを更新')
        st.caption('このボタンで対象と掲載内容を確認し、この生徒のPDFだけを更新します。')
        if st.button(label, key='tm_update_execute', type='primary'):
            result = complete_and_update(directory, sid, tech, course_id, day, review['signature'], status_display,
                                         retry_only=retry)
            st.session_state['tm_update_result'] = dict(sid=sid, pdf_updated=result['pdf_updated'], error=result.get('error',''))
            st.rerun()
    except (ValueError, OSError, UnicodeError) as exc:
        st.error('MAP更新を完了できませんでした：'+str(exc))
