"""Explicit, least-field projection of the ec7c760 classroom data format."""
from dataclasses import dataclass
import csv
import io
import json

from snapshot import ExportError


@dataclass(frozen=True)
class Columns:
    required: tuple
    optional: tuple
    semantic_only: tuple
    history: bool


def columns(required, optional='', *, semantic_only='', history=False):
    return Columns(tuple(required.split()), tuple(optional.split()), tuple(semantic_only.split()), history)


# Free text is omitted unless a business title is needed to recognise a record.
# Only scheduling notes are consulted, for established internal markers, never output.
SCHEMA = {
    'students': columns('student_id display_name', 'grade number_of_times join_date leave_date is_active'),
    'attendance_log': columns('date student_id kind', history=True),
    'default_seats': columns('student_id default_seat_no'),
    'seat_assignments': columns('date slot seat_no student_id', history=True),
    'student_schedule': columns('student_id weekday slot session_type', 'week_pattern'),
    'timeslots': columns('weekday slot start end'),
    'monthly_schedule': columns('date student_id slot session_type reason source', semantic_only='note', history=True),
    'schedule_overrides': columns('student_id date slot action start end session_type', semantic_only='note', history=True),
    'schedule_correction_log': columns('corrected_at operation source student_id date slot session_type'),
    'transfer_inbox': columns('request_id created_at request_type student_id source_date source_slot requested_date slot session_type status approved_at', history=True),
    'curriculum_courses': columns('course_id genre_id genre_name course_name course_order is_active'),
    'curriculum_tasks': columns('course_id task_id task_name order is_active student_id'),
    'curriculum_progress': columns('student_id course_id task_id is_done is_skip done_date', 'recorded_at', history=True),
    'progress_log': columns('date student_id curriculum status', 'course_id', semantic_only='note item', history=True),
    'progress_date_correction_log': columns('corrected_at student_id course_id task_id old_done_date new_done_date'),
    'sub_curricula': columns('sub_id sub_name main_course_id is_active created_at updated_at'),
    'sub_curriculum_items': columns('sub_id item_id item_name order is_active created_at updated_at'),
    'student_sub_progress': columns('student_id sub_id current_item_id is_active updated_at'),
    'sub_progress_log': columns('student_id sub_id item_id completed_at', history=True),
    'sub_daily_check': columns('date student_id sub_id item_id status checked_at'),
    'kentei_tasks': columns('grade task_id task_name order student_id'),
    'kentei_progress': columns('student_id grade task_id is_done is_skip done_date', history=True),
    'kentei_exam_schedule': columns('student_id exam_date exam_type grade'),
    'kentei_training_status': columns('student_id is_training grade updated_at'),
    'kentei_results': columns('student_id grade result score pass_date', history=True),
    'tech_map_events': columns('event_id record_id student_id technology_id event_type milestone event_date recorded_at target_event_id criteria_version mapping_version source_course_id source_task_ids schema_version', history=True),
    'additional_certification_results': columns('event_id record_id student_id certification_id action exam_date recorded_at target_event_id', history=True),
    'next_stage_responses': columns('response_id session_id student_id answered_date recorded_at questionnaire_version schema_version supersedes_response_id', history=True),
}

CONFIRMATION_FILE = 'monthly_schedule_confirmation.json'
INPUT_NAMES = tuple(name + '.csv' for name in SCHEMA) + (CONFIRMATION_FILE,)


def parse(data, encoding):
    tables = {}
    for name, spec in SCHEMA.items():
        try:
            text = data[name + '.csv'].decode(encoding, errors='strict')
            reader = csv.reader(io.StringIO(text, newline=''), strict=True)
            header = next(reader)
            if len(header) != len(set(header)) or not all(c in header for c in spec.required):
                raise ValueError
            selected = {key: header.index(key) for key in spec.required + spec.optional + spec.semantic_only if key in header}
            for key in spec.semantic_only:
                if key not in selected:
                    raise ValueError
            projected = []
            for line in reader:
                if len(line) != len(header):
                    raise ValueError
                row = {key: line[i].strip() for key, i in selected.items()}
                if not any(row.values()):
                    raise ValueError
                projected.append(row)
            tables[name] = projected
        except (UnicodeError, csv.Error, StopIteration, ValueError) as error:
            raise ExportError(f'入力の文字コード・列・行構成を確認してください（{name}.csv）。') from error
    try:
        def unique(pairs):
            by_key = dict(pairs)
            if len(by_key) != len(pairs):
                raise ValueError
            return by_key

        state = json.loads(data[CONFIRMATION_FILE].decode('utf-8-sig'), object_pairs_hook=unique)
        if (not isinstance(state, dict) or set(state) != {'version', 'confirmed_months', 'confirmed_dates'}
                or type(state['version']) is not int or state['version'] != 1):
            raise ValueError
        for field in ('confirmed_months', 'confirmed_dates'):
            group = state[field]
            if not isinstance(group, list) or not all(isinstance(x, str) for x in group) or len(group) != len(set(group)):
                raise ValueError
    except (UnicodeError, ValueError) as error:
        raise ExportError('月予定の確定JSONの構造を確認してください。') from error
    return tables, state
