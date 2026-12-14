"""Offline export for the unchanged LUMAI Phase 1-13 macro-enabled template."""

import argparse
from datetime import date, datetime
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from convert import project, require
from handover_export import ALLOWED_ENCODINGS, REFERENCE, publish, workbook_bytes
from schema import INPUT_NAMES, parse
from snapshot import CONFIRMATION, ExportError, capture, digest, local_windows_path
from trial_projection import project_trial
from xlsm_template import TEMPLATE_SHA256, make_xlsm, verify_xlsm


OPERATION_FILE = "教室運営_引き継ぎ用.xlsm"
ARCHIVE_FILE = "教室運営_履歴・原本照合.xlsx"
MANIFEST_FILE = "ID対応・出力確認.json"


def paths_for_export(root, template, destination):
    root = root.resolve(strict=True)
    require(root.is_dir() and template.is_file(), "入力フォルダまたは完成版テンプレートが見つかりません。")
    template = template.resolve(strict=True)
    parent = destination.parent.resolve(strict=True)
    destination = parent / destination.name
    require(parent.is_dir() and root not in (parent, *parent.parents) and parent not in root.parents,
            "元データとは別のローカル出力フォルダを指定してください。")
    require(root not in template.parents and template.suffix.lower() == ".xlsm",
            "元データとは別の場所の完成版xlsmテンプレートを指定してください。")
    require(
        destination.suffix.lower() == ".zip" and not destination.name.startswith((".", "~"))
        and ":" not in destination.name and not destination.is_reserved() and not os.path.lexists(destination),
        "上書きしない未使用のZIPファイル名を指定してください。",
    )
    return root, template, destination


def stage_bundle(staged, operation, archive, manifest):
    with staged.open("xb") as stream:
        with ZipFile(stream, "w", compression=ZIP_DEFLATED) as bundle:
            bundle.writestr(OPERATION_FILE, operation)
            bundle.writestr(ARCHIVE_FILE, archive)
            bundle.writestr(MANIFEST_FILE, manifest)
        stream.flush()
        os.fsync(stream.fileno())


def export(root, template, destination, confirmation, as_of, encoding, *, acquire=capture):
    root, template, destination = paths_for_export(root, template, destination)
    require(encoding in ALLOWED_ENCODINGS, "文字コードを確認してください。")
    template_blob = template.read_bytes()
    require(digest(template_blob) == TEMPLATE_SHA256, "完成版テンプレートが承認済みの内容と一致しません。")
    with acquire(root, INPUT_NAMES, confirmation) as (contents, verify_source):
        tables, state = parse(contents, encoding)
        projections = project(tables, state, as_of, as_of)
        mapped, report = project_trial(tables, projections, as_of)
        operation = make_xlsm(template_blob, mapped)
        archive = workbook_bytes(projections, tables, state, contents, as_of, as_of)
        report.update(
            schema_version=1, source_git=REFERENCE, snapshot_on=as_of.isoformat(),
            exported_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            template_sha256=TEMPLATE_SHA256,
            files_sha256={OPERATION_FILE: digest(operation), ARCHIVE_FILE: digest(archive)},
            input_sha256={name: digest(raw) for name, raw in contents.items()},
            structured_source_row_counts={name: len(rows) for name, rows in tables.items()},
        )
        manifest = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
        with TemporaryDirectory(prefix=".handover-p13-", dir=destination.parent) as temporary:
            staged = Path(temporary) / "bundle.zip"
            stage_bundle(staged, operation, archive, manifest)
            with ZipFile(staged) as bundle:
                require(bundle.testzip() is None and bundle.namelist() == [OPERATION_FILE, ARCHIVE_FILE, MANIFEST_FILE]
                        and bundle.read(ARCHIVE_FILE) == archive and bundle.read(MANIFEST_FILE) == manifest,
                        "一時出力の内容を照合できません。")
                verify_xlsm(template_blob, bundle.read(OPERATION_FILE), mapped)
            require(template.read_bytes() == template_blob, "処理中にテンプレートの変更を検出しました。")
            verify_source()
            publish(staged, destination)


def main(argv=None):
    parser = argparse.ArgumentParser(description="書込みを停止して作る教室引き継ぎ用ZIP")
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--encoding", default="utf-8-sig", choices=ALLOWED_ENCODINGS)
    args = parser.parse_args(argv)
    try:
        root = local_windows_path(args.data_dir)
        template = local_windows_path(args.template)
        directory = local_windows_path(args.output.parent)
        print("教室アプリ・他端末・同期・バックグラウンド処理・CSV編集をすべて停止してください。")
        confirmation = input(f"停止を確認できた場合だけ入力してください。{CONFIRMATION}: ")
        export(root, template, directory / args.output.name, confirmation, date.today(), args.encoding)
    except ExportError as error:
        print(f"停止：{error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, EOFError, KeyboardInterrupt):
        print("停止：ファイル操作・入力・検証のいずれかに失敗しました。", file=sys.stderr)
        return 1
    print("完了：引き継ぎ用ZIPを新規作成しました。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
