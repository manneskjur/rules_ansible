"""Checks which directory the library is taken from. e2e/toolchain checks that it has bytecode."""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from rules_ansible.launcher import library

NAME = f"lib/python{sys.version_info.major}.{sys.version_info.minor}"


class FindTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        # A virtual environment, the runfiles and the repository, each linked to the next.
        previous = None
        for place in ("repository", "runfiles", "venv"):
            program = self.root / place / "bin" / "python3"
            program.parent.mkdir(parents=True)
            if previous:
                program.symlink_to(os.path.relpath(previous, program.parent))
            else:
                program.touch()
            previous = program
            (self.root / place / NAME).mkdir(parents=True)

    def find(self):
        with (
            mock.patch.object(sys, "executable", str(self.root / "venv/bin/python3")),
            mock.patch.object(sys, "base_prefix", str(self.root / "repository")),
        ):
            return library.find()

    def test_the_runfiles_have_bytecode(self):
        (self.root / "runfiles" / NAME / "__pycache__").mkdir()
        self.assertEqual(
            self.find(),
            (str(self.root / "repository" / NAME), str(self.root / "runfiles" / NAME)),
        )

    def test_python_finds_the_bytecode_itself(self):
        (self.root / "repository" / NAME / "__pycache__").mkdir()
        self.assertIsNone(self.find())

    def test_there_is_no_bytecode(self):
        self.assertIsNone(self.find())


class UseTest(unittest.TestCase):
    def test_only_the_library_moves(self):
        package = types.ModuleType("package")
        package.__path__ = [f"/a/{NAME}/package"]
        other = types.ModuleType("other")
        other.__path__ = [f"/a/{NAME}2/other"]
        path = [f"/a/{NAME}", f"/a/{NAME}/lib-dynload", f"/a/{NAME}2", "/b"]
        modules = {"package": package, "other": other}
        with mock.patch.object(sys, "path", path), mock.patch.object(sys, "modules", modules):
            library.use(f"/a/{NAME}", "/runfiles")
        self.assertEqual(path, ["/runfiles", f"/a/{NAME}/lib-dynload", f"/a/{NAME}2", "/b"])
        self.assertEqual(package.__path__, ["/runfiles/package"])
        self.assertEqual(other.__path__, [f"/a/{NAME}2/other"])


if __name__ == "__main__":
    unittest.main()
