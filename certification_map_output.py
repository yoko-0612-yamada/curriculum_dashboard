"""Separate certification publication namespace; reuse tested atomic bytes and identity helpers."""
import hashlib
import json
import os
from pathlib import Path
from contextlib import contextmanager
from tech_map_update import atomic_bytes, student_key, _name_key, load_output
from tech_map_pdf import safe_filename
from certification_map import review as load_review
from certification_map_pdf import prepare_pdf, render_pdf as generate_pdf, OUTPUT_VERSION

MARKER=b'\n%LUMAI-CERTIFICATION-MAP '


def metadata(path):
    if path.is_symlink() or not path.is_file():return None
    try:
        content,raw=path.read_bytes().rsplit(MARKER,1);meta=json.loads(raw)
        if not isinstance(meta,dict) or meta.get('kind')!='certification' or not content.startswith(b'%PDF-') or meta.get('digest')!=hashlib.sha256(content).hexdigest():return None
        return meta
    except (ValueError,OSError):return None


def output_root(directory):
    root=load_output(directory)
    if root is None:raise ValueError('先にこのPCのMAP保存先を設定してください。')
    if root.is_symlink() or (root/'CERTIFICATION_MAP').is_symlink():raise ValueError('保存先リンクは使用できません。')
    return root/'CERTIFICATION_MAP'


def pdf_path(root,sid,name):
    files=list(root.iterdir()) if root.exists() else []
    base=safe_filename(name,'2000-01-01').removesuffix('_20000101.pdf').replace('TECH_MAP_','CERTIFICATION_MAP_',1)
    for suffix in ('','_'+student_key(sid)[:12],'_'+student_key(sid)):
        path=root/(base+suffix+'.pdf');hits=[p for p in files if _name_key(p.name)==_name_key(path.name)]
        if not hits:return path
        if len(hits)==1 and (metadata(hits[0]) or {}).get('student_key')==student_key(sid):return hits[0]
    raise ValueError('同名ファイルがあるため安全に保存できません。既存ファイルは保持しています。')


def current_pdf(directory,review):
    root=output_root(directory);path=pdf_path(root,review['student_id'],review['student_display_name']);meta=metadata(path)
    if (review['errors'] or not meta or meta.get('signature')!=review['signature']
            or meta.get('output_version')!=OUTPUT_VERSION):return None
    data=path.read_bytes()
    content,raw=data.rsplit(MARKER,1)
    if json.loads(raw)!=meta or hashlib.sha256(content).hexdigest()!=meta['digest']:return None
    return dict(path=path,data=data)


@contextmanager
def lock(path):
    try:fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError as exc:raise ValueError('別の検定保存・PDF更新中です。再試行してください。') from exc
    try:
        os.close(fd);yield
    finally:Path(path).unlink()


def publish(directory,sid,status_display,expected_signature):
    root=output_root(directory);review=load_review(directory,sid,status_display)
    if review['signature']!=expected_signature:raise ValueError('検定結果が変更されています。表示を再読込してから出力してください。')
    document=prepare_pdf(review)
    data=generate_pdf(document)
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):raise ValueError('PDF生成結果が不正です。')
    meta=dict(kind='certification',student_key=student_key(sid),signature=review['signature'],
              output_version=OUTPUT_VERSION,digest=hashlib.sha256(data).hexdigest())
    data+=MARKER+json.dumps(meta,sort_keys=True).encode()+b'\n'
    with lock(Path(directory)/'additional_certification_results.csv.lock'):
        latest=load_review(directory,sid,status_display)
        if latest['signature']!=review['signature'] or output_root(directory)!=root:raise ValueError('生成中に内容が変更されました。再読込してください。前のPDFは保持しています。')
        root.mkdir(parents=True,exist_ok=True)
        with lock(root/'.certification_publish.lock'):
            path=pdf_path(root,sid,review['student_display_name'])
            try:atomic_bytes(path,data)
            except PermissionError as exc:raise ValueError('PDFを閉じて再試行してください。置換できなかったため、前のPDFを保持しています。') from exc
    return dict(path=path,data=data,document=document,review=review)
