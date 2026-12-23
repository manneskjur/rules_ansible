"""The launcher can't import the resolver, so each has a way to tell what looks like tasks."""

import tempfile
import unittest
from pathlib import Path

from rules_ansible.launcher import lint
from rules_ansible.resolver import extract

#: Contents -> whether they look like tasks or a playbook.
SHAPES = {
    b"": False,
    b"---\n": False,
    b"[]\n": False,
    b"- one\n- two\n": False,
    b"- name: One\n- two\n": False,
    b"- name: One\n-\n": False,
    b"name: One\n": False,
    b"One\n": False,
    b"- name: One\n---\n- name: Two\n": False,
    b"- name: \xff\n": False,
    b"- name: [\n": False,
    b"$ANSIBLE_VAULT;1.1;AES256\n6162\n": False,
    b"- name: One\n": True,
    b"- hosts: all\n": True,
    b"- name: One\n  password: !vault secret\n": True,
    b"- {}\n": True,
}


class StepsTest(unittest.TestCase):
    def test_the_launcher_and_the_resolver_agree(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "steps.yml"
            for content, expected in SHAPES.items():
                with self.subTest(content):
                    path.write_bytes(content)
                    looks = extract.extract("steps.yml", content, ()).looks_like
                    self.assertEqual(looks in ("playbook", "tasks"), expected)
                    self.assertEqual(lint.holds_steps(path), expected)


if __name__ == "__main__":
    unittest.main()
