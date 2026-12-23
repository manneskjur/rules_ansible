import logging
import os
import tempfile
import unittest
from fnmatch import fnmatch
from pathlib import Path, PurePath
from unittest import mock

# Importing Ansible creates it. By default it is in the user's home, which a sandbox can forbid.
os.environ["ANSIBLE_HOME"] = tempfile.mkdtemp(dir=os.environ.get("TEST_TMPDIR"))

from ansiblelint import cli, config, file_utils
from ansiblelint._internal.rules import BaseRule

from rules_ansible.launcher import lint
from rules_ansible.launcher.tree import TreeError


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

    def test_a_trial_crash_has_to_be_logged(self):
        logger = logging.getLogger("ansiblelint._internal.rules")
        message = "Ignored exception from %s"

        def once(*_):
            logger.warning(message, "a rule")

        def another(*_):
            for _ in range(3):
                logger.warning("A rule raised: %s", "a rule")

        def nothing(*_):
            pass

        def raises(*_):
            once()
            raise RuntimeError("a trial")

        for getmatches in (nothing, once, another, raises):
            with (
                self.subTest(getmatches.__name__),
                mock.patch.object(BaseRule, "getmatches", getmatches),
                self.assertRaisesRegex(TreeError, "doesn't report a rule that crashes"),
            ):
                self.watch(logger)
        with self.assertRaisesRegex(TreeError, "doesn't report a rule that crashes"):
            self.watch(logging.getLogger("another"))
        crashes = self.watch(logger)
        self.assertEqual(crashes.messages, [])
        once()
        self.assertEqual(crashes.messages, ["Ignored exception from a rule"])

    def watch(self, logger: logging.Logger) -> lint.Crashes:
        crashes = lint.Crashes()
        self.addCleanup(logger.removeHandler, crashes)
        crashes.watch(logger, Path(__file__))
        return crashes

    def test_what_ansible_lint_is_told_has_to_take_effect(self):
        for name in ("DEFAULT_KINDS", "BASE_KINDS"):
            kinds = getattr(config, name)
            self.addCleanup(kinds.__setitem__, slice(None), [*kinds])
        with tempfile.TemporaryDirectory() as scratch:
            stage = Path(scratch).resolve()
            settings = stage / ".ansible-lint"
            settings.write_text("---\nprofile: min\n")
            path = "templates/my_playbook_steps.yml"
            (stage / "templates").mkdir()
            (stage / path).write_text("---\n- name: Nothing\n")
            command = ["--offline", "--config-file", str(settings)]
            early, early_base = [*config.DEFAULT_KINDS], [*config.BASE_KINDS]

            def require() -> None:
                with lint.require_kinds(told, stage, settings):
                    cli.get_config([*command])

            told = {path: "tasks"}
            with self.assertRaisesRegex(TreeError, "for 'text' .*says 'tasks'"):
                require()
            self.assertEqual(lint.tell_kinds([("tasks", path)], stage), told)
            require()
            with (
                mock.patch.object(cli, "DEFAULT_KINDS", early),
                self.assertRaisesRegex(TreeError, "for 'text' .*says 'tasks'"),
            ):
                require()
            with (
                mock.patch.object(file_utils, "BASE_KINDS", early_base),
                self.assertRaisesRegex(TreeError, r"for 'tasks' \('text'\)"),
            ):
                require()
            with (
                self.assertRaisesRegex(TreeError, "doesn't read its configuration"),
                lint.require_kinds(told, stage, settings),
            ):
                pass
            # The project has the last word.
            settings.write_text("---\nkinds:\n  - vars: templates/*.yml\n")
            require()


if __name__ == "__main__":
    unittest.main()
