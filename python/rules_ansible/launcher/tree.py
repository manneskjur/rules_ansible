"""Stages the files an `ansible_tree` target names."""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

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
    #: Workspace directories that are staged elsewhere.
    roots: dict[str, str] = field(default_factory=dict)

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
            elif kind == "root":
                source, _, target = value.partition("\t")
                tree.roots[source] = target
            else:
                raise TreeError(f"{manifest}: unknown entry {line!r}")
        return tree

    def staged_path(self, runfile: str) -> str:
        """Where a file goes, relative to the staged workspace."""
        if not runfile.startswith("/"):
            return "external/" + runfile
        path = runfile[1:]
        parents = [str(parent) for parent in PurePosixPath(path).parents]
        for parent in parents:  # The nearest directory first.
            source = "" if parent == "." else parent
            if source in self.roots:
                relative = path[len(source) :].lstrip("/")
                return f"{self.roots[source]}/{relative}".lstrip("/")
        return path

    def stage(self, runfiles: Path, workspace: str, destination: Path) -> bool:
        """Copy the tree to `destination`. Return whether the file system kept the modes."""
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
        placed: dict[str, str] = {}
        for runfile in self.files:
            staged = self.staged_path(runfile)
            if placed.setdefault(staged, runfile) != runfile:
                raise TreeError(f"{placed[staged]} and {runfile} would both be staged as {staged}")
            source = runfiles / (workspace + runfile if runfile.startswith("/") else runfile)
            target = destination / staged
            directory(target.parent)
            shutil.copyfile(source, target)
            mode = EXECUTABLE_MODE if runfile in self.executables else FILE_MODE
            kept &= _set_mode(target, mode)
        return kept


def _set_mode(path: Path, mode: int) -> bool:
    path.chmod(mode)
    return stat.S_IMODE(path.stat().st_mode) == mode


def writable_copy(source: Path, destination: Path) -> Path:
    """Copy a staged directory so that it can be edited, whatever the umask."""
    for parent, _, names in os.walk(source):
        copied = destination / Path(parent).relative_to(source)
        copied.mkdir(parents=True, exist_ok=True)
        copied.chmod(EXECUTABLE_MODE)
        for name in names:
            original = Path(parent) / name
            shutil.copyfile(original, copied / name)
            executable = original.stat().st_mode & stat.S_IXUSR
            (copied / name).chmod(EXECUTABLE_MODE if executable else FILE_MODE)
    return destination
