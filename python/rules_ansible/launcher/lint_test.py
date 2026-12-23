import unittest
from fnmatch import fnmatch
from pathlib import PurePath

from rules_ansible.launcher import lint


def excluded(path: str, pattern: str) -> bool:
    """As `Runner.is_excluded` of ansible-lint has it."""
    return path.startswith(pattern) or PurePath(path).match(pattern) or fnmatch(path, pattern)


class LintTest(unittest.TestCase):
    def test_a_pattern_excludes_one_path(self):
        paths = ["/s/roles/a", "/s/roles/a_b", "/s/roles/a/x.yml", "/s/roles/a/x.yml.j2"]
        paths += ["/s/roles/[b]", "/s/roles/*", "/s/x?", "/s/xy", "/t/s/roles/a"]
        for path in paths:
            with self.subTest(path=path):
                pattern = lint.exactly(path)
                self.assertEqual([one for one in paths if excluded(one, pattern)], [path])

    def test_others_are_files_and_whole_directories(self):
        own = ["roles/a_b/tasks/main.yml"]
        self.assertEqual(
            lint.others([*own, "roles/a/tasks/main.yml", "roles/x", "site.yml"], own),
            ["roles/a", "roles/a/tasks", "roles/a/tasks/main.yml", "roles/x", "site.yml"],
        )

    def test_playbooks_are_named_and_other_files_found(self):
        own = ["p/site.yml", "p/group_vars/all.yml", "p/group_vars/all/x.yml"]
        self.assertEqual(lint.to_lint(own, ["p/site.yml"]), ["p/site.yml", "p/group_vars"])
        self.assertEqual(lint.to_lint(["hosts"], []), ["."])


if __name__ == "__main__":
    unittest.main()
