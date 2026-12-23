"""Runs Bazel on an edited copy of an end-to-end module, to test failures and caching."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Self

E2E = Path(__file__).resolve().parent


class Workspace:
    """A scratch copy of `e2e/<name>` with a Bazel server of its own."""

    def __init__(self, name: str):
        self._scratch = tempfile.TemporaryDirectory(prefix=f"e2e-{name}-")
        self.root = Path(self._scratch.name).resolve() / name
        shutil.copytree(E2E / name, self.root, ignore=shutil.ignore_patterns("bazel-*"))
        module = self.root / "MODULE.bazel"
        module.write_text(
            re.sub(
                r'path = "(\.\./[^"]*)"',
                lambda match: f'path = "{(E2E / name / match[1]).resolve()}"',
                module.read_text(),
            )
        )
        self.command = [os.environ.get("BAZEL", "bazel"), "--nohome_rc"]

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.bazel("clean", "--expunge")
        self._scratch.cleanup()

    def bazel(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*self.command, *arguments], cwd=self.root, text=True, capture_output=True, check=False
        )

    def replace(self, path: str, old: str, new: str) -> None:
        file = self.root / path
        text = file.read_text()
        assert old in text, f"{path} does not contain {old!r}"
        file.write_text(text.replace(old, new))

    def files(self, *patterns: str) -> set[str]:
        """The files with such names, apart from what Bazel links to."""
        found = (
            path.relative_to(self.root)
            for name in patterns
            for path in self.root.glob(f"**/{name}")
        )
        return {path.as_posix() for path in found if not path.parts[0].startswith("bazel-")}

    def test(self, *arguments: str) -> tuple[set[str], set[str]]:
        """Run tests that must pass. Return those that ran and those that were cached."""
        events = self.root.parent / "events.json"
        events.unlink(missing_ok=True)
        completed = self.bazel("test", f"--build_event_json_file={events}", *arguments)
        assert completed.returncode == 0, completed.stderr + completed.stdout
        ran, cached = set(), set()
        for line in events.read_text().splitlines():
            event = json.loads(line)
            if result := event.get("testResult"):
                label = event["id"]["testResult"]["label"]
                reused = result.get("cachedLocally") or result.get("executionInfo", {}).get(
                    "cachedRemotely"
                )
                (cached if reused else ran).add(label)
        return ran, cached

    def aquery(self, expression: str) -> str:
        completed = self.bazel("aquery", expression)
        assert completed.returncode == 0, completed.stderr
        return completed.stdout

    def query(self, expression: str) -> set[str]:
        completed = self.bazel("query", expression)
        assert completed.returncode == 0, completed.stderr
        return set(completed.stdout.split())

    def fails(self, *arguments: str) -> str:
        """Run a command that must fail, and return what it said."""
        completed = self.bazel(*arguments)
        output = completed.stderr + completed.stdout
        assert completed.returncode != 0, f"{arguments} succeeded:\n{output}"
        return output
