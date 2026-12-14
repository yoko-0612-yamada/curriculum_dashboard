"""Teacher closure stamps and single-student PDF publication. No progress writes."""
import hashlib
import json
import os
import tempfile
import unicodedata
from pathlib import Path

import tech_map_events as events
from tech_map_events_ui import validate_context
from tech_map_review import load_review
from tech_map_criteria import CRITERIA
from tech_map_pdf import prepare_pdf, generate_pdf, safe_filename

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


def legacy_pdf_path(root, sid):
    return Path(root)/student_key(sid)/'TECH_MAP.pdf'


def _metadata(path):
    if path.is_symlink() or not path.is_file(): return None
    try:
        data = path.read_bytes()
        content, metadata = data.rsplit(MARKER, 1)
        meta = json.loads(metadata)
        if (not isinstance(meta, dict) or not content.startswith(b'%PDF-')
                or meta.get('digest') != hashlib.sha256(content).hexdigest()): return None
        return meta
    except (ValueError, UnicodeError): return None


def _owned(path, sid):
    meta = _metadata(path)
    return bool(meta and meta.get('student_key') == student_key(sid))


def _name_key(value):
    # Match Windows/macOS case-insensitive and Unicode-normalized filename collisions.
    return unicodedata.normalize('NFKC', value).casefold()


def pdf_path(root, sid, name=None):
    root = Path(root)
    files = list(root.iterdir()) if root.exists() else []
    if name is None:
        owned = [p for p in files if p.suffix.lower()=='.pdf' and _owned(p, sid)]
        return max(owned, key=lambda p:p.stat().st_mtime_ns) if owned else legacy_pdf_path(root,sid)
    base = safe_filename(name, '2000-01-01').removesuffix('_20000101.pdf')
    for suffix in ('', '_'+student_key(sid)[:12], '_'+student_key(sid)):
        candidate = root/(base+suffix+'.pdf')
        occupied = [p for p in files if _name_key(p.name)==_name_key(candidate.name)]
        if not occupied: return candidate
        if len(occupied)==1 and _owned(occupied[0],sid): return occupied[0]
    raise ValueError('PDFファイル名が競合しています。既存ファイルは上書きしていません。')


def pack_pdf(data, review):
    if not data.startswith(b'%PDF-') or not data.rstrip().endswith(b'%%EOF'):
        raise ValueError('PDF生成結果が不正です。')
    metadata = dict(signature=review['signature'], student_key=student_key(review['student_id']),
                    digest=hashlib.sha256(data).hexdigest())
    # A PDF comment after EOF carries no visible student information and requires no sidecar transaction.
    return data + MARKER + json.dumps(metadata, sort_keys=True).encode() + b'\n'


def current_pdf(root, review):
    """Never present an old PDF as current after correction/invalidation/config changes."""
    desired = pdf_path(root, review['student_id'], review['student_display_name'])
    path = desired if desired.exists() else pdf_path(root, review['student_id'])
    try: data = path.read_bytes()
    except FileNotFoundError: return None
    try:
        meta = _metadata(path)
        if meta is None: return None
        content, metadata = data.rsplit(MARKER, 1)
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
    if root.is_symlink(): raise ValueError('保存先リンクは使用できません。')
    lock = Path(directory)/'tech_map_events.csv.lock'
    try: fd = os.open(lock, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
    except FileExistsError as exc: raise ValueError('別の記録保存中です。MAP更新を再試行してください。') from exc
    try:
        os.close(fd)
        latest = load_review(directory, sid, status_display)
        if latest['signature'] != review['signature'] or load_output(directory) != root:
            raise ValueError('内容が変更されました。再確認してMAPを更新してください。')
        root.mkdir(parents=True, exist_ok=True)
        output_lock = root/'.tech_map_publish.lock'
        try: output_fd = os.open(output_lock, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
        except FileExistsError as exc: raise ValueError('別のPDF更新中です。再試行してください。') from exc
        try:
            os.close(output_fd)
            path = pdf_path(root, sid, review['student_display_name'])
            atomic_bytes(path, data)
        except PermissionError as exc:
            raise ValueError('PDFを置き換えられません。PDFを閉じ、保存先の権限を確認して再試行してください。前のPDFは残しています。') from exc
        finally: output_lock.unlink()
    finally: lock.unlink()
    return dict(path=path, data=data, review=review, document=document)


def selected_record(item, tech, milestone):
    """Exact origin and milestone, even when HTML/CSS evidence shares a display card."""
    return next((r for r in item.get('active_records', [])
                 if r['technology_id']==tech and r['milestone']==milestone), None)


def complete_and_update(directory, sid, tech, course_id, day, expected_signature, status_display, *, retry_only=False, milestone=events.COMPLETION):
    """Explicit completion/experience, then independent PDF publication. No state conversion."""
    if milestone not in (events.COMPLETION, 'experienced'):
        raise ValueError('個別MAPに記録する内容を確認してください。')
    before = load_review(directory, sid, status_display)
    if before['signature'] != expected_signature or before['readiness'] == 'BLOCKED':
        raise ValueError('対象または内容が変更されています。再確認してください。')
    if load_output(directory) is None: raise ValueError('先にMAP保存先を設定してください。')
    item = next((r for r in before['items'] if r['technology_id'] == tech), None)
    if item is None: raise ValueError('掲載する技術を確認してください。')
    record = selected_record(item, tech, milestone)
    if not record and not retry_only:
        row = events.make_event(sid, tech, milestone, day, source_course_id=course_id,
            criteria_version=CRITERIA.get(tech, {}).get('criteria_version', '') if milestone=='experienced' else '')
        def validate(row):
            validate_context(directory, row)
            now = load_review(directory, sid, status_display)
            if now['signature'] != expected_signature or now['readiness'] == 'BLOCKED':
                raise ValueError('対象または内容が変更されています。再確認してください。')
        events.save(Path(directory)/'tech_map_events.csv', row, validate)
    elif not record:
        raise ValueError('対象の記録が変更されています。最新の内容を確認してください。')
    try:
        result = publish(directory, sid, status_display)
        return dict(record_saved=True, pdf_updated=True, **result)
    except (ValueError, OSError, UnicodeError) as exc:
        return dict(record_saved=True, pdf_updated=False, error=str(exc))


def correct_date_and_update(directory, sid, tech, day, reason, expected_signature, status_display):
    """Append a date-only correction, preserving evidence and the original event forever."""
    before = load_review(directory, sid, status_display)
    if before['signature'] != expected_signature or before['readiness']=='BLOCKED':
        raise ValueError('対象または内容が変更されています。再確認してください。')
    if load_output(directory) is None: raise ValueError('先にPDF保存先を設定してください。')
    item = next((r for r in before['items'] if r['technology_id']==tech), None)
    stamp = item.get('completion_stamp') if item else None
    if not stamp: raise ValueError('有効な完了記録がありません。再確認してください。')
    value = '' if day is None else str(day)
    changed = value != stamp['event_date']
    if changed:
        if not reason.strip(): raise ValueError('訂正理由を入力してください。')
        row = dict(stamp)
        row.update(event_id=events.uuid4().hex, target_event_id=stamp['event_id'],
                   event_type='correction', event_date=value, reason=reason,
                   recorded_at=events.datetime.now(events.timezone.utc).isoformat())
        def validate(row):
            # Date-only correction keeps historical evidence even if its master was retired.
            identity = dict(row, source_course_id='', source_task_ids='[]')
            validate_context(directory, identity)
            latest = load_review(directory, sid, status_display)
            if latest['signature']!=expected_signature or latest['readiness']=='BLOCKED':
                raise ValueError('対象または内容が変更されています。再確認してください。')
        events.save(Path(directory)/'tech_map_events.csv', row, validate)
    try:
        return dict(record_saved=True, date_corrected=changed, pdf_updated=True,
                    **publish(directory, sid, status_display))
    except (ValueError, OSError, UnicodeError) as exc:
        return dict(record_saved=True, date_corrected=changed, pdf_updated=False, error=str(exc))
