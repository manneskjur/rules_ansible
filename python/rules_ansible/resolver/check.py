"""Compares the edges a BUILD file declares with what the content refers to.

A reference that can't be resolved exactly as Ansible would is an error, until a
declaration says what it names.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field

from rules_ansible.resolver import routing
from rules_ansible.resolver.expressions import ANCHOR, WILD
from rules_ansible.resolver.extract import File, LazyFile
from rules_ansible.resolver.index import Index
from rules_ansible.resolver.modules import MODULES, NETWORK_GROUPS
from rules_ansible.resolver.paths import (
    EXTENSIONS,
    Listing,
    Place,
    Use,
    can_name,
    find,
    join,
    split_anchor,
)
from rules_ansible.resolver.references import CONTENTS, Reference

SECTIONS = {"tasks": "tasks", "handlers": "handlers", "vars": "vars", "defaults": "vars"}
_COLLECTION_NAME = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*){2,}")
_BUILTIN = ("ansible.builtin", "ansible.legacy")


@dataclass(frozen=True)
class Edge:
    """What one declared label gives a file."""

    label: str
    #: Workspace paths of the files the label itself names.
    paths: frozenset[str] = frozenset()
    #: The role it is an entry of, and whether it brings the role's own context.
    role: str | None = None
    context: bool = False
    #: The name that finds the role wherever it is staged, if another repository has it.
    role_name: str | None = None
    #: The collection that the role belongs to.
    collection: str | None = None
    #: The collections it makes available.
    collections: frozenset[str] = frozenset()
    #: Whether its own target checks what its files refer to.
    checked: bool = True
    #: What its target takes its files for, where their place doesn't say.
    kinds: tuple[tuple[str, str], ...] = ()
    #: Every file of the role or the like that it belongs to.
    unit: frozenset[str] = frozenset()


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
    #: Reference -> what it may name.
    dynamic: dict[str, list[Edge]] = field(default_factory=dict)
    runtime_paths: set[str] = field(default_factory=set)
    caller_supplied: set[str] = field(default_factory=set)
    anchors: dict[str, str] = field(default_factory=dict)
    #: Where roles are searched for, besides the playbook's directory.
    roles_path: tuple[str, ...] = ()
    #: The collection the unit belongs to, which it need not declare.
    collection: str | None = None
    #: The one file that others name, if the target stands for a single file.
    entry: str | None = None
    #: The package's directory, which declarations leave out.
    package: str = ""

    @classmethod
    def load(cls, data: dict) -> Unit:
        units = {name: frozenset(files) for name, files in data.get("units", {}).items()}

        def edges(listed: list[dict]) -> list[Edge]:
            return [
                Edge(
                    edge["label"],
                    frozenset(edge.get("paths", ())),
                    edge.get("role"),
                    edge.get("context", False),
                    edge.get("role_name"),
                    edge.get("collection"),
                    frozenset(edge.get("collections", ())),
                    edge.get("checked", True),
                    tuple(sorted(edge.get("kinds", {}).items())),
                    units.get(edge.get("unit"), frozenset()),
                )
                for edge in listed
            ]

        return cls(
            role=data.get("role"),
            kinds=data.get("kinds", {}),
            files=data["files"],
            covered=set(data["covered"]),
            edges={path: edges(listed) for path, listed in data["edges"].items()},
            dynamic={key: edges(listed) for key, listed in data.get("dynamic", {}).items()},
            runtime_paths=set(data.get("runtime_paths", ())),
            caller_supplied=set(data.get("caller_supplied", ())),
            anchors=data.get("anchors", {}),
            roles_path=tuple(data.get("roles_path", ())),
            collection=data.get("collection"),
            entry=data.get("entry"),
            package=data.get("package", ""),
        )


def content_of(path: str, role: str | None, kinds: dict[str, str]) -> str | None:
    """What a file holds that Ansible can load by itself, judged by where it is."""
    if path in kinds:
        return kinds[path]
    if role is None:
        return None
    relative = posixpath.relpath(path, role)
    section = relative.partition("/")[0]
    if section in SECTIONS and path.endswith(EXTENSIONS):
        return SECTIONS[section]
    if section == "templates" and path.endswith(".j2"):
        return "template"
    if relative in {f"meta/main{extension}" for extension in EXTENSIONS}:
        return "meta"
    return None


def guess_content(path: str, role: str | None, file: File | LazyFile) -> str | None:
    """What a file outside the usual directories holds, judged by its content.

    Whoever includes it is in another target and knows. That target's check
    compares what it knows with this.
    """
    relative = posixpath.relpath(path, role or ".")
    if path.endswith(".j2") or relative.startswith("templates/"):
        return "template"
    if not path.endswith((".yml", ".yaml")) or relative.startswith("files/"):
        return None
    # A playbook is checked by its own target, which knows where it runs from.
    return None if file.looks_like == "playbook" else file.looks_like


def task_kind(name: str) -> str | None:
    """What a file of an `ansible_tasks` holds, by its path below the package.

    `agreement_test` compares it with content.bzl.
    """
    directory = name.partition("/")[0] if "/" in name else ""
    if directory == "templates":
        return "template" if name.endswith(".j2") else None
    if directory == "files" or not name.endswith((".yml", ".yaml")):
        return None
    return "vars" if directory == "vars" else "tasks"


def is_unchecked(file: File | LazyFile, content: str, taken: str | None) -> bool:
    """Whether a file that is read as `content` refers to what its own target doesn't check.

    That target takes the file for `taken`.
    """
    found = file.read_as(content)
    if taken == content or {taken, content} <= {"tasks", "handlers"}:
        return False
    return bool(found.references or found.error)


def contents_of(file: File | LazyFile, key: str) -> list[str]:
    """What a file holds that the reference `key` of `file` reads."""
    contents: set[str] = set()
    for kind in CONTENTS:
        for outer in file.read_as(kind).references:
            for reference in (outer, *(r for _, choice in outer.choices for r in choice)):
                if key not in {_key(reference, name) for name in (None, *(reference.names or ()))}:
                    continue
                if reference.content:
                    contents.add(reference.content)
                elif reference.names is None and reference.kind in ("lookup", "module"):
                    # Whatever this turns out to be, it may render a template.
                    contents.add("template")
    return sorted(contents)


class Checker:
    def __init__(
        self,
        unit: Unit,
        files: Mapping[str, File | LazyFile],
        indexes: dict[str, Index] | None = None,
    ):
        self.unit = unit
        self.files = files
        self.indexes = indexes or {}
        base = None
        for path, kind in unit.kinds.items():
            if kind == "playbook":
                base = posixpath.dirname(path)
        self.place = Place(unit.role, unit.anchors.get("playbook_dir", base), unit.anchors)
        self.problems: list[str] = []
        self.used: dict[str, set[Edge]] = defaultdict(set)
        #: Edges whose file another edge gives, unless they are used for more.
        self.needless: dict[str, set[Edge]] = defaultdict(set)
        self.declared: set[str] = set()
        #: Declared references that also have a part nobody can bound.
        self.unbounded: set[str] = set()
        #: Those with a name that is known in part, and the files that it can be.
        self.partial: dict[str, Reference] = {}
        self.bounded: dict[str, set[str]] = defaultdict(set)
        self.listings: dict[str, Listing] = {}

    def problem(self, where: str, message: str) -> None:
        line = f"{where}: {message}"
        if line not in self.problems:
            self.problems.append(line)

    def _spelled(self, key: str) -> str:
        """A reference as the BUILD file has to declare it."""
        return key.removeprefix(f"{self.unit.package}/") if self.unit.package else key

    def check(self) -> list[str]:
        read = self._read_all()
        self._dynamic()
        self._stale(read)
        return self.problems

    def _read_all(self) -> set[str]:
        """Check every covered file that Ansible can load. Return their paths."""
        kinds = self._placed()
        entry = self.unit.entry
        if entry and entry not in kinds:
            kinds |= self._guessed({entry})
        read = self._follow(kinds)
        # What nothing includes has a target, too.
        return read | self._follow(self._guessed(self.unit.covered - read))

    def _placed(self) -> dict[str, str]:
        """What the covered files hold whose place says so."""
        return {
            path: kind
            for path in self.unit.covered
            if (kind := content_of(path, self.unit.role, self.unit.kinds))
        }

    def _guessed(self, paths: set[str]) -> dict[str, str]:
        """What files hold whose place doesn't say so, judged by their content."""
        return {
            path: kind
            for path in sorted(paths)
            if (file := self.files.get(path))
            and (kind := guess_content(path, self.unit.role, file))
        }

    def _follow(self, kinds: dict[str, str]) -> set[str]:
        """Check files of these kinds and all that they include. Return their paths."""
        collections = self._own_collections()
        seen: set[tuple[str, Use]] = set()
        starts = [(path, Use(kind, collections=collections)) for path, kind in kinds.items()]
        # What renders a template says where it looks, so those that nothing here
        # renders come last.
        for is_template in (False, True):
            read = {(path, use.content) for path, use in seen}
            pending = [
                (path, use)
                for path, use in sorted(starts, key=lambda start: start[0])
                if (use.content == "template") == is_template and (path, use.content) not in read
            ]
            while pending:
                path, use = pending.pop()
                if (path, use) in seen:
                    continue
                seen.add((path, use))
                pending += self._read(path, use)
        return {path for path, _ in seen}

    def _own_collections(self) -> tuple[str, ...]:
        """The `collections` that the role's tasks start with."""
        found = [self.unit.collection] if self.unit.collection else []
        for extension in EXTENSIONS:
            meta = self.files.get(join(self.unit.role or ".", f"meta/main{extension}"))
            if self.unit.role is not None and meta:
                found += [name for name in meta.collections if name not in found]
        return tuple(found)

    def _read(self, path: str, use: Use) -> list[tuple[str, Use]]:
        """Check a file's references. Return the unit's own files that they include."""
        extract = self.files.get(path, File({})).read_as(use.content)
        if extract.error:
            self.problem(path, extract.error)
            return []
        pending = []
        for reference in extract.references:
            for one in self._module(reference, use) if reference.kind == "module" else [reference]:
                for found in self.reference(one, use):
                    if one.content and found in self.unit.covered:
                        pending.append((found, self._use(one, found, use)))
        return pending

    def _use(self, reference: Reference, path: str, use: Use) -> Use:
        """How a file is read that `reference` includes."""
        collections = use.collections if reference.collections is None else reference.collections
        assert reference.content
        if reference.content != "template":
            return Use(reference.content, collections=collections)
        if reference.kind == "jinja":
            return use
        is_task = use.content in ("tasks", "handlers", "playbook")
        return Use(
            "template",
            task=posixpath.dirname(reference.path) if is_task else use.task,
            action=reference.action or use.action,
            template=posixpath.dirname(path),
            by_lookup=reference.lookup,
            collections=collections,
        )

    # Modules

    def _module(self, reference: Reference, use: Use) -> list[Reference]:
        """The files that a module reads, once its name is resolved."""
        if reference.names is None:
            self._undecided(reference)
            return []
        collections = use.collections if reference.collections is None else reference.collections
        found: list[Reference] = []
        choices = dict(reference.choices)
        for name in reference.names:
            full, reason = self._module_name(name, collections, reference)
            if full and full not in choices and MODULES.get(full):
                full, reason = None, f"it is {full} now, whose options are only read by that name"
            if full is None:
                if not self._is_declared(reference, name):
                    self.problem(
                        reference.where,
                        f"{reason}, so nothing says which files {name} reads. Declare"
                        f" {self._spelled(_key(reference, name))!r} in `dynamic` with them, or in `runtime_paths`"
                        " if it reads none",
                    )
            else:
                found += choices.get(full, ())
        return found

    def _module_name(
        self, name: str, collections: tuple[str, ...], reference: Reference
    ) -> tuple[str | None, str]:
        """A module's full name if it is known which files it reads, or why it isn't."""
        plugin = name
        for prefix in _BUILTIN:
            plugin = plugin.removeprefix(f"{prefix}.")
        if plugin.count(".") >= 2:
            return self._collection_module(plugin, reference)
        own = self.unit.role and f"{self.unit.role}/"
        if own and any(
            file.startswith(f"{own}action_plugins/{plugin}.") for file in self.unit.files
        ):
            return None, "the role has an action plugin of that name"
        if plugin == name:
            for collection in collections:
                index = self.indexes.get(collection)
                if index and index.has(plugin):
                    return self._collection_module(f"{collection}.{plugin}", reference)
        if plugin in routing.modules():
            return f"ansible.builtin.{plugin}", ""
        if own and any(file.startswith(f"{own}library/{plugin}.") for file in self.unit.files):
            return "", ""
        if target := routing.moved("modules", plugin):
            return self._collection_module(target, reference)
        return None, "ansible-core has no such module, and neither do the role and its collections"

    def _collection_module(self, name: str, reference: Reference) -> tuple[str | None, str]:
        for _ in range(10):
            collection = ".".join(name.split(".")[:2])
            plugin = name.removeprefix(f"{collection}.")
            if collection in _BUILTIN:
                return f"ansible.builtin.{plugin}", ""
            index = self.indexes.get(collection)
            used = Reference(
                reference.path, reference.line, "collection", collection, (collection,)
            )
            self._collection(used, self.unit.edges.get(reference.path, []))
            if index is None:
                if name in MODULES:
                    return name, ""
                if collection != self.unit.collection and not self._is_declared(used, collection):
                    return "", ""  # That it isn't in the `edges` is enough to say.
                return None, f"the collection {collection} isn't in the `edges`"
            if plugin not in index.redirects:
                break
            name = index.redirects[plugin]
        if name in MODULES:
            return name, ""
        if not index.has(plugin):
            return None, f"the collection {collection} has no such module"
        runner = index.action_plugins.get(plugin, name)
        prefix = plugin.partition("_")[0]
        group = prefix if prefix in NETWORK_GROUPS and prefix in index.actions else plugin
        if runner != name or group in index.actions:
            return None, "it has an action plugin, which runs on the controller"
        # It runs on the target, and sees only its arguments.
        return "", ""

    def _use_collection(self, name: str, path: str) -> None:
        edges = self.unit.edges.get(path, [])
        self.used[path].update(edge for edge in edges if name in edge.collections)

    # References

    def reference(self, reference: Reference, use: Use) -> set[str]:
        """Check one reference. Return the unit's own files it names.

        A declaration settles only what depends on the run, or what no file or edge has.
        """
        edges = self.unit.edges.get(reference.path, [])
        if reference.names is None:
            self._undecided(reference)
        elif reference.kind == "collection":
            self._collection(reference, edges)
        elif reference.kind == "role":
            self._role(reference, edges, use)
        else:
            return self._files(reference, edges, use) | self._listed(reference)
        return self._listed(reference)

    def _listed(self, reference: Reference) -> set[str]:
        """The unit's own files among those that `dynamic` lists for a reference."""
        if not reference.content:
            return set()
        own: set[str] = set()
        for name in (None, *(reference.names or ())):
            key = _key(reference, name)
            for edge in self.unit.dynamic.get(key, ()) if key in self.declared else ():
                for path in sorted(edge.paths):
                    if path in self.unit.covered:
                        own.add(path)
                    else:
                        self._elsewhere(reference, path, [edge])
        return own

    def _undecided(self, reference: Reference) -> None:
        self.unbounded.add(reference.key)
        if self._is_declared(reference):
            return
        if reference.kind == "lookup":
            self.problem(
                reference.where,
                f"nothing says which files {reference.text!r} reads. Declare {self._spelled(reference.key)!r} in"
                " `dynamic` with them, or in `runtime_paths` if it reads none",
            )
            return
        self.problem(
            reference.where,
            f"what {reference.text!r} names depends on the run. Declare"
            f" {self._spelled(reference.key)!r} in `dynamic` with the files it may be, or in `caller_supplied` if"
            " the caller has them. `runtime_paths` is only for what is never a source file, and"
            " nothing can check that",
        )

    def _is_declared(self, reference: Reference, name: str | None = None) -> bool:
        """Whether a declaration settles a reference, or one name of it, that nothing else does."""
        unit, key = self.unit, _key(reference, name)
        if not (key in unit.dynamic or key in unit.runtime_paths or key in unit.caller_supplied):
            return False
        self.declared.add(key)
        return True

    def _listing(self, path: str) -> Listing:
        """The unit's files, and those of others that the file at `path` lists.

        A role of which it lists one file is there as a whole, so that a
        directory or a pattern can't silently name only some of its files.
        """
        if path not in self.listings:
            others = [
                one for edge in self.unit.edges.get(path, []) for one in edge.paths | edge.unit
            ]
            self.listings[path] = Listing([*self.unit.files, *others])
        return self.listings[path]

    def _files(self, reference: Reference, edges: list[Edge], use: Use) -> set[str]:
        assert reference.names
        listing = self._listing(reference.path)
        own: set[str] = set()
        missing = []
        for name in reference.names:
            if WILD in name and self._is_declared(reference):
                self._bounded(reference, name, listing, use)
                continue
            found = find(reference, name, self.place, listing, use)
            if not found and reference.kind == "playbook" and _COLLECTION_NAME.fullmatch(name):
                self._playbook(reference, name)
            elif not found:
                missing.append(name)
            for path in sorted(found):
                covering = self._covering(reference, path, edges)
                if path in self.unit.files:
                    own.add(path)
                elif reference.content:
                    self._elsewhere(reference, path, covering)
        # One of the names has to exist for first_found; every one has to otherwise.
        undeclared = [name for name in missing if not self._is_declared(reference, name)]
        if reference.kind == "first" and (
            len(missing) < len(reference.names) or len(undeclared) < len(missing)
        ):
            # Whether the controller has a file still changes what is found.
            undeclared = [name for name in undeclared if name.startswith(("/", "~"))]
        for name in undeclared:
            self._missing(reference, name, listing, use)
        return own

    def _covering(self, reference: Reference, path: str, edges: list[Edge]) -> list[Edge]:
        """The edges that give a file its reference reads."""
        covering = [edge for edge in edges if path in edge.paths]
        if not covering:
            self.problem(reference.where, f"reads {path}, which is not in its `edges`")
        # The target of the file alone makes a plain edge to it needless.
        own = any(edge.checked and not edge.context and edge.paths == {path} for edge in covering)
        for edge in covering:
            if edge.checked or not own:
                self.used[reference.path].add(edge)
            else:
                self.needless[reference.path].add(edge)
        return covering

    def _playbook(self, reference: Reference, name: str) -> None:
        """Check a playbook of a collection."""
        collection = ".".join(name.split(".")[:2])
        index = self.indexes.get(collection)
        self._use_collection(collection, reference.path)
        if not (index and name.removeprefix(f"{collection}.") in index.playbooks) and not (
            self._is_declared(reference, name)
        ):
            self.problem(
                reference.where,
                f"imports the playbook {name}, which no collection in its `edges` has",
            )

    def _missing(self, reference: Reference, name: str, listing: Listing, use: Use) -> None:
        key = _key(reference, name)
        if reference.kind != "jinja" and name.startswith(("/", "~")):
            self.problem(
                reference.where,
                f"{reference.text!r} reads {_shown(name)} from the controller's own disk. Declare"
                f" {self._spelled(key)!r} in `runtime_paths` if that is meant",
            )
            return
        hint = ""
        anchor, _ = split_anchor(name)
        if anchor and self.place.anchor(anchor) is None:
            hint = f". Nothing says where {anchor} is; give `anchors` its directory"
        elif self.place.base is None and not anchor:
            hint = ". A file beside the playbook is only found if `anchors` has the `playbook_dir`"
        self.problem(
            reference.where,
            f"{reference.text!r} names {_shown(name)}, which neither the target's files nor"
            f" this file's `edges` have where Ansible looks for it{hint}. If it is no source file,"
            f" declare {self._spelled(key)!r} in `runtime_paths`",
        )

    def _elsewhere(self, reference: Reference, path: str, edges: list[Edge]) -> None:
        """Check that somebody checks a file of another target as what it is read as.

        Something else in the same file may read it as text, by an edge of its own.
        """
        for edge in [edge for edge in edges if edge.checked] or edges:
            if not edge.checked:
                self.problem(
                    reference.where,
                    f"reads {path} as {noun(reference.content)}, but nothing checks what that"
                    " refers to. Add the file to `srcs`, or name the target of the rule that has it in its"
                    " own",
                )
                continue
            file = self.files.get(path)
            if file is None:
                self.problem(
                    reference.where,
                    f"reads {path} as {noun(reference.content)}, but {edge.label} takes it for"
                    " plain data. Move it to where that is plain, such as `templates`",
                )
                continue
            taken = content_of(path, edge.role, dict(edge.kinds)) or guess_content(
                path, edge.role, file
            )
            if is_unchecked(file, reference.content or "", taken):
                self.problem(
                    reference.where,
                    f"reads {path} as {noun(reference.content)}, but {edge.label} checks it as"
                    f" {noun(taken)}. Move it to where that is plain, or include it from its own"
                    " target",
                )

    def _bounded(self, reference: Reference, name: str, listing: Listing, use: Use) -> None:
        """Compare what `dynamic` lists with a name that is known in part."""
        paths = [path for edge in self.unit.dynamic.get(reference.key, []) for path in edge.paths]
        self.bounded[reference.key].update(
            path for path in paths if can_name(reference, name, path, self.place, listing, use)
        )
        self.partial.setdefault(reference.key, reference)

    def _dynamic(self) -> None:
        for key, reference in self.partial.items():
            if key in self.unbounded:
                continue
            for edge in self.unit.dynamic.get(key, []):
                for path in sorted(edge.paths - self.bounded[key]):
                    self.problem(
                        reference.where,
                        f"`dynamic` lists {path}, which {reference.text!r} can't name",
                    )

    # Roles and collections

    def _role(self, reference: Reference, edges: list[Edge], use: Use) -> None:
        assert reference.names is not None
        collections = use.collections if reference.collections is None else reference.collections
        for name in reference.names:
            entries, places = self._role_entries(name, edges, collections, reference.path)
            if entries is None:
                continue  # A fetched collection has it whole.
            if not any(entry.context for entry in entries):
                if self._is_declared(reference, name):
                    continue
                self.problem(
                    reference.where,
                    f"runs the role {name}, which is not in its `edges`. Ansible looks for it at"
                    f" {', '.join(places) or 'places that `roles_path` can name'}",
                )
                continue
            self.used[reference.path].update(entry for entry in entries if entry.context)
            wanted = dict(reference.sections)
            for section in ("tasks", "vars", "defaults", "handlers"):
                file = wanted.get(section)
                covering = [
                    entry
                    for entry in entries
                    if any(
                        _is_section_file(path, entry.role, section, file or "main")
                        for path in entry.paths
                    )
                ]
                self.used[reference.path].update(covering)
                if file and not covering:
                    self.problem(
                        reference.where,
                        f"runs {section}/{file} of the role {name}, which is not in its `edges`",
                    )

    def _role_entries(
        self, name: str, edges: list[Edge], collections: tuple[str, ...], path: str
    ) -> tuple[list[Edge] | None, list[str]]:
        """The edges to the role that Ansible takes for `name`, or where it would look.

        None instead of edges means that a fetched collection has the role.
        """
        entries = [edge for edge in edges if edge.role]
        full = bool(_COLLECTION_NAME.fullmatch(name))
        if full:
            candidates = [(".".join(name.split(".")[:2]), ".".join(name.split(".")[2:]))]
        else:
            candidates = [(collection, name) for collection in collections]
        for collection, short in candidates:
            if collection in _BUILTIN:
                continue
            directory = "/roles/" + short.replace(".", "/")
            found = [
                edge
                for edge in entries
                if edge.collection == collection and f"/{edge.role}".endswith(directory)
            ]
            if found:
                return found, []
            index = self.indexes.get(collection)
            if index and short in index.roles:
                self._use_collection(collection, path)
                return None, []
        if full:
            return [], [f"roles/{candidates[0][1]} in the collection {candidates[0][0]}"]
        if name.startswith(("/", "~")):
            return [], [name]
        places = self._role_places(name)
        for place in places:
            if found := [edge for edge in entries if edge.role == place]:
                return found, places
        # The launcher puts roles of other repositories on the search path.
        return [edge for edge in entries if edge.role_name == name], places

    def _role_places(self, name: str) -> list[str]:
        """Where Ansible looks for a role outside collections."""
        starts = [] if self.place.base is None else [join(self.place.base, "roles")]
        starts += self.unit.roles_path
        if self.unit.role is not None:
            starts.append(posixpath.dirname(self.unit.role))
        if self.place.base is not None:
            starts.append(self.place.base)
        return list(dict.fromkeys(join(start, name) for start in starts))

    def _collection(self, reference: Reference, edges: list[Edge]) -> None:
        covering = [edge for edge in edges if reference.text in edge.collections]
        self.used[reference.path].update(covering)
        if (
            not covering
            and reference.text != self.unit.collection
            and not self._is_declared(reference, reference.text)
        ):
            self.problem(
                reference.where,
                f"uses the collection {reference.text}, which is not in its `edges`",
            )

    def _stale(self, read: set[str]) -> None:
        """Report what nothing needs.

        A target that only copies a file, say, can't tell what another one that
        includes it needs. The target of the whole rule can.
        """
        is_whole = self.unit.covered >= set(self.unit.files)
        for path, edges in self.unit.edges.items():
            if not is_whole and path not in read:
                continue
            for edge in edges:
                if edge in self.used[path]:
                    continue
                reason = "nothing refers to"
                if edge in self.needless[path]:
                    reason = "another edge already has the file of"
                self.problem(path, f"{reason} {edge.label!r}; remove it from `edges`")
        for name in ("dynamic", "runtime_paths", "caller_supplied"):
            for key in sorted(set(getattr(self.unit, name)) - self.declared):
                if not is_whole and key.partition("::")[0] not in read:
                    continue
                self.problem(
                    key.partition("::")[0],
                    f"nothing needs {self._spelled(key)!r}; remove it from `{name}`",
                )


def noun(content: str | None) -> str:
    return {"vars": "variables", "template": "a template", None: "plain data"}.get(
        content, str(content)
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


def section_files(role: str, section: str, stem: str, listing: Listing) -> list[str]:
    """The files that Ansible takes for a name such as that of `tasks_from`."""
    base = join(role, f"{section}/{stem}")
    for extension in ("", *EXTENSIONS):
        if base + extension in listing.files:
            return [base + extension]
    return listing.below(base)


def _is_section_file(path: str, role: str | None, section: str, stem: str) -> bool:
    assert role is not None
    base = posixpath.normpath(posixpath.join(role, section, stem))
    return path == base or path.startswith(base + "/") or path in {base + e for e in EXTENSIONS}
