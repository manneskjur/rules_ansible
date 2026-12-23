"""Stages the files an `ansible_tree` target names."""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path, PurePosixPath

FILE_MODE = 0o644
EXECUTABLE_MODE = 0o755


class Modes(IntEnum):
    """What a file system keeps of the modes that files are given."""

    NONE = 0
    #: Whether a file is executable, and no more. Buildbarn's workers have such file systems.
    EXECUTABLE = 1
    ALL = 2


class TreeError(Exception):
    """A tree that cannot be staged as declared."""


@dataclass
class Tree:
    """What an `ansible_tree` manifest names, in runfiles paths."""

    files: list[str] = field(default_factory=list)
    executables: set[str] = field(default_factory=set)
    #: Directories that hold an `ansible_collections` directory.
    collections: list[str] = field(default_factory=list)
    #: Staged directories that go elsewhere in the tree.
    roots: dict[str, str] = field(default_factory=dict)
    #: The staged directories of other repositories' roles, by name.
    roles: dict[str, str] = field(default_factory=dict)
    #: Directories that hold Python packages for the content's plugins.
    imports: list[str] = field(default_factory=list)
    #: What to lint: the files to report on, the playbooks among them, and the configuration.
    own: list[str] = field(default_factory=list)
    playbooks: list[str] = field(default_factory=list)
    #: Those among them that hold tasks, whatever their directory says.
    tasks: list[str] = field(default_factory=list)
    #: The files to report on that no rule describes.
    plain: list[str] = field(default_factory=list)
    lint_config: str = ""
    #: The `ansible.cfg` that goes with it.
    config: str = ""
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
            elif kind == "root":
                source, _, target = value.partition("\t")
                tree.roots[source] = target
            elif kind == "role":
                name, _, directory = value.partition("\t")
                if tree.roles.setdefault(name, directory) != directory:
                    raise TreeError(f"{tree.roles[name]} and {directory} are both a role {name!r}")
            elif kind == "import":
                tree.imports.append(value)
            elif kind == "own":
                tree.own.append(value)
            elif kind == "playbook":
                tree.playbooks.append(value)
            elif kind == "tasks":
                tree.tasks.append(value)
            elif kind == "plain":
                tree.plain.append(value)
            elif kind == "lint-config":
                tree.lint_config = value
            elif kind == "config":
                tree.config = value
            elif kind == "workspace":
                tree.workspace = value
            else:
                raise TreeError(f"{manifest}: unknown entry {line!r}")
        return tree

    def staged_path(self, runfile: str) -> str:
        """Where a file goes, relative to the staged workspace."""
        repository, _, path = runfile.partition("/")
        if repository != self.workspace:
            path = f"external/{runfile}"
        for parent in PurePosixPath(path).parents:  # The nearest directory first.
            source = "" if str(parent) == "." else str(parent)
            if source in self.roots:
                relative = path[len(source) :].lstrip("/")
                return f"{self.roots[source]}/{relative}"
        return path

    def stage(self, find: Callable[[str], Path], destination: Path) -> Modes:
        """Copy the tree to `destination`. Return what the file system kept of the modes.

        `find` gives the path of a runfile, which can be a directory that a rule made.
        """
        kept = Modes.ALL
        made: set[Path] = set()

        def directory(path: Path) -> None:
            nonlocal kept
            if path in made:
                return
            if path != destination:
                directory(path.parent)
            path.mkdir(parents=path == destination, exist_ok=True)
            kept = min(kept, _set_mode(path, EXECUTABLE_MODE))
            made.add(path)

        directory(destination)
        placed: dict[str, str] = {}
        for runfile in self.files:
            staged = self.staged_path(runfile)
            if placed.setdefault(staged, runfile) != runfile:
                raise TreeError(f"{placed[staged]} and {runfile} would both be staged as {staged}")
            # Bazel makes every file that a rule wrote executable, so those of a
            # directory don't say which of them should be.
            mode = EXECUTABLE_MODE if runfile in self.executables else FILE_MODE
            found = find(runfile)
            if found.is_dir():
                directory(destination / staged)
            for source, relative in _files(found, runfile) if found.is_dir() else [(found, "")]:
                target = destination / staged / relative
                directory(target.parent)
                shutil.copyfile(source, target)
                kept = min(kept, _set_mode(target, mode))
        return kept

    def link_roles(self, stage: Path, directory: Path) -> Path | None:
        """Make a directory where Ansible finds the roles of other repositories by their names."""
        if not self.roles:
            return None
        directory.mkdir()
        for name, staged in self.roles.items():
            (directory / name).symlink_to(stage / staged, target_is_directory=True)
        return directory


def _files(directory: Path, runfile: str) -> Iterator[tuple[Path, str]]:
    """The files of a directory that a rule made, with their paths in it.

    A sandbox can have a link to each file, or one to the whole directory. Those
    are followed. The rule's own links have to stay in the directory, because
    whatever else they lead to is no input of the test.
    """
    made = runfile.partition("/")[2]
    homes = {directory.resolve()}

    def walk(path: Path, relative: str, parents: tuple[Path, ...]) -> Iterator[tuple[Path, str]]:
        while relative and path.is_symlink():
            target = os.path.normpath(path.parent / os.readlink(path))
            if not target.endswith(f"/{made}/{relative}"):
                break
            path = Path(target)
            homes.add(Path(target.removesuffix(f"/{relative}")).resolve())
        found = path.resolve()
        if not any(found.is_relative_to(home) for home in homes):
            raise TreeError(f"{runfile}/{relative} links to {found}, which is not in the directory")
        if found in parents:
            raise TreeError(f"{runfile}/{relative} links to a directory that it is in")
        if not found.exists():
            raise TreeError(f"{runfile}/{relative} links to a file that doesn't exist")
        if not found.is_dir():
            yield found, relative
            return
        for child in sorted(path.iterdir()):
            yield from walk(child, f"{relative}/{child.name}".lstrip("/"), (*parents, found))

    return walk(directory, "", ())


def _set_mode(path: Path, mode: int) -> Modes:
    path.chmod(mode)
    found = stat.S_IMODE(path.stat().st_mode)
    if found == mode:
        return Modes.ALL
    is_executable = found & stat.S_IXUSR == mode & stat.S_IXUSR
    return Modes.EXECUTABLE if is_executable else Modes.NONE
