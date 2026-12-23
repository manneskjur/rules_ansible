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
