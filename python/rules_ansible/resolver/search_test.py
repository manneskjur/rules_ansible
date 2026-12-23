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
from pathlib import Path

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


class SearchTest(unittest.TestCase):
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
                "ANSIBLE_CONFIG": f"{root}/ansible.cfg",
            }
            completed = subprocess.run(
                [sys.executable, "-c", CLI, "-i", "one,", "site.yml"],
                cwd=root,
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        return dict(re.findall(r"RESULT (\S+) \[(.*?)\]", completed.stdout))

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


if __name__ == "__main__":
    unittest.main()
