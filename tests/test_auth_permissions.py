from dataclasses import replace
import unittest

from auth_permissions import (
    Account,
    Operation,
    Role,
    StudentScope,
    can_access_student,
    can_access_students,
    can_disable_account,
)


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.policy = {
            Role.ADMINISTRATOR: frozenset({Operation.MANAGE_ACCOUNTS, Operation.READ}),
            Role.INSTRUCTOR: frozenset({Operation.READ, Operation.SAVE}),
            Role.VIEWER: frozenset({Operation.READ}),
        }
        self.viewer = Account(
            "viewer-test", Role.VIEWER, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "A1"}),
        )
        self.admin = Account("admin-test", Role.ADMINISTRATOR, True, StudentScope.ALL_STUDENTS)
        self.backup = replace(self.admin, account_id="backup-test")

    def test_role_policy_and_individual_overrides(self):
        self.assertTrue(can_access_student(self.viewer, self.policy, Operation.READ, "002"))
        self.assertFalse(can_access_student(self.viewer, self.policy, Operation.SAVE, "002"))
        with_overrides = replace(
            self.viewer,
            allowed_operations=frozenset({Operation.CORRECT, Operation.READ}),
            denied_operations=frozenset({Operation.READ}),
        )
        self.assertTrue(can_access_student(with_overrides, self.policy, Operation.CORRECT, "002"))
        self.assertFalse(can_access_student(with_overrides, self.policy, Operation.READ, "002"))
        self.assertFalse(can_access_student(with_overrides, self.policy, Operation.CORRECT, "2"))

    def test_explicit_all_and_empty_selected_are_different(self):
        self.assertTrue(can_access_students(self.admin, self.policy, Operation.READ, ("002", "2")))
        unassigned = replace(self.viewer, student_ids=frozenset())
        self.assertFalse(can_access_student(unassigned, self.policy, Operation.READ, "002"))

    def test_direct_student_id_must_match_exactly(self):
        for student_id in ("2", "a1", " 002", "", 2, None):
            with self.subTest(student_id=student_id):
                self.assertFalse(can_access_student(self.viewer, self.policy, Operation.READ, student_id))

    def test_bulk_decision_rejects_any_out_of_scope_or_invalid_target(self):
        self.assertTrue(can_access_students(self.viewer, self.policy, Operation.READ, ("002", "A1")))
        for ids in (("002", "2"), ("002", 2), (), "002", None):
            with self.subTest(ids=ids):
                self.assertFalse(can_access_students(self.viewer, self.policy, Operation.READ, ids))

    def test_invalid_account_and_operation_are_denied(self):
        invalid_accounts = (
            None,
            replace(self.viewer, active=False),
            replace(self.viewer, active=1),
            replace(self.viewer, role="viewer"),
            replace(self.viewer, student_scope=None),
            replace(self.viewer, student_ids=frozenset({2})),
            replace(self.viewer, student_scope=StudentScope.ALL_STUDENTS),
            replace(self.viewer, denied_operations=frozenset({"read"})),
        )
        for account in invalid_accounts:
            with self.subTest(account=account):
                self.assertFalse(can_access_student(account, self.policy, Operation.READ, "002"))
        self.assertFalse(can_access_student(self.viewer, self.policy, "read", "002"))
        self.assertFalse(can_access_student(self.admin, self.policy, Operation.MANAGE_ACCOUNTS, "002"))

    def test_missing_or_invalid_policy_is_denied(self):
        viewer = replace(self.viewer, allowed_operations=frozenset({Operation.READ}))
        for policy in (None, {}, {Role.INSTRUCTOR: frozenset()}, {Role.VIEWER: frozenset({"read"})}):
            with self.subTest(policy=policy):
                self.assertFalse(can_access_student(viewer, policy, Operation.READ, "002"))
        explicit_empty = {Role.VIEWER: frozenset()}
        self.assertTrue(can_access_student(viewer, explicit_empty, Operation.READ, "002"))

    def test_only_an_authorized_active_administrator_can_disable_accounts(self):
        viewer = replace(self.viewer, allowed_operations=frozenset({Operation.MANAGE_ACCOUNTS}))
        self.assertFalse(can_disable_account(viewer.account_id, self.admin.account_id, (viewer, self.admin), self.policy))
        inactive = replace(self.backup, active=False)
        self.assertFalse(can_disable_account(inactive.account_id, viewer.account_id, (inactive, viewer, self.admin), self.policy))
        self.assertTrue(can_disable_account(self.admin.account_id, viewer.account_id, (viewer, self.admin), self.policy))

    def test_disabling_must_leave_an_active_administrator_with_management_permission(self):
        for backup in (
            self.viewer,
            replace(self.backup, active=False),
            replace(self.backup, denied_operations=frozenset({Operation.MANAGE_ACCOUNTS})),
        ):
            with self.subTest(backup=backup):
                self.assertFalse(can_disable_account(self.admin.account_id, self.admin.account_id, (self.admin, backup), self.policy))
        roster = (self.admin, self.backup)
        self.assertTrue(can_disable_account(self.admin.account_id, self.admin.account_id, roster, self.policy))
        self.assertTrue(can_disable_account(self.admin.account_id, self.backup.account_id, roster, self.policy))

    def test_disabling_rejects_missing_or_ambiguous_accounts(self):
        roster = (self.admin, self.backup)
        self.assertFalse(can_disable_account("unknown", self.backup.account_id, roster, self.policy))
        self.assertFalse(can_disable_account(self.admin.account_id, "unknown", roster, self.policy))
        self.assertFalse(can_disable_account(self.admin.account_id, self.backup.account_id, roster + (self.admin,), self.policy))
