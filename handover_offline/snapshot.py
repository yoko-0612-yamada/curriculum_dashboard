"""Read only an explicitly quiesced, local Windows handover snapshot."""
import csv
import ctypes
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import io
import os
from pathlib import PureWindowsPath
import stat
import subprocess


class ExportError(Exception):
    """A validation failure that can be reported without exposing record content."""


CONFIRMATION = '全書込み停止を確認済み'
MAX_INPUT_BYTES = 32 * 1024 * 1024


def digest(value):
    return sha256(value).hexdigest()


def local_windows_path(path):
    if os.name != 'nt':
        raise ExportError('本番用の入口はWindows専用です。')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    get_drive_type = kernel.GetDriveTypeW
    get_drive_type.argtypes = [ctypes.c_wchar_p]
    get_drive_type.restype = ctypes.c_uint
    if not path.is_absolute() or get_drive_type(path.anchor) != 3:
        raise ExportError('固定ローカルドライブ内の絶対パスを指定してください。')
    for part in (path, *path.parents):
        info = part.lstat()
        if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ExportError('リパースポイントを含む保存場所は使用できません。')
    return path.resolve(strict=True)


def process_conflicts():
    """Fail closed for known local writers. The operator must verify all other writers."""
    deny = (
        'python', 'streamlit', 'uvicorn', 'gunicorn', 'excel', 'soffice',
        'onedrive', 'dropbox', 'googledrive', 'googledrivefs', 'box', 'syncthing',
    )
    system_root = os.environ.get('SystemRoot')
    if not system_root:
        raise ExportError('Windowsのプロセス一覧を照合できません。')
    tool = PureWindowsPath(system_root) / 'System32' / 'tasklist.exe'
    if not tool.is_absolute():
        raise ExportError('Windowsのプロセス一覧を照合できません。')
    try:
        result = subprocess.run([str(tool), '/FO', 'CSV', '/NH'], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        output = result.stdout.decode('oem', errors='replace')
        rows = list(csv.reader(io.StringIO(output)))
        if any(len(row) < 5 or not row[1].isdigit() for row in rows) or not rows:
            raise ValueError
        return any(int(row[1]) != os.getpid() and row[0].lower().startswith(deny) for row in rows)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ExportError('Windowsのプロセス一覧を照合できません。') from error


@contextmanager
def windows_reader(path):
    """Hold a Windows handle that allows other readers only."""
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ExportError('入力を読取り専用で確保できません。書込み中・権限・場所を確認してください。')
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        close(handle)
        raise
    try:
        stream = os.fdopen(descriptor, 'rb')
    except OSError:
        os.close(descriptor)
        raise
    with stream:
        yield stream


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read(stream):
    stream.seek(0)
    data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ExportError('入力ファイルが読取り上限を超えています。')
    return data


def _plain_file(path, *, stat_func=None):
    try:
        info = (stat_func or path.lstat)()
    except FileNotFoundError as error:
        raise ExportError(f'必要な入力がありません（{path.name}）。') from error
    if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ExportError('通常のローカルファイルだけを入力に使用できます。')
    return info


@contextmanager
def capture(root, names, confirmation, *, competing=process_conflicts, reader=windows_reader):
    if confirmation != CONFIRMATION:
        raise ExportError('すべての書込み停止の確認がありません。')
    names = tuple(names)

    def check_activity():
        if competing():
            raise ExportError('書込みの可能性があるプロセスを検出しました。')
        for name in names:
            if os.path.lexists(root / f'{name}.lock'):
                raise ExportError('入力の書込みロックが残っています。内容を変更せず停止します。')

    with ExitStack() as stack:
        check_activity()
        paths = {name: root / name for name in names}
        before = {name: _identity(_plain_file(path)) for name, path in paths.items()}
        streams = {name: stack.enter_context(reader(path)) for name, path in paths.items()}
        contents = {}
        remaining = MAX_INPUT_BYTES
        for name, stream in streams.items():
            data = _read(stream)
            remaining -= len(data)
            if remaining < 0:
                raise ExportError('入力全体が読取り上限を超えています。')
            contents[name] = data

        def verify():
            check_activity()
            for name, stream in streams.items():
                if (before[name] != _identity(_plain_file(paths[name]))
                        or before[name] != _identity(os.fstat(stream.fileno()))
                        or contents[name] != _read(stream)):
                    raise ExportError('入力の更新・置換を検出しました。完成版を作成しません。')

        verify()
        yield contents, verify
