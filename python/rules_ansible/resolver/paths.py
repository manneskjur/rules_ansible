"""Finds the files a reference names, in the order Ansible looks for them."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from rules_ansible.resolver.expressions import ANCHOR, WILD
from rules_ansible.resolver.references import Reference

EXTENSIONS = (".yml", ".yaml", ".json")
_ANCHORED = re.compile(f"^{ANCHOR}([^{ANCHOR}]*){ANCHOR}/*(.*)$", re.DOTALL)


class Listing:
    """The files that exist, by workspace path."""

    def __init__(self, files: Iterable[str]):
        self.files = frozenset(files)
        self._directories: dict[str, list[str]] = {}
        for file in sorted(self.files):
            parent = posixpath.dirname(file)
            while True:
                self._directories.setdefault(parent, []).append(file)
                if not parent:
                    break
                parent = posixpath.dirname(parent)

    def below(self, path: str) -> list[str]:
        """The file at `path`, or every file below it."""
        return [path] if path in self.files else self._directories.get(path, [])

    def matching(self, pattern: str) -> list[str]:
        """The files that a path with unknown parts can name."""
        directory = posixpath.dirname(pattern[: pattern.index(WILD)] + "x")
        expression = re.compile(_regex(pattern))
        return [file for file in self._directories.get(directory, []) if expression.fullmatch(file)]


def _regex(pattern: str) -> str:
    return "[^/]*".join(map(re.escape, pattern.split(WILD)))


def glob_pattern(name: str) -> str:
    """A `fileglob` name with its `*` as unknown text. Other wildcards count as `*` too."""
    return re.sub(r"\*+|\?|\[[^\]/]*\]", WILD, name)


@dataclass(frozen=True)
class Place:
    """Where a file stands: what Ansible searches depends on it."""

    #: The role's directory; None outside a role.
    role: str | None = None
    #: The directory of the playbook, if it is known.
    base: str | None = None
    #: Directories that variables hold, by the variable's name.
    anchors: Mapping[str, str] = field(default_factory=dict)

    def anchor(self, name: str) -> str | None:
        if name in self.anchors:
            return self.anchors[name]
        if name == "role_path":
            return self.role
        return self.base if name == "playbook_dir" else None


def join(directory: str, name: str) -> str:
    path = posixpath.normpath(posixpath.join(directory, name))
    return "" if path == "." else path


def split_anchor(name: str) -> tuple[str | None, str]:
    """The anchor a name starts with, and the rest."""
    match = _ANCHORED.match(name)
    return (match[1], match[2]) if match else (None, name)


def searches(reference: Reference, name: str, place: Place) -> Iterator[list[str]]:
    """Search orders, each a list of paths whose first existing one Ansible takes."""
    anchor, rest = split_anchor(name)
    if anchor is not None:
        directory = place.anchor(anchor)
        yield [] if directory is None else [join(directory, rest)]
        return
    here = posixpath.dirname(reference.path)
    if reference.kind in ("tasks", "handlers"):
        yield from _task_searches(reference, name, place)
        return
    if reference.kind == "playbook":
        yield [join(here, name)]
        return
    paths = []
    for directory in (place.role, here, place.base):
        if directory is None:
            continue
        if name.partition("/")[0] != reference.folder:
            paths.append(join(directory, f"{reference.folder}/{name}"))
        paths.append(join(directory, name))
    yield paths


def _task_searches(reference: Reference, name: str, place: Place) -> Iterator[list[str]]:
    """What `path_dwim_relative` in ansible-core tries for an include or an import.

    Ansible keeps no path for the including file. It joins the directories that
    the chain of includes was written with, innermost first, so `tasks/a/b/c.yml`
    may search below `tasks/b` before `tasks/a/b`.
    """
    here = posixpath.dirname(reference.path)
    folder = reference.folder
    base = [] if place.base is None else [place.base]
    if place.role is None:
        paths = []
        for start in base:
            for directory in _chain(posixpath.relpath(here or ".", start or ".")):
                paths += [join(start, f"{directory}/{name}"), join(start, name)]
        yield [*paths, join(here, name)]
        return

    def below(directory: str) -> list[str]:
        """One call of path_dwim_relative."""
        return [
            join(directory, f"{folder}/{name}"),
            *(join(start, f"{folder}/{name}") for start in base),
            join(directory, name),
            *(join(start, name) for start in base),
        ]

    role = below(place.role)
    if folder == "handlers":
        role.insert(1, join(place.role, f"tasks/{name}"))
    section = join(place.role, folder)
    relative = posixpath.relpath(here, section)
    if relative.startswith(".."):
        chain = [join(here, "")]
    else:
        chain = [join(section, directory) for directory in _chain(relative)]
    nested = [path for directory in chain for path in below(directory)]
    if posixpath.splitext(reference.path)[0] == join(section, "main"):
        # No include led here, so there is no chain.
        yield role
    elif not reference.static:
        yield [*role, *nested]
    else:
        yield [*nested, *role]


def _chain(directory: str) -> list[str]:
    """`c`, `b/c`, `a/b/c` for `a/b/c`."""
    parts = directory.split("/")
    if ".." in parts:
        return [directory]
    return ["/".join(parts[index:]) for index in reversed(range(len(parts)))]


def find(reference: Reference, name: str, place: Place, listing: Listing) -> set[str]:
    """The files that `name` stands for."""
    if reference.kind == "glob":
        name = glob_pattern(name)
    found: set[str] = set()
    for order in searches(reference, name, place):
        for path in order:
            if WILD in path:
                # Which one is found depends on the run, so every place counts.
                found.update(listing.matching(path))
            elif below := listing.below(path):
                found.update(below)
                break
    return found


def names_file(name: str, path: str, place: Place) -> bool:
    """Whether `path`, a file of another target, is what `name` stands for.

    A name without a known directory matches wherever Ansible may look for it.
    """
    anchor, rest = split_anchor(name)
    directory = None if anchor is None else place.anchor(anchor)
    if directory is None:
        prefix = "(.*/)?"
        rest = re.sub(r"^(\.\./)+", "", posixpath.normpath(rest))
    else:
        prefix = ""
        rest = join(directory, rest)
    return re.fullmatch(f"{prefix}{_regex(rest)}(/.*)?", path, re.DOTALL) is not None
