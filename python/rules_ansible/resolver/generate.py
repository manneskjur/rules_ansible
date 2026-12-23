"""Works out the `edges` that content needs, for the Gazelle extension.

It answers one JSON request on each line of its input, and reads the files of the
repository as it needs them. The rules of the search are those of the check.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import posixpath
import re
import sys
import traceback
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rules_ansible.resolver import classify, paths, routing
from rules_ansible.resolver.check import (
    _BUILTIN,
    _COLLECTION_NAME,
    Checker,
    Edge,
    Unit,
    _key,
    _shown,
    guess_content,
    section_files,
)
from rules_ansible.resolver.expressions import WILD
from rules_ansible.resolver.extract import Extract, File, describe, extract, extract_as
from rules_ansible.resolver.index import Index
from rules_ansible.resolver.index import describe as describe_collection
from rules_ansible.resolver.paths import Listing, Place, Use, join, split_anchor
from rules_ansible.resolver.references import Reference

BUILD_FILES = ("BUILD", "BUILD.bazel")
#: What no reference means, though a pattern or a directory would take it in.
_SKIPPED = {".git", "__pycache__"}
#: Modules that start a program, mostly on the controller if a path of the repository is in it.
_COMMANDS = {"command", "expect", "shell"}
#: The top-level packages that every controller has.
_CONTROLLER = {
    "ansible",
    "ansible_collections",
    "cryptography",
    "jinja2",
    "markupsafe",
    "packaging",
    "resolvelib",
    "yaml",
}


class Disk(Listing):
    """The files of the repository, read one directory at a time."""

    def __init__(self, root: str, ignored: tuple[str, ...] = ()):
        self.root = root
        self.ignored = frozenset(ignored)
        self.files = _Exists(self)
        self._entries: dict[str, tuple[list[str], list[str]]] = {}
        self._below: dict[str, list[str]] = {}

    def entries(self, directory: str) -> tuple[list[str], list[str]]:
        """The names of the files and directories in a directory."""
        if directory not in self._entries:
            self._entries[directory] = self._read(directory)
        return self._entries[directory]

    def _read(self, directory: str) -> tuple[list[str], list[str]]:
        if directory.startswith(("..", "/")):
            return [], []
        # A look in the parent first: some file systems don't mind the case of names.
        if directory:
            parent, _, name = directory.rpartition("/")
            if name not in self.entries(parent)[1]:
                return [], []
        files, directories = [], []
        here = os.path.join(self.root, directory)
        for entry in os.scandir(here):
            if entry.name in _SKIPPED or join(directory, entry.name) in self.ignored:
                continue
            if not entry.is_dir():
                if entry.name not in BUILD_FILES and entry.is_file():
                    files.append(entry.name)
            elif not entry.is_symlink():
                directories.append(entry.name)
            elif not (directory == "" and entry.name.startswith("bazel-")):
                # A link to a directory that holds it would never end.
                target = os.path.realpath(entry.path)
                if os.path.commonpath([target, os.path.realpath(here)]) != target:
                    directories.append(entry.name)
        return sorted(files), sorted(directories)

    def is_directory(self, path: str) -> bool:
        return not path or bool(self.below(path)) and path not in self.files

    def directories_below(self, path: str) -> list[str]:
        directories = {posixpath.dirname(file) for file in self.below(path)}
        found = set()
        for directory in directories:
            while directory.startswith(path) and directory not in found:
                found.add(directory)
                directory = posixpath.dirname(directory)
        return sorted(one for one in found if one == path or one.startswith(f"{path}/"))

    def below(self, path: str) -> list[str]:
        if path in self.files:
            return [path]
        if path not in self._below:
            files, directories = self.entries(path)
            found = [join(path, name) for name in files]
            for name in directories:
                found += self.below(join(path, name))
            self._below[path] = sorted(found)
        return self._below[path]

    def matching(self, pattern: str) -> list[str]:
        *parents, last = pattern.split("/")
        starts = [""]
        for part in parents:
            starts = [
                join(start, name)
                for start in starts
                for name in ([part] if WILD not in part else self.entries(start)[1])
                if WILD not in part or _matches(part, name)
            ]
        return sorted(
            join(start, name)
            for start in starts
            for name in self.entries(start)[0]
            if _matches(last, name)
        )


class _Exists:
    def __init__(self, disk: Disk):
        self.disk = disk

    def __contains__(self, path: str) -> bool:
        directory, _, name = path.rpartition("/")
        return bool(name) and name in self.disk.entries(directory)[0]


def _matches(pattern: str, name: str) -> bool:
    return bool(re.fullmatch(paths._regex(pattern), name, re.DOTALL))


class _Lazy:
    """A file whose references are extracted for the kinds of content it is read as."""

    def __init__(self, path: str, text: str, anchors: tuple[str, ...]):
        self.path = path
        self.text = text
        self.anchors = list(anchors)
        self.extracts: dict[str, Extract] = {}

    def read_as(self, content: str) -> Extract:
        if content not in self.extracts:
            self.extracts[content] = extract_as(content, self.path, self.text, self.anchors)
        return self.extracts[content]

    @functools.cached_property
    def _description(self) -> tuple[str | None, tuple[str, ...]]:
        return describe(self.path, self.text)

    @property
    def looks_like(self) -> str | None:
        return self._description[0]

    @property
    def collections(self) -> tuple[str, ...]:
        return self._description[1]


class Contents(dict[str, File | _Lazy]):
    """The references of the repository's files, extracted when needed."""

    def __init__(self, disk: Disk, anchors: tuple[str, ...]):
        super().__init__()
        self.disk = disk
        self.anchors = anchors

    def __missing__(self, path: str) -> File | _Lazy:
        if path not in self.disk.files:
            raise KeyError(path)
        data = Path(self.disk.root, path).read_bytes()
        try:
            self[path] = _Lazy(path, data.decode("utf-8"), self.anchors)
        except UnicodeDecodeError:
            self[path] = extract(path, data, list(self.anchors))
        return self[path]

    def get(self, path: str, default: Any = None) -> Any:
        try:
            return self[path]
        except KeyError:
            return default


@dataclass(frozen=True)
class _Recorded(Place):
    """A place that notes which anchors the content uses."""

    used: set[str] = field(default_factory=set, compare=False)

    def anchor(self, name: str) -> str | None:
        found = super().anchor(name)
        if found is not None and name != "role_path":
            self.used.add(name)
        return found


class Generator(Checker):
    """Collects what the check would ask for instead of comparing it with `edges`."""

    def __init__(self, unit: Unit, disk: Disk, files: Contents, indexes: dict[str, Index]):
        super().__init__(unit, files, indexes)
        self.disk = disk
        self.place = _Recorded(self.place.role, self.place.base, self.place.anchors)
        self.needs: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.found: list[dict[str, Any]] = []
        self.roles_path: list[str] = []
        #: Python files that a command names.
        self.programs: set[str] = set()
        self._level = "error"

    def generate(self) -> dict[str, Any]:
        read = self._follow(self._placed())
        # Each file has a target, which is checked by itself if nothing includes it.
        guessed = {
            path: kind
            for path in sorted(self.unit.covered - read)
            if (file := self.files.get(path))
            and (kind := guess_content(path, self.unit.role, file))
        }
        self._follow(guessed)
        return {
            "needs": {
                path: [needs[key] for key in sorted(needs)]
                for path, needs in sorted(self.needs.items())
            },
            "problems": self.found,
            "anchors": sorted(self.place.used),
            "roles_path": self.roles_path,
            "programs": sorted(self.programs),
        }

    def problem(self, where: str, message: str, **details: Any) -> None:
        found = {"level": self._level, "where": where, "message": message, **details}
        if found not in self.found:
            self.found.append(found)

    def _need(self, path: str, kind: str, name: str, **details: Any) -> None:
        self.needs[path][f"{kind} {name} {json.dumps(details, sort_keys=True)}"] = {
            kind: name,
            **details,
        }

    def _listing(self, path: str) -> Listing:
        return self.disk

    def _covering(self, reference: Reference, path: str, edges: list[Edge]) -> list[Edge]:
        details: dict[str, Any] = {}
        if reference.content:
            details["content"] = reference.content
            read = self.files[path].read_as(reference.content)
            if read.references or read.error:
                # Some target has to check that, so a plain file won't do.
                details["refers"] = True
        self._need(reference.path, "file", path, **details)
        role, base = self.unit.role, self.place.base
        is_beside_playbook = base is not None and _is_below(path, base)
        is_outside_role = role is not None and not _is_below(path, role)
        # An anchor in the name is noted where it is resolved.
        is_anchored = any(split_anchor(name)[0] for name in reference.names or ())
        if is_outside_role and is_beside_playbook and not is_anchored:
            self.place.used.add("playbook_dir")
        if path.endswith(".py") and (
            (reference.action or "").rpartition(".")[2] in _COMMANDS
            or "ansible_playbook_python" in reference.text
        ):
            self.programs.add(path)
        return []

    def _elsewhere(self, reference: Reference, path: str, edges: list[Edge]) -> None:
        pass  # The check of the target says so.

    def _undecided(self, reference: Reference) -> None:
        self._level = "undeclared"
        super()._undecided(reference)
        self._level = "error"

    def _missing(self, reference: Reference, name: str, listing: Listing, use: Use) -> None:
        candidates = [
            path
            for order in paths.searches(reference, name, self.place, listing, use)
            for path in order
        ]
        anchor, _ = split_anchor(name)
        is_literal = WILD not in name and not name.startswith(("/", "~"))
        if anchor and self.place.anchor(anchor) is None:
            self._level = "undeclared"
            self.problem(
                reference.where,
                f"{reference.text!r} names {_shown(name)}, and nothing says where {anchor} is. Add"
                f" `# gazelle:ansible_anchor {anchor} <directory>` to a BUILD file",
            )
        else:
            self._level = "error" if is_literal else "undeclared"
            what = f"{reference.text!r} names {_shown(name)}"
            advice = f"If it is no source file, declare {self._spelled(_key(reference, name))!r}"
            self.problem(
                reference.where,
                f"{what}, which doesn't exist where Ansible looks for it. {advice} in"
                " `runtime_paths`, or in `caller_supplied` if the caller has it"
                if is_literal
                else f"{what}, which no file of the repository is. {advice} in `runtime_paths`",
                candidates=[path for path in dict.fromkeys(candidates) if WILD not in path],
                path=reference.path,
            )
        self._level = "error"

    def _module(self, reference: Reference, use: Use) -> list[Reference]:
        self._level = "undeclared"
        found = super()._module(reference, use)
        self._level = "error"
        return found

    def _module_name(
        self, name: str, collections: tuple[str, ...], reference: Reference
    ) -> tuple[str | None, str]:
        full, reason = super()._module_name(name, collections, reference)
        others = [one for one in collections if one not in _BUILTIN and one not in self.indexes]
        if full is None and "." not in name and others:
            if len(others) == 1:
                return self._collection_module(f"{others[0]}.{name}", reference)
            reason = f"it may be in any of {', '.join(others)}, so use its full name"
        return full, reason

    def _collection(self, reference: Reference, edges: list[Edge]) -> None:
        name = reference.text
        if name != self.unit.collection and not self._is_declared(reference, name):
            self._need(reference.path, "collection", name)

    def _playbook(self, reference: Reference, name: str) -> None:
        if not self._is_declared(reference, name):
            self._need(reference.path, "collection", ".".join(name.split(".")[:2]))

    def _role(self, reference: Reference, edges: list[Edge], use: Use) -> None:
        collections = use.collections if reference.collections is None else reference.collections
        for name in reference.names or ():
            if self._is_declared(reference, name):
                continue
            sections = dict(reference.sections)
            details: dict[str, Any] = {"sections": sections, "where": reference.where}
            if _COLLECTION_NAME.fullmatch(name):
                self._need(reference.path, "role", name, names=[name], **details)
                continue
            places = [name] if name.startswith(("/", "~")) else self._role_places(name)
            found = next((place for place in places if self.disk.is_directory(place)), None)
            if found is None:
                others = [f"{one}.{name}" for one in collections if one not in _BUILTIN]
                details["declare"] = self._spelled(_key(reference, name))
                self._need(
                    reference.path, "role", name, names=[name, *others], places=places, **details
                )
                continue
            self._need(reference.path, "role", name, directory=found, **details)
            self._note_place(name, found)

    def _note_place(self, name: str, found: str) -> None:
        """Note how the role was found, if the check has to be told."""
        role, base = self.unit.role, self.place.base
        if role is None or found == join(posixpath.dirname(role), name):
            if role is not None or base is None:
                return
            if found in (join(base, f"roles/{name}"), join(base, name)):
                return
        for start in self.unit.roles_path:
            if found == join(start, name):
                if start not in self.roles_path:
                    self.roles_path.append(start)
                return
        self.place.used.add("playbook_dir")


def _is_below(path: str, directory: str) -> bool:
    return not directory or path.startswith(f"{directory}/")


def imports(path: str, source: bytes) -> dict[str, Any]:
    """The modules that a Python file imports, and whether it can do without each.

    A comment `# gazelle:ignore a,b` settles modules that are only on the target, as it
    does for the Python extension.
    """
    ignored = {
        name.strip()
        for listed in re.findall(rb"(?m)^\s*#\s*gazelle:ignore\s+(.+?)\s*$", source)
        for name in listed.decode("utf-8", "replace").split(",")
    }
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as error:
        return {"error": str(error)}
    found: dict[str, bool] = {}

    def add(name: str, optional: bool) -> None:
        top = name.partition(".")[0]
        parents = {name[: match.start()] for match in re.finditer(r"\.|$", name)}
        if not (top in sys.stdlib_module_names or top in _CONTROLLER or parents & ignored):
            found[name] = found.get(name, True) and optional

    def visit(node: ast.AST, optional: bool) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name, optional)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                add(node.module if alias.name == "*" else f"{node.module}.{alias.name}", optional)
        elif isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for child in node.orelse:
                visit(child, optional)
        elif isinstance(node, ast.Try):
            caught = any(
                handler.type is None
                or "Error" in (text := ast.unparse(handler.type))
                and any(name in text for name in ("ImportError", "ModuleNotFoundError"))
                for handler in node.handlers
            )
            for child in node.body:
                visit(child, optional or caught)
            for child in [*node.handlers, *node.orelse, *node.finalbody]:
                visit(child, optional)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, optional)

    visit(tree, False)
    return {"imports": [{"name": name, "optional": found[name]} for name in sorted(found)]}


class Server:
    def __init__(self, root: str, ignored: tuple[str, ...]):
        self.disk = Disk(root, ignored)
        self.contents: dict[tuple[str, ...], Contents] = {}

    def directory(self, request: dict[str, Any]) -> dict[str, Any]:
        """What a directory is, and what the files in it are."""
        path = request["path"]
        files, _ = self.disk.entries(path)
        playbooks, others = classify.playbooks(self.disk.root, path, files)
        found: dict[str, Any] = {
            "playbooks": playbooks,
            "others": others,
            "role": classify.is_role(path, self.disk),
            "inventory": classify.inventory_files(files),
            "hosts": classify.host_lists(files),
        }
        if "ansible.cfg" in files:
            found["config"] = classify.configuration(self.disk.root, path)
        if "galaxy.yml" in files:
            found["galaxy"] = classify.galaxy(self.disk.root, path)
        return found

    def section(self, request: dict[str, Any]) -> dict[str, Any]:
        """The files of a role that a name such as that of `tasks_from` stands for."""
        found = section_files(request["role"], request["section"], request["name"], self.disk)
        return {"files": found}

    def analyze(self, request: dict[str, Any]) -> dict[str, Any]:
        request = {"edges": {}, "covered": request["files"], **request}
        request["kinds"] = classify.kinds(
            request["rule"], request["package"], request["files"], request.get("vars", [])
        )
        request["dynamic"] = {key: [] for key in request.get("dynamic", ())}
        unit = Unit.load(request)
        anchors = tuple(sorted(unit.anchors))
        if anchors not in self.contents:
            self.contents[anchors] = Contents(self.disk, anchors)
        indexes = {}
        for name, directory in request.get("collections", {}).items():
            prefix = f"{directory}/" if directory else ""
            files = [file.removeprefix(prefix) for file in self.disk.below(directory)]
            runtime = Path(self.disk.root, directory, "meta/runtime.yml")
            text = runtime.read_text(encoding="utf-8") if runtime.is_file() else ""
            data = describe_collection(name, files, text)
            indexes[name] = Index(
                **{k: frozenset(v) if isinstance(v, list) else v for k, v in data.items()}
            )
        return Generator(unit, self.disk, self.contents[anchors], indexes).generate()

    def imports(self, request: dict[str, Any]) -> dict[str, Any]:
        return {
            path: imports(path, Path(self.disk.root, path).read_bytes())
            for path in request["files"]
        }


def main() -> None:
    # Text that Windows would otherwise write in its own encoding and line ends.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    server: Server | None = None
    for line in sys.stdin:
        request = json.loads(line)
        try:
            if server is None:
                server = Server(request["root"], tuple(request.get("ignored", ())))
                answer: dict[str, Any] = {"plugins": routing.plugin_directories()}
            else:
                answer = getattr(server, request.pop("command"))(request)
        except Exception:  # noqa: BLE001 - The other side shows it.
            answer = {"failure": traceback.format_exc()}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
