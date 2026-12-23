import ast
import re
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

    def test_the_check_agrees_on_what_gazelle_can_not_settle(self):
        """With the anchors that Gazelle writes, it refuses the same and takes the declarations."""
        tasks = "roles/a/tasks/main.yml"
        template = "roles/a/templates/x.j2"
        task = "- set_fact: {{x: '{}'}}\n  vars: {{inputs: [a], here: '{{{{ root }}}}'}}\n"
        cases = [
            (tasks, task.format(text))
            for text in (
                "{{ root | custom(inputs) }}",
                "{{ here | custom(inputs) }}",
                "{{ root }}/{{ y }}",
                "{{ root }}/out/{{ y }}.txt",
            )
        ]
        cases += [
            (tasks, f"- debug: {{msg: '{{{{ item }}}}'}}\n  {loop}: ['{text}']\n")
            for loop in ("loop", "with_first_found")
            for text in ("{{ root | custom }}", "{{ root }}/{{ y }}")
        ]
        cases += [
            (tasks, f"- debug: {{msg: \"{{{{ lookup('file', {argument}) }}}}\"}}\n")
            for argument in ("root | custom", "root ~ '/' ~ y")
        ]
        cases += [
            (template, text)
            for text in (
                "{% set v | custom %}{{ root }}{% endset %}",
                "{% for a, b in [root] %}{{ a }}{% endfor %}",
                "{% set a, b = root, y %}{{ a }}",
                "{{ root | custom }}",
                "{{ root }}/{{ y }}",
            )
        ]
        for path, content in cases:
            with self.subTest(content):
                server = self.serve({path: content})

                def analyze(server=server, path=path, **declared):
                    return server.analyze(
                        {
                            "rule": "ansible_role",
                            "package": "",
                            "role": "roles/a",
                            "files": [path],
                            "anchors": {"root": "", "unused": ""},
                            **declared,
                        }
                    )

                def check(anchors, path=path, content=content, **declared) -> list[str]:
                    anchors = dict.fromkeys(anchors, "")
                    files = {path: extract(path, content.encode(), tuple(anchors))}
                    unit = Unit("roles/a", {}, [path], {path}, {}, anchors=anchors, **declared)
                    return Checker(unit, files, {}).check()

                found = analyze()
                self.assertNotIn("unused", found["anchors"])
                declared = {"dynamic": {}, "runtime_paths": set()}
                for problem in found["problems"]:
                    (key,) = re.findall(
                        r"[Dd]eclare ('(?:[^'\\]|\\.)*'|\"[^\"]*\")", problem["message"]
                    )
                    if "in `dynamic`" in problem["message"]:
                        declared["dynamic"][ast.literal_eval(key)] = []
                    else:
                        declared["runtime_paths"].add(ast.literal_eval(key))
                count = sum(map(len, declared.values()))
                self.assertGreater(count, 0)
                self.assertEqual(len(check(found["anchors"])), count)
                found = analyze(**declared)
                self.assertEqual(found["problems"], [])
                self.assertEqual(check(found["anchors"], **declared), [])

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
