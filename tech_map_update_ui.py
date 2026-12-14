"""Optional single-student update entrance; no PDF work until the explicit final button."""
from datetime import date
from pathlib import Path
import tech_map_events as events
from tech_map_progress import context, candidates
from tech_map_criteria import MAPPING_DRAFTS
from tech_map_settings import load as load_settings
from tech_map_catalog import effective_technologies
from tech_map_review import load_review, MESSAGES
from tech_map_update import load_output, save_output, complete_and_update, current_pdf, pdf_path, correct_date_and_update, selected_record
from map_word_ui import display_current, remember


WORD_CACHE = 'tech_map_update_generated_word'


def render(st, directory, sid, name, course_id, day, status_display):
    key = 'tech_map_update_context'
    if st.session_state.get(key) != (sid, course_id, str(day)):
        st.session_state.pop('tech_map_update_draft', None)
        st.session_state.pop(WORD_CACHE, None)
        return
    st.subheader('個別MAPを更新')
    st.write(name+' さん')
    st.caption('先生が確認した一区切りは「完了」、途中までの学習経験は「学んだ」として残せます。入門クリアの認定ではありません。通常進捗は保存しません。')
    if st.button('MAP更新を閉じる', key='tm_update_close'):
        if st.session_state.get('tech_map_saved_course_context') == (sid, course_id, str(day)):
            st.session_state.pop('tech_map_saved_course_context', None)
        st.session_state.pop(key, None)
        st.session_state.pop('tech_map_update_draft', None)
        st.session_state.pop(WORD_CACHE, None)
        st.rerun()
    try:
        root = load_output(directory)
        if root is None:
            st.session_state.pop(WORD_CACHE, None)
            st.info('初回のみ、このツールを動かしているPC上の保存先を設定します。iPad内の保存先ではありません。')
            destination = st.text_input('PC上のMAP保存フォルダ（絶対パス）', key='tm_output_directory')
            if st.button('このPCの保存先を設定', key='tm_output_save', disabled=not destination.strip()):
                save_output(directory, destination); st.rerun()
            return
        config, _ = load_settings(Path(directory)/'tech_map_config'/'display.json')
        course_name, saved_tasks = context(directory, sid, course_id, day)
        options = candidates(config, MAPPING_DRAFTS, course_id, saved_tasks)
        included = [r for r in effective_technologies(config) if r['include']]
        labels = {r['technology_id']:r['display_name'] for r in included}
        if not labels:
            st.session_state.pop(WORD_CACHE, None)
            st.info('表示対象の技術がありません。'); return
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
            st.session_state.pop(WORD_CACHE, None)
            st.error('生徒表示が変わっています。進捗画面で生徒を選び直してください。'); return
        if review['readiness'] == 'BLOCKED':
            st.session_state.pop(WORD_CACHE, None)
            for code in review['blocking_errors']: st.error(MESSAGES.get(code, 'データを確認してください。'))
            return
        downloaded = current_pdf(root, review)
        if downloaded:
            filename = (pdf_path(root,sid,name) if pdf_path(root,sid,name).exists() else pdf_path(root,sid)).name
            st.download_button('更新済みMAPを開く・ダウンロード', data=downloaded,
                               file_name=filename, mime='application/pdf', key='tm_update_download')
        elif pdf_path(root, sid).exists():
            st.info('保存済みPDFは現在の記録と一致しません。再更新が必要です。')
        if not downloaded:
            st.session_state.pop(WORD_CACHE, None)
        draft_key='tech_map_update_draft'
        scope=(sid, course_id, str(day), tech)
        draft=st.session_state.get(draft_key)
        if not draft or draft['scope']!=scope:
            draft=dict(scope=scope,token=events.uuid4().hex)
            st.session_state[draft_key]=draft
            st.session_state.pop('tm_update_date_edit', None)
        if not tech: return
        milestone=st.radio('MAPに残す内容', [events.COMPLETION, 'experienced'],
            format_func=events.MILESTONE_LABELS.get, horizontal=True,
            key='tm_update_milestone_'+draft['token'])
        milestone_label=events.MILESTONE_LABELS[milestone]
        record_phrase=milestone_label+('こと' if milestone=='experienced' else '')
        item = next(r for r in review['items'] if r['technology_id'] == tech)
        record = selected_record(item, tech, milestone)
        stamp = record if milestone==events.COMPLETION else None
        st.write('対象：'+name+' さん ／ '+labels[tech])
        st.caption('対象教材：'+course_name+' ／ 確認日：'+str(day))
        st.caption('未保存の進捗は根拠に含めません。課題完了数からスタンプを判定しません。')
        edit_key = 'tm_update_date_edit'
        edit = st.session_state.get(edit_key)
        if edit and (not stamp or edit != (sid, tech, stamp['event_id'])):
            st.session_state.pop(edit_key, None); edit = None
        if record:
            st.info('「'+milestone_label+'」は記録済みです。記録を増やさずPDFだけ更新できます。')
            st.write(events.date_label(milestone)+'：'+(record['event_date'] or '日付不明'))
            if stamp and st.button('日付を修正', key='tm_update_edit_date'):
                st.session_state[edit_key] = (sid, tech, stamp['event_id']); st.rerun()
        selected_day = day
        reason = ''
        if not record or edit:
            token = '_'.join((draft['token'], milestone, stamp['event_id'] if edit else 'new'))
            initial = (date.fromisoformat(stamp['event_date']) if stamp['event_date'] else None) if edit else draft.get('last_day', day)
            unknown = milestone==events.COMPLETION and st.checkbox('日付不明', value=initial is None, key='tm_update_unknown_'+token)
            selected_day = None if unknown else st.date_input(events.date_label(milestone), value=initial, key='tm_update_day_'+token)
            draft['last_day']=selected_day
            if milestone=='experienced':
                st.caption('経験日は実際に学習した日です。「学んだ」は日付が必要です。基準やmappingを承認する操作ではありません。')
            if edit:
                reason = st.text_input('訂正理由（必須）', key='tm_update_reason_'+token)
                if st.button('日付修正を閉じる', key='tm_update_edit_close'):
                    st.session_state.pop(edit_key,None); st.rerun()

        with st.expander('掲載内容・確認事項'):
            for row in review['items']:
                if row['record_status'] == 'explicit_record': st.write(row['technology_display_name']+' ／ '+row['display_status'])
            for code in review['warning_codes']: st.caption(MESSAGES.get(code, code))
            st.caption('保存先：'+str(root))
        flash = st.session_state.get('tm_update_result')
        if flash and (flash['sid'],flash.get('tech'),flash.get('milestone'))!=(sid,tech,milestone):
            flash=None
        if flash and flash['pdf_updated']:
            st.session_state.pop('tm_update_result', None)
        if flash and flash['sid'] == sid:
            if flash['pdf_updated']:
                if flash.get('action') == 'correction':
                    st.success('完了日を修正し、'+name+' さんのPDFを更新しました')
                elif flash.get('action') == 'record':
                    st.success(record_phrase+'を記録し、'+name+' さんのPDFを出力しました')
                else:
                    st.success(name+' さんのPDFを更新しました。'+('完了記録' if milestone==events.COMPLETION else '学習経験の記録')+'は変更していません。')
            else:
                if flash.get('action') == 'correction':
                    st.warning('完了日は保存しましたが、PDFは更新できていません。前のPDFがある場合は残しています。')
                else:
                    st.warning('「'+milestone_label+'」の記録は保存済みです。PDFは更新できていません。前のPDFがある場合は残しています。')
                st.caption(flash['error'])
        retry = bool(record)
        label = record_phrase+'を記録してPDFを出力'
        if retry:
            label = ('PDF更新を再試行' if flash and flash['sid'] == sid and not flash['pdf_updated']
                     else 'PDFを更新（上書き）')
        if edit: label = '保存してPDFを更新'
        st.caption(name+' さん ／ '+labels[tech]+' ／ '+milestone_label+'：この生徒のPDFだけを更新します。')
        changed = edit and (str(selected_day) if selected_day else '') != stamp['event_date']
        missing_day = not retry and milestone=='experienced' and selected_day is None
        if missing_day: st.info('経験日を入力してください。日付不明を今日の日付で補完しません。')
        if st.button(label, key='tm_update_execute', type='primary', disabled=bool((changed and not reason.strip()) or missing_day)):
            st.session_state.pop(WORD_CACHE, None)
            if edit:
                result = correct_date_and_update(directory, sid, tech, selected_day, reason, review['signature'], status_display)
                action = 'correction' if result['date_corrected'] else 'pdf'
                st.session_state.pop(edit_key,None)
            else:
                result = complete_and_update(directory, sid, tech, course_id, selected_day, review['signature'], status_display,
                                             retry_only=retry, milestone=milestone)
                action = 'pdf' if retry else 'record'
            if result['pdf_updated']:
                remember(st, WORD_CACHE, 'tech', result, result['review'])
            st.session_state['tm_update_result'] = dict(sid=sid, tech=tech, milestone=milestone, action=action, pdf_updated=result['pdf_updated'], error=result.get('error',''))
            st.rerun()
        if downloaded:
            display_current(st, WORD_CACHE, 'tm_update_word_download', downloaded, filename, review)
    except (ValueError, OSError, UnicodeError) as exc:
        st.session_state.pop(WORD_CACHE, None)
        st.error('処理を完了できませんでした。保存結果を確認してください。PDFは更新していません：'+str(exc))
