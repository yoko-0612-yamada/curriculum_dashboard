"""Read and update only the selected student's seats for the preparation card."""

from collections import defaultdict
import re

import pandas as pd


PREPARATION_SEAT_SLOTS = ("1", "2", "3", "4", "5", "6", "7")
PREPARATION_SEAT_NUMBERS = ("1", "2", "3", "4", "5")
_COLUMNS = ("date", "slot", "seat_no", "student_id", "note")
_RESERVED = "__RESERVED__"


def _seat_number(value):
    number = str(value).strip()
    match = re.fullmatch(r"0*([1-5])(?:\.0+)?", number)
    return match[1] if match else number


def _day_positions(saved, day, normalize_slot):
    if not saved.columns.is_unique or not set(_COLUMNS).issubset(saved.columns):
        raise ValueError("座席表に必要な列がそろっていません。")
    dates = saved["date"].astype(str).str.strip()
    legacy = ~dates.str.fullmatch(r"\d{4}-\d{2}-\d{2}")
    if legacy.any():
        dates.loc[legacy] = pd.to_datetime(dates.loc[legacy], format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
    day_rows = saved.loc[dates.eq(str(day))]
    return pd.DataFrame({
        "slot": day_rows["slot"].map(normalize_slot),
        "seat_no": day_rows["seat_no"].map(_seat_number),
        "student_id": day_rows["student_id"].fillna("").astype(str).str.strip(),
    })


def _checked_saved_seat(rows, slot):
    if len(rows) != 1 or rows.iloc[0]["seat_no"] not in PREPARATION_SEAT_NUMBERS:
        raise ValueError(f"{slot}コマの保存済みの席を座席表で確認してください。")
    return rows.iloc[0]["seat_no"]


def saved_preparation_seat_numbers(saved, *, day, student_id, normalize_slot):
    """Return the student's saved seat for each supported slot."""
    positions = _day_positions(saved, day, normalize_slot)
    student = positions.loc[
        positions["student_id"].eq(student_id) & positions["slot"].isin(PREPARATION_SEAT_SLOTS)
    ]
    return {slot: _checked_saved_seat(rows, slot) for slot, rows in student.groupby("slot", sort=False)}


def preparation_seat_occupants(saved, *, day, normalize_slot):
    """Index saved seats once for all attendance cards, including reserved seats."""
    positions = _day_positions(saved, day, normalize_slot)
    occupants = {}
    for slot, seat_no, student_id in positions.itertuples(index=False, name=None):
        if student_id:
            occupants.setdefault((slot, seat_no), []).append(student_id)
    return occupants


def available_basic_seats_by_student(default_seats, plan, eligible_ids, occupants, *, normalize_slot):
    """Find free basic seats claimed by just one scheduled student per slot."""
    defaults = defaultdict(set)
    for sid, seat in default_seats[["student_id", "default_seat_no"]].itertuples(index=False, name=None):
        defaults[sid].add(_seat_number(seat))
    valid_seats = set(PREPARATION_SEAT_NUMBERS)
    basic_by_student = {
        sid: next(iter(seats)) for sid, seats in defaults.items()
        if sid in eligible_ids and len(seats) == 1 and seats <= valid_seats
    }
    claims = defaultdict(set)
    for sid, raw_slot in plan[["student_id", "slot"]].itertuples(index=False, name=None):
        seat = basic_by_student.get(sid)
        if seat:
            slot = normalize_slot(raw_slot)
            if slot in PREPARATION_SEAT_SLOTS and not occupants.get((slot, seat)):
                claims[slot, seat].add(sid)
    available = defaultdict(dict)
    for (slot, seat), students in claims.items():
        if len(students) == 1:
            available[next(iter(students))][slot] = seat
    return available


def apply_preparation_seat_choices(saved, *, day, student_id, choices, normalize_slot):
    """Validate the selected seats and preserve every position outside the requested moves."""
    if not isinstance(student_id, str) or not student_id or student_id.strip() != student_id or student_id == _RESERVED:
        raise ValueError("座席を登録する生徒を確認してください。")
    original = saved.reset_index(drop=True)
    positions = _day_positions(original, day, normalize_slot)
    updates = {}
    additions = []
    for slot, seat_no in choices.items():
        if seat_no == "":
            continue
        if slot not in PREPARATION_SEAT_SLOTS or seat_no not in PREPARATION_SEAT_NUMBERS:
            raise ValueError("座席表にあるコマと席番号を選んでください。")

        in_slot = positions.loc[positions["slot"].eq(slot)]
        occupied = in_slot.loc[in_slot["seat_no"].eq(seat_no)]
        if occupied["student_id"].eq(_RESERVED).any():
            raise ValueError(f"{slot}コマの席{seat_no}は使用予定です。")
        if not occupied["student_id"].eq(student_id).all() or len(occupied) > 1:
            raise ValueError(f"{slot}コマの席{seat_no}は使用中です。座席表を確認してください。")

        own = in_slot.loc[in_slot["student_id"].eq(student_id)]
        if own.empty:
            additions.append(dict(date=str(day), slot=slot, seat_no=seat_no, student_id=student_id, note=""))
        elif _checked_saved_seat(own, slot) != seat_no:
            updates[own.index[0]] = (slot, seat_no)

    if not updates and not additions:
        return saved

    result = original.copy()
    for index, (slot, seat_no) in updates.items():
        result.loc[index, ["slot", "seat_no"]] = [slot, seat_no]
    if additions:
        result = pd.concat([result, pd.DataFrame(additions)], ignore_index=True)
    return result
