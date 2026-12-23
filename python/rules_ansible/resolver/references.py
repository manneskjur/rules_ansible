"""Lists what one file of Ansible content refers to."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import MISSING, dataclass, fields, replace
from typing import Any

import jinja2
from jinja2 import nodes

from rules_ansible.resolver import expressions, routing
from rules_ansible.resolver.documents import (
    ContentError,
    Mapping,
    Opaque,
    is_vault,
    load,
    split_arguments,
)
from rules_ansible.resolver.expressions import ANCHOR, UNKNOWN, WILD, Scope, alternatives, evaluate
from rules_ansible.resolver.modules import (
    FILELESS_LOOKUPS,
    LOOKUPS,
    MODULES,
    Source,
)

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
        "tags",
        "throttle",
        "timeout",
        "until",
        "vars",
        "when",
    ]
)
CONDITIONS = frozenset({"when", "until", "changed_when", "failed_when", "that", "break_when"})
BLOCKS = ("block", "rescue", "always")


#: Options of a template that change how it is read.
DELIMITERS = tuple(
    f"{part}_{end}_string" for part in ("variable", "block", "comment") for end in ("start", "end")
)
#: Whatever a file is included as, `Extractor.extract` can read it as one of these.
#: What a module's text without a name stands for, if it takes any.
FREE_FORM = (("file",), ("cmd",))
#: Ansible's variable for the interpreter that runs it, and what stands for its value.
CONTROLLER_PYTHON = "ansible_playbook_python"
PYTHON = "\x03"
LOOKUP_FUNCTIONS = ("lookup", "query", "q")
CONTENTS = ("tasks", "handlers", "vars", "template", "playbook", "meta")


@dataclass(frozen=True)
class Reference:
    """One mention of a file, a role, a module or a collection."""

    path: str
    line: int
    #: tasks, handlers, role, playbook, module, collection, lookup, or how a file is searched
    #: for: file, first, glob, jinja, vars_dir, relative, beside_playbook, or python for a
    #: module that the controller's Python runs
    kind: str
    #: The reference as it is written, which also names it in a declaration.
    text: str
    #: What it can name, with WILD and anchors; None if the source doesn't decide.
    names: tuple[str, ...] | None
    #: The folder it is searched for in. Empty if that depends on the task that uses it.
    folder: str = "files"
    content: str | None = None
    #: Whether it is an import, which Ansible searches for in another order.
    static: bool = False
    #: For a role: (section, file) of each `<section>_from`.
    sections: tuple[tuple[str, str], ...] = ()
    #: Whether a lookup makes it. They find a few files that modules don't.
    lookup: bool = False
    #: The task's action, as written.
    action: str | None = None
    #: The `collections` in effect; None if whoever includes the file decides.
    collections: tuple[str, ...] | None = None
    #: For a module: the files it reads if its name stands for each of these.
    choices: tuple[tuple[str, tuple[Reference, ...]], ...] = ()

    @property
    def key(self) -> str:
        return f"{self.path}::{self.text}"

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}"

    def to_json(self) -> dict[str, Any]:
        """The fields that differ from their defaults."""
        result = {
            field.name: getattr(self, field.name)
            for field in fields(self)
            if field.default is MISSING or getattr(self, field.name) != field.default
        }
        if self.choices:
            result["choices"] = [
                [name, [reference.to_json() for reference in references]]
                for name, references in self.choices
            ]
        return result

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Reference:
        values = {
            key: tuple(value) if isinstance(value, list) else value for key, value in data.items()
        }
        if "sections" in data:
            values["sections"] = tuple(map(tuple, data["sections"]))
        if "choices" in data:
            values["choices"] = tuple(
                (name, tuple(map(cls.from_json, references)))
                for name, references in data["choices"]
            )
        return cls(**values)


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
    """Whether a name is a place on the controller rather than a source file."""
    return name.startswith(("/", "~"))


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
    #: Where `first_found` looks. Empty if that depends on the task that uses the value.
    folder: str = ""
    content: str | None = None
    #: The loop's variable, if its values are known.
    loop: str | None = None
    #: The task's action, as written.
    action: str | None = None


class Extractor:
    """Collects the references of one file."""

    def __init__(self, path: str, anchors: Iterable[str] = ()):
        self.path = path
        self.anchors = frozenset(anchors) | {"role_path", "playbook_dir"}
        self.references: list[Reference] = []
        #: What a module, an include or a role names, which needs no second reference.
        self._named: set[str] = set()
        self._anchored: list[tuple[str, Reference]] = []
        #: The `collections` in effect.
        self._collections: tuple[str, ...] | None = None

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
                if not isinstance(data, list) or not data:
                    raise ContentError(f"{self.path}:1: expected a list of plays")
                for play in data:
                    self._play(play, scope)
            elif kind == "meta":
                self._meta(data, scope)
            else:
                self._scan(data, _Context(scope, 1))
        known = {
            (one.line, name)
            for reference in self.references
            for one in (reference, *(r for _, choice in reference.choices for r in choice))
            for name in one.names or ()
        }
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
            self._add(node.lineno, "jinja", unparse(node.template), values, "templates", "template")

    def _meta(self, data: Any, scope: Scope) -> None:
        if data is None:
            return
        if not isinstance(data, dict):
            raise ContentError(f"{self.path}:1: expected a mapping")
        self._enter(data)
        dependencies = data.get("dependencies") or []
        if not isinstance(dependencies, list):
            raise ContentError(f"{self.path}:{_line_of(data, 'dependencies')}: expected a list")
        for item in dependencies:
            line = _line(item, _line(data))
            if isinstance(item, dict) and not (item.get("role") or item.get("name")):
                # Ansible runs this too, by the name that ansible-galaxy would install it as.
                item = {**item, "name": _requirement_name(str(item.get("src") or ""))}
            self._role(item, scope, line, is_statement=False)

    def _enter(self, statement: Any) -> tuple[str, ...] | None:
        """Take over a statement's `collections`. Returns those in effect before."""
        before = self._collections
        listed = statement.get("collections") if isinstance(statement, dict) else None
        if listed is not None:
            self._collections = tuple(str(name) for name in _listed(listed))
            for name in self._collections:
                if name.count(".") == 1:
                    self._collection(name + ".", _line_of(statement, "collections"))
        return before

    def _play(self, play: Any, scope: Scope) -> None:
        if not isinstance(play, dict):
            raise ContentError(f"{self.path}:1: expected a play, not {play!r}")
        self._collections = ()
        self._enter(play)
        line = _line(play)
        for name, value in play.items():
            if _short(name) == "import_playbook":
                self._include("playbook", value, scope, _line_of(play, name))
                self._scan(play.get("vars"), _Context(scope, line))
                return
        self._defaults(play, scope)
        for item in _listed(play.get("vars_files")):
            for choice in _listed(item):
                kind = "first" if isinstance(item, list) else "file"
                self._path(kind, choice, scope, _line_of(play, "vars_files"), "vars", "vars")
        for item in _listed(play.get("roles")):
            self._role(item, scope, _line(item, _line_of(play, "roles")), is_statement=False)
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
        before = self._enter(task)
        self._defaults(task, scope)
        self._statement(task, section, scope)
        self._collections = before

    def _statement(self, task: dict, section: str, scope: Scope) -> None:
        line = _line(task)
        scope = self._with_variables(task.get("vars"), scope)
        if "block" in task:
            for part in BLOCKS:
                self._tasks(task.get(part), section, scope)
            rest = {key: value for key, value in task.items() if key not in BLOCKS}
            self._scan(rest, _Context(scope, line))
            return
        name, arguments, action_line = self._action(task)
        short = _short(name)
        # `first_found` looks for these words in the action.
        folder = next((f"{word}s" for word in ("template", "var") if word in name), "files")
        is_include = short in ("include_tasks", "import_tasks")
        content = section if is_include else _loop_content(name)
        context = _Context(scope, line, folder, content, action=name)
        looped = self._with_loop(task, scope, context)
        context.loop = next(
            (
                name
                for name, values in looped.variables.items()
                if values is not scope.variables.get(name)
            ),
            None,
        )
        context.scope = looped
        self._scan(task, context)
        if is_include:
            free, options = _arguments(arguments, ("file",))
            static = short == "import_tasks"
            self._include(section, options.get("file", free), looped, action_line, static)
        elif short in ("include_role", "import_role"):
            _, options = _arguments(arguments, ())
            self._role(options, looped, action_line)
        else:
            self._module(name, arguments, context, action_line)

    def _defaults(self, statement: dict, scope: Scope) -> None:
        """A `module_defaults` can name files as the module's own options do."""
        defaults = statement.get("module_defaults")
        for name, options in defaults.items() if isinstance(defaults, dict) else ():
            line = _line_of(defaults, name)
            if not str(name).startswith("group/") and any(
                references for _, references in self._choices(name, options, _Context(scope, line))
            ):
                self._module(name, options, _Context(scope, line, action=name), line)

    def _action(self, task: dict) -> tuple[str, Any, int]:
        extra = task.get("args")
        if isinstance(extra, str) and extra:
            self._unknown(_line_of(task, "args"), "file", extra)
        extra = dict(extra) if isinstance(extra, dict) else {}
        for key, value in task.items():
            if key in ("action", "local_action"):
                line = _line_of(task, key)
                if isinstance(value, dict):
                    options = {k: v for k, v in value.items() if k != "module"}
                    module = str(value.get("module", ""))
                    if " " in module and "{{" not in module:
                        module, _, rest = module.partition(" ")
                        options = {**split_arguments(rest)[1], **options}
                    return module, {**extra, **options}, line
                match = re.match(r"\s*((?:{{.*?}}|\S)*)\s*(.*)", str(value), re.DOTALL)
                assert match
                return match[1], _with_options(match[2], extra), line
        for key, arguments in task.items():
            if key not in TASK_KEYWORDS and not str(key).startswith("with_"):
                return str(key), _with_options(arguments, extra), _line_of(task, key)
        raise ContentError(f"{self.path}:{_line(task)}: a task without an action")

    def _module(self, name: str, arguments: Any, context: _Context, line: int) -> None:
        """Record a module, with the files it reads. What its name stands for shows later."""
        names: tuple[str, ...] | None = (name,)
        if "{{" in name:
            found, unknown = self._names(name, context.scope)
            names = None if unknown or not found else tuple(found)
        for one in names or ():
            if one.count(".") >= 2:
                self._collection(one, line)
        choices = [
            choice
            for one in names or ()
            for choice in self._choices(one, arguments, replace(context, line=line))
        ]
        self.references.append(
            Reference(
                self.path,
                line,
                "module",
                name,
                names,
                collections=self._collections,
                choices=tuple(choices),
            )
        )

    def _choices(
        self, name: str, arguments: Any, context: _Context
    ) -> list[tuple[str, tuple[Reference, ...]]]:
        """The files read for each module that a name could stand for."""
        full = _full(name)
        is_short = name.count(".") < 2
        choices = []
        for candidate, sources in MODULES.items():
            if candidate == full or (is_short and candidate.rpartition(".")[2] == _short(name)):
                kept, self.references = self.references, []
                free, _ = _arguments(arguments, ())
                if "{{" in free and sources and not any(s.options in FREE_FORM for s in sources):
                    self._unknown(context.line, "file", free)
                for source in sources:
                    self._source(source, arguments, context)
                if candidate == "ansible.builtin.uri":
                    self._form(arguments, context)
                found, self.references = self.references, kept
                choices.append((candidate, tuple(dict.fromkeys(found))))
        return choices

    def _source(self, source: Source, arguments: Any, context: _Context) -> None:
        free, options = _arguments(arguments, source.options)
        remote = options.get(source.remote_option, source.remote)
        if source.options == ("src",) and "copy" in options:
            # What `unarchive` called it at first.
            remote = not _is_true(options["copy"])
        for option in source.options:
            if options.get(option) not in (None, ""):
                value = options[option]
                break
        else:
            if not free or source.options not in FREE_FORM:
                return
            value = free
        if source.options == ("cmd",) and isinstance(value, str):
            # The program comes first; its arguments follow.
            value = re.match(r"\s*((?:{{.*?}}|'[^']*'|\"[^\"]*\"|\S)*)", value)[1].strip("'\"")
        if source.kind == "relative" and options.get("mode") == "pull":
            return
        settings = {**options, **value} if isinstance(value, dict) else options
        values = [
            item.get("path") if isinstance(item, dict) else item
            for item in (value if isinstance(value, list) else [value])
        ]
        scopes = [context.scope]
        if context.loop:
            # What an item says of `remote_src` holds for its own path only.
            items = context.scope.variables[context.loop]
            scopes = [context.scope.binding({context.loop: [item]}) for item in items]
        found: list[Any] = []
        for scope in scopes:
            if not all(map(_is_true, alternatives(remote, scope))):
                for item in values:
                    found += self._evaluated(item, scope)
        if source.urls:
            found = [one for one in found if not re.match(r"[a-z]+://", str(one))]
        if source.kind == "relative":
            found = [one for one in found if one is UNKNOWN or ":" not in str(one)]
        if not found:
            return
        content = source.content
        for item in values:
            self._named.add(_spelling(item))
        text = str(value if not isinstance(value, (dict, list)) else values[0])
        if content == "template" and any(key in settings for key in DELIMITERS):
            content = None
            self._unknown(context.line, "file", f"{text} with other delimiters")
        self._add(
            context.line, source.kind, text, found, source.folder, content, action=context.action
        )

    def _form(self, arguments: Any, context: _Context) -> None:
        """The files that `uri` sends in a form."""
        options = arguments if isinstance(arguments, dict) else {}
        body = options.get("body")
        if options.get("body_format") != "form-multipart" or _is_true(options.get("remote_src")):
            return
        if not isinstance(body, dict):
            self._unknown(context.line, "file", str(body))
            return
        for field in body.values():
            if isinstance(field, dict) and field.get("filename") and not field.get("content"):
                self._path("file", field["filename"], context.scope, context.line, "files", None)

    def _unknown(self, line: int, kind: str, text: str) -> None:
        self.references.append(Reference(self.path, line, kind, text, None))

    def _role(self, item: Any, scope: Scope, line: int, is_statement: bool = True) -> None:
        options = {"name": item} if isinstance(item, str) else dict(item or {})
        # A list of roles prefers `role`, and ignores `tasks_from` and its like.
        keys = ("name", "role") if is_statement else ("role", "name")
        name = next((options[key] for key in keys if options.get(key)), None)
        if name is None:
            raise ContentError(f"{self.path}:{line}: a role without a name")
        self._named.add(_spelling(name))
        names, unknown = self._names(name, scope)
        choices: list[tuple[tuple[str, str], ...]] = [()]
        text = str(name)
        for section in ("tasks", "vars", "defaults", "handlers") if is_statement else ():
            if (value := options.get(f"{section}_from")) is None:
                continue
            text += f" {section}_from={value}"
            values, unsure = self._names(value, scope)
            unknown |= unsure
            choices = [(*choice, (section, v)) for choice in choices for v in values]
        if unknown:
            self._unknown(line, "role", text)
        for one in names:
            for choice in choices:
                self.references.append(
                    Reference(
                        self.path,
                        line,
                        "role",
                        text,
                        (one,),
                        sections=choice,
                        collections=self._collections,
                    )
                )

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
        lookup: bool = False,
        action: str | None = None,
    ) -> None:
        """Add what `values` name. Names that the run decides become a reference of their
        own, so that declaring it leaves the others checked.
        """
        for names in _split(values):
            self.references.append(
                Reference(
                    self.path,
                    line,
                    kind,
                    text,
                    names,
                    folder,
                    content,
                    static,
                    lookup=lookup,
                    action=action,
                    collections=self._collections if content in ("tasks", "handlers") else None,
                )
            )

    def _collection(self, name: str, line: int) -> None:
        namespace, collection = name.split(".")[:2]
        if namespace == "ansible" and collection in ("builtin", "legacy"):
            return
        text = f"{namespace}.{collection}"
        self.references.append(Reference(self.path, line, "collection", text, (text,)))

    def _plugin(self, kind: str, name: str, line: int) -> str:
        """The name of a filter, a test or a lookup, in full if a collection has it."""
        if name.count(".") < 2:
            name = routing.moved(kind, name) or name
        if name.count(".") >= 2:
            self._collection(name, line)
        return _short(name)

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
            line = _line_of(task, key)
            style = "items"
            if key != "loop":
                style = self._plugin("lookup", str(key).removeprefix("with_"), line)
            if style in LOOKUPS or not (
                style in FILELESS_LOOKUPS or style in ("items", "list", "flattened")
            ):
                self._lookup(
                    style,
                    [value],
                    {},
                    replace(context, scope=scope, line=line),
                    str(value),
                )
                return scope.binding({variable: [FOUND if style in LOOKUPS else UNKNOWN]})
            style = style.removeprefix("community.general.")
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
        if isinstance(value, (list, str)) and not isinstance(value, Opaque):
            self._python(value, context)
        if isinstance(value, dict):
            line = _line(value, context.line)
            for name, member in value.items():
                inner = replace(context, line=_line_of(value, name, line))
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

    def _python(self, value: Any, context: _Context) -> None:
        """Find the modules that a command runs with the controller's Python."""
        written = value if isinstance(value, list) else [value]
        if not any(re.search(r"(^|\W)-[A-Za-z]*m\b", str(word)) for word in written):
            return
        scope = context.scope.binding({CONTROLLER_PYTHON: [PYTHON]})
        commands = [value] if isinstance(value, list) else alternatives(value, scope)
        if UNKNOWN in commands and "{{" in value:
            # What a list starts with can be clear although the rest of it isn't.
            lists = expressions.parse(value).find_all(nodes.List)
            starts = [one for node in lists for one in evaluate(node, scope) if one is not UNKNOWN]
            commands = [one for one in starts if PYTHON in one] or commands
        for command in commands:
            if isinstance(command, list):
                words = [alternatives(word, scope) for word in command]
            elif isinstance(command, str):
                words = [[word.strip("'\"")] for word in re.split(r"[\s;|&()]+", command)]
            elif CONTROLLER_PYTHON in str(value) and not re.search(r"\b(lookup|query|q)\(", value):
                self._unknown(context.line, "python", str(value))
                continue
            else:
                continue
            for index, word in enumerate(words):
                if PYTHON not in word:
                    continue
                rest = iter(words[index + 1 :])
                for option in rest:
                    if option in (["-W"], ["-X"]):
                        next(rest, None)
                    elif re.fullmatch(r"-[A-Za-z]*m", str(option[0])):
                        self._python_module(next(rest, [UNKNOWN]), str(value), context.line)
                        break
                    elif option == ["-c"] or not str(option[0]).startswith("-"):
                        break

    def _python_module(self, names: list[Any], command: str, line: int) -> None:
        for name in names:
            if not isinstance(name, str) or not re.fullmatch(r"\w+(\.\w+)*", name):
                self._unknown(line, "python", command)
            else:
                self.references.append(Reference(self.path, line, "python", f"-m {name}", (name,)))

    def _parse(
        self, parse: Callable[[str], nodes.Template], text: str, line: int
    ) -> nodes.Template:
        try:
            return parse(text)
        except jinja2.TemplateSyntaxError as error:
            raise ContentError(f"{self.path}:{line + error.lineno - 1}: {error.message}") from error

    def _lookups(self, tree: nodes.Node, context: _Context, whole: bool = False) -> None:
        scope = _loops(tree, context.scope)
        for node in tree.find_all((nodes.Assign, nodes.With)):
            # Under another name, its calls would not be seen.
            for value in node.values if isinstance(node, nodes.With) else [node.node]:
                if isinstance(value, nodes.Name) and value.name in LOOKUP_FUNCTIONS:
                    self._unknown(context.line if whole else node.lineno, "lookup", value.name)
        for node in tree.find_all((nodes.Call, nodes.Filter, nodes.Test)):
            line = context.line if whole else node.lineno
            if not isinstance(node, nodes.Call):
                kind = "filter" if isinstance(node, nodes.Filter) else "test"
                self._plugin(kind, node.name, line)
                continue
            if not _is_lookup(node):
                continue
            for name in evaluate(node.args[0], scope):
                if not isinstance(name, str) or WILD in name:
                    self._unknown(line, "lookup", unparse(node))
                    continue
                name = self._plugin("lookup", name, line)
                options = {}
                for option in node.kwargs:
                    values = evaluate(option.value, scope)
                    options[option.key] = values[0] if len(values) == 1 else UNKNOWN
                inner = replace(context, scope=scope, line=line)
                self._lookup(name, node.args[1:], options, inner, unparse(node))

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
            if _lookup_name(node) in LOOKUPS:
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

        if name in ("pipe", "lines"):
            scope = context.scope.binding({CONTROLLER_PYTHON: [PYTHON]})
            for term in terms:
                for command in evaluate(term, scope) if isinstance(term, nodes.Node) else ():
                    if isinstance(command, str):
                        self._python(command, context)
        if name not in LOOKUPS:
            if name not in FILELESS_LOOKUPS:
                self._unknown(context.line, "lookup", text)
            return

        def add(kind: str, found: list[Any], folder: str, content: str | None = None) -> None:
            self._add(
                context.line,
                kind,
                text,
                found,
                folder,
                content,
                lookup=True,
                action=context.action,
            )

        if name in ("csvfile", "ini"):
            default = options.get("file", "ansible.csv" if name == "csvfile" else "ansible.ini")
            found = []
            for term in terms:
                for value in values(term):
                    # `key file=x.ini` is the older way to name it.
                    inline = split_arguments(value)[1] if isinstance(value, str) else {}
                    unsure = value is UNKNOWN or (isinstance(value, str) and WILD in value)
                    is_plain = isinstance(value, str) and "=" not in value and " " not in value
                    if unsure and not is_plain and "file" not in options:
                        found.append(UNKNOWN)
                    else:
                        found.append(inline.get("file", default))
            add("file", found or [default], "files")
            return
        if name == "password":
            # It reads the file beside the playbook if there is one, and writes it if not.
            found = [
                split_arguments(value)[0] if isinstance(value, str) else value
                for term in terms
                for value in values(term)
            ]
            add("beside_playbook", [one for one in found if one != "/dev/null"], "")
            return
        content = context.content if name in ("fileglob", "first_found") else None
        folder = LOOKUPS[name]
        if name == "template":
            content = "template"
        elif name == "first_found":
            folder = context.folder
        kinds = {"fileglob": "glob", "first_found": "first"}
        kind = kinds.get(name, "relative" if name == "community.general.filetree" else "file")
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
        if name == "template" and any(option in options for option in DELIMITERS):
            content = None
            self._unknown(context.line, "file", f"{text} with other delimiters")
        add(kind, found, folder, content)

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
        elif is_host_path(value) or is_bounded(value):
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


def _is_lookup(node: nodes.Node) -> bool:
    return (
        isinstance(node, nodes.Call)
        and isinstance(node.node, nodes.Name)
        and node.node.name in LOOKUP_FUNCTIONS
        and bool(node.args)
    )


def _lookup_name(node: nodes.Node) -> str | None:
    """The plugin that a `lookup`, `query` or `q` call names, if it says so itself."""
    if not _is_lookup(node) or not isinstance(node.args[0], nodes.Const):
        return None
    name = str(node.args[0].value)
    return _short(name if name.count(".") >= 2 else routing.moved("lookup", name) or name)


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


def _with_options(arguments: Any, extra: dict[str, Any]) -> Any:
    """A module's arguments with those under `args`, which its own override."""
    if not extra:
        return arguments
    if isinstance(arguments, dict):
        return {**extra, **arguments}
    free, options = split_arguments(arguments) if isinstance(arguments, str) else ("", {})
    return {**extra, **options, "": free}


def _loop_content(name: str) -> str | None:
    """What a file that a loop finds for this module holds."""
    kinds = {
        source.content
        for candidate, sources in MODULES.items()
        if candidate.rpartition(".")[2] == name.rpartition(".")[2]
        for source in sources
        if source.content
    }
    return next(iter(kinds), None)


def _requirement_name(source: str) -> str:
    """The role's name in ansible-galaxy's `src`, as `repo_url_to_role_name` works it out."""
    if "://" not in source and "@" not in source:
        return source
    name = source.rpartition("/")[2]
    return name.removesuffix(".git").removesuffix(".tar.gz").partition(",")[0]


def _arguments(arguments: Any, known: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
    """A module's free text and options, however they are written."""
    if isinstance(arguments, dict):
        options = dict(arguments)
        raw = str(options.pop("_raw_params", ""))
        return str(options.pop("", "")) or raw, options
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
