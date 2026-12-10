"""Global TECH MAP presentation settings only. Explicit saves, never auto-create."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from tech_map_catalog import TECHNOLOGY_NAMES, effective_technologies, LEGACY_COMPONENTS, REQUIRED_IDS
ICON_KEYS = ('default', *TECHNOLOGY_NAMES)


def default_config():
    order = [key for key in TECHNOLOGY_NAMES if key not in (*LEGACY_COMPONENTS, 'html_css')]
    order.insert(3, 'html_css')
    order.extend(LEGACY_COMPONENTS)
    return {'schema_version':1,'config_version':1,'technologies':[
        {'technology_id':key,'display_name':name,'include':True,'display_order':order.index(key)+1,
         'icon_key':key,'category':''} for key,name in TECHNOLOGY_NAMES.items()]}


def validate(config):
    if not isinstance(config,dict) or set(config)!={'schema_version','config_version','technologies'}:
        raise ValueError('表示設定の必須項目・構造を確認してください')
    if type(config['schema_version']) is not int or config['schema_version']!=1:
        raise ValueError('未対応の表示設定形式です')
    if type(config['config_version']) is not int or config['config_version']<1:
        raise ValueError('設定版が不正です')
    if not isinstance(config['technologies'],list): raise ValueError('技術一覧が不正です')
    ids=[];orders=[]
    for item in config['technologies']:
        if not isinstance(item,dict) or set(item)!={'technology_id','display_name','include','display_order','icon_key','category'}:
            raise ValueError('技術の必須項目・構造を確認してください')
        if not isinstance(item['technology_id'],str) or item['technology_id'] not in TECHNOLOGY_NAMES:
            raise ValueError('未対応の技術IDです')
        ids.append(item['technology_id'])
        if type(item['include']) is not bool: raise ValueError('表示ON/OFFは真偽値で指定してください')
        if type(item['display_order']) is not int or item['display_order']<1:
            raise ValueError('表示順は1以上の整数で指定してください')
        orders.append(item['display_order'])
        if not isinstance(item['display_name'],str) or not item['display_name'].strip() or len(item['display_name'])>80:
            raise ValueError('表示名は1〜80文字で入力してください')
        if item['icon_key'] not in ICON_KEYS: raise ValueError('アイコンは用意されたキーから選択してください')
        if not isinstance(item['category'],str) or len(item['category'])>40:
            raise ValueError('カテゴリは40文字以内で入力してください')
    if len(ids)!=len(set(ids)) or not REQUIRED_IDS.issubset(ids):
        raise ValueError('登録済み技術の固定IDを変更・削除・重複できません')
    if len(set(orders))!=len(orders): raise ValueError('表示順が重複しています')


def _unique_object(pairs):
    out={}
    for k,v in pairs:
        if k in out: raise ValueError('JSONの項目が重複しています')
        out[k]=v
    return out


def load(path):
    path=Path(path)
    try:
        raw=path.read_bytes()
    except FileNotFoundError:
        return default_config(),None
    try:
        config=json.loads(raw.decode('utf-8'),object_pairs_hook=_unique_object)
        validate(config)
    except Exception as exc:
        raise ValueError('TECH MAP表示設定を読み込めません。既定値へ置き換えず、設定の適用・保存を停止します：'+str(exc)) from exc
    return config,hashlib.sha256(raw).hexdigest()


def save(path,config,expected_signature):
    """Optimistic revision check under lock, backup, atomic replace, read-back."""
    validate(config)
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    lock=path.with_suffix(path.suffix+'.lock')
    try: fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError: raise ValueError('別の設定保存処理中です。再読込して確認してください')
    tmp=None
    try:
        os.close(fd)
        current,signature=load(path)
        if signature!=expected_signature: raise ValueError('表示設定が変更されています。再読込して確認してください')
        result=deepcopy(config)
        result['config_version']=current['config_version']+1 if signature is not None else 1
        validate(result)
        if signature is not None:
            backup=path.with_name(path.name+'.bak_'+uuid4().hex)
            with backup.open('xb') as f:
                f.write(path.read_bytes());f.flush();os.fsync(f.fileno())
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,
                                         prefix=path.name+'.',suffix='.tmp',delete=False) as f:
            tmp=Path(f.name)
            json.dump(result,f,ensure_ascii=False,indent=2);f.write('\n');f.flush();os.fsync(f.fileno())
        tmp.replace(path);tmp=None
        actual,_=load(path)
        if actual!=result: raise ValueError('保存後確認が一致しません。再保存せず内容を確認してください')
        return result
    finally:
        if tmp is not None:tmp.unlink(missing_ok=True)
        lock.unlink()


def render_settings(st,path,*,feedback=None):
    """Return validated saved configuration, not the unsaved editor contents."""
    feedback=st if feedback is None else feedback
    st.caption('全生徒共通の表示設定。表示OFFは非掲載にするだけで、学習記録は変更しません。')
    try: config,signature=load(path)
    except (ValueError,OSError) as exc:
        feedback.error(str(exc));return None
    st.caption(f"表示設定：schema {config['schema_version']} ／ config version {config['config_version']}")
    if signature is None: st.caption('表示設定は未保存です。8つの掲載候補と、旧HTML／CSSの掲載設定を保持する初期値を使用しています。')
    draft_key='tech_map_display_draft'
    if draft_key not in st.session_state:
        st.session_state[draft_key]={'config':deepcopy(config),'signature':signature,'token':uuid4().hex}
    draft=st.session_state[draft_key]
    if signature!=draft['signature']:feedback.warning('他の操作で設定が変わりました。保存前に再読込してください。')
    if st.button('表示設定を再読込（未保存の設定編集を破棄）',key='tm_config_reload'):
        st.session_state.pop(draft_key,None);st.rerun()
    prefix='tm_config_'+draft['token']+'_'
    with st.form(prefix+'form'):
        edited=deepcopy(draft['config'])
        if not any(r['technology_id']=='html_css' for r in edited['technologies']):
            combined=next(r for r in effective_technologies(edited) if r['technology_id']=='html_css')
            for row in edited['technologies']:
                if row['display_order']>=combined['display_order']: row['display_order']+=1
            edited['technologies'].append(combined)
        present={r['technology_id'] for r in edited['technologies']}
        for key,name in TECHNOLOGY_NAMES.items():
            if key not in present:
                edited['technologies'].append(dict(technology_id=key,display_name=name,include=False,
                    display_order=max(r['display_order'] for r in edited['technologies'])+1,
                    icon_key=key if key in ICON_KEYS else 'default',category=''))
        st.caption('旧HTML／CSSの表示設定は、統合カード内の旧記録だけに適用します。HTML / CSSをOFFにするとカード全体が非掲載になります。')
        for item in edited['technologies']:
            key=item['technology_id'];st.markdown('**'+TECHNOLOGY_NAMES[key]+('（旧記録の掲載）' if key in LEGACY_COMPONENTS else '')+'**');st.caption('固定ID：'+key)
            cols=st.columns([1,2,1])
            item['include']=cols[0].checkbox('表示',value=item['include'],key=prefix+key+'_include')
            item['display_name']=cols[1].text_input('表示名',value=item['display_name'],max_chars=80,key=prefix+key+'_name')
            item['display_order']=cols[2].number_input('順序',min_value=1,value=item['display_order'],step=1,key=prefix+key+'_order')
            cols=st.columns(2)
            item['icon_key']=cols[0].selectbox('アイコンキー',ICON_KEYS,index=ICON_KEYS.index(item['icon_key']),key=prefix+key+'_icon')
            item['category']=cols[1].text_input('カテゴリ（任意）',value=item['category'],max_chars=40,key=prefix+key+'_category')
        st.caption('全生徒の今後のTECH MAP表示に適用されます。教材mapping・教育基準・進捗は変更しません。')
        submitted=st.form_submit_button('全生徒共通の表示設定を保存')
    if submitted:
        try:save(path,edited,draft['signature'])
        except (ValueError,OSError) as exc:feedback.error('設定を保存できません：'+str(exc))
        else:
            st.session_state.pop(draft_key,None);st.session_state['tech_map_config_saved']=True;st.rerun()
    if st.session_state.pop('tech_map_config_saved',False):feedback.success('表示設定を保存し、再読込を確認しました。')
    return config
