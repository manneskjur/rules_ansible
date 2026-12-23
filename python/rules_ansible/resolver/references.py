"""Lists what one file of Ansible content refers to."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import jinja2
from jinja2 import nodes

from rules_ansible.resolver import expressions
from rules_ansible.resolver.documents import (
    ContentError,
    Mapping,
    Opaque,
    is_vault,
    load,
    split_arguments,
)
from rules_ansible.resolver.expressions import ANCHOR, UNKNOWN, WILD, Scope, alternatives, evaluate

#: A path that a lookup already found, so using it reads nothing more.
FOUND = "\x02"

TASK_KEYWORDS = frozenset(
    [
        "action",
        "any_errors_fatal",
        "args",
        "async",
        "become",
        "become_exe",
        "become_flags",
        "become_method",
        "become_user",
        "changed_when",
        "check_mode",
        "collections",
        "connection",
        "debugger",
        "delay",
        "delegate_facts",
        "delegate_to",
        "diff",
        "environment",
        "failed_when",
        "ignore_errors",
        "ignore_unreachable",
        "listen",
        "local_action",
        "loop",
        "loop_control",
        "module_defaults",
        "name",
        "no_log",
        "notify",
        "poll",
        "port",
        "register",
        "remote_user",
        "retries",
        "run_once",
        "static",
        "tags",
        "throttle",
        "timeout",
        "until",
        "vars",
        "vars_files",
        "when",
    ]
)
CONDITIONS = frozenset({"when", "until", "changed_when", "failed_when", "that", "break_when"})
BLOCKS = ("block", "rescue", "always")


@dataclass(frozen=True)
class Source:
    """Where a module names the controller's file it reads."""

    options: tuple[str, ...]
    folder: str = "files"
    #: What the file holds, if it can itself refer to files.
    content: str | None = None
    #: Its default for `remote_src`.
    remote: bool = False


MODULES = {
    "ansible.builtin.assemble": Source(("src",), remote=True),
    "ansible.builtin.copy": Source(("src",)),
    "ansible.builtin.include_vars": Source(("file", "dir"), "vars", "vars"),
    "ansible.builtin.script": Source(("cmd",)),
    "ansible.builtin.template": Source(("src",), "templates", "template"),
    "ansible.builtin.unarchive": Source(("src",)),
    "ansible.posix.patch": Source(("src",)),
    "ansible.windows.win_copy": Source(("src",)),
    "ansible.windows.win_powershell": Source(("path",)),
    "ansible.windows.win_template": Source(("src",), "templates", "template"),
}
#: Lookups that read a file, and the folder they look in.
LOOKUPS = {
    "csvfile": "files",
    "file": "files",
    "fileglob": "files",
    "first_found": "files",
    "ini": "files",
    "template": "templates",
    "unvault": "files",
}


@dataclass(frozen=True)
class Reference:
    """One mention of a file, a role or a collection."""

    path: str
    line: int
    #: tasks, handlers, role, playbook, file, glob, first or collection
    kind: str
    #: The reference as it is written, which also names it in a declaration.
    text: str
    #: What it can name, with WILD and anchors; None if the source doesn't decide.
    names: tuple[str, ...] | None
    #: The role folder it is searched for in.
    folder: str = "files"
    content: str | None = None
    #: Whether it is an import, which Ansible searches for in another order.
    static: bool = False
    #: For a role: (section, file) of each `<section>_from`.
    sections: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        return f"{self.path}::{self.text}"

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}"


def is_bounded(name: str) -> bool:
    """Whether a name with unknown parts is specific enough to list what it matches.

    `inspect-{{ x }}.yml` and `os/{{ x }}.yml` are; `{{ x }}.yml` would match
    everything, and `{{ x }}/main.yml` may be anywhere.
    """
    if WILD not in name:
        return True
    rest = re.sub(f"^{ANCHOR}[^{ANCHOR}]*{ANCHOR}/*", "", name).removeprefix("./")
    if rest.partition("/")[0] == WILD:
        return False
    for folder in ("tasks/", "handlers/", "templates/", "files/", "vars/", "defaults/"):
        rest = rest.removeprefix(folder)
    stem = re.sub(r"\.[A-Za-z0-9]+(\.j2)?$", "", rest)
    return bool(re.search(r"[A-Za-z0-9]", stem.replace(WILD, "")))


def is_host_path(name: str) -> bool:
    """Whether a name is outside the sources: absolute, in a home directory, or a URL."""
    return name.startswith(("/", "~")) or bool(re.match(r"[a-z][a-z0-9+.-]*://", name))


#: An anchor joined to a path, up to where a command line or a sentence ends the path.
_ANCHORED = re.compile(f"{ANCHOR}[^{ANCHOR}]*{ANCHOR}/[^\\s'\"`;|&()<>,=:]*")
_SEPARATORS = re.compile("([\\s'\"`;|&()<>,=:]+)")
_SHELL_VARIABLE = re.compile(r"\$(\w+|\{[^}]*\})")


def anchored_paths(value: Any) -> list[str]:
    """The paths below an anchor that a text mentions. An anchor alone is none."""
    if not isinstance(value, str):
        return []
    found = []
    for path in _ANCHORED.findall(value):
        path = _SHELL_VARIABLE.sub(WILD, path)
        path = re.sub(r"(?<=\w)\.$", "", path)  # The end of a sentence.
        parts = path.rpartition(ANCHOR)[2].split("/")
        if any(part not in ("", ".", "..") for part in parts):
            found.append(path)
    return found


@dataclass
class _Context:
    scope: Scope
    line: int
    folder: str = "files"
    content: str | None = None
    #: The loop's variable, if its values are known.
    loop: str | None = None


class Extractor:
    """Collects the references of one file."""

    def __init__(self, path: str, anchors: Iterable[str] = ()):
        self.path = path
        self.anchors = frozenset(anchors) | {"role_path", "playbook_dir"}
        self.references: list[Reference] = []
        #: What a module, an include or a role names, which needs no second reference.
        self._named: set[str] = set()
        self._anchored: list[tuple[str, Reference]] = []

    def extract(self, kind: str, text: str) -> list[Reference]:
        """The references of a file whose content is of `kind`."""
        if is_vault(text):
            return []
        scope = Scope(anchors=self.anchors)
        if kind == "template":
            self._template(text, scope)
        else:
            data = load(text, self.path)
            if kind in ("tasks", "handlers"):
                self._tasks(data, kind, scope)
            elif kind == "playbook":
                for play in data if isinstance(data, list) else []:
                    self._play(play, scope)
            elif kind == "meta":
                self._meta(data, scope)
            else:
                self._scan(data, _Context(scope, 1))
        known = {(r.line, name) for r in self.references for name in r.names or ()}
        for source, reference in self._anchored:
            is_named = not self._named.isdisjoint((_spelling(source), _spelling(reference.text)))
            if reference.names and known.issuperset((reference.line, n) for n in reference.names):
                is_named = True
            if not is_named:
                self.references.append(reference)
        return list(dict.fromkeys(self.references))

    # Files

    def _template(self, text: str, scope: Scope) -> None:
        environment, text = expressions.template_environment(text)
        tree = self._parse(environment.parse, text, 1)
        self._lookups(tree, _Context(scope, 0))
        self._anchors(tree, _Context(scope, 0))
        for node in tree.find_all((nodes.Include, nodes.Extends, nodes.Import, nodes.FromImport)):
            values = []
            for value in evaluate(node.template, scope):
                values += value if isinstance(value, list) else [value]
            self._named.add(_spelling(unparse(node.template)))
            self._add(node.lineno, "file", unparse(node.template), values, "templates", "template")

    def _meta(self, data: Any, scope: Scope) -> None:
        for item in (data.get("dependencies") or []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and not (item.get("role") or item.get("name")):
                continue  # Requirements to install, not a role to run.
            self._role(item, scope, _line(item, _line(data)))

    def _play(self, play: Any, scope: Scope) -> None:
        if not isinstance(play, dict):
            return
        line = _line(play)
        for name, value in play.items():
            if _short(name) == "import_playbook":
                self._include("playbook", value, scope, _line_of(play, name))
                return
        for item in _listed(play.get("vars_files")):
            for choice in _listed(item):
                kind = "first" if isinstance(item, list) else "file"
                self._path(kind, choice, scope, _line_of(play, "vars_files"), "vars", "vars")
        for item in _listed(play.get("roles")):
            self._role(item, scope, _line(item, _line_of(play, "roles")))
            if isinstance(item, dict):
                self._scan(item, _Context(scope, _line(item, line)))
        for section in ("pre_tasks", "tasks", "post_tasks"):
            self._tasks(play.get(section), "tasks", scope)
        self._tasks(play.get("handlers"), "handlers", scope)
        rest = {
            key: value
            for key, value in play.items()
            if key not in ("roles", "pre_tasks", "tasks", "post_tasks", "handlers", "vars_files")
        }
        self._scan(rest, _Context(scope, line))

    # Tasks

    def _tasks(self, tasks: Any, section: str, scope: Scope) -> None:
        if tasks is None:
            return
        if not isinstance(tasks, list):
            raise ContentError(f"{self.path}:1: expected a list of tasks")
        for task in tasks:
            if not isinstance(task, dict):
                raise ContentError(f"{self.path}:1: expected a task, not {task!r}")
            self._task(task, section, scope)

    def _task(self, task: dict, section: str, scope: Scope) -> None:
        line = _line(task)
        scope = self._with_variables(task.get("vars"), scope)
        if "block" in task:
            for part in BLOCKS:
                self._tasks(task.get(part), section, scope)
            rest = {key: value for key, value in task.items() if key not in BLOCKS}
            self._scan(rest, _Context(scope, line))
            return
        name, arguments, action_line = self._action(task)
        full = _full(name)
        context = _Context(scope, line)
        if source := MODULES.get(full):
            context = _Context(scope, line, source.folder, source.content)
        elif _short(full) in ("include_tasks", "import_tasks"):
            context = _Context(scope, line, "files", section)
        looped = self._with_loop(task, scope, context)
        loop = next(
            (
                name
                for name, values in looped.variables.items()
                if values is not scope.variables.get(name)
            ),
            None,
        )
        inner = _Context(looped, line, context.folder, context.content, loop)
        self._scan(task, inner)
        if full.count(".") >= 2:
            self._collection(full, action_line)
        for collection in _listed(task.get("collections")):
            if isinstance(collection, str):
                self._collection(collection + ".", action_line)
        short = _short(full)
        if short in ("include_tasks", "import_tasks"):
            free, options = _arguments(arguments, ("file",))
            static = short == "import_tasks"
            self._include(section, options.get("file", free), inner.scope, action_line, static)
        elif short in ("include_role", "import_role"):
            _, options = _arguments(arguments, ())
            self._role(options, inner.scope, action_line)
        elif source:
            self._module(source, arguments, inner, action_line)

    def _action(self, task: dict) -> tuple[str, Any, int]:
        for key, value in task.items():
            if key in ("action", "local_action"):
                if isinstance(value, dict):
                    options = {k: v for k, v in value.items() if k != "module"}
                    return str(value.get("module", "")), options, _line_of(task, key)
                name, _, rest = str(value).partition(" ")
                return name, rest, _line_of(task, key)
        for key, arguments in task.items():
            if key not in TASK_KEYWORDS and not str(key).startswith("with_"):
                extra = task.get("args")
                if isinstance(extra, dict):
                    if isinstance(arguments, dict):
                        arguments = {**extra, **arguments}
                    elif isinstance(arguments, str):
                        free, options = split_arguments(arguments)
                        arguments = {**extra, **options, "": free}
                return str(key), arguments, _line_of(task, key)
        raise ContentError(f"{self.path}:{_line(task)}: a task without an action")

    def _module(self, source: Source, arguments: Any, context: _Context, line: int) -> None:
        free, options = _arguments(arguments, source.options)
        remote = options.get("remote_src", source.remote)
        for option in source.options:
            if option in options:
                value = options[option]
                break
        else:
            if not free:
                return
            value = free
        if source.options == ("cmd",) and isinstance(value, str):
            # The program comes first; its arguments follow.
            value = re.match(r"\s*((?:{{.*?}}|\S)*)", value)[1]
        scopes = [context.scope]
        if context.loop:
            # What an item says of `remote_src` holds for its own path only.
            items = context.scope.variables[context.loop]
            scopes = [context.scope.binding({context.loop: [item]}) for item in items]
        found = []
        for scope in scopes:
            if not all(map(_is_true, alternatives(remote, scope))):
                found += self._evaluated(value, scope)
        if found:
            self._named.add(_spelling(value))
            self._add(line, "file", str(value), found, source.folder, source.content)

    def _role(self, item: Any, scope: Scope, line: int) -> None:
        options = {"name": item} if isinstance(item, str) else dict(item or {})
        name = options.get("name", options.get("role"))
        if name is None:
            raise ContentError(f"{self.path}:{line}: a role without a name")
        self._named.add(_spelling(name))
        names, unknown = self._names(name, scope)
        choices: list[tuple[tuple[str, str], ...]] = [()]
        text = str(name)
        for section in ("tasks", "vars", "defaults", "handlers"):
            if (value := options.get(f"{section}_from")) is None:
                continue
            text += f" {section}_from={value}"
            values, unsure = self._names(value, scope)
            unknown |= unsure
            choices = [(*choice, (section, v)) for choice in choices for v in values]
        if unknown:
            self.references.append(Reference(self.path, line, "role", text, None))
        for one in names:
            for choice in choices:
                self.references.append(
                    Reference(self.path, line, "role", text, (one,), sections=choice)
                )
            if one.count(".") == 2:
                self._collection(one, line)

    # Paths

    def _include(
        self, kind: str, value: Any, scope: Scope, line: int, static: bool = False
    ) -> None:
        if value in (None, ""):
            raise ContentError(f"{self.path}:{line}: an include without a file")
        self._named.add(_spelling(value))
        self._add(line, kind, str(value), self._evaluated(value, scope), kind, kind, static)

    def _path(
        self, kind: str, value: Any, scope: Scope, line: int, folder: str, content: str | None
    ) -> None:
        self._named.add(_spelling(value))
        self._add(line, kind, str(value), self._evaluated(value, scope), folder, content)

    def _names(self, value: Any, scope: Scope) -> tuple[list[str], bool]:
        """The names the source decides, and whether there may be others."""
        found = alternatives(value, scope)
        names = [n for n in found if isinstance(n, str) and WILD not in n and ANCHOR not in n]
        return names, len(names) < len(found)

    def _add(
        self,
        line: int,
        kind: str,
        text: str,
        values: list[Any],
        folder: str,
        content: str | None,
        static: bool = False,
    ) -> None:
        """Add what `values` name. Names that the run decides become a reference of their
        own, so that declaring it leaves the others checked.
        """
        for names in _split(values):
            self.references.append(
                Reference(self.path, line, kind, text, names, folder, content, static)
            )

    def _collection(self, name: str, line: int) -> None:
        namespace, collection = name.split(".")[:2]
        if namespace == "ansible" and collection in ("builtin", "legacy"):
            return
        text = f"{namespace}.{collection}"
        self.references.append(Reference(self.path, line, "collection", text, (text,)))

    # Variables

    def _with_variables(self, variables: Any, scope: Scope) -> Scope:
        if not isinstance(variables, dict):
            return scope
        # They may use each other and outer ones; a name's own value ends a cycle.
        return scope.binding({str(name): [value] for name, value in variables.items()})

    def _with_loop(self, task: dict, scope: Scope, context: _Context) -> Scope:
        control = task.get("loop_control") or {}
        variable = str(control.get("loop_var", "item")) if isinstance(control, dict) else "item"
        for key, value in task.items():
            if key != "loop" and not str(key).startswith("with_"):
                continue
            style = "items" if key == "loop" else _short(str(key).removeprefix("with_"))
            line = _line_of(task, key)
            if style in LOOKUPS:
                self._lookup(
                    style,
                    [value],
                    {},
                    _Context(scope, line, context.folder, context.content),
                    str(value),
                )
                return scope.binding({variable: [FOUND]})
            if style not in ("items", "list", "flattened", "random_choice", "indexed_items"):
                return scope.binding({variable: [UNKNOWN]})
            items: list[Any] = []
            for alternative in self._evaluated(value, scope):
                if not isinstance(alternative, list):
                    items.append(FOUND if alternative == FOUND else UNKNOWN)
                    continue
                for item in alternative:
                    values = self._evaluated(item, scope)
                    for one in values:
                        flat = key != "loop" and isinstance(one, list)
                        items += one if flat else [one]
            if style == "indexed_items":
                items = [[UNKNOWN, item] for item in items]
            return scope.binding({variable: items or [UNKNOWN]})
        return scope

    def _evaluated(self, value: Any, scope: Scope) -> list[Any]:
        """Alternatives, where a value that is itself a lookup counts as found."""
        if isinstance(value, str) and "{{" in value and not isinstance(value, Opaque):
            body = expressions.parse(value).body
            if len(body) == 1 and isinstance(body[0], nodes.Output) and len(body[0].nodes) == 1:
                node = body[0].nodes[0]
                while isinstance(node, nodes.Filter) and node.node is not None:
                    node = node.node
                if _lookup_name(node) in ("fileglob", "first_found"):
                    return [FOUND]
        return alternatives(value, scope)

    # Expressions

    def _scan(self, value: Any, context: _Context, key: str = "") -> None:
        """Find the lookups, and the collections' filters and tests, in every string below `value`."""
        if isinstance(value, dict):
            line = _line(value, context.line)
            for name, member in value.items():
                inner = _Context(
                    context.scope, _line_of(value, name, line), context.folder, context.content
                )
                self._scan(member, inner, str(name))
        elif isinstance(value, list):
            for member in value:
                self._scan(member, context, key)
        elif isinstance(value, str) and not isinstance(value, Opaque):
            if key in CONDITIONS and "{{" not in value and "{%" not in value:
                value = "{{ " + value + " }}"
                parse = expressions.ENVIRONMENT.parse
            elif "{{" in value or "{%" in value:
                parse = expressions.parse
            else:
                return
            tree = self._parse(parse, value, context.line)
            self._lookups(tree, context, whole=True)
            self._anchors(tree, context, value)

    def _parse(
        self, parse: Callable[[str], nodes.Template], text: str, line: int
    ) -> nodes.Template:
        try:
            return parse(text)
        except jinja2.TemplateSyntaxError as error:
            raise ContentError(f"{self.path}:{line + error.lineno - 1}: {error.message}") from error

    def _lookups(self, tree: nodes.Node, context: _Context, whole: bool = False) -> None:
        scope = _loops(tree, context.scope)
        for node in tree.find_all((nodes.Call, nodes.Filter, nodes.Test)):
            line = context.line if whole else node.lineno
            if isinstance(node, nodes.Call):
                name = _lookup_name(node, plain=False)
                if name is None:
                    continue
                if name.count(".") >= 2:
                    self._collection(name, line)
                short = _short(name)
                if short in LOOKUPS:
                    options = {
                        option.key: values[0]
                        for option in node.kwargs
                        if len(values := evaluate(option.value, scope)) == 1
                    }
                    self._lookup(
                        short,
                        node.args[1:],
                        options,
                        _Context(scope, line, context.folder, context.content),
                        unparse(node),
                    )
            elif node.name.count(".") >= 2:
                self._collection(node.name, line)

    def _anchors(self, tree: nodes.Node, context: _Context, source: str | None = None) -> None:
        """Find each anchor that is joined to a path, whatever reads the result."""
        scope = _loops(tree, context.scope)

        def add(line: int, text: str, values: list[Any]) -> bool:
            paths = [path for value in values for path in anchored_paths(value)]
            for kind, chosen in (
                ("file", [path for path in paths if "*" not in path]),
                ("glob", [path for path in paths if "*" in path]),
            ):
                for names in _split(chosen):
                    reference = Reference(self.path, line, kind, text, names)
                    self._anchored.append((source or text, reference))
            return bool(paths)

        def inside(node: nodes.Node, line: int) -> None:
            if _short(_lookup_name(node) or "") in LOOKUPS:
                return  # `_lookups` has it.
            joins = isinstance(node, (nodes.Concat, nodes.Add)) or (
                isinstance(node, nodes.Filter) and node.name in ("path_join", "dirname")
            )
            if joins and add(line, "{{ " + unparse(node) + " }}", evaluate(node, scope)):
                return
            for child in node.iter_child_nodes():
                inside(child, line)

        for output in tree.find_all(nodes.Output):
            for word in _words(output.nodes):
                line = context.line if source is not None else word[0].lineno
                text = "".join(
                    part.data
                    if isinstance(part, nodes.TemplateData)
                    else f"{{{{ {unparse(part)} }}}}"
                    for part in word
                )
                parts = [
                    nodes.TemplateData(_SHELL_VARIABLE.sub(WILD, part.data))
                    if isinstance(part, nodes.TemplateData)
                    else part
                    for part in word
                ]
                if not add(line, text, evaluate(nodes.Concat(parts), scope)):
                    for part in word:
                        inside(part, line)
        for node in tree.find_all((nodes.If, nodes.For, nodes.Assign)):
            for part in (getattr(node, name, None) for name in ("test", "iter", "node")):
                if isinstance(part, nodes.Node):
                    inside(part, context.line if source is not None else node.lineno)

    def _lookup(
        self, name: str, terms: list[Any], options: dict[str, Any], context: _Context, text: str
    ) -> None:
        def values(term: Any) -> list[Any]:
            found = (
                evaluate(term, context.scope)
                if isinstance(term, nodes.Node)
                else self._evaluated(term, context.scope)
            )
            flat = []
            for value in found:
                flat += value if isinstance(value, list) else [value]
            return flat

        if name in ("csvfile", "ini"):
            default = "ansible.csv" if name == "csvfile" else "ansible.ini"
            found = [options.get("file", default)]
            self._add(context.line, "file", text, found, "files", None)
            return
        content = context.content if name in ("fileglob", "first_found") else None
        folder = LOOKUPS[name]
        if name == "template":
            content = "template"
        elif name == "first_found" and context.folder in ("templates", "vars"):
            folder = context.folder
        kind = {"fileglob": "glob", "first_found": "first"}.get(name, "file")
        found = []
        for term in terms or [options]:
            for value in values(term):
                if name == "first_found" and isinstance(value, dict):
                    found += self._first_found(value, context.scope)
                elif isinstance(value, str) and "{{" in value:
                    found += alternatives(value, context.scope)
                else:
                    found.append(value)
        if name == "first_found" and "paths" in options and terms:
            found = self._first_found({"files": found, **options}, context.scope)
        self._add(context.line, kind, text, found, folder, content)

    def _first_found(self, term: dict, scope: Scope) -> list[Any]:
        def each(key: str, separators: str) -> list[Any]:
            result: list[Any] = []
            for item in _listed(term.get(key)):
                for value in alternatives(item, scope):
                    if isinstance(value, str):
                        result += [part for part in re.split(f"[{separators}]", value) if part]
                    elif isinstance(value, list):
                        result += value
                    else:
                        result.append(value)
            return result

        files, paths = each("files", ",;"), each("paths", ",:;")
        if not paths:
            return files
        return [
            UNKNOWN if UNKNOWN in (path, file) else f"{path}/{file}"
            for path in paths
            for file in files
        ]


def _split(values: list[Any]) -> list[tuple[str, ...] | None]:
    """The names among `values` that the source decides, then None if there are others."""
    names, unknown = [], False
    for value in values:
        if value is None or value == "" or value == FOUND:
            continue
        if isinstance(value, (bool, int, float)):
            value = str(value)
        if value is UNKNOWN or not isinstance(value, str) or isinstance(value, Opaque):
            unknown = True
        elif not is_host_path(value):
            if is_bounded(value):
                names.append(value)
            else:
                unknown = True
    return ([tuple(dict.fromkeys(names))] if names else []) + ([None] if unknown else [])


def _words(parts: list[nodes.Node]) -> list[list[nodes.Node]]:
    """The parts of a text between separators, without those that have no expression."""
    words: list[list[nodes.Node]] = [[]]
    for part in parts:
        if not isinstance(part, nodes.TemplateData):
            words[-1].append(part)
            continue
        line = part.lineno
        for index, piece in enumerate(_SEPARATORS.split(part.data)):
            if index % 2:
                words.append([])
                line += piece.count("\n")
            elif piece:
                words[-1].append(nodes.TemplateData(piece, lineno=line))
    return [
        word for word in words if any(not isinstance(part, nodes.TemplateData) for part in word)
    ]


def _spelling(text: Any) -> str:
    """A reference without its spaces, which `unparse` may place differently."""
    return re.sub(r"\s+", "", str(text))


def _is_true(value: Any) -> bool:
    return value is True or str(value).lower() in ("true", "yes", "on", "1")


def _loops(tree: nodes.Node, scope: Scope) -> Scope:
    """Bind the variables of `{% for %}` loops over literals; the rest hide outer ones."""
    bound: dict[str, list[Any]] = {}
    for node in tree.find_all(nodes.For):
        targets = (
            [node.target]
            if isinstance(node.target, nodes.Name)
            else node.target.find_all(nodes.Name)
        )
        items: list[Any] = [UNKNOWN]
        if isinstance(node.target, nodes.Name):
            items = []
            for value in evaluate(node.iter, scope.binding(bound)):
                items += value if isinstance(value, list) else [UNKNOWN]
        for target in targets:
            bound[target.name] = bound.get(target.name, []) + (items or [UNKNOWN])
    for node in tree.find_all(nodes.Assign):
        if isinstance(node.target, nodes.Name):
            bound[node.target.name] = bound.get(node.target.name, []) + evaluate(
                node.node, scope.binding(bound)
            )
    return scope.binding(bound)


def _lookup_name(node: nodes.Node, plain: bool = True) -> str | None:
    """The plugin that a `lookup`, `query` or `q` call names."""
    if (
        isinstance(node, nodes.Call)
        and isinstance(node.node, nodes.Name)
        and node.node.name in ("lookup", "query", "q")
        and node.args
        and isinstance(node.args[0], nodes.Const)
    ):
        return _short(str(node.args[0].value)) if plain else str(node.args[0].value)
    return None


def _short(name: str) -> str:
    return str(name).removeprefix("ansible.builtin.").removeprefix("ansible.legacy.")


def _full(name: str) -> str:
    return (
        name
        if name.count(".") >= 2 and not name.startswith("ansible.legacy.")
        else "ansible.builtin." + _short(name)
    )


def _listed(value: Any) -> list[Any]:
    return [] if value is None else value if isinstance(value, list) else [value]


def _line(value: Any, default: int = 1) -> int:
    return value.line if isinstance(value, Mapping) else default


def _line_of(mapping: Any, key: Any, default: int = 1) -> int:
    return mapping.lines.get(key, default) if isinstance(mapping, Mapping) else default


def _arguments(arguments: Any, known: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
    """A module's free text and options, however they are written."""
    if isinstance(arguments, dict):
        options = dict(arguments)
        return str(options.pop("", "")), options
    if isinstance(arguments, str):
        free, options = split_arguments(arguments)
        if known == ("cmd",):
            return arguments, {}
        return free, options
    return "", {}


def unparse(node: nodes.Node) -> str:
    """A Jinja expression in one canonical spelling, to name it in a declaration."""
    if isinstance(node, nodes.Const):
        return repr(node.value)
    if isinstance(node, nodes.TemplateData):
        return repr(node.data)
    if isinstance(node, nodes.Name):
        return node.name
    if isinstance(node, nodes.Getattr):
        return f"{unparse(node.node)}.{node.attr}"
    if isinstance(node, nodes.Getitem):
        return f"{unparse(node.node)}[{unparse(node.arg)}]"
    if isinstance(node, nodes.Slice):
        return ":".join("" if part is None else unparse(part) for part in (node.start, node.stop))
    if isinstance(node, (nodes.List, nodes.Tuple)):
        return "[" + ", ".join(map(unparse, node.items)) + "]"
    if isinstance(node, nodes.Dict):
        return "{" + ", ".join(f"{unparse(p.key)}: {unparse(p.value)}" for p in node.items) + "}"
    if isinstance(node, nodes.Concat):
        return " ~ ".join(map(unparse, node.nodes))
    if isinstance(node, nodes.CondExpr):
        other = f" else {unparse(node.expr2)}" if node.expr2 is not None else ""
        return f"{unparse(node.expr1)} if {unparse(node.test)}{other}"
    if isinstance(node, nodes.Filter):
        inner = unparse(node.node) + " | " if node.node is not None else ""
        return inner + node.name + (_call(node) if node.args or node.kwargs else "")
    if isinstance(node, nodes.Test):
        return f"{unparse(node.node)} is {node.name}" + (_call(node) if node.args else "")
    if isinstance(node, nodes.Call):
        return unparse(node.node) + _call(node)
    if isinstance(node, nodes.Compare):
        return unparse(node.expr) + "".join(f" {op.op} {unparse(op.expr)}" for op in node.ops)
    if isinstance(node, nodes.BinExpr):
        return f"{unparse(node.left)} {node.operator} {unparse(node.right)}"
    if isinstance(node, nodes.UnaryExpr):
        return f"{node.operator} {unparse(node.node)}"
    return type(node).__name__


def _call(node: Any) -> str:
    keywords = [f"{option.key}={unparse(option.value)}" for option in node.kwargs]
    return "(" + ", ".join([*map(unparse, node.args), *keywords]) + ")"
