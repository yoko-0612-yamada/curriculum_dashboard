"""Exercise the access boundary with synthetic trusted identity and policy adapters."""

from dataclasses import replace
import unittest
from unittest.mock import Mock

from auth_access import (
    AccessContext,
    AccessControl,
    AccessDenied,
    AuthenticatedSubject,
    PermissionSnapshot,
)
from auth_permissions import Account, Operation, Role, StudentScope


class AccessControlTests(unittest.TestCase):
    def setUp(self):
        self.subject_a = AuthenticatedSubject("staff-a", "session-a")
        self.subject_b = AuthenticatedSubject("staff-b", "session-b")
        self.subject = self.subject_a
        self.account_a = Account(
            "staff-a", Role.INSTRUCTOR, True, StudentScope.SELECTED_STUDENTS, frozenset({"002", "A1"}),
        )
        self.account_b = replace(self.account_a, account_id="staff-b")
        self.policy = {
            Role.INSTRUCTOR: frozenset({
                Operation.READ, Operation.LIST, Operation.AGGREGATE, Operation.GET_PDF, Operation.SAVE,
            }),
        }
        self.snapshots = {
            "staff-a": PermissionSnapshot(self.account_a, self.policy, "revision-a"),
            "staff-b": PermissionSnapshot(self.account_b, self.policy, "revision-b"),
        }
        self.subject_adapter = Mock(side_effect=lambda: self.subject)
        self.permission_adapter = Mock(side_effect=self.snapshots.get)
        self.access = AccessControl(self.subject_adapter, self.permission_adapter)

    def assert_read_denied(self, context, operation=Operation.READ, ids=("002",)):
        reader = Mock()
        with self.assertRaises(AccessDenied):
            self.access.read_students(context, operation, ids, reader)
        reader.assert_not_called()

    def test_current_context_binds_account_session_and_revision(self):
        context = self.access.current_context()
        self.assertEqual(context, AccessContext(self.subject_a, "revision-a"))
        self.permission_adapter.assert_called_with("staff-a")
        self.assertTrue(self.access.permits_students(context, Operation.READ, ("002", "A1")))
        self.assertFalse(self.access.permits_students(context, Operation.DELETE, ("002",)))

    def test_individual_permission_overrides_do_not_expand_student_scope(self):
        permitted = replace(
            self.account_a,
            allowed_operations=frozenset({Operation.CORRECT, Operation.READ}),
            denied_operations=frozenset({Operation.READ}),
        )
        self.snapshots["staff-a"] = PermissionSnapshot(permitted, self.policy, "override")
        context = self.access.current_context()
        self.assertTrue(self.access.permits_students(context, Operation.CORRECT, ("002",)))
        self.assertFalse(self.access.permits_students(context, Operation.CORRECT, ("2",)))
        self.assert_read_denied(context)

    def test_invalid_ids_and_mixed_batches_reject_before_read(self):
        context = self.access.current_context()
        for ids in (("2",), ("002", "2"), (" 002",), ("",), (2,), (None,), (), "002", None):
            with self.subTest(ids=ids):
                self.assertFalse(self.access.permits_students(context, Operation.READ, ids))
                self.assert_read_denied(context, ids=ids)
        self.assert_read_denied(context, operation="read")

    def test_read_and_export_operations_load_fresh_data_for_exact_targets(self):
        context = self.access.current_context()
        ids = ("002", "A1")
        operations = (
            Operation.READ,
            Operation.LIST,
            Operation.AGGREGATE,
            Operation.GET_PDF,
            Operation.READ,
        )
        reader = Mock(side_effect=[{"generation": i} for i in range(len(operations))])
        for index, operation in enumerate(operations):
            with self.subTest(operation=operation):
                result = self.access.read_students(context, operation, ids, reader)
                self.assertEqual(result, {"generation": index})
                reader.assert_called_with(ids)
        self.assertEqual(reader.call_count, len(operations))

    def test_read_interface_does_not_execute_writes_even_if_permitted(self):
        context = self.access.current_context()
        self.assertTrue(self.access.permits_students(context, Operation.SAVE, ("002",)))
        for operation in (Operation.SAVE, Operation.CORRECT, Operation.DELETE, Operation.GENERATE_PDF):
            with self.subTest(operation=operation):
                self.assert_read_denied(context, operation=operation)

    def test_missing_or_invalid_authenticated_subject_never_loads_permissions(self):
        previous = AccessContext(self.subject_a, "revision-a")
        invalid = (
            None,
            "staff-a",
            AuthenticatedSubject("", "session-a"),
            AuthenticatedSubject(" staff-a", "session-a"),
            AuthenticatedSubject(1, "session-a"),
            AuthenticatedSubject("staff-a", ""),
            AuthenticatedSubject("staff-a", None),
        )
        for subject in invalid:
            with self.subTest(subject=subject):
                self.subject = subject
                self.assertIsNone(self.access.current_context())
                self.assertFalse(self.access.permits_students(previous, Operation.READ, ("002",)))
                self.assert_read_denied(previous)
        self.permission_adapter.assert_not_called()

    def test_missing_malformed_disabled_or_mismatched_permissions_fail_closed(self):
        previous = self.access.current_context()
        invalid = (
            None,
            PermissionSnapshot(self.account_b, self.policy, "revision-a"),
            PermissionSnapshot(replace(self.account_a, active=False), self.policy, "revision-a"),
            PermissionSnapshot(replace(self.account_a, student_scope=None), self.policy, "revision-a"),
            PermissionSnapshot(self.account_a, None, "revision-a"),
            PermissionSnapshot(self.account_a, {}, "revision-a"),
            PermissionSnapshot(self.account_a, {Role.INSTRUCTOR: {"read"}}, "revision-a"),
            PermissionSnapshot(self.account_a, self.policy, ""),
        )
        for snapshot in invalid:
            with self.subTest(snapshot=snapshot):
                self.snapshots["staff-a"] = snapshot
                self.assertIsNone(self.access.current_context())
                self.assertFalse(self.access.permits_students(previous, Operation.READ, ("002",)))
                self.assert_read_denied(previous)

    def test_adapter_errors_do_not_fall_back_to_previous_context(self):
        previous = self.access.current_context()
        self.permission_adapter.side_effect = RuntimeError("synthetic permission lookup failure")
        self.assertIsNone(self.access.current_context())
        self.assertFalse(self.access.permits_students(previous, Operation.READ, ("002",)))
        self.assert_read_denied(previous)

        self.permission_adapter.side_effect = self.snapshots.get
        self.subject_adapter.side_effect = RuntimeError("synthetic authentication lookup failure")
        self.assertIsNone(self.access.current_context())
        self.assertFalse(self.access.permits_students(previous, Operation.READ, ("002",)))
        self.assert_read_denied(previous)

    def test_subject_change_during_permission_lookup_cannot_bind_old_account(self):
        def switch_before_returning(account_id):
            self.subject = self.subject_b
            return self.snapshots[account_id]

        self.permission_adapter.side_effect = switch_before_returning
        self.assertIsNone(self.access.current_context())

    def test_logout_and_same_account_relogin_reject_the_old_context(self):
        old_context = self.access.current_context()
        self.subject = None
        self.assertIsNone(self.access.current_context())
        self.assertFalse(self.access.permits_students(old_context, Operation.READ, ("002",)))
        self.assert_read_denied(old_context)

        self.subject = replace(self.subject_a, session_generation="session-a-new")
        new_context = self.access.current_context()
        self.assertNotEqual(new_context, old_context)
        self.assert_read_denied(old_context)
        self.assertTrue(self.access.permits_students(new_context, Operation.READ, ("002",)))

    def test_account_switch_cannot_reuse_old_context_even_with_shared_target(self):
        old_context = self.access.current_context()
        self.subject = self.subject_b
        new_context = self.access.current_context()
        self.assertEqual(new_context, AccessContext(self.subject_b, "revision-b"))
        self.assertFalse(self.access.permits_students(old_context, Operation.READ, ("002",)))
        self.assert_read_denied(old_context)
        self.assertTrue(self.access.permits_students(new_context, Operation.READ, ("002",)))

    def test_permission_revision_change_invalidates_context_but_rechecks_new_scope(self):
        old_context = self.access.current_context()
        before = self.snapshots["staff-a"]
        narrowed = replace(self.account_a, student_ids=frozenset({"002"}))
        self.snapshots["staff-a"] = replace(before, account=narrowed, revision="revision-a-new")
        new_context = self.access.current_context()
        self.assertNotEqual(new_context, old_context)
        self.assert_read_denied(old_context)
        self.assertTrue(self.access.permits_students(new_context, Operation.READ, ("002",)))
        self.assert_read_denied(new_context, ids=("A1",))

        self.snapshots["staff-a"] = replace(before, revision="revision-restored")
        self.assert_read_denied(old_context)
        self.assert_read_denied(new_context)

    def test_read_result_is_rejected_after_logout_switch_or_revision_change(self):
        previous = self.snapshots["staff-a"]
        mutations = {
            "logout": lambda: setattr(self, "subject", None),
            "switch": lambda: setattr(self, "subject", self.subject_b),
            "revision": lambda: self.snapshots.__setitem__(
                "staff-a", replace(previous, revision="changed-while-reading"),
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                self.subject = self.subject_a
                self.snapshots["staff-a"] = previous
                context = self.access.current_context()

                def later_result(ids):
                    mutate()
                    return {"ids": ids, "synthetic": "result from old context"}

                reader = Mock(side_effect=later_result)
                with self.assertRaises(AccessDenied):
                    self.access.read_students(context, Operation.READ, ("002",), reader)
                reader.assert_called_once_with(("002",))
