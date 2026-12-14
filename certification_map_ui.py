"""One-student certification results and PDF output; existing Scratch results stay read-only."""
from datetime import date
from uuid import uuid4
from pathlib import Path
import certification_map as model
import certification_results as results
import certification_map_output as output
from tech_map_update import load_output, save_output
from map_word_ui import display_current, remember


WORD_CACHE = 'certification_generated_word'


def render(st,directory,status_display,*,excluded_student_ids=(),student_candidate_mask=None):
    st.subheader('検定MAP')
    try:
        sources = model.read_sources(directory, include_candidate_frame=student_candidate_mask is not None)
        entries=model.options(sources,status_display,excluded_student_ids=excluded_student_ids,
                              student_candidate_mask=student_candidate_mask)
        requested = st.session_state.get('certification_requested_student')
        requested_unavailable = requested is not None and requested not in entries
        previous = st.session_state.get('certification_student')
        if requested_unavailable or previous not in entries:
            for key in ('certification_student','certification_draft','certification_flash','certification_pdf_failure',WORD_CACHE):
                st.session_state.pop(key,None)
            if not requested_unavailable and previous:
                st.info('選択していた生徒が候補から外れました。対象を選び直してください。')
        if requested_unavailable:
            st.warning(f'引き継いだ生徒（ID {requested}）は現在の候補条件で選択できません。サイドバーの設定を確認するか、生徒を選び直してください。')
        if not entries:st.info('現在の条件に合う生徒がいません。サイドバーの生徒候補設定と生徒マスタを確認してください。');return
        ids=sorted(entries,key=lambda sid:(entries[sid]['state']!='在籍',entries[sid]['name'],sid))
        if requested is not None and not requested_unavailable:
            st.session_state['certification_student'] = requested
        elif not requested_unavailable and st.session_state.get('certification_student') not in ids:
            st.session_state['certification_student'] = ids[0]

        def clear_requested_student():
            st.session_state.pop('certification_requested_student', None)

        sid = st.selectbox(
            '検定MAPの生徒', ids, index=None if requested_unavailable else 0,
            format_func=lambda sid: entries[sid]['name']+' ／ '+entries[sid]['state']+'（'+sid+'）',
            key='certification_student', on_change=clear_requested_student,
        )
        if sid is None:
            st.session_state.pop(WORD_CACHE, None)
            return
        current=model.review(directory,sid,status_display,sources=sources)
        if current['errors']:
            st.session_state.pop(WORD_CACHE, None)
            for message in current['errors']:st.error(message)
            return
        st.write(current['student_display_name']+' さんの合格記録')
        st.caption('日付は受験日です。Scratchの合格記録は既存の検定結果から取得します。')
        for item in current['items']:
            if item['passed']:
                st.write(item['category']+' ／ '+item['name']+'：合格')
                st.caption('受験日：'+(item['exam_date'] or '不明（PDFでは日付を省略）'))
        if not any(item['passed'] for item in current['items']):st.info('合格記録はまだ確認されていません。PDFには氏名・更新日と、これからの挑戦への案内を表示します。')
        for message in current['warnings']:st.warning(message)
        flash=st.session_state.pop('certification_flash',None)
        if flash and flash[0]==sid:st.success(flash[1])
        root=load_output(directory)
        if root is None:
            st.session_state.pop(WORD_CACHE, None)
            st.info('初回のみ、このPC上のMAP保存先を指定します。TECH MAPと同じ設定を使い、検定MAPは専用サブフォルダへ保存します。')
            folder=st.text_input('PC上のMAP保存フォルダ（絶対パス）',key='cert_output_folder')
            if st.button('このPCの保存先を設定',key='cert_output_save',disabled=not folder.strip()):
                save_output(directory,folder);st.rerun()
        else:
            existing=output.current_pdf(directory,current)
            if not existing:
                st.session_state.pop(WORD_CACHE, None)
                st.caption('現在の記録に一致するPDFはまだありません。出力・更新してください。')
            failure=st.session_state.get('certification_pdf_failure')
            if failure and failure[0]==sid:st.error('PDFを更新できていません。前のPDFがある場合は保持しています。'+failure[1])
            label='PDF更新を再試行' if failure and failure[0]==sid else 'PDFを出力・更新'
            if st.button(label,key='cert_publish',type='primary'):
                st.session_state.pop(WORD_CACHE, None)
                try:result=output.publish(directory,sid,status_display,current['signature'])
                except (ValueError,OSError,UnicodeError) as exc:st.session_state['certification_pdf_failure']=(sid,str(exc))
                else:
                    remember(st, WORD_CACHE, 'certification', result, result['review'])
                    st.session_state.pop('certification_pdf_failure',None)
                    st.session_state['certification_flash']=(sid,current['student_display_name']+' さんの検定MAPを出力・更新しました。')
                st.rerun()
            if existing:
                st.download_button('検定MAPを開く・ダウンロード',data=existing['data'],file_name=existing['path'].name,mime='application/pdf',key='cert_download')
                display_current(st, WORD_CACHE, 'cert_word_download', existing['data'], existing['path'].name, current)
        draft=st.session_state.get('certification_draft')
        editing=bool(draft and draft['scope'][0]==sid and draft['action'] in ('correction','cancellation'))
        with st.expander('追加検定の登録・訂正・取消',expanded=editing):
            additional=[item for item in current['items'] if item['source']=='additional']
            if additional:
                by_id={r['certification_id']:r for r in additional}
                cert=st.selectbox('追加する検定名・級',list(by_id),format_func=lambda key:by_id[key]['category']+' ／ '+by_id[key]['name'],key='cert_add_type')
                source=next(iter(by_id[cert]['records']),None)
                scope=(sid,cert,source['event_id'] if source else '')
                draft=st.session_state.get('certification_draft')
                if not draft or draft['scope']!=scope:
                    draft=dict(scope=scope,token=uuid4().hex,action='record' if source is None else None)
                    st.session_state['certification_draft']=draft
                if source:
                    st.write('保存済み：合格 ／ 受験日：'+(source['exam_date'] or '不明'))
                    if st.button('受験日を訂正',key='cert_correct'):draft.update(action='correction',token=uuid4().hex);st.rerun()
                    if st.button('合格記録を取消',key='cert_cancel'):draft.update(action='cancellation',token=uuid4().hex);st.rerun()
                action=draft['action'];token=draft['token']
                if action:
                    st.write('対象：'+current['student_display_name']+' さん ／ '+by_id[cert]['category']+' ／ '+by_id[cert]['name'])
                    if action=='cancellation':
                        st.warning('この合格記録を掲載対象から外します。履歴は残します。')
                        day=None;confirmed=st.checkbox('この合格記録を取消します',key='cert_confirm_'+token)
                    else:
                        unknown=st.checkbox('受験日不明',value=bool(source and not source['exam_date']),key='cert_unknown_'+token)
                        initial=date.fromisoformat(source['exam_date']) if source and source['exam_date'] else (None if source else date.today())
                        day=None if unknown else st.date_input('受験日',value=initial,key='cert_day_'+token)
                        confirmed=unknown or day is not None
                    label={'record':'合格記録を保存','correction':'受験日の訂正を保存','cancellation':'取消を保存'}[action]
                    if st.button(label,key='cert_save_'+token,disabled=not confirmed):
                        if source and action=='correction' and (str(day) if day else '')==source['exam_date']:
                            st.info('受験日は変更されていません。訂正は追加していません。')
                        else:
                            row=results.make_record(sid,cert,day,source=source,action=action)
                            pending=draft.get('pending')
                            if pending:
                                if any(row[k]!=pending[k] for k in results.COLS if k not in ('event_id','record_id','recorded_at')):
                                    raise ValueError('前回の保存結果を確認してください。入力を閉じて再読込してください。')
                                row=pending
                            else:draft['pending']=row
                            results.save(directory,row)
                            st.session_state.pop('certification_draft',None)
                            st.session_state['certification_flash']=(sid,'検定結果を保存しました。PDFへ反映するには「PDFを出力・更新」を押してください。')
                            st.rerun()
                    if source and st.button('入力を閉じる',key='cert_close'):
                        draft.update(action=None);draft.pop('pending',None);st.rerun()
            with st.expander('追加検定の履歴'):
                st.dataframe(current['additional_history'],hide_index=True)
        st.caption('Scratchの受験日・合否は、既存の「検定課題」→「検定 合格登録」の受験履歴から修正してください。PDF専用の日付は保存しません。')
    except (ValueError,OSError,UnicodeError) as exc:
        st.session_state.pop(WORD_CACHE, None)
        st.error('検定MAPの処理を停止しました：'+str(exc))
