"""Checks that content.bzl and the resolver say the same."""

import json
import unittest
from pathlib import Path

from rules_ansible.resolver import routing
from rules_ansible.resolver.check import task_kind


class AgreementTest(unittest.TestCase):
    def setUp(self):
        self.starlark = json.loads(Path(__file__).with_name("agreement.json").read_text())

    def test_what_the_files_of_ansible_tasks_hold(self):
        kinds = self.starlark["task_kinds"]
        self.assertEqual(kinds, {path: task_kind(path) for path in kinds})
        self.assertEqual(set(kinds.values()), {"tasks", "vars", "template", None})

    def test_where_plugins_are(self):
        self.assertEqual(self.starlark["plugin_directories"], routing.plugin_directories())


if __name__ == "__main__":
    unittest.main()
