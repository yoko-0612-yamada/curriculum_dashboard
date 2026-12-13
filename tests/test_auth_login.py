"""Synthetic local authentication and account-stop boundary tests."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import logging
import unittest
from unittest.mock import patch

import auth_login
from auth_access import AccessDenied, AuthenticatedSubject
from auth_login import LocalAuthentication, LoginDirectory, LoginRecord, PasswordDigest, hash_password
from auth_permissions import Account, Operation, Role, StudentScope


_ADMIN = "synthetic-admin"
_BACKUP = "synthetic-backup"
_TEACHER = "synthetic-teacher"
_VIEWER = "synthetic-viewer"
_PASSWORD = "synthetic test phrase for the local authentication fixture"


class SyntheticTransaction:
    def __init__(self, store):
        self.store = store
        self.staged = None

    def read(self):
        return self.store.read()

    def replace(self, directory):
        self.staged = directory
        self.store.stage_attempts += 1
        if self.store.after_stage is not None:
            self.store.after_stage()


class SyntheticDirectory:
    def __init__(self, directory):
        self.directory = directory
        self.stage_attempts = 0
        self.after_stage = None

    def read(self):
        return self.directory

    @contextmanager
    def transaction(self):
        transaction = SyntheticTransaction(self)
        yield transaction
        if transaction.staged is not None:
            self.directory = transaction.staged


def stored_record(directory, account_id):
    return next(record for record in directory.records if record.account.account_id == account_id)


def stopped(directory, account_id, revision):
    records = tuple(
        replace(record, account=replace(record.account, active=False))
        if record.account.account_id == account_id else record
        for record in directory.records
    )
    return replace(directory, records=records, revision=revision)


class LocalAuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_digest = hash_password(_PASSWORD)
        cls.policy = {
            Role.ADMINISTRATOR: frozenset({Operation.READ, Operation.SAVE, Operation.MANAGE_ACCOUNTS}),
            Role.INSTRUCTOR: frozenset({Operation.READ, Operation.SAVE}),
            Role.VIEWER: frozenset({Operation.READ}),
        }

    def setUp(self):
        primary = Account(_ADMIN, Role.ADMINISTRATOR, True, StudentScope.ALL_STUDENTS)
        backup = Account(_BACKUP, Role.ADMINISTRATOR, True, StudentScope.ALL_STUDENTS)
        teacher = Account(
            _TEACHER, Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002"}),
        )
        viewer = Account(
            _VIEWER, Role.VIEWER, True, StudentScope.SELECTED_STUDENTS, frozenset({"2"}),
        )
        accounts = (("Administrator", primary), ("Standby", backup), ("Lecturer", teacher), ("Viewer", viewer))
        self.store = SyntheticDirectory(LoginDirectory(
            tuple(LoginRecord(login, account, self.password_digest) for login, account in accounts),
            dict(self.policy), "synthetic-revision",
        ))
        self.subject = None
        self.auth = LocalAuthentication(self.store.read, lambda: self.subject, self.store.transaction)

    def login_context(self, login_name):
        self.subject = self.auth.authenticate(login_name, _PASSWORD)
        self.assertIsInstance(self.subject, AuthenticatedSubject)
        context = self.auth.access.current_context()
        self.assertIsNotNone(context)
        return context

    def test_random_salts_produce_distinct_non_plaintext_password_digests(self):
        first = self.password_digest
        second = hash_password(_PASSWORD)
        self.assertIsInstance(first, PasswordDigest)
        self.assertIsInstance(first.salt, bytes)
        self.assertIsInstance(first.digest, bytes)
        self.assertTrue(first.salt)
        self.assertTrue(first.digest)
        self.assertNotEqual(first.salt, second.salt)
        self.assertNotEqual(first.digest, second.digest)
        self.assertNotIn(_PASSWORD.encode(), first.digest)

    def test_password_and_digest_values_are_not_reported_in_repr_or_output(self):
        directory = self.store.directory
        record = stored_record(directory, _TEACHER)
        digest = record.password
        stdout, stderr, logs = StringIO(), StringIO(), StringIO()
        logger = logging.getLogger()
        old_level = logger.level
        handler = logging.StreamHandler(logs)
        logger.addHandler(handler)
        logger.setLevel(logging.NOTSET)
        try:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.auth.authenticate("Lecturer", _PASSWORD)
                self.auth.authenticate("Lecturer", _PASSWORD + "-incorrect")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)

        text = "\n".join((repr(directory), repr(record), repr(digest), stdout.getvalue(), stderr.getvalue(), logs.getvalue()))
        for secret in (_PASSWORD, repr(digest.salt), repr(digest.digest), digest.salt.hex(), digest.digest.hex()):
            self.assertNotIn(secret, text)

    def test_relogin_preserves_internal_id_but_issues_a_new_session_generation(self):
        old_context = self.login_context("Lecturer")
        previous = self.subject
        new_context = self.login_context("Lecturer")
        self.assertEqual(previous.account_id, _TEACHER)
        self.assertEqual(self.subject.account_id, _TEACHER)
        self.assertNotEqual(previous.session_generation, self.subject.session_generation)
        self.assertFalse(self.auth.access.permits_students(old_context, Operation.READ, ("002",)))
        self.assertTrue(self.auth.access.permits_students(new_context, Operation.READ, ("002",)))

    def test_login_name_and_password_are_exact_and_wrong_credentials_are_rejected(self):
        for login_name, password in (
            ("lecturer", _PASSWORD), ("Lecturer ", _PASSWORD), (" Lecturer", _PASSWORD),
            ("Lecturer", _PASSWORD + " "), ("Lecturer", "different synthetic phrase"),
            ("Absent", _PASSWORD), ("", _PASSWORD), (None, _PASSWORD), ("Lecturer", None),
        ):
            with self.subTest(login_name=login_name):
                self.assertIsNone(self.auth.authenticate(login_name, password))
        self.assertIsNone(self.auth.permission_snapshot("absent-id"))
        self.assertIsNone(self.auth.permission_snapshot(" synthetic-teacher"))

    def test_roles_and_exact_student_scopes_are_preserved_by_the_common_access_interface(self):
        expected = {
            "Administrator": (Role.ADMINISTRATOR, True, True, True),
            "Lecturer": (Role.INSTRUCTOR, True, False, True),
            "Viewer": (Role.VIEWER, False, True, False),
        }
        for login, (role, read_padded, read_unpadded, may_save) in expected.items():
            with self.subTest(login=login):
                context = self.login_context(login)
                snapshot = self.auth.permission_snapshot(self.subject.account_id)
                self.assertEqual(snapshot.account.role, role)
                self.assertEqual(self.auth.access.permits_students(context, Operation.READ, ("002",)), read_padded)
                self.assertEqual(self.auth.access.permits_students(context, Operation.READ, ("2",)), read_unpadded)
                target = "002" if read_padded else "2"
                self.assertEqual(self.auth.access.permits_students(context, Operation.SAVE, (target,)), may_save)
                self.assertFalse(self.auth.access.permits_students(context, Operation.READ, (2,)))
                self.assertEqual(self.auth.access.permits_students(context, Operation.READ, ("002", "2")), login == "Administrator")

    def test_disabled_and_missing_directory_are_denied_without_falling_back(self):
        context = self.login_context("Lecturer")
        self.store.directory = stopped(self.store.directory, _TEACHER, "disabled-revision")
        self.assertIsNone(self.auth.authenticate("Lecturer", _PASSWORD))
        self.assertIsNone(self.auth.permission_snapshot(_TEACHER))
        self.assertFalse(self.auth.access.permits_students(context, Operation.READ, ("002",)))
        self.store.directory = None
        self.assertIsNone(self.auth.authenticate("Administrator", _PASSWORD))
        self.assertIsNone(self.auth.permission_snapshot(_ADMIN))

        def fail_read():
            raise OSError("synthetic directory read failure")

        failed = LocalAuthentication(fail_read, lambda: self.subject)
        self.assertIsNone(failed.authenticate("Administrator", _PASSWORD))
        self.assertIsNone(failed.permission_snapshot(_ADMIN))

    def test_malformed_directory_data_denies_authentication_and_permission_lookup(self):
        before = self.store.directory
        teacher = stored_record(before, _TEACHER)
        records = tuple(record for record in before.records if record is not teacher)
        malformed = (
            ("missing revision", replace(before, revision="")),
            ("duplicate account ID", replace(before, records=(*before.records, replace(teacher, login_name="Alias")))),
            ("duplicate login name", replace(before, records=(*before.records, replace(
                teacher, account=replace(teacher.account, account_id="synthetic-other"),
            )))),
            ("unsupported password verifier", replace(before, records=(*records, replace(
                teacher, password=replace(self.password_digest, version="unknown-version"),
            )))),
            ("missing role policy", replace(before, policy={
                role: permissions for role, permissions in before.policy.items() if role is not Role.INSTRUCTOR
            })),
        )
        for case, directory in malformed:
            with self.subTest(case=case):
                self.store.directory = directory
                self.assertIsNone(self.auth.authenticate("Lecturer", _PASSWORD))
                self.assertIsNone(self.auth.permission_snapshot(_TEACHER))

    def test_stopping_another_account_updates_only_its_status_and_rotates_revision(self):
        teacher_context = self.login_context("Lecturer")
        teacher_subject = self.subject
        admin_context = self.login_context("Administrator")
        previous = self.store.directory

        self.auth.stop_account(admin_context, _TEACHER)
        current = self.store.directory
        self.assertNotEqual(current.revision, previous.revision)
        self.assertEqual(current.policy, previous.policy)
        for prior in previous.records:
            with self.subTest(account=prior.account.account_id):
                after = stored_record(current, prior.account.account_id)
                expected = replace(prior, account=replace(prior.account, active=False)) if prior.account.account_id == _TEACHER else prior
                self.assertEqual(after, expected)
        self.assertEqual(self.store.stage_attempts, 1)
        self.assertIsNone(self.auth.authenticate("Lecturer", _PASSWORD))
        self.subject = teacher_subject
        self.assertFalse(self.auth.access.permits_students(teacher_context, Operation.READ, ("002",)))

    def test_cannot_disable_last_effective_administrator(self):
        context = self.login_context("Administrator")
        self.auth.stop_account(context, _BACKUP)
        # Reauthenticate because stopping the other account advanced the directory revision.
        current = self.login_context("Administrator")
        before = self.store.directory
        with self.assertRaises(AccessDenied):
            self.auth.stop_account(current, _ADMIN)
        self.assertEqual(self.store.directory, before)
        self.assertEqual(self.store.stage_attempts, 1)

    def test_an_active_administrator_with_explicit_manage_denial_does_not_count(self):
        before = self.store.directory
        backup = stored_record(before, _BACKUP)
        restricted = replace(backup, account=replace(
            backup.account, denied_operations=frozenset({Operation.MANAGE_ACCOUNTS}),
        ))
        self.store.directory = replace(before, records=tuple(
            restricted if record is backup else record for record in before.records
        ))
        administrator = self.login_context("Administrator")
        with self.assertRaises(AccessDenied):
            self.auth.stop_account(administrator, _ADMIN)
        self.assertEqual(self.store.stage_attempts, 0)

    def test_instructor_and_read_only_adapter_cannot_stop_accounts(self):
        self.store.directory = replace(self.store.directory, policy={
            **self.policy,
            Role.INSTRUCTOR: self.policy[Role.INSTRUCTOR] | {Operation.MANAGE_ACCOUNTS},
        })
        teacher = self.login_context("Lecturer")
        before = self.store.directory
        with self.assertRaises(AccessDenied):
            self.auth.stop_account(teacher, _VIEWER)
        admin = self.login_context("Administrator")
        read_only = LocalAuthentication(self.store.read, lambda: self.subject)
        with self.assertRaises(AccessDenied):
            read_only.stop_account(admin, _VIEWER)
        self.assertEqual(self.store.directory, before)
        self.assertEqual(self.store.stage_attempts, 0)

    def test_subject_change_during_staged_stop_rolls_back(self):
        administrator = self.login_context("Administrator")
        before = self.store.directory

        def revoke():
            self.subject = None

        self.store.after_stage = revoke
        with self.assertRaises(AccessDenied):
            self.auth.stop_account(administrator, _VIEWER)
        self.assertEqual(self.store.directory, before)
        self.assertEqual(self.store.stage_attempts, 1)

    def test_login_rereads_directory_after_password_derivation(self):
        before = self.store.directory
        real_derive = auth_login._derive
        for updated in (
            replace(before, revision="new-revision"),
            stopped(before, _TEACHER, "stopped-while-authenticating"),
        ):
            with self.subTest(revision=updated.revision):
                self.store.directory = before

                def change_directory(*args, **kwargs):
                    digest = real_derive(*args, **kwargs)
                    self.store.directory = updated
                    return digest

                with patch.object(auth_login, "_derive", side_effect=change_directory):
                    self.assertIsNone(self.auth.authenticate("Lecturer", _PASSWORD))
