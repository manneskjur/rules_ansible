"""Compares the files the resolver finds with those that ansible-core takes."""

import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from rules_ansible.resolver.check import Checker, Unit
from rules_ansible.resolver.extract import extract
from rules_ansible.resolver.paths import Listing, Place, find
from rules_ansible.resolver.references import Reference

CLI = "import sys; from ansible.cli.playbook import main; sys.exit(main())"
BASES = [[], ["{folder}/x"], ["x"], ["{folder}/x", "x"]]


def subsets(items: list[str]) -> list[tuple[str, ...]]:
    return [
        chosen for size in range(len(items) + 1) for chosen in itertools.combinations(items, size)
    ]


def found_by_resolver(path: str, action: str, role: str | None, files: list[str]) -> set[str]:
    kind, folder = ("file", "files") if action == "lookup" else ("tasks", "tasks")
    reference = Reference(
        path, 1, kind, "x", ("x",), folder=folder, static=action == "import_tasks"
    )
    return find(reference, "x", Place(role, ""), Listing(files))


def content(action: str, path: str, name: str) -> str:
    """An `x` that says where it is."""
    return path if action == "lookup" else json.dumps([message(name, path)])


def message(name: str, found: str) -> dict:
    return {"debug": {"msg": f"RESULT {name} [{found}]"}}


def play(action: str, name: str) -> list[dict]:
    """Tasks that print which `x` they found."""
    if action == "lookup":
        return [message(name, "{{ lookup('file', 'x', errors='ignore') }}")]
    return [{action: "x", "vars": {"which": name}}]


class PlaybookTest(unittest.TestCase):
    maxDiff = None

    def run_playbooks(self, cases: list[dict[str, str]]) -> list[dict[str, str]]:
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(self.run_playbook, cases))

    def run_playbook(self, files: dict[str, str]) -> dict[str, str]:
        """Run site.yml and return the result it prints for each name."""
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            (root / "ansible.cfg").touch()
            environment = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join(sys.path),
                "HOME": str(root),
                # The interpreter's standard library comes without bytecode, and on a clean
                # machine compiling it is almost half of a run.
                "PYTHONPYCACHEPREFIX": os.path.join(os.environ["TEST_TMPDIR"], "bytecode"),
                # Otherwise it is below the account's home, not `HOME`.
                "ANSIBLE_REMOTE_TEMP": f"{root}/tmp",
                "ANSIBLE_PIPELINING": "True",
                "ANSIBLE_PYTHON_INTERPRETER": sys.executable,
                "ANSIBLE_CONFIG": f"{root}/ansible.cfg",
            }
            completed = subprocess.run(
                [sys.executable, "-c", CLI, "-i", "one,", "-c", "local", "site.yml"],
                cwd=root,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return dict(re.findall(r"RESULT (\S+) \[(.*?)\]", completed.stdout))


class SearchTest(PlaybookTest):
    def compare(self, action: str, start: str, places: list[str]) -> None:
        """Run `action` in the role file `start`, for every set of `places` that has an `x`."""
        is_lookup = action == "lookup"
        folder = "files" if is_lookup else "tasks"

        cases = []
        for base in BASES:
            shared = [path.format(folder=folder) for path in base]
            files = {path: content(action, path, "{{ which }}") for path in shared}
            expected, plays = {}, []
            for index, chosen in enumerate(subsets(places)):
                role = f"r{index}"
                present = [f"roles/{role}/{path}" for path in chosen]
                path = f"roles/{role}/{start}"
                found = found_by_resolver(path, action, f"roles/{role}", shared + present)
                if not found and not is_lookup:
                    # Ansible stops at a missing file; e2e/graph has a case.
                    continue
                expected[role] = (present, found)
                files |= {path: content(action, path, "{{ which }}") for path in present}
                main = f"roles/{role}/tasks/main.yml"
                if path != main:
                    relative = start.removeprefix("tasks/")
                    files[main] = json.dumps([{"include_tasks": relative}])
                files[path] = json.dumps(play(action, role))
                plays.append({"hosts": "all", "gather_facts": False, "roles": [role]})
            files["site.yml"] = json.dumps(plays)
            cases.append((shared, expected, files))
        results = self.run_playbooks([files for _, _, files in cases])
        for (shared, expected, _), actual in zip(cases, results, strict=True):
            for role, (present, found) in expected.items():
                with self.subTest(base=shared, present=present):
                    self.assertEqual(found, {actual.get(role, "")} - {""})

    def test_lookup(self):
        places = ["files/x", "x", "tasks/sub/files/x", "tasks/sub/x"]
        self.compare("lookup", "tasks/sub/go.yml", places)

    def test_include_from_main(self):
        self.compare("include_tasks", "tasks/main.yml", ["tasks/x", "x", "tasks/tasks/x"])

    def test_include_from_a_subdirectory(self):
        places = ["tasks/x", "x", "tasks/sub/x", "tasks/sub/tasks/x"]
        self.compare("include_tasks", "tasks/sub/go.yml", places)

    def test_import_from_main(self):
        self.compare("import_tasks", "tasks/main.yml", ["tasks/x", "x", "tasks/tasks/x"])

    def test_import_beside_main(self):
        self.compare("import_tasks", "tasks/go.yml", ["tasks/x", "x", "tasks/tasks/x"])

    def test_import_from_a_subdirectory(self):
        places = ["tasks/x", "x", "tasks/sub/x", "tasks/sub/tasks/x"]
        self.compare("import_tasks", "tasks/sub/go.yml", places)

    def test_a_playbook(self):
        cases = []
        for action in ("lookup", "include_tasks", "import_tasks"):
            for files in subsets(["files/x", "steps/files/x", "steps/x", "x"])[1:]:
                found = found_by_resolver("steps/go.yml", action, None, list(files))
                if not found:
                    continue
                texts = {path: content(action, path, "play") for path in files}
                texts["steps/go.yml"] = json.dumps(play(action, "play"))
                tasks = [{"include_tasks": "steps/go.yml"}]
                texts["site.yml"] = json.dumps(
                    [{"hosts": "all", "gather_facts": False, "tasks": tasks}]
                )
                cases.append((action, files, found, texts))
        results = self.run_playbooks([texts for *_, texts in cases])
        for (action, files, found, _), actual in zip(cases, results, strict=True):
            with self.subTest(action, files=files):
                self.assertEqual(found, {actual["play"]})


@dataclass(frozen=True)
class Case:
    """A role that prints which of several `x` it found, and the places to put them."""

    #: The file of the role that names `x`.
    start: str
    #: The role's files. `ROLE` in them stands for the role's name.
    files: dict[str, object]
    places: list[str]
    #: The same beside the playbook.
    shared: list[str]
    #: Whether `x` holds variables instead of its own path.
    variables: bool = False


def shows(expression: str) -> dict:
    return {**message("ROLE", expression), "ignore_errors": True}


# What a dry run of `copy` and `template` asks the target: there is no such file.
# The real modules start Python each time, which was most of this test's time.
MODULES = {
    "library/stat": """#!/bin/sh\necho '{"stat": {"exists": false}}'\n""",
    "library/file": """#!/bin/sh\necho '{"state": "absent"}'\n""",
}


def writes(action: str, source: str) -> list[dict]:
    """Tasks that print what `copy` or `template` would write.

    A dry run finds and renders the source on the controller as any run does. On
    the target it only looks at the destination, for which `MODULES` are enough.
    """
    return [
        {
            action: {"src": source, "dest": "{{ playbook_dir }}/out-ROLE"},
            "check_mode": True,
            "diff": True,
            "ignore_errors": True,
            "register": "written",
        },
        message("ROLE", "{{ (written.diff | default([{}], true) | first).after | default('') }}"),
    ]


def includes(options: object) -> list[dict]:
    return [
        {"include_vars": options, "ignore_errors": True, "register": "loaded"},
        message("ROLE", "{{ loaded.ansible_facts.which | default('') }}"),
    ]


MAIN = "tasks/main.yml"
SUB = {MAIN: [{"include_tasks": "sub/go.yml"}]}
LOOKUP = "{{ lookup('file', 'x') }}"
FIRST = "{{ lookup('file', lookup('first_found', ['x'])) }}"
GLOB = "{{ query('fileglob', '%s') | map('relpath', playbook_dir) | join(',') }}"
CASES = {
    "copy": Case(
        "tasks/sub/go.yml",
        {
            **SUB,
            "tasks/sub/go.yml": writes("copy", "x"),
        },
        ["files/x", "x", "tasks/x", "tasks/sub/files/x", "tasks/sub/x"],
        ["files/x", "x"],
    ),
    "a lookup in a subdirectory": Case(
        "tasks/sub/go.yml",
        {**SUB, "tasks/sub/go.yml": [shows(LOOKUP)]},
        ["files/x", "x", "tasks/x", "tasks/sub/files/x", "tasks/sub/x"],
        ["files/x", "x"],
    ),
    "include_vars with a file": Case(
        MAIN,
        {MAIN: includes("x.yml")},
        ["vars/x.yml", "x.yml", "tasks/x.yml", "tasks/vars/x.yml"],
        ["vars/x.yml", "x.yml"],
        variables=True,
    ),
    "include_vars with a directory": Case(
        MAIN,
        {MAIN: includes({"dir": "extra"})},
        ["vars/extra/x.yml", "extra/x.yml", "tasks/vars/extra/x.yml"],
        ["vars/extra/x.yml", "extra/x.yml"],
        variables=True,
    ),
    "include_vars with a directory below vars": Case(
        MAIN,
        {MAIN: includes({"dir": "vars/extra"})},
        ["vars/extra/x.yml", "vars/vars/extra/x.yml"],
        [],
        variables=True,
    ),
    "a lookup in a template": Case(
        "templates/t.j2",
        {MAIN: writes("template", "t.j2"), "templates/t.j2": LOOKUP},
        ["files/x", "x", "tasks/files/x", "tasks/x", "templates/files/x", "templates/x"],
        ["files/x", "x"],
    ),
    "a lookup in an included template": Case(
        "templates/other/u.j2",
        {
            MAIN: writes("template", "sub/t.j2"),
            "templates/sub/t.j2": "{% include 'other/u.j2' %}",
            "templates/other/u.j2": LOOKUP,
        },
        ["files/x", "templates/x", "templates/sub/x", "templates/other/x"],
        ["x"],
    ),
    "a lookup in a template that a lookup renders": Case(
        "templates/t.j2",
        {MAIN: [shows("{{ lookup('template', 't.j2') }}")], "templates/t.j2": LOOKUP},
        ["files/x", "x", "tasks/files/x", "tasks/x", "templates/files/x", "templates/x"],
        ["files/x", "x"],
    ),
    "a template's include": Case(
        "templates/sub/t.j2",
        {MAIN: writes("template", "sub/t.j2"), "templates/sub/t.j2": "{% include 'x' %}"},
        ["templates/x", "x", "tasks/x", "templates/sub/x", "templates/sub/templates/x"],
        ["templates/x", "x"],
    ),
    "an include of an included template": Case(
        "templates/other/u.j2",
        {
            MAIN: writes("template", "sub/t.j2"),
            "templates/sub/t.j2": "{% include 'other/u.j2' %}",
            "templates/other/u.j2": "{% include 'x' %}",
        },
        ["templates/x", "templates/sub/x", "templates/other/x"],
        ["templates/x", "x"],
    ),
    "an include of a template that a lookup renders": Case(
        "templates/sub/t.j2",
        {
            MAIN: [shows("{{ lookup('template', 'sub/t.j2') }}")],
            "templates/sub/t.j2": "{% include 'x' %}",
        },
        ["templates/x", "x", "tasks/x", "templates/sub/x"],
        ["templates/x", "x"],
    ),
    "first_found": Case(
        MAIN,
        {MAIN: [shows(FIRST)]},
        ["files/x", "x", "tasks/x", "templates/x"],
        ["files/x", "x"],
    ),
    "first_found for a template": Case(
        MAIN,
        {
            MAIN: writes("template", "{{ lookup('first_found', ['x']) }}"),
        },
        ["files/x", "x", "templates/x"],
        ["templates/x", "x"],
    ),
    "first_found for copy": Case(
        MAIN,
        {MAIN: writes("copy", "{{ lookup('first_found', ['x']) }}")},
        ["files/x", "x", "tasks/x", "templates/x"],
        ["files/x", "x"],
    ),
    "first_found in a template": Case(
        "templates/t.j2",
        {MAIN: writes("template", "t.j2"), "templates/t.j2": FIRST},
        ["files/x", "x", "templates/x"],
        ["templates/x", "x"],
    ),
    "first_found in a template that a lookup renders": Case(
        "templates/t.j2",
        {MAIN: [shows("{{ lookup('template', 't.j2') }}")], "templates/t.j2": FIRST},
        ["files/x", "x", "templates/x"],
        ["files/x", "x"],
    ),
    # The check can't tell what renders this one.
    "a lookup in a template with a computed name": Case(
        "templates/sub/t.j2",
        {
            MAIN: writes("template", "{{ 'c3ViL3QuajI=' | b64decode }}"),
            "templates/sub/t.j2": LOOKUP,
        },
        ["files/x", "templates/x", "templates/sub/x"],
        ["x"],
    ),
    "a lookup in the defaults": Case(
        "defaults/main.yml",
        {MAIN: [shows("{{ found }}")], "defaults/main.yml": {"found": LOOKUP}},
        ["files/x", "x", "defaults/x"],
        ["files/x", "x"],
    ),
    "fileglob with a directory": Case(
        MAIN,
        {MAIN: [shows(GLOB % "d/x*")]},
        ["files/d/x", "d/x", "d/other"],
        ["files/d/x", "d/x"],
    ),
    "fileglob without a directory": Case(
        MAIN,
        {MAIN: [shows(GLOB % "x*")]},
        ["files/x", "x", "tasks/files/x"],
        ["files/x", "x"],
    ),
}


def found_by_check(role: str, start: str, files: dict[str, str]) -> set[str]:
    """What the check says that `start` reads, when no edge is declared."""
    unit = Unit(
        role=role,
        kinds={},
        files=list(files),
        covered={path for path in files if path.startswith(f"{role}/")},
        edges={},
        anchors={"playbook_dir": ""},
    )
    extracts = {path: extract(path, text.encode(), ()) for path, text in files.items()}
    problems = Checker(unit, extracts).check()
    pattern = re.compile(rf"{re.escape(role)}/{re.escape(start)}:\d+: reads (\S+), which is not")
    return {match[1] for problem in problems if (match := pattern.match(problem))}


class CheckSearchTest(PlaybookTest):
    """Runs the whole check on roles that ansible-core also runs."""

    def run_case(self, case: Case, shared: tuple[str, ...]) -> None:
        def text(value: object, role: str) -> str:
            value = value if isinstance(value, str) else json.dumps(value)
            return value.replace("ROLE", role)

        def place(path: str) -> str:
            return json.dumps({"which": path}) if case.variables else path

        everywhere = {path: place(path) for path in shared}
        expected, files, plays = {}, everywhere | MODULES, []
        for index, chosen in enumerate(subsets(case.places)):
            role = f"r{index}"
            own = {f"roles/{role}/{path}": text(t, role) for path, t in case.files.items()}
            own |= {path: place(path) for path in (f"roles/{role}/{one}" for one in chosen)}
            expected[role] = (chosen, found_by_check(f"roles/{role}", case.start, everywhere | own))
            files |= own
            plays.append({"hosts": "all", "gather_facts": False, "roles": [role]})
        # Several playbooks, to run them side by side.
        runs = [files | {"site.yml": json.dumps(plays[start::4])} for start in range(4)]
        actual = {}
        for results in self.run_playbooks(runs):
            actual |= results
        self.assertTrue(any(actual.values()), "no role found a file")
        for role, (chosen, found) in expected.items():
            with self.subTest(role=chosen):
                self.assertEqual(found, set(actual.get(role, "").split(",")) - {""})


# A test for each, which Bazel runs side by side.
for _title, _case in CASES.items():
    for _shared in subsets(_case.shared):
        _name = "_".join(["test", *re.findall(r"\w+", " ".join([_title, "with", *_shared]))])
        setattr(
            CheckSearchTest,
            _name,
            lambda self, case=_case, shared=_shared: self.run_case(case, shared),
        )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern
) -> unittest.TestSuite:
    """Leave the tests of Bazel's other shards to them."""
    if status := os.environ.get("TEST_SHARD_STATUS_FILE"):
        Path(status).touch()
    count = int(os.environ.get("TEST_TOTAL_SHARDS", "1"))
    every = [test for suite in tests for test in suite]
    return unittest.TestSuite(every[int(os.environ.get("TEST_SHARD_INDEX", "0")) :: count])


if __name__ == "__main__":
    unittest.main()
