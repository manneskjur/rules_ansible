"""Checks that routing.json is what the pinned ansible-core says."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

import ansible
from rules_ansible.resolver import routing


class RoutingTest(unittest.TestCase):
    def test_the_table_is_up_to_date(self):
        table = json.loads(Path(routing.__file__).with_name("routing.json").read_text())
        self.assertTrue(
            table == routing.describe(Path(ansible.__file__).parent),
            "run: bazel run //python/rules_ansible/resolver:update_routing",
        )

    def test_the_environment_is_put_back(self):
        with mock.patch.dict(os.environ, {"ANSIBLE_HOME": "/mine"}):
            os.environ.pop("ANSIBLE_CONFIG", None)
            before = dict(os.environ)
            routing.describe(Path(ansible.__file__).parent)
            self.assertEqual(dict(os.environ), before)


if __name__ == "__main__":
    unittest.main()
