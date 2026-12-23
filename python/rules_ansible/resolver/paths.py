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

    def is_directory(self, path: str) -> bool:
        return path in self._directories

    def directories_below(self, path: str) -> list[str]:
        """`path` and every directory in it."""
        return [d for d in self._directories if d == path or d.startswith(f"{path}/")]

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


@dataclass(frozen=True)
class Use:
    """How Ansible reads a file, which decides where it looks for what the file names."""

    #: What it holds: one of `references.CONTENTS`.
    content: str
    #: The directory of the task that reads it. A task file is its own; for the rest, None
    #: means that any task may.
    task: str | None = None
    #: That task's action.
    action: str | None = None
    #: The directory of the template that was rendered, for what it includes.
    template: str | None = None
    #: Whether a lookup rendered the template, not a module.
    by_lookup: bool = False
    #: The `collections` in effect.
    collections: tuple[str, ...] = ()


def searches(
    reference: Reference, name: str, place: Place, listing: Listing, use: Use
) -> Iterator[list[str]]:
    """Search orders, each a list of paths whose first existing one Ansible takes.

    There are several if the file is read in ways that this check can't tell apart.
    """
    anchor, rest = split_anchor(name)
    if anchor is not None:
        directory = place.anchor(anchor)
        yield [] if directory is None else [join(directory, rest)]
        return
    here = posixpath.dirname(reference.path)
    if reference.kind != "jinja" and name.startswith(("/", "~")):
        return
    if reference.kind in ("tasks", "handlers"):
        yield from _task_searches(reference, name, place)
    elif reference.kind == "playbook":
        yield [join(here, name)]
    elif reference.kind == "beside_playbook":
        yield [] if place.base is None else [join(place.base, name)]
    elif reference.kind == "vars_dir":
        if place.role is None:
            yield [join(here, name)]
        else:
            start = "" if name.partition("/")[0] == "vars" else "vars"
            yield [join(place.role, f"{start}/{name}".lstrip("/"))]
    elif reference.kind == "relative":
        yield _relative(name, place)
    else:
        for task in _task_directories(use, here, place, listing):
            if reference.kind == "jinja":
                yield from _jinja_searches(name.lstrip("/"), place, use, task, here)
                continue
            # A module's template can also look beside itself, after the playbook.
            extra = []
            if use.content == "template" and not use.by_lookup and place.base is not None:
                extra = [place.base, use.template or here]
            for folder in _folders(reference, use):
                yield _needle(reference, folder, name, place, listing, task, extra)


def _task_directories(use: Use, here: str, place: Place, listing: Listing) -> list[str | None]:
    """Where the task that reads a file may be."""
    if use.content not in ("vars", "template", "meta"):
        return [here]
    if use.task is not None:
        return [use.task]
    if place.role is None:
        return [place.base]
    found: list[str | None] = []
    for folder in ("tasks", "handlers"):
        found += listing.directories_below(join(place.role, folder))
    return found or [None]


def _folders(reference: Reference, use: Use) -> list[str]:
    if reference.folder:
        return [reference.folder]
    if use.action is None:
        return ["files", "templates", "vars"]
    return [next((f"{word}s" for word in ("template", "var") if word in use.action), "files")]


def _needle(
    reference: Reference,
    folder: str,
    name: str,
    place: Place,
    listing: Listing,
    task: str | None,
    extra: list[str],
) -> list[str]:
    """`path_dwim_relative_stack` in ansible-core, which modules and lookups share."""
    starts = [start for start in (place.role, task) if start is not None]
    starts = list(dict.fromkeys(starts)) + extra
    inside = [] if name.partition("/")[0] == folder else [folder]
    paths = []
    for start in starts:
        parent = posixpath.dirname(start)
        is_role = (reference.lookup and place.role is not None) or _is_role(start, listing)
        if is_role and posixpath.basename(parent) == "tasks":
            paths += [join(posixpath.dirname(parent), f"{folder}/{name}"), join(parent, name)]
        paths += [join(start, f"{directory}/{name}") for directory in inside]
        paths.append(join(start, name))
    if place.base is not None:
        paths += [join(place.base, f"{directory}/{name}") for directory in inside]
        paths.append(join(place.base, name))
    return paths


def _is_role(path: str, listing: Listing) -> bool:
    """What ansible-core takes for a role's directory."""

    def has_main(directory: str) -> bool:
        return any(
            join(directory, f"main{extension}") in listing.files
            for extension in ("", ".yml", ".yaml")
        )

    return (posixpath.basename(path) == "tasks" and has_main(path)) or any(
        has_main(join(directory, section))
        for directory in (path, posixpath.dirname(path))
        for section in ("tasks", "meta")
    )


def _jinja_searches(
    name: str, place: Place, use: Use, task: str | None, here: str
) -> Iterator[list[str]]:
    """Where a template looks for one that it includes."""
    if ".." in name.split("/"):
        return  # Jinja refuses these.
    beside = use.template or here
    starts = [start for start in (place.role, task, place.base) if start is not None]
    if use.template is None or not use.by_lookup:
        module = [*starts, beside]
        yield [
            path
            for start in module
            for path in (join(start, f"templates/{name}"), join(start, name))
        ]
    if use.template is None or use.by_lookup:
        yield [
            join(beside, name),
            *(p for start in starts for p in (join(start, f"templates/{name}"), join(start, name))),
        ]


def _relative(name: str, place: Place) -> list[str]:
    """`path_dwim_relative` in ansible-core, for `files`."""
    if place.role is None:
        starts = []
    else:
        starts = [f"{place.role}/files", f"{place.role}/tasks", place.role]
        if name.endswith("files"):
            starts.pop(1)
    if place.base is not None:
        starts += [join(place.base, "files"), place.base]
    return [join(start, name) for start in starts]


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


def find(
    reference: Reference, name: str, place: Place, listing: Listing, use: Use | None = None
) -> set[str]:
    """The files that `name` stands for."""
    use = use or Use("tasks")
    if reference.kind == "glob":
        return _glob(reference, name, place, listing, use)
    found: set[str] = set()
    for order in searches(reference, name, place, listing, use):
        for path in order:
            if WILD in path:
                # Which one is found depends on the run, so every place counts.
                found.update(listing.matching(path))
            elif below := listing.below(path):
                found.update(below)
                break
    return found


def _glob(reference: Reference, name: str, place: Place, listing: Listing, use: Use) -> set[str]:
    """What `fileglob` lists: files of one directory, the first that is there or has any."""
    directory, _, base = name.rpartition("/")
    pattern = glob_pattern(base)
    orders: list[list[str]]
    if split_anchor(name)[0] is not None or WILD in directory:
        orders = [
            [posixpath.dirname(path) for path in order]
            for order in searches(reference, name, place, listing, use)
        ]
    elif directory:
        orders = [
            next(([path] for path in order if listing.is_directory(path)), [])
            for order in searches(reference, directory, place, listing, use)
        ]
    else:
        orders = []
        here = posixpath.dirname(reference.path)
        for task in _task_directories(use, here, place, listing):
            starts = [start for start in (place.role, task) if start is not None]
            if place.base is not None:
                starts.append(place.base)
                if use.content == "template" and not use.by_lookup:
                    starts.append(use.template or here)
            orders.append([path for start in starts for path in (join(start, "files"), start)])
    found: set[str] = set()
    for order in orders:
        for start in order:
            path = join(start, pattern)
            matches = listing.matching(path) if WILD in path else listing.below(path)
            matches = [one for one in matches if not posixpath.basename(one).startswith(".")]
            found.update(matches)
            if matches and WILD not in start:
                break
    return found


def can_name(
    reference: Reference, name: str, path: str, place: Place, listing: Listing, use: Use
) -> bool:
    """Whether a run could take `path` for a name with unknown parts."""
    return any(
        re.fullmatch(f"{_regex(candidate)}(/.*)?", path, re.DOTALL)
        for order in searches(reference, name, place, listing, use)
        for candidate in order
    )
