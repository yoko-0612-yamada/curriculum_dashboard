"""Teacher closure stamps and single-student PDF publication. No progress writes."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

import tech_map_events as events
from tech_map_events_ui import validate_context
from tech_map_review import load_review
from tech_map_pdf import prepare_pdf, generate_pdf

MARKER = b'\n%LUMAI-MAP '


def config_path(directory):
    return Path(directory)/'tech_map_output.local.json'


def load_output(directory):
    try:
        value = json.loads(config_path(directory).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (ValueError, UnicodeError) as exc:
        raise ValueError('MAP保存先設定を読めません。管理者に確認してください。') from exc
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'directory'}
            or value['schema_version'] != 1 or not isinstance(value['directory'], str)
            or not Path(value['directory']).is_absolute()):
        raise ValueError('MAP保存先設定が不正です。')
    return Path(value['directory'])


def atomic_bytes(path, data):
    """Only replace after the complete temporary file has been flushed and verified."""
    path = Path(path); tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.'+path.name+'.', suffix='.tmp', delete=False) as f:
            tmp = Path(f.name); f.write(data); f.flush(); os.fsync(f.fileno())
        if tmp.read_bytes() != data:
            raise ValueError('書込内容を確認できません。以前のファイルは変更していません。')
        os.replace(tmp, path); tmp = None
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)


def save_output(directory, destination):
    """Explicit initial PC-local setting, not a shared display setting. No output mkdir."""
    path = Path(str(destination).strip()).expanduser()
    if not path.is_absolute(): raise ValueError('このPC上の絶対パスを指定してください。')
    target = config_path(directory)
    fd = os.open(str(target)+'.lock', os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
    try:
        os.close(fd)
        if target.exists(): raise ValueError('保存先は設定済みです。変更は管理者に確認してください。')
        atomic_bytes(target, json.dumps(dict(schema_version=1, directory=str(path)), ensure_ascii=False).encode())
    finally: Path(str(target)+'.lock').unlink()


def student_key(sid):
    if not isinstance(sid, str) or not sid.strip(): raise ValueError('生徒を確認してください。')
    return hashlib.sha256(sid.encode('utf-8')).hexdigest()


def pdf_path(root, sid):
    return Path(root)/student_key(sid)/'TECH_MAP.pdf'


def pack_pdf(data, review):
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
        raise ValueError('PDF生成結果が不正です。')
    metadata = dict(signature=review['signature'], student_key=student_key(review['student_id']),
                    digest=hashlib.sha256(data).hexdigest())
    # A PDF comment after EOF carries no visible student information and requires no sidecar transaction.
    return data + MARKER + json.dumps(metadata, sort_keys=True).encode() + b'\n'


def current_pdf(root, review):
    """Never present an old PDF as current after correction/invalidation/config changes."""
    path = pdf_path(root, review['student_id'])
    try: data = path.read_bytes()
    except FileNotFoundError: return None
    try:
        content, metadata = data.rsplit(MARKER, 1); meta = json.loads(metadata)
        if (review['readiness'] == 'BLOCKED' or meta['signature'] != review['signature']
                or meta['student_key'] != student_key(review['student_id'])
                or meta['digest'] != hashlib.sha256(content).hexdigest()): return None
    except (ValueError, KeyError, TypeError): return None
    return data


def publish(directory, sid, status_display):
    """Generate only from fresh Phase C data; recheck under event lock before atomic replace."""
    root = load_output(directory)
    if root is None: raise ValueError('先にこのPCのMAP保存先を設定してください。')
    review = load_review(directory, sid, status_display)
    document = prepare_pdf(review, review, acknowledged=True)
    data = pack_pdf(generate_pdf(document), review)
    path = pdf_path(root, sid)
    # Reject symlink destinations rather than overwriting another student's file.
    if path.parent.is_symlink() or path.is_symlink(): raise ValueError('保存先リンクは使用できません。')
    lock = Path(directory)/'tech_map_events.csv.lock'
    try: fd = os.open(lock, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
    except FileExistsError as exc: raise ValueError('別の記録保存中です。MAP更新を再試行してください。') from exc
    try:
        os.close(fd)
        latest = load_review(directory, sid, status_display)
        if latest['signature'] != review['signature'] or load_output(directory) != root:
            raise ValueError('内容が変更されました。再確認してMAPを更新してください。')
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_bytes(path, data)
    finally: lock.unlink()
    return dict(path=path, data=data, review=review)


def complete_and_update(directory, sid, tech, course_id, day, expected_signature, status_display, *, retry_only=False):
    """An event commit and PDF publication are separate successes; never roll back events."""
    before = load_review(directory, sid, status_display)
    if before['signature'] != expected_signature or before['readiness'] == 'BLOCKED':
        raise ValueError('対象または内容が変更されています。再確認してください。')
    if load_output(directory) is None: raise ValueError('先にMAP保存先を設定してください。')
    item = next((r for r in before['items'] if r['technology_id'] == tech), None)
    if item is None: raise ValueError('掲載する技術を確認してください。')
    stamp = item.get('completion_stamp')
    if not stamp and not retry_only:
        row = events.make_event(sid, tech, events.COMPLETION, day, source_course_id=course_id)
        def validate(row):
            validate_context(directory, row)
            now = load_review(directory, sid, status_display)
            if now['signature'] != expected_signature or now['readiness'] == 'BLOCKED':
                raise ValueError('対象または内容が変更されています。再確認してください。')
        events.save(Path(directory)/'tech_map_events.csv', row, validate)
    elif not stamp:
        raise ValueError('完了記録が変更されています。最新の内容を確認してください。')
    try:
        result = publish(directory, sid, status_display)
        return dict(record_saved=True, pdf_updated=True, **result)
    except (ValueError, OSError, UnicodeError) as exc:
        return dict(record_saved=True, pdf_updated=False, error=str(exc))
