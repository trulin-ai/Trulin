import unittest
from uuid import uuid4

from app.core.workspace_scope import visible_workspaces


class WorkspaceSelectionTests(unittest.TestCase):
    def setUp(self):
        self.user = uuid4()

    def visible(self, *entries):
        return set(visible_workspaces({"workspaces": list(entries)}, self.user))

    def test_existing_shared_workspace(self):
        self.assertEqual(self.visible({"id": "finance"}), {"finance"})

    def test_membership_subset(self):
        self.assertEqual(self.visible(
            {"id": "one", "member_ids": [str(self.user)]},
            {"id": "two", "member_ids": [str(uuid4())]},
        ), {"one"})

    def test_explicit_restrictions_fail_closed(self):
        for members in ([], None, str(self.user), [str(self.user), None], [str(self.user), "invalid"]):
            with self.subTest(members=members):
                self.assertFalse(self.visible({"id": "one", "member_ids": members}))

    def test_duplicate_ids_are_ambiguous(self):
        self.assertFalse(self.visible({"id": "one"}, {"id": "one", "member_ids": []}))

    def test_missing_and_reserved_identifiers(self):
        self.assertFalse(self.visible({}, None, {"id": "all"}, {"id": " "}))

    def test_malformed_restrictions(self):
        self.assertFalse(self.visible({"id": "one", "member_ids": None}))
        self.assertFalse(visible_workspaces({"workspaces": "one"}, self.user))
