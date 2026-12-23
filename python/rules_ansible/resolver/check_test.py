import unittest

from rules_ansible.resolver.check import Checker, Edge, Unit


def own(*paths: str) -> list[Edge]:
    return [Edge(path, frozenset({path})) for path in paths]


class CheckTest(unittest.TestCase):
    maxDiff = None

    def check(self, files: dict[str, str], edges=None, role="roles/a", **unit) -> list[str]:
        unit.setdefault("kinds", {})
        unit.setdefault("covered", set(files))
        specification = Unit(role=role, files=list(files), edges=edges or {}, **unit)
        return Checker(specification, files.__getitem__).check()

    def test_declared_edges_pass(self):
        files = {
            "roles/a/tasks/main.yml": "- include_tasks: b.yml\n- template: {src: c.j2, dest: /c}",
            "roles/a/tasks/b.yml": "- copy: {src: d, dest: /d}",
            "roles/a/templates/c.j2": "{% include 'e.j2' %}",
            "roles/a/templates/e.j2": "",
            "roles/a/files/d/one": "",
            "roles/a/files/d/two": "",
        }
        edges = {
            "roles/a/tasks/main.yml": own("roles/a/tasks/b.yml", "roles/a/templates/c.j2"),
            "roles/a/tasks/b.yml": own("roles/a/files/d/one", "roles/a/files/d/two"),
            "roles/a/templates/c.j2": own("roles/a/templates/e.j2"),
        }
        self.assertEqual(self.check(files, edges), [])
        edges["roles/a/tasks/b.yml"].pop()
        self.assertEqual(
            self.check(files, edges),
            ["roles/a/tasks/b.yml:1: reads roles/a/files/d/two, which is not in its `edges`"],
        )

    def test_a_missing_file_and_a_stale_edge(self):
        files = {"roles/a/tasks/main.yml": "\n- include_tasks: gone.yml", "roles/a/files/x": ""}
        problems = self.check(files, {"roles/a/tasks/main.yml": own("roles/a/files/x")})
        self.assertEqual(len(problems), 2)
        self.assertRegex(problems[0], r"^roles/a/tasks/main.yml:2: 'gone.yml' names gone.yml")
        self.assertIn("nothing refers to 'roles/a/files/x'", problems[1])

    def test_a_new_dynamic_reference_needs_its_own_declaration(self):
        files = {"roles/a/tasks/main.yml": "- include_tasks: '{{ x }}'\n- include_tasks: '{{ y }}'"}
        key = "roles/a/tasks/main.yml::{{ x }}"
        for declaration in ("dynamic", "runtime_paths", "caller_supplied"):
            with self.subTest(declaration):
                (problem,) = self.check(files, **{declaration: {key}})
                self.assertIn("main.yml:2: what '{{ y }}' names depends on the run", problem)
        problems = self.check({"roles/a/tasks/main.yml": ""}, dynamic={key})
        self.assertIn("remove it from `dynamic`", problems[0])

    def test_a_declaration_leaves_the_rest_checked(self):
        task = "- copy: {src: '{{ item }}', dest: /x}\n  loop: "
        files = {
            "roles/a/tasks/main.yml": f"{task}['{{{{ built }}}}']\n{task}[a, gone]\n",
            "roles/a/files/a": "",
        }
        key = "roles/a/tasks/main.yml::{{ item }}"
        problems = self.check(files, runtime_paths={key})
        self.assertEqual(len(problems), 2)
        self.assertIn("main.yml:3: reads roles/a/files/a, which is not in its `edges`", problems[0])
        self.assertIn("main.yml:3: '{{ item }}' names gone", problems[1])
        self.assertEqual(
            self.check(files, runtime_paths={key, "roles/a/tasks/main.yml::gone"}), problems[:1]
        )

    def test_a_declaration_can_narrow_a_name_with_an_unknown_part(self):
        files = {
            "roles/a/tasks/main.yml": "- include_tasks: os/{{ os }}.yml",
            "roles/a/tasks/os/a.yml": "",
        }
        key = "roles/a/tasks/main.yml::os/{{ os }}.yml"
        self.assertEqual(self.check(files, dynamic={key}), [])

    def test_a_declaration_that_settles_nothing(self):
        files = {
            "roles/a/tasks/main.yml": "- copy: {src: a, dest: /x}",
            "roles/a/files/a": "",
        }
        edges = {"roles/a/tasks/main.yml": own("roles/a/files/a")}
        (problem,) = self.check(files, edges, runtime_paths={"roles/a/tasks/main.yml::a"})
        self.assertIn("nothing needs", problem)

    def test_a_path_that_a_play_writes(self):
        files = {"roles/a/tasks/main.yml": "- file: {path: '{{ role_path }}/out', state: touch}"}
        (problem,) = self.check(files)
        key = "roles/a/tasks/main.yml::{{ role_path }}/out"
        self.assertIn(f"declare {key!r} in `runtime_paths`", problem)
        self.assertEqual(self.check(files, runtime_paths={key}), [])

    def test_precedence_follows_ansible(self):
        files = {
            "roles/a/tasks/sub/main.yml": "- import_tasks: x.yml",
            "roles/a/tasks/x.yml": "",
            "roles/a/tasks/sub/x.yml": "",
            "roles/a/tasks/main.yml": "- template: {src: t, dest: /t}",
            "roles/a/templates/t": "",
            "roles/a/t": "",
        }
        edges = {
            "roles/a/tasks/sub/main.yml": own("roles/a/tasks/sub/x.yml"),
            "roles/a/tasks/main.yml": own("roles/a/templates/t"),
        }
        self.assertEqual(self.check(files, edges), [])

    def test_files_of_other_packages(self):
        main = "roles/a/tasks/main.yml"
        cases = {
            "../../b/templates/x.j2": True,
            "x.j2": True,
            "{{ playbook_dir }}/roles/b/templates/x.j2": True,
            "{{ root }}/roles/b/templates/x.j2": True,
            "y.j2": False,
            "{{ root }}/x.j2": False,
        }
        edge = Edge("//roles/b:x", frozenset({"roles/b/templates/x.j2"}))
        for source, passes in cases.items():
            with self.subTest(source):
                files = {main: f"- template: {{src: '{source}', dest: /x}}"}
                problems = self.check(files, {main: [edge]}, anchors={"root": ""})
                self.assertEqual(problems == [], passes, problems)

    def test_only_the_covered_files_are_read(self):
        files = {
            "roles/a/tasks/main.yml": "- include_tasks: other.yml",
            "roles/a/tasks/other.yml": "- include_tasks: '{{ x }}'",
        }
        covered = {"roles/a/tasks/main.yml"}
        (problem,) = self.check(files, covered=covered)
        self.assertIn("reads roles/a/tasks/other.yml, which is not in its `edges`", problem)

    def test_a_single_file_outside_the_usual_directories(self):
        for path, text in {
            "roles/a/steps/x.yml": "- include_tasks: '{{ x }}'",
            "roles/a/templates/x.conf": "{% include x %}",
        }.items():
            with self.subTest(path):
                (problem,) = self.check({path: text}, entry=path)
                self.assertIn("depends on the run", problem)

    def test_role_entries(self):
        main = "roles/a/tasks/main.yml"
        files = {main: "- include_role: {name: b, tasks_from: install}"}
        context = Edge("//roles/b:b.context", frozenset(), "roles/b", True)
        install = Edge("//b:i", frozenset({"roles/b/tasks/install.yml"}), "roles/b")
        self.assertEqual(self.check(files, {main: [context, install]}), [])
        self.assertIn("runs tasks/install of the role b", self.check(files, {main: [context]})[0])
        self.assertIn("runs the role b", self.check(files, {main: [install]})[0])

    def test_collections(self):
        main = "roles/a/tasks/main.yml"
        files = {main: "- ansible.posix.mount: {path: /x}"}
        self.assertIn("uses the collection ansible.posix", self.check(files)[0])
        edge = Edge("@c//:ansible.posix", collections=frozenset({"ansible.posix"}))
        self.assertEqual(self.check(files, {main: [edge]}), [])
        self.assertEqual(self.check(files, collection="ansible.posix"), [])

    def test_a_playbook_searches_its_own_directory(self):
        files = {
            "plays/site.yml": "- hosts: all\n  tasks:\n    - include_tasks: tasks/x.yml",
            "plays/tasks/x.yml": "- copy: {src: y, dest: /y}",
            "plays/files/y": "",
        }
        edges = {
            "plays/site.yml": own("plays/tasks/x.yml"),
            "plays/tasks/x.yml": own("plays/files/y"),
        }
        self.assertEqual(self.check(files, edges, None, kinds={"plays/site.yml": "playbook"}), [])


if __name__ == "__main__":
    unittest.main()
