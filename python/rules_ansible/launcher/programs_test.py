import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rules_ansible.launcher import programs


class ProgramsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=os.environ.get("TEST_TMPDIR")))

    def config(self, text: str) -> Path:
        path = self.root / "ansible.cfg"
        path.write_text(text)
        return path

    def test_discovery_is_replaced_by_this_interpreter(self):
        configs = [None, self.config("[ssh_connection]\npipelining = True\n")]
        for config in configs:
            self.assertEqual(programs.choose_interpreter({}, config)[0], sys.executable)
        for discovery in ("auto", "auto_silent", "auto_legacy", "auto ; a comment"):
            config = self.config(f"[defaults]\ninterpreter_python = {discovery}\n")
            self.assertEqual(programs.choose_interpreter({}, config)[0], sys.executable)

    def test_other_processes_import_what_this_one_can(self):
        library = self.root / "a library"
        library.mkdir()
        (library / "only_here.py").write_text("found = True\n")
        code = "import only_here, sys, yaml; print(sys.executable)"
        path = [*sys.path, str(library)]
        with mock.patch.object(sys, "executable"), mock.patch.object(sys, "path", path):
            programs.use_private_python(self.root / "python")
            python = sys.executable
        ran = subprocess.run(
            [python, "-I", "-c", code], text=True, capture_output=True, env={}, check=False
        )
        self.assertEqual((ran.returncode, ran.stdout.strip()), (0, python), ran.stderr)

    def test_a_named_interpreter_stays(self):
        config = self.config("[defaults]\ninterpreter_python = /opt/python\n")
        chosen, reason = programs.choose_interpreter({}, config)
        self.assertIsNone(chosen)
        self.assertIn("/opt/python", reason)
        environment = {"ANSIBLE_PYTHON_INTERPRETER": "auto"}
        self.assertIsNone(programs.choose_interpreter(environment, None)[0])

    def test_host_paths_are_replaced_unless_something_sets_them(self):
        private = programs.private_environment(self.root)
        for name in ("ANSIBLE_INVENTORY", "ANSIBLE_ROLES_PATH", "ANSIBLE_LIBRARY"):
            self.assertTrue(private[name].startswith(str(self.root)), private[name])
        self.assertEqual(private["ANSIBLE_REMOTE_TEMP"], "${HOME}/.ansible/tmp")
        config = self.config("[defaults]\nroles_path = roles\nremote_tmp = /var/tmp/x\n")
        environ = {"ANSIBLE_LIBRARY": "modules"}
        private = programs.private_environment(self.root, environ, config)
        for name in ("ANSIBLE_ROLES_PATH", "ANSIBLE_LIBRARY", "ANSIBLE_REMOTE_TEMP"):
            self.assertNotIn(name, private)
        self.assertIn("ANSIBLE_INVENTORY", private)
        config = self.config("[defaults]\nroles_path =\n")
        self.assertNotIn("ANSIBLE_ROLES_PATH", programs.private_environment(self.root, {}, config))

    def test_a_setting_that_a_later_release_adds_is_found(self):
        definitions = {
            "NEW": {
                "default": '{{ ANSIBLE_HOME ~ "/new:/usr/share/ansible/new:/etc/ansible/new" }}',
                "env": [{"name": "ANSIBLE_NEW"}],
                "ini": [{"section": "new", "key": "path"}],
            },
            "OTHER": {"default": "~/.ansible", "env": [{"name": "ANSIBLE_OTHER"}]},
            "NONE": {"default": None},
        }
        expected = programs.HostPaths(("ANSIBLE_NEW",), (("new", "path"),), ("new",))
        self.assertEqual(programs.host_paths(definitions), [expected])

    def test_a_host_path_that_nothing_can_replace_is_an_error(self):
        definitions = {"SEALED": {"default": "/etc/ansible/sealed", "ini": []}}
        with self.assertRaisesRegex(SystemExit, "reads SEALED from the host"):
            programs.host_paths(definitions)

    def test_roles_are_added_to_the_configured_path(self):
        last = Path("/scratch/roles")
        config = self.config("[defaults]\nroles_path = roles:/shared\n")
        self.assertEqual(
            programs.roles_path({}, config, last), f"{self.root}/roles:/shared:/scratch/roles"
        )
        environ = {"ANSIBLE_ROLES_PATH": "mine"}
        self.assertEqual(programs.roles_path(environ, config, last), "mine:/scratch/roles")

    def test_an_ansible_core_that_nothing_was_checked_for_is_refused(self):
        programs.require_supported_version()
        refused = self.assertRaisesRegex(SystemExit, "has ansible-core 2.20.4.*2.21 and 2.22")
        with mock.patch("ansible.release.__version__", "2.20.4"), refused:
            programs.require_supported_version()

    def test_no_collections_means_none_at_all(self):
        settings = programs.collections_environment([], self.root)
        self.assertEqual(settings["ANSIBLE_COLLECTIONS_PATH"], str(self.root))
        self.assertEqual(settings["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"], "False")

    def test_a_locale_is_found_without_one_in_the_environment(self):
        code = (
            "import locale, os\n"
            f"import sys; sys.path[:] = {sys.path!r}\n"
            "from rules_ansible.launcher import programs\n"
            "programs.ensure_utf8(os.environ)\n"
            "print(locale.getlocale()[1])\n"
        )
        output = subprocess.run(
            [sys.executable, "-c", code],
            env={"LC_ALL": "C"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(output.strip().lower().replace("-", ""), "utf8")

    def test_programs_need_no_path(self):
        bin_directory = programs.write_programs(self.root / "a directory" / "bin")
        script = bin_directory / ".program.py"
        script.write_text("import sys; print(sys.argv[1:])")
        output = subprocess.run(
            [bin_directory / "ansible-playbook", "a b"],
            env={},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(output.strip(), "['ansible-playbook', 'a b']")


if __name__ == "__main__":
    unittest.main()
