import tempfile
import unittest
from pathlib import Path

from rules_ansible.resolver.check import Checker, Unit
from rules_ansible.resolver.extract import extract
from rules_ansible.resolver.generate import Server, imports


class GenerateTest(unittest.TestCase):
    maxDiff = None

    def serve(self, files: dict[str, str], ignored: tuple[str, ...] = ()) -> Server:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        for name, text in files.items():
            path = Path(scratch.name, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return Server(scratch.name, ignored)

    def playbooks(self, text: str) -> tuple[list[str], list[str]]:
        found = self.serve({"x.yml": text}).directory({"path": ""})
        return found["playbooks"], found["others"]

    def test_what_is_a_playbook(self):
        for text in (
            "- hosts: all\n",
            "---\n# A comment.\n- name: x\n  hosts: all\n",
            "- {name: x, 'hosts': all}\n",
            "- import_playbook: y.yml\n",
            "- ansible.builtin.import_playbook: y.yml\n",
        ):
            with self.subTest(text):
                self.assertEqual(self.playbooks(text), (["x.yml"], []))
        for text in (
            "",
            "- debug:\n  vars:\n    hosts: [a, b]\n",
            "- debug:\n  vars: {hosts: [a, b]}\n",
            "hosts: all\n",
            "all:\n  hosts:\n    a:\n",
        ):
            with self.subTest(text):
                self.assertEqual(self.playbooks(text), ([], ["x.yml"]))
        for text in ("- hosts: [\n", "- hosts\n", "$ANSIBLE_VAULT;1.1;AES256\n6162\n"):
            with self.subTest(text):
                self.assertEqual(self.playbooks(text), ([], []))

    def test_what_a_directory_is(self):
        server = self.serve(
            {
                "roles/a/tasks/main.json": "[]",
                "roles/b/tasks/README.md": "",
                "roles/c/meta/main.yaml": "",
                "off/tasks/main.yml": "",
                "hosts/inventory.yaml": "",
                "hosts/hosts.md": "",
                "hosts/notes~": "",
                "hosts/extra": "",
            },
            ("off",),
        )
        names = ("roles/a", "roles/b", "roles/c", "off")
        roles = [server.directory({"path": name})["role"] for name in names]
        self.assertEqual(roles, [True, False, True, False])
        hosts = server.directory({"path": "hosts"})
        self.assertEqual(hosts["hosts"], ["inventory.yaml"])
        self.assertEqual(hosts["inventory"], ["extra", "inventory.yaml"])

    def test_the_directories_of_a_configuration(self):
        text = """[defaults]
        # library = no
        ROLES_PATH = roles:../shared:~/x:/etc/x:{{CWD}}/more:../../out ; ours
        library = "modules"
        callback_plugins: plugins/$X:plugins/callback
        [other]
        filter_plugins = no
        """.replace("        ", "")
        found = self.serve({"a/ansible.cfg": text}).directory({"path": "a"})["config"]
        self.assertEqual(found["roles_path"], ["a/roles", "shared", "a/more"])
        self.assertEqual(found["plugins"], ["a/plugins/callback", "a/modules"])
        found = self.serve({"ansible.cfg": "x\n"}).directory({"path": ""})["config"]
        self.assertIn("no section headers", found["error"])

    def test_the_fields_of_a_collection(self):
        def galaxy(text: str) -> dict:
            return self.serve({"galaxy.yml": text}).directory({"path": ""})["galaxy"]

        self.assertEqual(
            galaxy("{namespace: a, name: b, dependencies: {'c.d': '*'}}"),
            {"namespace": "a", "name": "b", "dependencies": ["c.d"]},
        )
        self.assertIn("error", galaxy("namespace: '{{ x }}'\nname: b\n"))
        self.assertIn("error", galaxy("a: ["))

    def test_the_files_of_a_section(self):
        server = self.serve({"r/tasks/a.yaml": "", "r/tasks/b/x.yml": "", "r/tasks/c": ""})

        def section(name: str) -> list[str]:
            return server.section({"role": "r", "section": "tasks", "name": name})["files"]

        self.assertEqual(section("a"), ["r/tasks/a.yaml"])
        self.assertEqual(section("a.yaml"), ["r/tasks/a.yaml"])
        self.assertEqual(section("b"), ["r/tasks/b/x.yml"])
        self.assertEqual(section("c"), ["r/tasks/c"])
        self.assertEqual(section("gone"), [])

    def test_a_file_that_is_found_beside_the_playbook(self):
        """The check has to be told where the playbook is, if only the search leads there."""
        files = {
            "plays/templates/x.j2": "{% include 'y.j2' %}",
            "plays/templates/y.j2": "",
            "roles/a/templates/z.j2": "",
        }
        for name, anchors, refers in (("x.j2", ["playbook_dir"], True), ("z.j2", [], False)):
            with self.subTest(name):
                main = "roles/a/tasks/main.yml"
                server = self.serve(files | {main: f"- template: {{src: {name}, dest: /x}}"})
                found = server.analyze(
                    {
                        "rule": "ansible_role",
                        "package": "roles/a",
                        "role": "roles/a",
                        "files": [main],
                        "anchors": {"playbook_dir": "plays"},
                    }
                )
                self.assertEqual(found["anchors"], anchors)
                (need,) = found["needs"][main]
                self.assertEqual(need.get("refers", False), refers)

    def test_the_check_agrees_on_what_only_an_anchor_makes_a_reference(self):
        main = "roles/a/tasks/main.yml"
        task = "- set_fact: {{x: '{}'}}\n  vars: {{inputs: [a], here: '{{{{ root }}}}'}}\n"
        for text, declaration in (
            ("{{ root | custom(inputs) }}", "dynamic"),
            ("{{ here | custom(inputs) }}", "dynamic"),
            ("{{ root }}/{{ y }}", "dynamic"),
            ("{{ root }}/out/{{ y }}.txt", "runtime_paths"),
        ):
            with self.subTest(text):
                content = task.format(text)
                request = {
                    "rule": "ansible_role",
                    "package": "roles/a",
                    "role": "roles/a",
                    "files": [main],
                }
                key = f"{main}::{text}"

                def check(content: str, anchors: list[str], **declared) -> list[str]:
                    unit = Unit(
                        role="roles/a",
                        kinds={},
                        files=[main],
                        covered={main},
                        edges={},
                        anchors=dict.fromkeys(anchors, ""),
                        **declared,
                    )
                    files = {main: extract(main, content.encode(), tuple(anchors))}
                    return Checker(unit, files, {}).check()

                server = self.serve({main: content})
                anchors = {"root": "", "unused": ""}
                found = server.analyze({**request, "anchors": anchors})
                self.assertEqual(found["anchors"], ["root"])
                self.assertEqual(len(found["problems"]), 1)
                self.assertEqual(len(check(content, found["anchors"])), 1)
                declared = {key: []} if declaration == "dynamic" else {key}
                found = server.analyze({**request, "anchors": anchors, declaration: declared})
                self.assertEqual((found["anchors"], found["problems"]), (["root"], []))
                self.assertEqual(check(content, found["anchors"], **{declaration: declared}), [])

    def test_a_role_with_a_playbook_to_test_it(self):
        files = {"roles/a/tests/test.yml": "- hosts: localhost\n  roles: [a]\n"}
        found = self.serve(files).analyze(
            {"rule": "ansible_role", "package": "", "role": "roles/a", "files": list(files)}
        )
        self.assertEqual((found["needs"], found["problems"]), ({}, []))

    def test_imports(self):
        source = b"""
import json, one.two
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import types_only
else:
    from three import four
try:
    import five
except ImportError:
    import six
from . import beside
import seven.x
from eight import nine
import ten
# gazelle:ignore seven, eight.nine
"""
        self.assertEqual(
            {one["name"]: one["optional"] for one in imports("x.py", source)["imports"]},
            {"one.two": False, "three.four": False, "five": True, "six": False, "ten": False},
        )
        self.assertIn("error", imports("x.py", b"import"))


if __name__ == "__main__":
    unittest.main()
