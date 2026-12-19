"""Stage related CSV writes and restore published files on an ordinary failure.

The lock serializes batches in this process. This is not a persistent journal:
readers can see a partial batch while publishing, and process death or writers
outside this helper cannot be made transactional by individual file replaces.
"""
import json
from pathlib import Path
from shutil import copy2
from tempfile import NamedTemporaryFile
from threading import Lock


_publication_lock = Lock()


def classroom_file_signature(path):
    try:
        meta = Path(path).stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns


def write_csv_batch(writes, *, json_writes=(), expected_signatures=()):
    """Publish related CSVs and optional JSON state, restoring files on error."""
    targets = []
    names = set()
    for raw, rows, suffix in [
        *((path, rows, ".csv") for path, rows in writes),
        *((path, state, ".json") for path, state in json_writes),
    ]:
        path = Path(raw)
        path = path.parent.resolve(strict=True) / path.name
        if path.suffix.lower() != suffix or path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Invalid {suffix[1:].upper()} target: {path}")
        name = str(path).casefold()
        if name in names:
            raise ValueError(f"Duplicate CSV target: {path}")
        names.add(name)
        targets.append((path, rows, suffix))

    with _publication_lock:
        for path, expected in expected_signatures:
            if classroom_file_signature(path) != expected:
                raise OSError(f"File changed before saving: {Path(path).name}")
        temporary = set()
        retained = set()
        prepared = []
        published = []
        try:
            for path, rows, suffix in targets:
                original_signature = classroom_file_signature(path)
                backup = None
                if original_signature is not None:
                    with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".",
                                            suffix=".rollback.tmp", delete=False) as old:
                        backup = Path(old.name)
                        temporary.add(backup)
                    copy2(path, backup, follow_symlinks=False)

                with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                        prefix=path.name + ".", suffix=".stage.tmp", delete=False) as new:
                    staged = Path(new.name)
                    temporary.add(staged)
                    if suffix == ".json":
                        json.dump(rows, new, ensure_ascii=False, indent=2)
                        new.write("\n")
                    else:
                        rows.to_csv(new, index=False, encoding="utf-8")
                prepared.append((path, staged, backup, original_signature))

            for path, staged, backup, old_signature in prepared:
                if classroom_file_signature(path) != old_signature:
                    raise OSError(f"CSV changed before its batch replacement: {path.name}")
                new_signature = classroom_file_signature(staged)
                staged.replace(path)
                published.append((path, backup, new_signature))
        except BaseException as error:
            for path, backup, new_signature in reversed(published):
                try:
                    if classroom_file_signature(path) != new_signature:
                        raise OSError("File changed after the batch replaced it")
                    if backup is None:
                        path.unlink()
                    else:
                        backup.replace(path)
                except OSError as rollback_error:
                    if backup is not None:
                        retained.add(backup)
                    note = f"Could not restore {path.name}: {rollback_error}"
                    if backup is not None:
                        note += f". Recovery copy: {backup}"
                    if hasattr(error, "add_note"):
                        error.add_note(note)
            raise
        finally:
            for path in temporary - retained:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
