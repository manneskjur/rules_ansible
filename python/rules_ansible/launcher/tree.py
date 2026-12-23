"""Stages the files an `ansible_tree` target names."""

from __future__ import annotations

import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

FILE_MODE = 0o644
EXECUTABLE_MODE = 0o755


class TreeError(Exception):
    """A tree that cannot be staged as declared."""


@dataclass
class Tree:
    """What an `ansible_tree` manifest names, in runfiles paths."""

    files: list[str] = field(default_factory=list)
    executables: set[str] = field(default_factory=set)
    #: Directories that hold an `ansible_collections` directory.
    collections: list[str] = field(default_factory=list)
    #: The main repository's directory in the runfiles.
    workspace: str = "_main"

    @classmethod
    def load(cls, manifest: Path) -> Tree:
        tree = cls()
        for line in manifest.read_text(encoding="utf-8").splitlines():
            kind, _, value = line.partition("\t")
            if kind == "file":
                tree.files.append(value)
            elif kind == "executable":
                tree.executables.add(value)
            elif kind == "collections":
                tree.collections.append(value)
            elif kind == "workspace":
                tree.workspace = value
            else:
                raise TreeError(f"{manifest}: unknown entry {line!r}")
        return tree

    def staged_path(self, runfile: str) -> str:
        """Where a file goes, relative to the staged workspace."""
        repository, _, path = runfile.partition("/")
        return path if repository == self.workspace else f"external/{runfile}"

    def stage(self, find: Callable[[str], Path], destination: Path) -> bool:
        """Copy the tree to `destination`. Return whether the file system kept the modes.

        `find` gives the path of a runfile.
        """
        kept = True
        made: set[Path] = set()

        def directory(path: Path) -> None:
            nonlocal kept
            if path in made:
                return
            if path != destination:
                directory(path.parent)
            path.mkdir(parents=path == destination, exist_ok=True)
            kept &= _set_mode(path, EXECUTABLE_MODE)
            made.add(path)

        directory(destination)
        for runfile in self.files:
            target = destination / self.staged_path(runfile)
            directory(target.parent)
            shutil.copyfile(find(runfile), target)
            mode = EXECUTABLE_MODE if runfile in self.executables else FILE_MODE
            kept &= _set_mode(target, mode)
        return kept


def _set_mode(path: Path, mode: int) -> bool:
    path.chmod(mode)
    return stat.S_IMODE(path.stat().st_mode) == mode
