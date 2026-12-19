"""Read saved absence records and record the lesson that makes up one canceled slot."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from classroom_csv import classroom_file_signature


_INPUTS = {
    "attendance": ("attendance_log.csv", ("date", "student_id", "kind")),
    "overrides": ("schedule_overrides.csv", ("date", "student_id", "slot", "action")),
    "monthly": ("monthly_schedule.csv", ("date", "student_id", "slot")),
    "weekly": ("student_schedule.csv", ("student_id", "weekday", "slot")),
    "students": ("students.csv", ("student_id", "display_name")),
    "slots": ("timeslots.csv", ("slot",)),
    "seats": ("seat_assignments.csv", ("date", "student_id", "slot")),
    "inbox": ("transfer_inbox.csv", ("student_id", "requested_date", "slot", "status")),
    "imported": ("seat_transfer_import_log.csv", ("student_id", "request_type", "requested_date", "requested_slot")),
}
_OVERRIDE_FIELDS = ("student_id", "date", "slot", "action", "start", "end", "session_type", "note")
_NEW_NOTE = "月カレンダー手動振替 / 振替追加 / 特別追加 / 出席の欠席・振替"
_CANCEL_NOTE = "出席の欠席・振替 / 振替先取消"
_NON_COUNTED_REASONS = {"前月振替", "自習", "補習・確認", "特典追加", "その他回数外", "回数外", "月回数外"}
_Key = tuple[str, date, str]


@dataclass(frozen=True)
class MakeupStatus:
    state: str
    message: str
    target: tuple[date, str] | None = None
    can_change: bool = True


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(str(value).strip(), errors="coerce")
    return None if pd.isna(parsed) else parsed.date()


def _read_table(path, columns, signature):
    if signature is None:
        return pd.DataFrame(columns=list(columns))
    try:
        try:
            result = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except UnicodeDecodeError:
            result = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="cp932")
    except (ValueError, OSError) as exc:
        raise ValueError(f"{path.name} を読み込めませんでした。") from exc
    if not set(columns).issubset(result.columns):
        raise ValueError(f"{path.name} に必要な列がありません。")
    return result


def _read_state(path, initial, signature):
    if signature is None:
        return initial
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError("unsupported state")
        if any(not isinstance(state.get(key), list) for key in initial if key != "version"):
            raise ValueError("invalid state")
        return state
    except (ValueError, OSError) as exc:
        raise ValueError(f"{path.name} の記録を確認できませんでした。") from exc


def _lesson(row):
    return str(row.get("session_type", "")).strip() in ("", "授業", "lesson")


def _target_signature(row):
    fields = ("session_type", "source", "reason", "note")
    raw = json.dumps([str(row.get(key, "")).strip() for key in fields], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _change_note(row):
    note = str(row.get("note", "")).strip()
    parts = [note] if note.startswith(_NEW_NOTE) else [_NEW_NOTE] + ([note] if note else [])
    reason = str(row.get("reason", "")).strip()
    if reason in _NON_COUNTED_REASONS and "回数外" not in note:
        # An addition has its own display reason. Preserve the existing count rule in its memo.
        parts.append(f"回数外（{reason}）")
    return " / ".join(parts)


class AbsenceMakeup:
    """Read a saved schedule snapshot and check it again at publication."""

    def __init__(self, *, data_dir, today, normalize_slot, normalize_action, resolve_overrides,
                 build_plan, prepare_days, active_plan, validate_destination, publish):
        self.today = today
        self._slot = normalize_slot
        self._action = normalize_action
        self._resolve = resolve_overrides
        self._build_plan = build_plan
        self._prepare_days = prepare_days
        self._active_plan = active_plan
        self._validate_destination = validate_destination
        self._publish = publish

        data_dir = Path(data_dir)
        paths = {key: data_dir / name for key, (name, _) in _INPUTS.items()}
        self._link_path = data_dir / "absence_makeups.json"
        self._confirmation_path = data_dir / "monthly_schedule_confirmation.json"
        all_paths = [*paths.values(), self._link_path, self._confirmation_path]
        self._signatures = {path: classroom_file_signature(path) for path in all_paths}
        self._tables = {
            key: _read_table(path, _INPUTS[key][1], self._signatures[path])
            for key, path in paths.items()
        }
        self._overrides_path = paths["overrides"]
        self._seats_path = paths["seats"]
        self._confirmation = _read_state(
            self._confirmation_path, {"version": 1, "confirmed_months": [], "confirmed_dates": []},
            self._signatures[self._confirmation_path],
        )
        for key, fmt in (("confirmed_months", "%Y-%m"), ("confirmed_dates", "%Y-%m-%d")):
            try:
                if any(datetime.strptime(value, fmt).strftime(fmt) != value
                       for value in self._confirmation[key]):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("月予定の確定情報を確認できませんでした。") from exc

        state = _read_state(self._link_path, {"version": 1, "links": []}, self._signatures[self._link_path])
        self._links = {}
        self._targets = {}
        for row in state["links"]:
            source, target = self._record_keys(row)
            if source in self._links or target in self._targets:
                raise ValueError("保存済みの振替の対応関係を確認できませんでした。")
            self._links[source] = (target, row.get("target_signature"))
            self._targets[target] = source
        self._link_rows = state["links"]
        self._retired_rows = state.get("retired", [])
        if not isinstance(self._retired_rows, list):
            raise ValueError("保存済みの振替履歴を確認できませんでした。")
        self._retired = {}
        for row in self._retired_rows:
            source, target = self._record_keys(row)
            self._retired.setdefault(source, set()).add(target)
        self._retired_targets = {target for targets in self._retired.values() for target in targets}
        self._known_sources = {}
        self._known_targets = {}
        self._pending = set()
        self._index_legacy_transfers()
        self._resolved = self._resolve(self._tables["overrides"])
        self._override_rows = self._resolved.to_dict("records")
        self._daily_cache = {}
        self._source_cache = {}

        attendance = self._tables["attendance"]
        self._absences = {}
        for row in attendance.to_dict("records"):
            sid = row["student_id"].strip()
            day = _date(row["date"])
            if sid and day:
                # The attendance screen takes the last saved type for each day and student.
                self._absences.setdefault(day, {})[sid] = row["kind"].strip().lower() in ("absence", "欠席")
        self._names = dict(zip(
            self._tables["students"]["student_id"].str.strip(),
            self._tables["students"]["display_name"].str.strip(),
        ))
        self._verify_snapshot()

    def _key(self, sid, day, slot) -> _Key | None:
        if not isinstance(sid, str):
            return None
        sid, day, slot = str(sid).strip(), _date(day), self._slot(slot)
        return (sid, day, slot) if sid and day is not None and slot else None

    def _record_keys(self, row):
        if not isinstance(row, dict):
            raise ValueError("保存済みの振替の対応関係を確認できませんでした。")
        sid = row.get("student_id", "")
        source = self._key(sid, row.get("source_date", ""), row.get("source_slot", ""))
        target = self._key(sid, row.get("target_date", ""), row.get("target_slot", ""))
        if source is None or target is None or source == target:
            raise ValueError("保存済みの振替の対応関係を確認できませんでした。")
        return source, target

    def _index_legacy_transfers(self):
        # Only explicit source fields establish a link. Free-text notes never establish ownership.
        for table, kind, target_slot in (("inbox", "振替", "slot"), ("imported", "lesson_transfer", "requested_slot")):
            for row in self._tables[table].to_dict("records"):
                if str(row.get("request_type", "")).strip() != kind:
                    continue
                sid = row["student_id"]
                source = self._key(sid, row.get("source_date", ""), row.get("source_slot", ""))
                target = self._key(sid, row["requested_date"], row[target_slot])
                if source is None:
                    continue
                if table == "inbox":
                    state = row["status"].strip().lower()
                    if state in ("pending", ""):
                        self._pending.add(source)
                    if state != "approved":
                        continue
                # Missing destinations still signal a legacy transfer that needs investigation.
                self._known_sources.setdefault(source, set()).add(target)
                if target:
                    self._known_targets.setdefault(target, set()).add(source)

    def _verify_snapshot(self):
        if any(classroom_file_signature(path) != expected for path, expected in self._signatures.items()):
            raise OSError("出欠または予定が更新されました。画面を開き直して確認してください。")

    @property
    def snapshot_token(self):
        return tuple(self._signatures.values())

    def absence_days(self):
        return sorted(day for day, rows in self._absences.items() if day <= self.today and any(rows.values()))

    def absences(self, day):
        return {
            sid: self._names.get(sid) or sid
            for sid, absent in self._absences.get(day, {}).items()
            if absent and day <= self.today
        }

    def _daily(self, day, resolved=None, *, historic_source=False):
        cached = resolved is None and not historic_source
        if cached and day in self._daily_cache:
            return self._daily_cache[day]
        if resolved is None:
            resolved = self._resolved
        monthly = self._tables["monthly"]
        prepared = self._prepare_days(day, day, monthly, resolved, self._confirmation)[day.isoformat()]
        weekly = self._tables["weekly"]
        if historic_source:
            weekly = weekly.iloc[:0]  # Current fixed slots are not a record of a past lesson.
        result = self._active_plan(self._build_plan(
            day, self._tables["students"], weekly, monthly, resolved, self._tables["slots"],
            include_inactive=True, preserve_conflicts=True, prepared_calendar_day=prepared,
        ))
        if cached:
            self._daily_cache[day] = result
        return result

    def _matching(self, plan, sid, slot):
        if plan.empty:
            return []
        return plan.loc[
            plan["student_id"].astype(str).str.strip().eq(sid)
            & plan["slot"].map(self._slot).eq(slot)
        ].to_dict("records")

    def sources(self, day, sid):
        key = (day, sid)
        if key in self._source_cache:
            return self._source_cache[key]
        output = {}
        if sid not in self.absences(day):
            return output

        matches = {}
        for row in self._override_rows:
            if row["student_id"].strip() == sid and _date(row["date"]) == day:
                slot = self._slot(row["slot"])
                if slot:
                    matches[slot] = row
        cancelled = {
            slot: row for slot, row in matches.items()
            if self._action(row["action"]) == "キャンセル" and not self._is_ended_makeup(row, (sid, day, slot))
        }
        if cancelled:
            effective = self._daily(day)
            remove = [
                row["student_id"].strip() == sid and _date(row["date"]) == day
                and self._action(row["action"]) == "キャンセル" and self._slot(row["slot"]) in cancelled
                for row in self._override_rows
            ]
            without_cancel = self._resolved.iloc[[i for i, drop in enumerate(remove) if not drop]]
            original = self._daily(day, without_cancel, historic_source=day < self.today)
            for slot, row in cancelled.items():
                if self._matching(effective, sid, slot):
                    continue
                before = self._matching(original, sid, slot)
                if str(row.get("session_type", "")).strip() == "自習" or (before and all(not _lesson(r) for r in before)):
                    continue
                output[slot] = f"{slot}コマ" if len(before) == 1 else f"{slot}コマ（元の授業を確認）"
        self._source_cache[key] = dict(sorted(output.items(), key=lambda item: (not item[0].isdigit(), int(item[0]) if item[0].isdigit() else item[0])))
        return self._source_cache[key]

    def status(self, sid, source_day, source_slot):
        source = (sid, source_day, source_slot)
        if source in self._links:
            target, signature = self._links[source]
            results = self._matching(self._daily(target[1]), sid, target[2])
            if len(results) != 1 or not _lesson(results[0]) or (signature and _target_signature(results[0]) != signature):
                return MakeupStatus("stale", "振替先が変更・取消された可能性があります。保存済みの振替を確認してください。", target[1:])
            external = "座席予約連携" in str(results[0].get("note", ""))
            return MakeupStatus("linked", "振替済み", target[1:], can_change=not external)
        if source in self._pending:
            return MakeupStatus("pending", "このコマの振替がインボックスで承認待ちです。")
        retired = self._retired.get(source, set())
        known = self._known_sources.get(source, set()) - retired
        if known:
            if len(known) != 1 or None in known:
                return MakeupStatus("stale", "元のコマに関連する過去の振替を確認してください。")
            target = next(iter(known))
            rows = self._matching(self._daily(target[1]), sid, target[2])
            if len(rows) != 1 or not _lesson(rows[0]):
                return MakeupStatus("stale", "過去の振替先を確認できません。登録済みの予定を確認してください。", target[1:])
            return MakeupStatus("review", "既存の振替記録があります。同じ振替先を選んで結び付けてください。", target[1:])

        # Legacy manual additions do not carry a source key. The teacher confirms an unlinked history.
        unlinked = any(
            row["student_id"].strip() == sid and self._action(row["action"]) == "追加"
            and "振替" in str(row.get("note", ""))
            and (target := self._key(sid, row["date"], row["slot"])) is not None
            and target[1] >= source_day and target not in self._targets and target not in retired
            for row in self._override_rows
        )
        restored = any(
            self._matching(self._daily(target[1]), sid, target[2])
            for target in retired if target not in self._targets
        )
        source_label = self.sources(source_day, sid).get(source_slot, "")
        if unlinked or restored or (not retired and (source_day < self.today or "元の授業を確認" in source_label)):
            return MakeupStatus("review", "登録済みの振替があるか確認してください。")
        return MakeupStatus("ready", "")

    def destination_slots(self, sid, target_day, *, existing):
        target_day = _date(target_day)
        if target_day is None:
            return {}
        slots = {}
        weekday = "月火水木金土日"[target_day.weekday()]
        for row in self._tables["slots"].to_dict("records"):
            if str(row.get("weekday", "")).strip() not in ("", weekday):
                continue
            slot = self._slot(row["slot"])
            if slot:
                start, end = str(row.get("start", "")).strip(), str(row.get("end", "")).strip()
                slots[slot] = f"{slot}コマ {start}〜{end}" if start and end else f"{slot}コマ"

        plan = self._daily(target_day)
        by_slot = {}
        if not plan.empty:
            for row in plan.loc[plan["student_id"].astype(str).str.strip().eq(sid)].to_dict("records"):
                by_slot.setdefault(self._slot(row["slot"]), []).append(row)
        if existing:
            return {
                slot: slots.get(slot, f"{slot}コマ")
                for slot, rows in by_slot.items() if slot and len(rows) == 1 and _lesson(rows[0])
            }
        return slots

    def _same_slot(self, row, key):
        return self._key(row.get("student_id", ""), row.get("date", ""), row.get("slot", "")) == key

    def _is_ended_makeup(self, row, key):
        return key in self._retired_targets and str(row.get("note", "")).startswith(_CANCEL_NOTE)

    def _ensure_unclaimed(self, source, target):
        legacy_owners = self._known_targets.get(target, set())
        if target in self._targets or any(
            owner != source and target not in self._retired.get(owner, set()) for owner in legacy_owners
        ):
            raise ValueError("この振替先は、別の欠席の振替として記録されています。")

    def _verify_source(self, source):
        self._verify_snapshot()
        sid, day, slot = source
        if slot not in self.sources(day, sid):
            raise ValueError("保存済みの欠席に対応する元の授業コマを確認できません。")

    def _plan_rows(self, key, overrides=None):
        sid, day, slot = key
        resolved = self._resolve(overrides) if overrides is not None else None
        return self._matching(self._daily(day, resolved), sid, slot)

    def _append_override(self, overrides, target, action, note):
        sid, day, slot = target
        row = dict.fromkeys(_OVERRIDE_FIELDS, "")
        row.update(student_id=sid, date=day.isoformat(), slot=slot, action=action, session_type="授業", note=note)
        return pd.concat([overrides, pd.DataFrame([row])], ignore_index=True).fillna("")

    def _add_target(self, overrides, target, *, note=_NEW_NOTE):
        sid, day, slot = target
        if self._plan_rows(target):
            raise ValueError("振替先には同じ生徒の予定があります。既存の授業との結び付けを確認してください。")
        if sid in self.absences(day):
            latest = next((row for row in reversed(self._override_rows) if self._same_slot(row, target)), None)
            if latest is not None and self._action(latest["action"]) == "キャンセル" and not self._is_ended_makeup(latest, target):
                raise ValueError("このコマは欠席で取り消されています。別の日付またはコマを選んでください。")
        self._validate_destination(self._tables["students"], sid, day)
        if slot not in self.destination_slots(sid, day, existing=False):
            raise ValueError("教室のコマ設定から振替先を選んでください。")
        overrides = self._append_override(overrides, target, "追加", note)
        rows = self._plan_rows(target, overrides)
        if len(rows) != 1 or not _lesson(rows[0]):
            raise ValueError("追加後に授業を1件に特定できません。振替先の履歴を確認してください。")
        return overrides, rows[0]

    def _record(self, source, target, row):
        sid, source_day, source_slot = source
        _, target_day, target_slot = target
        return dict(student_id=sid, source_date=source_day.isoformat(), source_slot=source_slot,
                    target_date=target_day.isoformat(), target_slot=target_slot, target_signature=_target_signature(row))

    def _publish_records(self, writes, links, retired):
        self._publish(
            writes, json_writes=[(self._link_path, {"version": 1, "links": links, "retired": retired})],
            expected_signatures=list(self._signatures.items()),
        )

    def save(self, sid, source_day, source_slot, target_day, target_slot, *, existing, confirmed_unregistered=False):
        source, target = self._key(sid, source_day, source_slot), self._key(sid, target_day, target_slot)
        if source is None or target is None or source == target:
            raise ValueError("元の授業と異なる振替先の日付・コマを選んでください。")
        self._verify_source(source)
        status = self.status(*source)
        if status.state in ("linked", "pending", "stale"):
            raise ValueError(status.message)
        if status.target and (not existing or target[1:] != status.target):
            raise ValueError("過去の振替記録にある振替先を選んでください。")
        self._ensure_unclaimed(source, target)
        writes = []
        if existing:
            rows = self._plan_rows(target)
            if len(rows) != 1 or not _lesson(rows[0]):
                raise ValueError("結び付ける授業が1件に特定できません。振替先を確認してください。")
            row = rows[0]
        else:
            if status.state == "review" and not confirmed_unregistered:
                raise ValueError("振替が未登録であることを確認してください。")
            overrides, row = self._add_target(self._tables["overrides"], target)
            writes.append((self._overrides_path, overrides))

        self._publish_records(writes, [*self._link_rows, self._record(source, target, row)], self._retired_rows)

    def change(self, sid, source_day, source_slot, target_day, target_slot):
        source = self._key(sid, source_day, source_slot)
        new_target = self._key(sid, target_day, target_slot)
        if new_target is None or new_target == source:
            raise ValueError("元の授業と異なる振替先の日付・コマを選んでください。")
        self._retire(source, new_target)

    def cancel(self, sid, source_day, source_slot):
        self._retire(self._key(sid, source_day, source_slot), None)

    def _retire(self, source, new_target):
        if source is None:
            raise ValueError("元の授業日とコマを確認してください。")
        self._verify_source(source)
        status = self.status(*source)
        if status.state != "linked":
            raise ValueError(status.message or "変更・取消できる振替がありません。")
        old_target, _ = self._links[source]
        row = self._plan_rows(old_target)[0]
        if new_target is not None:
            if not status.can_change:
                raise ValueError("外部受付由来の予定は、受付元で日程を変更してください。")
            if new_target == old_target:
                raise ValueError("現在の振替先と異なる日付・コマを選んでください。")
            if source in self._pending or self._known_sources.get(source, set()) - self._retired.get(source, set()) - {old_target}:
                raise ValueError("このコマに別の振替記録があります。既存の振替を確認してください。")
            self._ensure_unclaimed(source, new_target)

        retired = self._record(source, old_target, row)
        overrides = self._end_target(old_target, row, retired)
        links = [entry for entry in self._link_rows if self._record_keys(entry)[0] != source]
        if new_target is not None:
            overrides, new_row = self._add_target(overrides, new_target, note=_change_note(row))
            links.append(self._record(source, new_target, new_row))
        if self._plan_rows(old_target, overrides):
            raise ValueError("古い振替先の取消を確認できません。予定を開き直して確認してください。")

        writes = [(self._overrides_path, overrides)]
        seats = self._tables["seats"]
        keep = [i for i, seat in enumerate(seats.to_dict("records")) if not self._same_slot(seat, old_target)]
        if len(keep) != len(seats):
            writes.append((self._seats_path, seats.iloc[keep]))
        self._publish_records(writes, links, [*self._retired_rows, retired])

    def _end_target(self, target, row, retired):
        overrides = self._tables["overrides"]
        note = str(row.get("note", "")).strip()
        external = "座席予約連携" in note
        if row.get("source") == "schedule_overrides" and row.get("action_norm") == "追加" and not external:
            # Archive the one proven addition so a later registration at this slot cannot revive it.
            # Leave time changes in place: they may suppress other slots on the same day.
            matches = [i for i, raw in enumerate(overrides.to_dict("records"))
                       if self._same_slot(raw, target) and self._action(raw["action"]) == "追加"
                       and str(raw.get("note", "")).strip() == note]
            if len(matches) == 1 and _lesson(overrides.iloc[matches[0]]):
                retired["previous_addition"] = overrides.iloc[matches[0]].to_dict()
                overrides = overrides.drop(overrides.index[matches[0]])
        cancel_note = f"{_CANCEL_NOTE} / 座席予約連携" if external else _CANCEL_NOTE
        return self._append_override(overrides, target, "キャンセル", cancel_note)
