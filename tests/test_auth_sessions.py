"""Synthetic server-side session tests with explicit time and directory state."""

from contextlib import contextmanager
from dataclasses import replace
import unittest

from auth_access import AccessDenied
from auth_login import LocalAuthentication, LoginDirectory, LoginRecord, hash_password
from auth_permissions import Account, Operation, Role, StudentScope
from auth_sessions import SessionManager, SessionPolicy


_ADMIN = "session-admin"
_LECTURER = "session-lecturer"
_VIEWER = "session-viewer"
_PASSWORD = "synthetic phrase for the initial session fixture"
_NEW_PASSWORD = "synthetic phrase for the updated session fixture"


class FakeClock:
    def __init__(self):
        self.seconds = 100.0

    def __call__(self):
        return self.seconds

    def advance(self, seconds):
        self.seconds += seconds


class SyntheticWrite:
    def __init__(self):
        self.records = ("previous record",)
        self.stage_attempts = 0

    @contextmanager
    def transaction(self):
        store = self

        class Stage:
            records = store.records

            def replace(self, records):
                self.records = records
                store.stage_attempts += 1

        stage = Stage()
        yield stage
        store.records = stage.records


class SessionManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_digest = hash_password(_PASSWORD)
        cls.new_digest = hash_password(_NEW_PASSWORD)

    def setUp(self):
        self.clock = FakeClock()
        administrator = Account(_ADMIN, Role.ADMINISTRATOR, True, StudentScope.ALL_STUDENTS)
        lecturer = Account(
            _LECTURER, Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002"}),
        )
        viewer = Account(
            _VIEWER, Role.VIEWER, True, StudentScope.SELECTED_STUDENTS, frozenset({"2"}),
        )
        self.directory = LoginDirectory(
            tuple(LoginRecord(name, account, self.password_digest) for name, account in (
                ("Administrator", administrator), ("Lecturer", lecturer), ("Viewer", viewer),
            )),
            {
                Role.ADMINISTRATOR: frozenset({Operation.MANAGE_ACCOUNTS, Operation.READ, Operation.SAVE}),
                Role.INSTRUCTOR: frozenset({Operation.READ, Operation.SAVE}),
                Role.VIEWER: frozenset({Operation.READ}),
            },
            "session-revision-one",
        )
        self.authentication = LocalAuthentication(lambda: self.directory, lambda: None)
        self.policy = SessionPolicy(login_timeout=4.0, idle_timeout=6.0, absolute_timeout=20.0, max_sessions_per_account=2)
        self.manager = SessionManager(self.authentication, self.policy, clock=self.clock)

    def ticket(self, login="Lecturer", password=_PASSWORD, *, replacing=None):
        ticket = self.manager.begin_login(login, password, replacing=replacing)
        self.assertIsNotNone(ticket)
        return ticket

    def login(self, login="Lecturer", password=_PASSWORD):
        return self.manager.issue(self.ticket(login, password))

    def change_lecturer(self, *, revision, **record_changes):
        self.directory = replace(self.directory, records=tuple(
            replace(record, **record_changes) if record.account.account_id == _LECTURER else record
            for record in self.directory.records
        ), revision=revision)

    def test_session_policy_requires_explicit_valid_limits(self):
        invalid = (
            {"login_timeout": 0.0},
            {"idle_timeout": float("inf")},
            {"absolute_timeout": float("nan")},
            {"idle_timeout": -1.0},
            {"max_sessions_per_account": 0},
            {"max_sessions_per_account": 1.5},
        )
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises((TypeError, ValueError)):
                policy = replace(self.policy, **kwargs)
                SessionManager(self.authentication, policy, clock=self.clock)

    def test_ticket_rejects_invalid_credentials_and_is_consumed_when_issued(self):
        self.assertIsNone(self.manager.begin_login("Lecturer", _PASSWORD + " wrong"))
        ticket = self.ticket()
        handle = self.manager.issue(ticket)
        self.assertEqual(self.manager.resolve(handle).account_id, _LECTURER)
        with self.assertRaises(AccessDenied):
            self.manager.issue(ticket)
        self.assertEqual(self.manager.resolve(handle).account_id, _LECTURER)

    def test_unissued_ticket_expires_at_login_deadline(self):
        ticket = self.ticket()
        self.clock.advance(self.policy.login_timeout)
        with self.assertRaises(AccessDenied):
            self.manager.issue(ticket)
        fresh = self.login()
        self.assertEqual(self.manager.resolve(fresh).account_id, _LECTURER)

    def test_pending_ticket_rejects_stopped_account_or_changed_password_or_permissions(self):
        original = self.directory
        lecturer = next(record.account for record in original.records if record.account.account_id == _LECTURER)
        changes = (
            ("stopped", {"account": replace(lecturer, active=False)}),
            ("new password", {"password": self.new_digest}),
            ("scope change", {"account": replace(lecturer, student_ids=frozenset({"2"}))}),
        )
        for label, fields in changes:
            with self.subTest(label=label):
                self.directory = original
                ticket = self.ticket()
                self.change_lecturer(revision="revision-" + label, **fields)
                with self.assertRaises(AccessDenied):
                    self.manager.issue(ticket)

    def test_idle_timeout_blocks_resolution_and_cached_state(self):
        handle = self.login()
        self.manager.state_set(handle, "learner-form", {"student_id": "002"})
        self.clock.advance(self.policy.idle_timeout)
        self.assertIsNone(self.manager.resolve(handle))
        with self.assertRaises(AccessDenied):
            self.manager.state_get(handle, "learner-form")
        with self.assertRaises(AccessDenied):
            self.manager.state_set(handle, "learner-form", "outdated")

    def test_renewal_replaces_generation_and_cannot_extend_absolute_deadline(self):
        original = self.login()
        first_subject = self.manager.resolve(original)
        self.manager.state_set(original, "draft", {"student_id": "002"})
        self.clock.advance(5)
        current = self.manager.renew(original)
        self.assertEqual(self.manager.resolve(current).account_id, first_subject.account_id)
        self.assertNotEqual(self.manager.resolve(current).session_generation, first_subject.session_generation)
        self.assertIsNone(self.manager.resolve(original))
        self.assertIsNone(self.manager.state_get(current, "draft"))

        for _ in range(2):
            self.clock.advance(5)
            previous = current
            current = self.manager.renew(previous)
            self.assertIsNone(self.manager.resolve(previous))
        self.clock.advance(4)
        self.assertIsNotNone(self.manager.resolve(current))
        self.clock.advance(1)
        with self.assertRaises(AccessDenied):
            self.manager.renew(current)
        self.assertIsNone(self.manager.resolve(current))

    def test_account_switch_invalidates_previous_authority_and_drops_draft(self):
        previous = self.login()
        access = self.manager.access(previous)
        previous_context = access.current_context()
        self.assertTrue(access.permits_students(previous_context, Operation.READ, ("002",)))
        self.manager.state_set(previous, "draft", {"learner": "002"})

        ticket = self.ticket("Viewer", replacing=previous)
        switched = self.manager.issue(ticket)
        self.assertIsNone(self.manager.resolve(previous))
        self.assertFalse(access.permits_students(previous_context, Operation.READ, ("002",)))
        self.assertEqual(self.manager.resolve(switched).account_id, _VIEWER)
        self.assertIsNone(self.manager.state_get(switched, "draft"))
        current_access = self.manager.access(switched)
        current = current_access.current_context()
        self.assertTrue(current_access.permits_students(current, Operation.READ, ("2",)))
        self.assertFalse(current_access.permits_students(current, Operation.READ, ("002",)))

    def test_logout_revokes_one_session_without_exposing_its_server_state(self):
        one = self.login()
        two = self.login()
        self.manager.state_set(one, "selection", "002")
        self.assertIsNone(self.manager.state_get(two, "selection"))
        self.manager.logout(one)
        self.manager.logout(one)
        self.assertIsNone(self.manager.resolve(one))
        with self.assertRaises(AccessDenied):
            self.manager.state_get(one, "selection")
        self.assertIsNotNone(self.manager.resolve(two))

    def test_max_sessions_per_account_does_not_evict_existing_sessions(self):
        first, second = (self.login() for _ in range(2))
        third = self.manager.begin_login("Lecturer", _PASSWORD)
        if third is not None:
            with self.assertRaises(AccessDenied):
                self.manager.issue(third)
        self.assertIsNotNone(self.manager.resolve(first))
        self.assertIsNotNone(self.manager.resolve(second))
        unrelated = self.login("Viewer")
        self.assertIsNotNone(self.manager.resolve(unrelated))
        self.manager.logout(second)
        replacement = self.login()
        self.assertIsNotNone(self.manager.resolve(replacement))

    def test_stopped_account_loses_existing_session_and_cannot_start_another(self):
        handle = self.login()
        lecturer = next(record.account for record in self.directory.records if record.account.account_id == _LECTURER)
        self.change_lecturer(revision="stopped-revision", account=replace(lecturer, active=False))
        self.assertIsNone(self.manager.resolve(handle))
        self.assertIsNone(self.manager.begin_login("Lecturer", _PASSWORD))

    def test_password_change_and_restoration_do_not_revive_an_older_session(self):
        old = self.login()
        self.change_lecturer(revision="new-password-revision", password=self.new_digest)
        self.assertIsNone(self.manager.resolve(old))
        self.assertIsNone(self.manager.begin_login("Lecturer", _PASSWORD))
        changed = self.login(password=_NEW_PASSWORD)
        self.change_lecturer(revision="restored-password-revision", password=self.password_digest)
        self.assertIsNone(self.manager.resolve(changed))
        self.assertIsNone(self.manager.resolve(old))
        fresh = self.login()
        self.assertEqual(self.manager.resolve(fresh).account_id, _LECTURER)

    def test_credential_material_is_rechecked_even_if_snapshot_revision_is_unchanged(self):
        original = self.directory
        old = self.login()
        pending = self.ticket()
        self.change_lecturer(revision=original.revision, password=self.new_digest)
        self.assertIsNone(self.manager.resolve(old))
        with self.assertRaises(AccessDenied):
            self.manager.issue(pending)

        self.directory = original
        self.assertIsNone(self.manager.resolve(old))
        with self.assertRaises(AccessDenied):
            self.manager.issue(pending)

    def test_directory_revision_invalidates_old_operation_and_requires_fresh_login(self):
        handle = self.login()
        access = self.manager.access(handle)
        context = access.current_context()
        self.assertTrue(access.permits_students(context, Operation.SAVE, ("002",)))

        # A change elsewhere in the authoritative directory also requires rebinding.
        self.directory = replace(self.directory, revision="different-directory-revision")
        self.assertFalse(access.permits_students(context, Operation.SAVE, ("002",)))
        self.assertIsNone(self.manager.resolve(handle))

        lecturer = next(record.account for record in self.directory.records if record.account.account_id == _LECTURER)
        self.change_lecturer(revision="new-scope-revision", account=replace(lecturer, student_ids=frozenset({"2"})))
        current = self.manager.access(self.login())
        new_context = current.current_context()
        self.assertTrue(current.permits_students(new_context, Operation.SAVE, ("2",)))
        self.assertFalse(current.permits_students(new_context, Operation.SAVE, ("002",)))
        self.assertFalse(current.permits_students(new_context, Operation.SAVE, ("002", "2")))

    def test_transaction_commits_for_live_session_and_rolls_back_when_logged_out_after_staging(self):
        handle = self.login()
        store = SyntheticWrite()
        with self.manager.transaction(handle, store.transaction) as transaction:
            transaction.replace(("saved record",))
        self.assertEqual(store.records, ("saved record",))

        with self.assertRaises(AccessDenied):
            with self.manager.transaction(handle, store.transaction) as transaction:
                transaction.replace(("revoked record",))
                self.manager.logout(handle)
        self.assertEqual(store.stage_attempts, 2)
        self.assertEqual(store.records, ("saved record",))
