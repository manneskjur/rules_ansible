import json
import textwrap
import unittest

from rules_ansible.resolver.documents import ContentError
from rules_ansible.resolver.expressions import ANCHOR, WILD
from rules_ansible.resolver.references import Extractor, Reference


def show(name: str) -> str:
    return name.replace(WILD, "*").replace(ANCHOR, "|")


def extract(kind: str, text: str, anchors=()):
    return Extractor("f.yml", anchors).extract(kind, textwrap.dedent(text))


class ReferencesTest(unittest.TestCase):
    maxDiff = None

    def names(self, text: str, kind: str = "tasks", anchors=()):
        """(kind, names) of each reference; None where the run decides."""
        found = []
        for reference in extract(kind, text, anchors):
            if reference.kind != "module":
                found.append(reference)
            elif reference.choices:
                found += reference.choices[0][1]
        return [(r.kind, None if r.names is None else [show(n) for n in r.names]) for r in found]

    def include(self, value: str, extra: str = ""):
        found = self.names(f"- include_tasks: {value}\n{textwrap.indent(extra, '  ')}")
        self.assertEqual(len(found), 1, found)
        return found[0][1]

    def test_every_branch_of_a_conditional(self):
        self.assertEqual(self.include("\"{{ 'a.yml' if x else 'b.yml' }}\""), ["a.yml", "b.yml"])
        self.assertEqual(
            self.include('"{% if x %}a{% else %}b{% endif %}.yml"'), ["a.yml", "b.yml"]
        )
        # Declaring the unknown branch must leave the known one checked.
        text = "- include_tasks: \"{{ 'a.yml' if x else y }}\""
        self.assertEqual(self.names(text), [("tasks", ["a.yml"]), ("tasks", None)])

    def test_a_lookup_in_a_literal_dictionary(self):
        value = "\"{{ {'Linux': 'posix.yml', 'Windows': 'windows.yml'}[ansible_facts.system] }}\""
        self.assertEqual(self.include(value), ["posix.yml", "windows.yml"])
        self.assertEqual(
            self.include("\"{{ {'a': 'x.yml'}.get(k, 'y.yml') }}\""), ["x.yml", "y.yml"]
        )

    def test_a_name_with_a_literal_part(self):
        self.assertEqual(self.include("inspect-{{ platform }}.yml"), ["inspect-*.yml"])
        self.assertEqual(self.include("'{{ platform }}-inspect.yml'"), ["*-inspect.yml"])
        self.assertEqual(self.include("os/{{ platform }}.yml"), ["os/*.yml"])

    def test_a_name_that_could_be_anything(self):
        for value in ("{{ x }}", "{{ x }}.yml", "{{ x }}/main.yml", "tasks/{{ x }}.yml"):
            with self.subTest(value):
                self.assertIsNone(self.include(f"'{value}'"))

    def test_literal_loops(self):
        self.assertEqual(self.include("'{{ item }}'", "loop: [a.yml, b.yml]"), ["a.yml", "b.yml"])
        self.assertEqual(
            self.include(
                "'{{ part.file }}.yml'",
                "with_items: [{file: a}, {file: b}]\nloop_control: {loop_var: part}",
            ),
            ["a.yml", "b.yml"],
        )
        self.assertEqual(
            self.include("'{{ item }}'", "loop: \"{{ ['a.yml'] + ['b.yml'] }}\""),
            ["a.yml", "b.yml"],
        )
        self.assertIsNone(self.include("'{{ item }}'", "loop: '{{ files }}'"))

    def test_variables_of_the_task_and_its_blocks(self):
        text = """
            - vars: {name: a, file: "{{ name }}.yml"}
              block:
                - include_tasks: "{{ file }}"
                  vars: {name: b}
        """
        self.assertEqual(self.names(text), [("tasks", ["b.yml"])])

    def test_a_variable_that_names_itself(self):
        self.assertIsNone(self.include("'{{ x }}'", "vars: {x: '{{ x }}'}"))

    def test_fileglob(self):
        text = "- debug: msg={{ query('ansible.builtin.fileglob', playbook_dir + '/roles/x/files' + '/*') }}"
        self.assertEqual(self.names(text), [("glob", ["|playbook_dir|/roles/x/files/*"])])
        text = "- copy: {src: '{{ item }}', dest: /x}\n  with_fileglob: [conf.d/*.conf]"
        self.assertEqual(self.names(text), [("glob", ["conf.d/*.conf"])])

    def test_first_found(self):
        text = """
            - include_vars: "{{ lookup('first_found', params) }}"
              vars:
                params:
                  files: ["os-{{ ansible_distribution }}.yml", default.yml]
                  paths: [vars]
        """
        self.assertEqual(self.names(text), [("first", ["vars/os-*.yml", "vars/default.yml"])])
        reference = extract("tasks", text)[0]
        self.assertEqual((reference.content, reference.folder), ("vars", "vars"))

    def test_anchors(self):
        text = "- copy: {src: '{{ repo_root }}/tools/a', dest: /a}"
        self.assertEqual(self.names(text), [("file", None)])
        self.assertEqual(
            self.names(text, anchors=["repo_root"]), [("file", ["|repo_root|/tools/a"])]
        )

    def test_an_anchored_path_counts_wherever_it_is(self):
        cases = {
            "command: {argv: [python3, '{{ role_path }}/files/t.py']}": ["|role_path|/files/t.py"],
            "shell: cd /x && sh {{ role_path }}/files/a.sh>out; {{ role_path }}/files/b.sh": [
                "|role_path|/files/a.sh",
                "|role_path|/files/b.sh",
            ],
            "command: x --config=@{{ role_path }}/files/a.json": ["|role_path|/files/a.json"],
            "command: x {{ role_path }}/files/t-{{ y }}.sh": ["|role_path|/files/t-*.sh"],
            "command: x {{ role_path }}/files/t-$name.sh": ["|role_path|/files/t-*.sh"],
            "command: x {{ role_path }}/files/*.d": ["|role_path|/files/*.d"],
            "command: x {{ role_path }}/files/{{ y }}": None,
            "command: x {{ role_path | dirname }}/b/files/c": ["|role_path|/../b/files/c"],
            "debug: {msg: 'Edit {{ role_path }}/files/a.txt.'}": ["|role_path|/files/a.txt"],
            "debug: {msg: \"{{ (role_path ~ '/files/a.json') | custom }}\"}": [
                "|role_path|/files/a.json"
            ],
            "debug: {msg: \"{{ [role_path, 'files', 'a'] | path_join | custom }}\"}": [
                "|role_path|/files/a"
            ],
            "debug: {msg: \"{{ lookup('pipe', role_path + '/files/a.sh') }}\"}": [
                "|role_path|/files/a.sh"
            ],
            "stat: {path: '{{ item }}/a'}\n  loop: ['{{ role_path }}/files']": [
                "|role_path|/files/a",
                "|role_path|/files",
            ],
            "copy: {src: '{{ role_path }}/files/a', dest: /b, remote_src: true}": [
                "|role_path|/files/a"
            ],
            "command: git -C {{ role_path }} status": [],
            "command: git -C {{ role_path }}/.. status": [],
            "command: x {{ role_path }}-old/files": [],
        }
        for task, expected in cases.items():
            with self.subTest(task):
                found = [names for _, names in self.names(f"- {task}")]
                if expected is None:
                    self.assertEqual(found, [None])
                else:
                    self.assertCountEqual([n for names in found for n in names], expected)

    def test_an_anchor_that_gets_lost_is_undecided(self):
        lost = (
            "{{ '%s/files/x.sh' | format(role_path) }}",
            "{{ 'ROOT/files/x.sh' | replace('ROOT', role_path) }}",
            "{{ '{}/files/x.sh'.format(role_path) }}",
            "{{ '%s/files/x.sh' % role_path }}",
            "{{ role_path[:-1] }}files/x.sh",
            "{{ role_path | regex_replace('$', '/files/x.sh') }}",
            "{{ [role_path] | product(['files/x.sh']) | map('join', '/') | first }}",
            "{{ (role_path ~ '/..') | custom }}",
            "{{ ([role_path] + parts) | path_join }}",
            "{{ ([role_path] + parts) | join('/') }}",
            # Ansible takes this backslash as it is, so nothing separates the members.
            "{{ (['x', role_path] + tools) | join('\\n') }}/files/x.sh",
            "{% set all = [role_path] + parts %}{{ all | join('/') }}",
            "{{ (parts + [role_path]) | custom }}",
            "{% set a, b = role_path, 'x' %}{{ a }}/files/x.sh",
            "{% macro at(d) %}{{ d }}/files/x.sh{% endmacro %}{{ at(role_path) }}",
        )
        for text in lost:
            for task in ({"command": f"sh {text}"}, {"debug": {"msg": text}}):
                with self.subTest(text, task=task):
                    self.assertIn(("file", None), self.names(json.dumps([task])))
        kept = {
            "{{ role_path }}": [],
            "{{ here | default(role_path) }}": [],
            "{{ role_path | quote }}": [],
            "{{ role_path | length }}": [],
            "{{ ['a', '--repo', role_path] + tools }}": [],
            "{{ tools + ['a', '--repo', role_path] + more }}": [],
            "{{ (['--repo', role_path] + tools) | join(' ') }}": [],
            "{{ ['a', role_path ~ '/files/a'] + tools }}": ["|role_path|/files/a"],
            "{{ (['a', role_path ~ '/files/a'] + tools) | join(' ') }}": ["|role_path|/files/a"],
            # The unknown list can be empty.
            "{{ (['x', role_path] + tools) | join(' ') }}/files/a": ["|role_path|/files/a"],
            "{{ (['x', role_path] + tools) | join(' ') ~ '/files/a' }}": ["|role_path|/files/a"],
            "{{ (['x', role_path] + tools) | join('\n') }}/files/a": ["|role_path|/files/a"],
            "{{ (['x', role_path] + tools + more) | join(' ') }}/files/a": ["|role_path|/files/a"],
            "{{ (['x', role_path, y] + tools) | join(' ') }}/files/a": [],
            "{{ ['a', role_path ~ '/files/a', '--repo', role_path] + tools }}": [
                "|role_path|/files/a"
            ],
            "{{ role_path is defined and role_path != x }}": [],
            "{% set d = role_path %}{{ d }}/files/a": ["|role_path|/files/a"],
            "{% set d %}{{ role_path }}{% endset %}{{ d }}/files/a": ["|role_path|/files/a"],
            "{% with d = role_path %}{{ d }}/files/a{% endwith %}": ["|role_path|/files/a"],
        }
        for text, names in kept.items():
            with self.subTest(text):
                found = self.names(json.dumps([{"command": f"sh {text}"}]))
                self.assertEqual(found, [("file", [name]) for name in names])

    def test_an_anchored_path_is_counted_once(self):
        for task in (
            "copy: {src: '{{role_path}}/files/{{x}}', dest: /b}",
            "script: '{{ role_path }}/files/{{ x }} --flag'",
            "include_tasks: '{{ role_path }}/tasks/{{ x }}'",
            "include_role: {name: '{{ playbook_dir }}/roles/{{ x }}'}",
            "debug: {msg: \"{{ lookup('file', role_path ~ '/files/' ~ x) }}\"}",
        ):
            with self.subTest(task):
                self.assertEqual([names for _, names in self.names(f"- {task}")], [None])

    def test_an_anchored_path_in_a_template(self):
        text = "#!/bin/sh\n{% if x %}\nexec {{ playbook_dir }}/bin/a \\\n  {{ role_path }}/b\n{% endif %}\n"
        self.assertEqual(
            [(r.line, r.text, show(r.names[0])) for r in extract("template", text)],
            [
                (3, "{{ playbook_dir }}/bin/a", "|playbook_dir|/bin/a"),
                (4, "{{ role_path }}/b", "|role_path|/b"),
            ],
        )

    def test_remote_src_of_each_item(self):
        text = """
            - copy: {src: "{{ item.src }}", dest: /x, remote_src: "{{ item.remote }}"}
              loop:
                - {src: "{{ built }}", remote: true}
                - {src: a.conf, remote: false}
        """
        self.assertEqual(self.names(text), [("file", ["a.conf"])])

    def test_what_modules_read(self):
        cases = {
            "copy: src=a dest=/b": ["a"],
            "copy: {content: x, dest: /b}": [],
            "copy: {src: a, dest: /b, remote_src: true}": [],
            "copy: {src: /etc/hosts, dest: /b}": ["/etc/hosts"],
            "copy:\n  args: {src: a, dest: /b}": ["a"],
            "action: {module: copy, src: a, dest: /b}": ["a"],
            "action: copy\n  args: {src: a, dest: /b}": ["a"],
            "local_action: copy src=a dest=/b": ["a"],
            "assemble: {src: /parts, dest: /b}": [],
            "script: run.sh --flag {{ x }}": ["run.sh"],
            "unarchive: {src: a, dest: /b, copy: false}": [],
            "kubernetes.core.k8s: {src: 'https://example.com/a.yml', template: {path: b.j2}}": [
                "b.j2"
            ],
            "ansible.posix.synchronize: {src: a, dest: 'rsync://b/c'}": ["a"],
            "ansible.posix.synchronize: {src: a, dest: /b, mode: pull}": [],
            "uri: {url: x, body_format: form-multipart, body: {f: {filename: a}, g: {content: b, filename: c}}}": [
                "a"
            ],
            "script: \"{{ (playbook_dir + '/x.py') | quote }} {{ y | quote }}\"": [
                "|playbook_dir|/x.py"
            ],
            "action: copy src='a b' dest=/c": ["a b"],
            "ansible.windows.win_powershell: {script: 'Get-Item x'}": [],
            "command: cat {{ x }}": [],
        }
        for task, expected in cases.items():
            with self.subTest(task):
                files = [
                    n
                    for kind, names in self.names(f"- {task}")
                    if kind in ("file", "relative")
                    for n in names
                ]
                self.assertEqual(files, expected)

    def test_roles(self):
        text = """
            - include_role: {name: web, tasks_from: "{{ item }}"}
              loop: [install, start]
            - import_role: {name: "{{ role }}"}
        """
        references = extract("tasks", text)
        self.assertEqual(
            [(r.names, r.sections) for r in references],
            [(("web",), (("tasks", "install"),)), (("web",), (("tasks", "start"),)), (None, ())],
        )
        play = "- hosts: all\n  roles: [a, {role: b, tags: x}]\n"
        self.assertEqual(self.names(play, "playbook"), [("role", ["a"]), ("role", ["b"])])
        meta = "dependencies: [a, {role: b}, {src: 'git+https://example.com/x'}]"
        roles = [("role", ["a"]), ("role", ["b"]), ("role", ["x"])]
        self.assertEqual(self.names(meta, "meta"), roles)
        # Ansible ignores it here.
        play = "- hosts: all\n  roles: [{role: b, tasks_from: x}]\n"
        self.assertEqual(extract("playbook", play)[0].sections, ())

    def test_playbooks(self):
        text = """
            - import_playbook: other.yml
            - hosts: all
              vars_files: [a.yml, [b.yml, c.yml]]
              handlers:
                - include_tasks: h.yml
        """
        self.assertEqual(
            self.names(text, "playbook"),
            [
                ("playbook", ["other.yml"]),
                ("file", ["a.yml"]),
                ("first", ["b.yml"]),
                ("first", ["c.yml"]),
                ("handlers", ["h.yml"]),
            ],
        )

    def test_templates(self):
        text = """
            {% extends 'base.j2' %}
            {% include ['a.j2', 'b.j2'] %}
            {% for f in ['x', 'y'] %}{{ lookup('file', f) }}{% endfor %}
            {{ value | ansible.utils.ipaddr }}
        """
        self.assertEqual(
            sorted(self.names(text, "template")),
            [
                ("collection", ["ansible.utils"]),
                ("file", ["x", "y"]),
                ("jinja", ["a.j2", "b.j2"]),
                ("jinja", ["base.j2"]),
            ],
        )
        text = "#jinja2: variable_start_string: '[%', variable_end_string: '%]'\n[% lookup('file', 'a') %] {{ x"
        self.assertEqual(self.names(text, "template"), [("file", ["a"])])

    def test_collections(self):
        text = """
            - ansible.posix.mount: {path: /x, state: mounted}
              when: x is community.general.a_test
            - ansible.builtin.debug: {msg: "{{ lookup('community.general.dig', 'x') }}"}
        """
        self.assertEqual(
            {names[0] for _, names in self.names(text)}, {"ansible.posix", "community.general"}
        )

    def test_a_collection_may_be_implied(self):
        cases = {
            "- debug: {msg: \"{{ x | json_query('y') }}\"}": "community.general",
            "- debug: {msg: \"{{ lookup('dig', 'x') }}\"}": "community.general",
            "- debug: {msg: '{{ item }}'}\n  with_community.general.filetree: a": "community.general",
            "- {debug: {msg: x}, collections: [a.b]}": "a.b",
        }
        for text, collection in cases.items():
            with self.subTest(text):
                self.assertIn(("collection", [collection]), self.names(text))

    def test_lookups(self):
        cases = {
            "ini', 'k section=s file=a.ini": ("file", ["a.ini"]),
            "ini', 'k', file='a.ini": ("file", ["a.ini"]),
            "csvfile', 'k file=a.csv delimiter=,": ("file", ["a.csv"]),
            "csvfile', 'k": ("file", ["ansible.csv"]),
            "password', 'a length=8": ("beside_playbook", ["a"]),
            "file', '/etc/passwd": ("file", ["/etc/passwd"]),
            "a.b.c', 'x": ("lookup", None),
        }
        for call, expected in cases.items():
            with self.subTest(call):
                self.assertIn(expected, self.names(f"x: \"{{{{ lookup('{call}') }}}}\"", "vars"))
        self.assertEqual(self.names("x: \"{{ lookup(y, 'a') }}\"", "vars"), [("lookup", None)])
        self.assertEqual(self.names("x: \"{{ lookup('password', '/dev/null') }}\"", "vars"), [])
        self.assertEqual(self.names("x: \"{{ lookup('env', 'HOME') }}\"", "vars"), [])

    def test_delimiters_of_its_own_make_a_template_unreadable(self):
        text = "- template: {src: a.j2, dest: /x, variable_start_string: '[['}"
        self.assertEqual(self.names(text), [("file", None), ("file", ["a.j2"])])

    def test_defaults_of_a_module_can_name_files(self):
        text = "- debug: {msg: x}\n  module_defaults: {copy: {src: a}, group/aws: {src: b}}"
        self.assertEqual(self.names(text), [("file", ["a"])])

    def test_content_that_ansible_refuses(self):
        for kind, text in {
            "playbook": "hosts: all",
            "meta": "[a]",
            "tasks": "a: b",
        }.items():
            with self.subTest(kind), self.assertRaisesRegex(ContentError, "expected a"):
                extract(kind, text)

    def test_arguments_that_only_the_run_knows(self):
        for text, reference in {
            "- copy: '{{ options }}'": "{{ options }}",
            "- copy: {dest: /x}\n  args: '{{ options }}'": "{{ options }}",
            "- debug: {msg: \"{% set find = lookup %}{{ find('file', 'x') }}\"}": "lookup",
        }.items():
            with self.subTest(text):
                (found,) = [r for r in extract("tasks", text) if r.kind != "module"] or [
                    r for m in extract("tasks", text) for r in m.choices[0][1]
                ]
                self.assertEqual((found.names, found.text), (None, reference))
        text = "- action: {module: script, _raw_params: x.sh one}"
        self.assertEqual(self.names(text), [("file", ["x.sh"])])

    def test_references_survive_json(self):
        text = """
            - include_role: {name: a, tasks_from: b}
              collections: [c.d]
            - template: {src: a.j2, dest: /x}
            - import_tasks: '{{ x }}'
        """
        for reference in extract("tasks", text):
            data = json.loads(json.dumps(reference.to_json()))
            self.assertEqual(Reference.from_json(data), reference)

    def test_encrypted_and_unsafe_values_say_nothing(self):
        text = """
            secret: !vault |
              $ANSIBLE_VAULT;1.1;AES256
              6162
            raw: !unsafe "{{ lookup('file', 'a') }}"
        """
        self.assertEqual(self.names(text, "vars"), [])
        self.assertEqual(self.names("$ANSIBLE_VAULT;1.1;AES256\n6162\n", "vars"), [])

    def test_backslashes(self):
        # Ansible doubles them in values, not in conditions or template files.
        text = r"""
            - copy: {content: "x", dest: '{{ home }}{{ "C:\Users" }}'}
              when: x is match('^\d+')
        """
        self.assertEqual(self.names(text), [])
        value = r"""'{{ x | replace("C:\Users", "") }}{% if x %}{% endif %}'"""
        self.assertIsNone(self.include(value))

    def test_a_key_is_the_reference_as_written(self):
        reference = extract("tasks", "- name: x\n  include_tasks:\n    file: '{{ a }}'\n")[0]
        self.assertEqual((reference.key, reference.line), ("f.yml::{{ a }}", 2))
        reference = extract("tasks", "- debug: {msg: \"{{ lookup('file',a.b ~ '/c') }}\"}")[0]
        self.assertEqual(reference.key, "f.yml::lookup('file', a.b ~ '/c')")

    def test_errors_name_the_line(self):
        for text in ("- a: b\n- c: d: e\n", "- debug: {msg: x}\n- debug: {msg: '{{ x'}\n"):
            with self.subTest(text), self.assertRaisesRegex(ContentError, r"^f.yml:2: "):
                extract("tasks", text)


if __name__ == "__main__":
    unittest.main()
