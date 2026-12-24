import unittest

from rules_ansible.resolver.check import Checker, Edge, Unit
from rules_ansible.resolver.extract import extract
from rules_ansible.resolver.index import Index


def own(*paths: str) -> list[Edge]:
    return [Edge(path, frozenset({path})) for path in paths]


class CheckTest(unittest.TestCase):
    maxDiff = None

    def check(
        self, files: dict[str, str], edges=None, role="roles/a", indexes=(), elsewhere=(), **unit
    ) -> list[str]:
        unit.setdefault("kinds", {})
        unit.setdefault("covered", set(files))
        specification = Unit(role=role, files=list(files), edges=edges or {}, **unit)
        extracts = {
            path: extract(path, text.encode(), tuple(specification.anchors))
            for path, text in (files | dict(elsewhere)).items()
        }
        checker = Checker(specification, extracts, {one.name: one for one in indexes})
        return checker.check()

    def test_the_same_file_can_have_other_anchors(self):
        """A worker keeps what it extracted, and two targets can both read a file."""
        text = b"path: '{{ here }}/files/x'"
        found = [extract("a.yml", text, anchors).read_as("vars") for anchors in ((), ("here",), ())]
        self.assertEqual([len(one.references) for one in found], [0, 1, 0])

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

    def test_a_playbook_in_a_role_is_not_read_as_tasks(self):
        """`ansible-galaxy init` makes one, which runs the role itself."""
        name = "roles/a/tests/test.yml"
        files = {name: "- hosts: localhost\n  roles: [a]"}
        self.assertEqual(self.check(files, entry=name), [])

    def test_what_nothing_includes_is_checked_by_its_content(self):
        """Gazelle writes edges for such a file, since it has a target of its own."""
        name = "roles/a/tests/test.yml"
        files = {name: "- include_role: {name: b}", "roles/a/tasks/main.yml": "- ping:"}
        edges = {name: [Edge("//roles/b", frozenset({"roles/b/tasks/main.yml"}), "roles/b", True)]}
        for entry in (None, name):
            with self.subTest(entry=entry):
                self.assertEqual(self.check(files, edges, entry=entry), [])
                (problem,) = self.check(files, entry=entry)
                self.assertIn("runs the role b, which is not in its `edges`", problem)

    def test_only_the_whole_rule_can_tell_that_a_file_needs_less(self):
        main, steps, x = "roles/a/tasks/main.yml", "roles/a/files/steps.yml", "roles/a/files/x"
        files = {
            main: "- debug: {msg: \"{{ lookup('file', role_path + '/files/steps.yml') }}\"}",
            steps: "- include_tasks: '{{ what }}'",
            x: "",
            "roles/a/tasks/other.yml": "",
        }
        edges = {main: own(steps), steps: own(x)}
        dynamic = {f"{steps}::{{{{ what }}}}": own(x)}
        some = {main, steps, x}
        self.assertEqual(self.check(files, edges, dynamic=dynamic, covered=some), [])
        self.assertEqual(len(self.check(files, edges, dynamic=dynamic)), 2)
        # It can for a file that it follows.
        edges[main] = own(steps, x)
        (problem,) = self.check(files, edges, covered=some)
        self.assertIn(f"nothing refers to {x!r}", problem)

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
                (problem,) = self.check(files, **{declaration: {key: []}})
                self.assertIn("main.yml:2: what '{{ y }}' names depends on the run", problem)
        problems = self.check({"roles/a/tasks/main.yml": ""}, dynamic={key: []})
        self.assertIn("remove it from `dynamic`", problems[0])

    def test_what_dynamic_lists_is_checked_as_what_reads_it(self):
        main = "roles/a/tasks/main.yml"
        files = {main: "- include_tasks: '{{ x }}'", "roles/a/more/x.yml": "- include_tasks: gone"}
        dynamic = {f"{main}::{{{{ x }}}}": own("roles/a/more/x.yml")}
        (problem,) = self.check(files, dynamic=dynamic)
        self.assertIn("roles/a/more/x.yml:1: 'gone' names gone", problem)
        plain = Edge("//b:x.yml", frozenset({"b/x.yml"}), checked=False)
        (problem,) = self.check({main: files[main]}, dynamic={f"{main}::{{{{ x }}}}": [plain]})
        self.assertIn("reads b/x.yml as tasks, but nothing checks what that refers to", problem)

    def test_paths_joined_to_ansibles_own_directories(self):
        main = "roles/a/tasks/main.yml"
        tasks = (
            "- command: {argv: [python3, -P, '{{ V }}/src/x.py']}",
            "- shell: python3 -P {{ V }}/src/x.py --all | cat",
            "- command: python3 {{ V ~ '/src/x.py' }}",
            "- raw: python3 '{{ V }}/src/x.py'",
        )
        places = {"playbook_dir": "plays", "inventory_dir": "hosts", "role_path": "roles/a"}
        for variable, directory in places.items():
            path = f"{directory}/src/x.py"
            library = Edge("//x", frozenset({path}), checked=False)
            anchors = {} if variable == "role_path" else {variable: directory}
            for task in tasks:
                with self.subTest(variable, task=task):
                    files = {main: task.replace("V", variable)}
                    (problem,) = self.check(files, anchors=anchors)
                    self.assertIn(f"names {{{{ {variable} }}}}/src/x.py, which neither", problem)
                    if anchors:
                        (problem,) = self.check(files)
                        self.assertIn(f"Nothing says where {variable} is", problem)
                    self.assertEqual(self.check(files, {main: [library]}, anchors=anchors), [])
                    (problem,) = self.check(files | {path: ""}, anchors=anchors, covered={main})
                    self.assertIn(f"reads {path}, which is not in its `edges`", problem)

    def test_words_of_a_command_are_not_guessed_at(self):
        for command in ("python3 -m tools.report", "sh files/x.sh", "cat a.txt > /etc/b"):
            files = {"roles/a/tasks/main.yml": f"- shell: {command}"}
            self.assertEqual(self.check(files), [])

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
        self.assertEqual(self.check(files, dynamic={key: []}), [])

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
            # A file is not found just because its name fits.
            "x.j2": False,
            "../../../anywhere/roles/b/templates/x.j2": False,
            "{{ playbook_dir }}/roles/b/templates/x.j2": False,
            "{{ root }}/roles/b/templates/x.j2": True,
            "y.j2": False,
            "{{ root }}/x.j2": False,
        }
        path = "roles/b/templates/x.j2"
        edge = Edge("//roles/b:x", frozenset({path}), "roles/b")
        for source, passes in cases.items():
            with self.subTest(source):
                files = {main: f"- template: {{src: '{source}', dest: /x}}"}
                elsewhere = {path: "{{ y }}"}
                problems = self.check(
                    files, {main: [edge]}, elsewhere=elsewhere, anchors={"root": ""}
                )
                self.assertEqual(problems == [], passes, problems)

    def test_a_directory_of_another_role_is_listed_whole(self):
        main = "roles/a/tasks/main.yml"
        directory = {"roles/b/files/d/one", "roles/b/files/d/two"}
        edges = [
            Edge(
                f"//{path}", frozenset({path}), "roles/b", unit=frozenset({*directory, "roles/b/x"})
            )
            for path in sorted(directory)
        ]
        for task in (
            "copy: {src: '{{ root }}/roles/b/files/d/', dest: /d}",
            "debug: {msg: \"{{ lookup('fileglob', root ~ '/roles/b/files/d/*') }}\"}",
        ):
            with self.subTest(task):
                files = {main: f"- {task}"}
                self.assertEqual(self.check(files, {main: edges}, anchors={"root": ""}), [])
                (problem,) = self.check(files, {main: edges[:1]}, anchors={"root": ""})
                self.assertIn("reads roles/b/files/d/two, which is not in its `edges`", problem)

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
        index = Index("ansible.posix", modules=frozenset({"mount"}))
        self.assertEqual(self.check(files, {main: [edge]}, indexes=[index]), [])
        self.assertEqual(self.check(files, indexes=[index], collection="ansible.posix"), [])

    def test_modules(self):
        main = "roles/a/tasks/main.yml"
        index = Index(
            "n.c",
            modules=frozenset({"quiet", "acts", "ios_config"}),
            actions=frozenset({"acts", "ios"}),
            redirects={"old": "n.c.quiet", "copied": "ansible.windows.win_copy"},
        )
        windows = Index("ansible.windows", modules=frozenset({"win_copy"}))
        edge = Edge("@c//:all", collections=frozenset({"n.c", "ansible.windows"}))
        cases = {
            "n.c.quiet: {src: x}": None,
            "n.c.old: {src: x}": None,
            "n.c.acts: {src: x}": "has an action plugin",
            "n.c.ios_config: {src: x}": "has an action plugin",
            "n.c.gone: {src: x}": "has no such module",
            "n.c.copied: {src: x}": "it is ansible.windows.win_copy now",
            "win_copy: {src: x}": "names x, which",
            "quiet: {src: x}\n  collections: [n.c]": None,
            "acts: {src: x}\n  collections: [n.c]": "has an action plugin",
            "acts: {src: x}": "no such module",
            "helped: {src: x}": None,
            "copy: {src: x}": "names x, which",
            "'{{ y }}': {src: x}": "depends on the run",
            "assembel: {src: x}": "no such module",
        }
        for task, message in cases.items():
            with self.subTest(task):
                files = {main: f"- {task}", "roles/a/library/helped.py": ""}
                problems = self.check(files, {main: [edge]}, indexes=[index, windows])
                problems = [one for one in problems if "nothing refers to" not in one]
                if message:
                    self.assertIn(message, problems[0])
                else:
                    self.assertEqual(problems, [])
        files = {main: "- n.c.acts: {src: x}"}
        self.assertEqual(
            self.check(files, {main: [edge]}, indexes=[index], runtime_paths={f"{main}::n.c.acts"}),
            [],
        )

    def test_a_short_name_can_need_a_collection(self):
        (problem,) = self.check({"roles/a/tasks/main.yml": "- docker_container: {name: x}"})
        self.assertIn("uses the collection community.docker, which is not in its `edges`", problem)

    def test_where_roles_are_found(self):
        def edge(role: str, **more) -> Edge:
            return Edge(f"//{role}", frozenset(), role, True, **more)

        collected = edge("coll/roles/web", collection="n.c")
        cases = [
            ("web", edge("roles/web"), True),
            ("web", edge("shared/web"), True),
            ("web", edge("web"), True),
            ("web", edge("vendor/web"), False),
            ("../vendor/web", edge("vendor/web"), True),
            ("../elsewhere/web", edge("vendor/web"), False),
            ("vendor/web", edge("vendor/web"), True),
            ("n.c.web", edge("roles/web"), False),
            ("n.c.web", collected, True),
            ("web", collected, False),
            ("web", edge("external/x+/web", role_name="web"), True),
            ("web", edge("external/x+", role_name="web"), True),
            ("web", edge("external/x+/web"), False),
        ]
        for name, one, passes in cases:
            with self.subTest(name, role=one.role):
                files = {"site.yml": f"- hosts: all\n  roles: [{name}]"}
                problems = self.check(
                    files,
                    {"site.yml": [one]},
                    None,
                    kinds={"site.yml": "playbook"},
                    roles_path=("shared",),
                )
                self.assertEqual(problems == [], passes, problems)

    def test_a_role_or_playbook_of_a_fetched_collection(self):
        index = Index("n.c", roles=frozenset({"web"}), playbooks=frozenset({"site"}))
        edge = Edge("@c//:n.c", collections=frozenset({"n.c"}))
        cases = {
            "- {hosts: all, roles: [n.c.web]}": True,
            "- {hosts: all, roles: [n.c.gone]}": False,
            "- {hosts: all, roles: [web], collections: [n.c]}": True,
            "- import_playbook: n.c.site": True,
            "- import_playbook: n.c.gone": False,
        }
        for text, passes in cases.items():
            with self.subTest(text):
                problems = self.check(
                    {"site.yml": text},
                    {"site.yml": [edge]},
                    None,
                    indexes=[index],
                    kinds={"site.yml": "playbook"},
                )
                self.assertEqual(problems == [], passes, problems)

    def test_the_controllers_own_files(self):
        main = "roles/a/tasks/main.yml"
        for text, name in {
            "- copy: {src: /etc/hosts, dest: /x}": "/etc/hosts",
            "- copy: {src: ~/.ssh/id, dest: /x}": "~/.ssh/id",
            "- debug: {msg: \"{{ lookup('first_found', ['/etc/a', 'b']) }}\"}": "/etc/a",
        }.items():
            with self.subTest(name):
                files = {main: text, "roles/a/files/b": ""}
                edges = {main: own("roles/a/files/b")} if "first" in text else {}
                (problem,) = self.check(files, edges)
                self.assertIn(f"reads {name} from the controller's own disk", problem)
                self.assertEqual(self.check(files, edges, runtime_paths={f"{main}::{name}"}), [])

    def test_somebody_has_to_check_a_file_of_another_target(self):
        main = "roles/a/tasks/main.yml"
        path = "shared/x.conf"
        files = {main: "- template: {src: '{{ root }}/shared/x.conf', dest: /x}"}
        plain = Edge("//shared:x.conf", frozenset({path}), checked=False)
        checked = Edge("//shared:x", frozenset({path}))
        template = Edge("//s:x", frozenset({path}), kinds=((path, "template"),))
        cases = [
            ([plain], "plain", "nothing checks"),
            ([checked], "plain", None),
            ([checked], "{% include 'y' %}", "checks it as plain data"),
            ([template], "{% include 'y' %}", None),
        ]
        for edges, text, message in cases:
            with self.subTest(text, message=message):
                problems = self.check(
                    files, {main: edges}, elsewhere={path: text}, anchors={"root": ""}
                )
                self.assertEqual(len(problems), 0 if message is None else 1, problems)
                self.assertIn(message or "", "".join(problems))

    def test_a_plain_edge_is_needless_beside_the_target_of_the_file(self):
        main = "roles/a/tasks/main.yml"
        path = "roles/b/tasks/x.yml"
        files = {
            main: "- include_tasks: '{{ root }}/roles/b/tasks/x.yml'\n"
            "- debug: {msg: \"{{ lookup('file', root + '/roles/b/tasks/x.yml') }}\"}\n"
        }
        one = Edge("//roles/b:b.tasks/x.yml", frozenset({path}), "roles/b")
        plain = Edge("//roles/b:tasks/x.yml", frozenset({path}), checked=False)
        group = Edge("//roles/b:files", frozenset({path, "roles/b/y"}), checked=False)
        whole = Edge("//roles/b:b.all", frozenset({path, "roles/b/tasks/main.yml"}), "roles/b")
        context = Edge("//roles/b", frozenset({path}), "roles/b", True)
        needless = "another edge already has the file of '{}'; remove it"
        cases = [
            ([one], []),
            ([one, plain], [needless.format(plain.label)]),
            ([one, group], [needless.format(group.label)]),
            # Gazelle writes a plain edge beside the target of a whole role.
            ([whole, plain], []),
            ([context, plain], []),
        ]
        for edges, messages in cases:
            with self.subTest([edge.label for edge in edges]):
                problems = self.check(
                    files, {main: edges}, elsewhere={path: "- ping:"}, anchors={"root": ""}
                )
                self.assertEqual(len(problems), len(messages), problems)
                for problem, message in zip(problems, messages, strict=True):
                    self.assertIn(message, problem)

    def test_a_plain_edge_can_also_give_another_file(self):
        main = "roles/a/tasks/main.yml"
        files = {
            main: "- include_tasks: '{{ root }}/b/x.yml'\n"
            "- copy: {src: '{{ root }}/b/y', dest: /y}\n"
        }
        one = Edge("//b:shared.x.yml", frozenset({"b/x.yml"}))
        group = Edge("//b:files", frozenset({"b/x.yml", "b/y"}), checked=False)
        found = self.check(
            files,
            {main: [one, group]},
            elsewhere={"b/x.yml": "- ping:", "b/y": ""},
            anchors={"root": ""},
        )
        self.assertEqual(found, [])

    def test_dynamic_lists_only_what_the_name_can_be(self):
        main = "roles/a/tasks/main.yml"
        files = {
            main: "- include_tasks: os/{{ os }}.yml",
            "roles/a/tasks/os/a.yml": "",
            "roles/a/tasks/b.yml": "",
        }
        listed = own("roles/a/tasks/os/a.yml", "roles/a/tasks/b.yml")
        (problem,) = self.check(files, dynamic={f"{main}::os/{{{{ os }}}}.yml": listed})
        self.assertIn("lists roles/a/tasks/b.yml, which", problem)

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
