"""Prepare and save an explicit insertion into the existing exam task order."""

import csv
from collections import Counter
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
import re
from threading import Lock

import pandas as pd


_TASK_COLUMNS = {"grade", "task_id", "task_name", "order", "student_id"}
_INSERT_LOCK = Lock()
_MAX_SAFE_INTEGER = 2**53 - 1


def _read_tasks(source):
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = source.decode("cp932")
        except UnicodeDecodeError as error:
            raise ValueError("検定課題一覧の文字コードを確認してください。") from error

    try:
        reader = csv.reader(StringIO(text, newline=""), strict=True)
        columns = next(reader, [])
        if not _TASK_COLUMNS.issubset(columns) or len(columns) != len(set(columns)):
            raise ValueError("検定課題一覧のCSV見出しを確認してください。")
        rows = []
        for values in reader:
            if not values:
                continue
            if len(values) != len(columns):
                raise ValueError("検定課題一覧のCSVの列数が一致しません。")
            rows.append(dict(zip(columns, values)))
    except csv.Error as error:
        raise ValueError("検定課題一覧のCSV形式を確認してください。") from error
    return columns, rows


def _existing_order(text):
    message = "同じ級に順番の空欄または整数として扱えない値があります。課題一覧で確認してください。"
    try:
        value = Decimal(text.strip())
    except InvalidOperation as error:
        raise ValueError(message) from error
    if not value.is_finite() or abs(value) > _MAX_SAFE_INTEGER or value != value.to_integral_value():
        raise ValueError(message)
    return int(value)


def _insert_tasks(columns, rows, grade, start_order, student_id, names):
    same_grade = [row for row in rows if row["grade"].strip() == grade]
    ids_in_grade = [row["task_id"].strip() for row in same_grade]
    if "" in ids_in_grade or len(ids_in_grade) != len(set(ids_in_grade)):
        raise ValueError("同じ級に空欄または重複したtask_idがあります。課題一覧で確認してください。")

    shifts = []
    for row in same_grade:
        order = _existing_order(row["order"])
        if order >= start_order:
            shifts.append((row, order + len(names)))
    if not shifts:
        raise ValueError("この順番以降に既存の課題がありません。末尾には通常の追加を使ってください。")

    prefix = f"k{grade}_"
    numbered_ids = (
        re.fullmatch(rf"{prefix}([0-9]+)", row["task_id"].strip())
        for row in rows
    )
    next_id = max((int(item[1]) for item in numbered_ids if item), default=0) + 1
    added = []
    for offset, name in enumerate(names):
        row = dict.fromkeys(columns, "")
        row.update(
            grade=grade,
            task_id=f"{prefix}{next_id + offset:03d}",
            task_name=name,
            order=str(start_order + offset),
            student_id=student_id,
        )
        added.append(row)

    # The existing progress-screen editor limits an order to max(200, visible tasks + 50).
    owner_counts = Counter(row["student_id"].strip() for row in same_grade + added)
    for row, order in shifts + [(row, int(row["order"])) for row in added]:
        owner = row["student_id"].strip()
        visible = owner_counts[""] + (owner_counts[owner] if owner else 0)
        if order > max(200, visible + 50):
            raise ValueError("挿入後の順番が進捗画面で扱える上限を超えます。")
    for row, order in shifts:
        row["order"] = str(order)
    return pd.DataFrame(rows + added, columns=columns)


def _insertion_names(grade, start_order, task_names):
    names = [name.strip() for name in task_names.splitlines() if name.strip()]
    if not names:
        raise ValueError("挿入する課題名を1行に1件入力してください。")
    if grade not in {"4", "3", "2", "1"} or type(start_order) is not int or start_order < 1:
        raise ValueError("挿入先の級と順番を確認してください。")
    return names


def plan_kentei_task_insertion(tasks, grade, start_order, student_id, task_names):
    """Return the updated task master without changing the input or writing files."""
    names = _insertion_names(grade, start_order, task_names)
    columns = list(tasks.columns)
    if not _TASK_COLUMNS.issubset(columns) or len(columns) != len(set(columns)):
        raise ValueError("検定課題一覧のCSV見出しを確認してください。")
    return _insert_tasks(columns, tasks.to_dict("records"), grade, start_order, student_id, names)


def save_kentei_task_insertion(path, grade, start_order, student_id, task_names, atomic_writer):
    """Read the latest master and save the new group and shifted orders together."""
    names = _insertion_names(grade, start_order, task_names)
    path = Path(path)
    with _INSERT_LOCK:
        source = path.read_bytes()
        columns, rows = _read_tasks(source)
        updated = _insert_tasks(columns, rows, grade, start_order, student_id, names)
        if path.read_bytes() != source:
            raise ValueError("検定課題一覧が変更されました。最新の順番を確認してからやり直してください。")
        atomic_writer(updated, path)
    return len(names)
