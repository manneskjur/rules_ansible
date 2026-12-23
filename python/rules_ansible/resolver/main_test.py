import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rules_ansible.resolver import main


class MainTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def write(self, name: str, text: str) -> str:
        (self.root / name).write_text(text)
        return str(self.root / name)

    def test_a_worker_answers_each_request(self):
        tasks = self.write("main.yml", "- include_tasks: gone.yml")
        references = str(self.root / "references.json")
        specification = {
            "label": "//a",
            "role": "a",
            "files": ["a/tasks/main.yml"],
            "covered": ["a/tasks/main.yml"],
            "edges": {},
            "anchors": {},
            "references": 1,
            "plain": [],
        }
        requests = [
            ["extract", references, "a/tasks/main.yml", tasks],
            [
                "check",
                str(self.root / "marker"),
                self.write("check.json", json.dumps(specification)),
                references,
            ],
            ["extract", references, "a/tasks/main.yml", str(self.root / "gone")],
        ]
        completed = subprocess.run(
            [sys.executable, main.__file__, "--persistent_worker"],
            input="".join(json.dumps({"arguments": one}) + "\n" for one in requests),
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            text=True,
            capture_output=True,
            check=True,
        )
        good, bad, broken = map(json.loads, completed.stdout.splitlines())
        self.assertEqual(good, {"exitCode": 0, "output": "", "requestId": 0})
        self.assertEqual(bad["exitCode"], 1)
        self.assertIn("a/tasks/main.yml:1: 'gone.yml' names gone.yml", bad["output"])
        self.assertIn("FileNotFoundError", broken["output"])
        self.assertFalse((self.root / "marker").exists())

    def supplied(self, reader: str, reference: str, source: str, **file) -> str | None:
        """What is wrong with supplying `source` for a reference of the tasks in `reader`."""
        references = str(self.root / "references.json")
        main._extract(references, "r/tasks/main.yml", self.write("reader.yml", reader))
        files = [{"path": "p/x", "checked": False, "role": None, "kinds": {}, **file}]
        data = {"label": "//p", "reference": reference, "anchors": [], "files": files}
        specification = self.write("supplied.json", json.dumps(data))
        marker = str(self.root / "supplied")
        return main._run(["supplied", marker, specification, references, source])

    def test_a_supplied_file_is_read_as_its_reference_says(self):
        refers = self.write("motd.tmpl", "{% include 'nope.j2' %}")
        plain = self.write("plain.tmpl", "{{ motd }}")
        lookup = "- debug: {msg: \"{{ lookup('template', motd) }}\"}"
        module = "- template: {src: '{{ motd }}', dest: /x}"
        for reader, reference in ((lookup, "lookup('template', motd)"), (module, "{{ motd }}")):
            with self.subTest(reader):
                problem = self.supplied(reader, reference, refers)
                self.assertIn("p/x is read as a template", problem or "")
                self.assertIsNone(self.supplied(reader, reference, plain))
                # Its own target takes it for plain data, or for the template that it is.
                self.assertIsNotNone(self.supplied(reader, reference, refers, checked=True))
                path = "p/templates/x"
                kept = self.supplied(reader, reference, refers, checked=True, path=path, role="p")
                self.assertEqual(kept is None, True, kept)
        copy = "- copy: {src: '{{ motd }}', dest: /x}"
        self.assertIsNone(self.supplied(copy, "{{ motd }}", refers))

    def test_a_supplied_directory_is_read_whole(self):
        (self.root / "made/sub").mkdir(parents=True)
        self.write("made/sub/x.yml", "a: \"{{ lookup('file', 'nope') }}\"")
        reader = "- include_vars: {dir: '{{ d }}'}"
        problem = self.supplied(reader, "{{ d }}", str(self.root / "made"))
        self.assertIn("p/x/sub/x.yml is read as variables", problem or "")

    def test_a_collection_can_be_the_whole_repository(self):
        listing = self.write("files", "plugins/modules/new.py\nplugins/modules/__init__.py\n")
        runtime = self.write("runtime.yml", "plugin_routing: {modules: {old: {redirect: a.b.new}}}")
        output = str(self.root / "index.json")
        lines = f"index\n{output}\na.b\n.\n{listing}\n{runtime}"
        parameters = self.write("params", lines)
        subprocess.run(
            [sys.executable, main.__file__, f"@{parameters}"],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            check=True,
        )
        index = json.loads(Path(output).read_text())
        self.assertEqual((index["modules"], index["redirects"]), (["new"], {"old": "a.b.new"}))


if __name__ == "__main__":
    unittest.main()
