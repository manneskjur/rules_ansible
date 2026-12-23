"""Compares the edges a BUILD file declares with what the content refers to."""

from __future__ import annotations

import json
import posixpath
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from rules_ansible.resolver.documents import ContentError, load
from rules_ansible.resolver.expressions import ANCHOR, WILD
from rules_ansible.resolver.paths import EXTENSIONS, Listing, Place, find, glob_pattern, names_file
from rules_ansible.resolver.references import Extractor, Reference

SECTIONS = {"tasks": "tasks", "handlers": "handlers", "vars": "vars", "defaults": "vars"}


@dataclass(frozen=True)
class Edge:
    """What one declared label gives a file."""

    label: str
    #: Workspace paths of the files the label itself names.
    paths: frozenset[str] = frozenset()
    #: The role it is an entry of, and whether it brings the role's own context.
    role: str | None = None
    context: bool = False
    collections: frozenset[str] = frozenset()


@dataclass
class Unit:
    """A role, or a playbook with the files beside it."""

    #: The role's directory; None for a playbook.
    role: str | None
    #: What files hold that Ansible loads by themselves, besides a role's sections.
    kinds: dict[str, str]
    files: list[str]
    #: Those that this check covers. The others only take part in searches.
    covered: set[str]
    edges: dict[str, list[Edge]]
    dynamic: set[str] = field(default_factory=set)
    runtime_paths: set[str] = field(default_factory=set)
    caller_supplied: set[str] = field(default_factory=set)
    anchors: dict[str, str] = field(default_factory=dict)
    #: The collection the unit belongs to, which it need not declare.
    collection: str | None = None
    #: The one file that others name, if the target stands for a single file.
    entry: str | None = None

    @classmethod
    def load(cls, data: dict) -> Unit:
        edges = {
            path: [
                Edge(
                    edge["label"],
                    frozenset(edge.get("paths", ())),
                    edge.get("role"),
                    edge.get("context", False),
                    frozenset(edge.get("collections", ())),
                )
                for edge in listed
            ]
            for path, listed in data["edges"].items()
        }
        return cls(
            role=data.get("role"),
            kinds=data.get("kinds", {}),
            files=data["files"],
            covered=set(data["paths"]),
            edges=edges,
            dynamic=set(data.get("dynamic", ())),
            runtime_paths=set(data.get("runtime_paths", ())),
            caller_supplied=set(data.get("caller_supplied", ())),
            anchors=data.get("anchors", {}),
            collection=data.get("collection"),
            entry=data.get("entry"),
        )


def initial_kinds(unit: Unit) -> dict[str, str]:
    """The covered files that Ansible can load by themselves, and what each holds."""
    kinds = {path: kind for path, kind in unit.kinds.items() if path in unit.covered}
    if unit.role is None:
        return kinds
    for path in unit.covered:
        relative = posixpath.relpath(path, unit.role)
        section = relative.partition("/")[0]
        if section in SECTIONS and path.endswith(EXTENSIONS):
            kinds[path] = SECTIONS[section]
        elif section == "templates" and path.endswith(".j2"):
            kinds[path] = "template"
        elif relative in {f"meta/main{extension}" for extension in EXTENSIONS}:
            kinds[path] = "meta"
    return kinds


class Checker:
    def __init__(self, unit: Unit, read):
        self.unit = unit
        self.read = read
        self.listing = Listing(unit.files)
        base = None
        for path, kind in unit.kinds.items():
            if kind == "playbook":
                base = posixpath.dirname(path)
        self.place = Place(unit.role, unit.anchors.get("playbook_dir", base), unit.anchors)
        self.problems: list[str] = []
        self.used: dict[str, set[Edge]] = defaultdict(set)
        self.declared: set[str] = set()

    def problem(self, where: str, message: str) -> None:
        line = f"{where}: {message}"
        if line not in self.problems:
            self.problems.append(line)

    def check(self) -> list[str]:
        kinds = initial_kinds(self.unit)
        entry = self.unit.entry
        if entry and entry not in kinds and (kind := self._guess(entry)):
            kinds[entry] = kind
        pending = sorted(kinds.items())
        seen = set()
        while pending:
            path, kind = pending.pop()
            if (path, kind) in seen:
                continue
            seen.add((path, kind))
            try:
                text = self.read(path)
                references = Extractor(path, self.unit.anchors).extract(kind, text)
            except (ContentError, UnicodeDecodeError) as error:
                self.problem(path, str(error).removeprefix(f"{path}:"))
                continue
            for reference in references:
                for found in self.reference(reference):
                    if reference.content and found in self.unit.covered:
                        pending.append((found, reference.content))
        self._stale()
        return self.problems

    def _guess(self, path: str) -> str | None:
        """What a file outside a role's usual directories holds, from its content.

        Whoever includes it is in another target and knows, but this target is the
        one that declares what it reads.
        """
        relative = posixpath.relpath(path, self.unit.role or "")
        if path.endswith(".j2") or relative.startswith("templates/"):
            return "template"
        if not path.endswith((".yml", ".yaml")) or relative.startswith("files/"):
            return None
        try:
            document = load(self.read(path), path)
        except (ContentError, UnicodeDecodeError):
            return None
        is_tasks = isinstance(document, list) and all(isinstance(task, dict) for task in document)
        return "tasks" if is_tasks else None

    def reference(self, reference: Reference) -> set[str]:
        """Check one reference. Return the unit's own files it names.

        A declaration settles only what depends on the run, or what no file or edge has.
        """
        edges = self.unit.edges.get(reference.path, [])
        if reference.kind == "collection":
            self._collection(reference, edges)
            return set()
        if reference.names is None:
            if self._is_declared(reference):
                return set()
            self.problem(
                reference.where,
                f"what {reference.text!r} names depends on the run. Declare"
                f" {reference.key!r} in `dynamic` with the files it may be, in"
                " `runtime_paths` if it is never a source file, or in `caller_supplied`",
            )
            return set()
        if reference.kind == "role":
            self._role(reference, edges)
            return set()
        return self._files(reference, edges)

    def _is_declared(self, reference: Reference, name: str | None = None) -> bool:
        """Whether a declaration settles a reference, or one name of it, that nothing else does."""
        unit, key = self.unit, _key(reference, name)
        if key not in unit.dynamic | unit.runtime_paths | unit.caller_supplied:
            return False
        self.declared.add(key)
        return True

    def _files(self, reference: Reference, edges: list[Edge]) -> set[str]:
        assert reference.names is not None
        own: set[str] = set()
        missing = []
        for name in reference.names:
            if WILD in name and self._is_declared(reference):
                continue  # The declaration is narrower than every file that matches.
            found = find(reference, name, self.place, self.listing)
            outside = []
            if not found:
                pattern = glob_pattern(name) if reference.kind == "glob" else name
                outside = [
                    edge
                    for edge in edges
                    if any(
                        path not in self.listing.files and names_file(pattern, path, self.place)
                        for path in edge.paths
                    )
                ]
            if not found and not outside:
                missing.append(name)
            self.used[reference.path].update(outside)
            for path in sorted(found):
                covering = [edge for edge in edges if path in edge.paths]
                if not covering:
                    self.problem(reference.where, f"reads {path}, which is not in its `edges`")
                self.used[reference.path].update(covering)
            own |= found
        # One of the names has to exist for first_found; every one has to otherwise.
        undeclared = [name for name in missing if not self._is_declared(reference, name)]
        if reference.kind == "first" and (
            len(missing) < len(reference.names) or len(undeclared) < len(missing)
        ):
            return own
        for name in undeclared:
            self.problem(
                reference.where,
                f"{reference.text!r} names {_shown(name)}, which neither the target's files nor"
                " this file's `edges` have. If it is no source file, declare"
                f" {_key(reference, name)!r} in `runtime_paths`",
            )
        return own

    def _role(self, reference: Reference, edges: list[Edge]) -> None:
        assert reference.names is not None
        for name in reference.names:
            short = name.rpartition(".")[2] if name.count(".") == 2 else posixpath.basename(name)
            entries = [e for e in edges if e.role and posixpath.basename(e.role) == short]
            if not any(entry.context for entry in entries):
                if self._is_declared(reference, name):
                    continue
                self.problem(reference.where, f"runs the role {name}, which is not in its `edges`")
                continue
            self.used[reference.path].update(entry for entry in entries if entry.context)
            wanted = dict(reference.sections)
            for section in ("tasks", "vars", "defaults", "handlers"):
                file = wanted.get(section)
                stem = file or "main"
                covering = [
                    entry
                    for entry in entries
                    if any(
                        _is_section_file(path, entry.role, section, stem) for path in entry.paths
                    )
                ]
                self.used[reference.path].update(covering)
                if file and not covering:
                    self.problem(
                        reference.where,
                        f"runs {section}/{file} of the role {name}, which is not in its `edges`",
                    )

    def _collection(self, reference: Reference, edges: list[Edge]) -> None:
        covering = [edge for edge in edges if reference.text in edge.collections]
        self.used[reference.path].update(covering)
        if (
            not covering
            and reference.text != self.unit.collection
            and not self._is_declared(reference)
        ):
            self.problem(
                reference.where,
                f"uses the collection {reference.text}, which is not in its `edges`",
            )

    def _stale(self) -> None:
        for path, edges in self.unit.edges.items():
            for edge in edges:
                if edge not in self.used[path]:
                    self.problem(path, f"nothing refers to {edge.label!r}; remove it from `edges`")
        for name in ("dynamic", "runtime_paths", "caller_supplied"):
            for key in sorted(getattr(self.unit, name) - self.declared):
                self.problem(
                    key.partition("::")[0], f"nothing needs {key!r}; remove it from `{name}`"
                )


def _shown(name: str) -> str:
    return re.sub(f"{ANCHOR}([^{ANCHOR}]*){ANCHOR}", r"{{ \1 }}", name).replace(WILD, "*")


def _key(reference: Reference, name: str | None) -> str:
    """What a declaration calls a reference.

    A name that the source decides goes by itself, so that a declaration for the
    rest of a loop or a conditional doesn't hide a mistake in it.
    """
    if name is None or WILD in name:
        return reference.key
    return f"{reference.path}::{_shown(name)}"


def _is_section_file(path: str, role: str | None, section: str, stem: str) -> bool:
    assert role is not None
    base = posixpath.normpath(posixpath.join(role, section, stem))
    return path == base or path.startswith(base + "/") or path in {base + e for e in EXTENSIONS}


def main() -> None:
    specification, marker = map(Path, sys.argv[1:])
    data = json.loads(specification.read_text(encoding="utf-8"))
    real = data["paths"]
    unit = Unit.load(data)
    problems = Checker(unit, lambda path: Path(real[path]).read_text(encoding="utf-8")).check()
    if problems:
        sys.exit(
            f"{data['label']}: the declared files differ from what the content reads.\n  "
            + "\n  ".join(sorted(problems))
            + "\nCorrect the target, or run Gazelle if it generates it."
        )
    marker.touch()


if __name__ == "__main__":
    main()
