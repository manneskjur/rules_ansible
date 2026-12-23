"""Works out every value a Jinja expression can take, where the source decides it."""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import jinja2
from jinja2 import nodes

from rules_ansible.resolver.documents import Opaque

#: Stands for text that only a run can know. It matches within one path segment.
WILD = "\x00"
#: Surround the name of an anchor, a variable that holds a known directory.
ANCHOR = "\x01"
#: More combinations than this count as unknown.
LIMIT = 500


class _Unknown:
    def __repr__(self) -> str:
        return "UNKNOWN"


UNKNOWN = _Unknown()

ENVIRONMENT = jinja2.Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
_SETTINGS = re.compile(r"^#jinja2:([^\n]*)\n")
#: Filters whose result is no text that could hold a path.
_NOT_TEXT = {"bool", "count", "length", "type_debug"}
_BETWEEN_WORDS = (" ", "\n")
_NAMED = re.compile(f"{ANCHOR}([^{ANCHOR}]+){ANCHOR}")
#: An anchor without a path: at the end, or before something else than a name below it.
_BARE = re.compile(f"{ANCHOR}[^{ANCHOR}]+{ANCHOR}(?!/*(?:\\.\\.?/+)*(?!\\.\\.?(?:/|$))[^/\\s])")
#: Filters that change neither a path nor a list of them.
_TRANSPARENT = {"string", "trim", "list", "unique", "mandatory", "sort", "realpath"}


def template_environment(text: str) -> tuple[jinja2.Environment, str]:
    """The environment for a template file, whose first line may change the delimiters."""
    if not (match := _SETTINGS.match(text)):
        return ENVIRONMENT, text
    names = (
        "block_start_string",
        "block_end_string",
        "variable_start_string",
        "variable_end_string",
        "comment_start_string",
        "comment_end_string",
        "line_statement_prefix",
        "line_comment_prefix",
    )
    settings = {}
    for name in names:
        if value := re.search(rf"\b{name}\s*:\s*(['\"])(.*?)\1", match[1]):
            settings[name] = value[2]
    # Keep the line count.
    return ENVIRONMENT.overlay(**settings), "\n" + text[match.end() :]


class Scope:
    """The variables whose values the source fixes where an expression stands."""

    def __init__(
        self, variables: Mapping[str, Any] | None = None, anchors: frozenset[str] = frozenset()
    ):
        #: name -> its possible values, each a parsed YAML value or UNKNOWN.
        self.variables = dict(variables or {})
        self.anchors = anchors

    def binding(self, values: Mapping[str, list[Any]]) -> Scope:
        return Scope({**self.variables, **values}, self.anchors)


def parse(text: str) -> nodes.Template:
    """Parse a value of a YAML file, where a backslash in a string stands for itself.

    Ansible doubles those inside `{{ }}`, but not in template files or conditions.
    """
    if "\\" in text:
        parts, inside = [], False
        for _, token, value in ENVIRONMENT.lex(text):
            if token in ("variable_begin", "variable_end"):
                inside = token == "variable_begin"
            parts.append(value.replace("\\", "\\\\") if inside and token == "string" else value)
        text = "".join(parts)
    return ENVIRONMENT.parse(text)


def alternatives(value: Any, scope: Scope) -> list[Any]:
    """Every value that `value`, as written in YAML, can have after templating."""
    return _limit(_template(value, scope, ()))


def evaluate(node: nodes.Node, scope: Scope) -> list[Any]:
    """Every value that a Jinja expression can have."""
    return _limit(_evaluate(node, scope, ()))


def _limit(values: Iterator[Any]) -> list[Any]:
    found: list[Any] = []
    for value in itertools.islice(values, LIMIT + 1):
        if value not in found:
            found.append(value)
        if len(found) > LIMIT:
            return [UNKNOWN]
    return found


def _template(value: Any, scope: Scope, seen: tuple[str, ...]) -> Iterator[Any]:
    if not isinstance(value, str) or isinstance(value, Opaque) or not re.search(r"{[{%#]", value):
        yield value
        return
    parsed = parse(value)
    body = parsed.body
    if len(body) != 1 or not isinstance(body[0], nodes.Output):
        # Statements, such as `{% if %}`.
        yield from (_text(body, scope, seen) if body else [""])
        return
    parts = body[0].nodes
    if len(parts) == 1 and not isinstance(parts[0], nodes.TemplateData):
        yield from _evaluate(parts[0], scope, seen)
        return
    yield from _join(parts, scope, seen)


def text(body: list[nodes.Node], scope: Scope) -> list[Any]:
    """Every text that a template's body can produce."""
    return _limit(iter(_text(body, scope, ())))


def is_lost(node: nodes.Node, scope: Scope) -> bool:
    """Whether an anchor goes into an operation, and nothing tells what comes out.

    A path that is already joined to an anchor is a reference by itself.
    """
    if isinstance(node, nodes.Filter) and node.name in _NOT_TEXT:
        return False
    if not any(holds_anchor(evaluate(part, scope)) for part in operands(node)):
        return False
    values = evaluate(node, scope)
    return _holds(
        values, lambda one: one is UNKNOWN or (isinstance(one, str) and WILD in one)
    ) and not _holds(values, lambda one: isinstance(one, str) and ANCHOR in one)


def anchors_of(value: Any) -> frozenset[str]:
    """The names of the anchors in a value."""
    if isinstance(value, dict):
        return anchors_of([*value, *value.values()])
    if isinstance(value, (list, tuple)):
        return frozenset().union(*map(anchors_of, value))
    return frozenset(_NAMED.findall(value)) if isinstance(value, str) else frozenset()


def holds_anchor(value: Any) -> bool:
    """Whether a value has an anchor with no path joined to it."""
    return _holds(value, lambda one: isinstance(one, str) and bool(_BARE.search(one)))


def _holds(value: Any, is_one: Callable[[Any], bool]) -> bool:
    if isinstance(value, dict):
        return any(_holds(member, is_one) for member in [*value, *value.values()])
    if isinstance(value, (list, tuple)):
        return any(_holds(member, is_one) for member in value)
    return is_one(value)


def operands(node: nodes.Node) -> list[nodes.Node]:
    """What an operation makes its result from."""
    if isinstance(node, nodes.BinExpr):
        return [node.left, node.right]
    if isinstance(node, (nodes.Getattr, nodes.Getitem)):
        return [node.node]
    if not isinstance(node, (nodes.Call, nodes.Filter)):
        return []
    source = node.node.node if isinstance(node.node, nodes.Getattr) else node.node
    extra = [node.dyn_args, node.dyn_kwargs]
    values = [source, *node.args, *(option.value for option in node.kwargs), *extra]
    return [value for value in values if value is not None]


def _text(body: list[nodes.Node], scope: Scope, seen: tuple[str, ...]) -> list[Any]:
    """The texts that statements can produce, if they are only `if` and output."""
    options: list[list[Any]] = []
    for node in body:
        if isinstance(node, nodes.Output):
            options.append(list(itertools.islice(_join(node.nodes, scope, seen), LIMIT)))
        elif isinstance(node, nodes.If):
            branches = _text(node.body, scope, seen) + _text(node.else_, scope, seen)
            for other in node.elif_:
                branches += _text(other.body, scope, seen)
            options.append(branches)
        else:
            return [UNKNOWN]
    return [
        "".join(map(_string, choice))
        for choice in itertools.islice(itertools.product(*options), LIMIT)
    ]


def _string(value: Any) -> str:
    if value is UNKNOWN or isinstance(value, (list, dict, Opaque)):
        return WILD
    return str(value)


def _join(parts: list[nodes.Node], scope: Scope, seen: tuple[str, ...]) -> Iterator[str]:
    options = [
        [part.data]
        if isinstance(part, nodes.TemplateData)
        else [_string(value) for value in itertools.islice(_evaluate(part, scope, seen), LIMIT)]
        for part in parts
    ]
    for choice in itertools.product(*options):
        yield "".join(choice)


def _evaluate(node: nodes.Node, scope: Scope, seen: tuple[str, ...]) -> Iterator[Any]:
    if isinstance(node, nodes.Const):
        yield node.value
    elif isinstance(node, nodes.TemplateData):
        yield node.data
    elif isinstance(node, nodes.Name):
        if node.name in scope.variables and node.name not in seen:
            for value in scope.variables[node.name]:
                yield from _template(value, scope, (*seen, node.name))
        elif node.name in scope.anchors:
            yield f"{ANCHOR}{node.name}{ANCHOR}"
        else:
            yield UNKNOWN
    elif isinstance(node, nodes.CondExpr):
        yield from _evaluate(node.expr1, scope, seen)
        if node.expr2 is not None:
            yield from _evaluate(node.expr2, scope, seen)
    elif isinstance(node, (nodes.List, nodes.Tuple)):
        options = [
            list(itertools.islice(_evaluate(item, scope, seen), LIMIT)) for item in node.items
        ]
        for choice in itertools.product(*options):
            yield list(choice)
    elif isinstance(node, nodes.Dict):
        # Each value stays a list of its own alternatives, for a later lookup.
        result: dict[Any, Any] = {}
        for pair in node.items:
            keys = list(itertools.islice(_evaluate(pair.key, scope, seen), 2))
            if len(keys) != 1 or keys[0] is UNKNOWN or isinstance(keys[0], (list, dict)):
                yield UNKNOWN
                return
            result[keys[0]] = _Choices(itertools.islice(_evaluate(pair.value, scope, seen), LIMIT))
        yield result
    elif isinstance(node, (nodes.Getattr, nodes.Getitem)):
        key = nodes.Const(node.attr) if isinstance(node, nodes.Getattr) else node.arg
        for container in _evaluate(node.node, scope, seen):
            yield from _members(container, list(_evaluate(key, scope, seen)), scope, seen)
    elif isinstance(node, nodes.Concat):
        yield from _join(node.nodes, scope, seen)
    elif isinstance(node, nodes.Add):
        lefts = list(itertools.islice(_evaluate(node.left, scope, seen), LIMIT))
        rights = list(itertools.islice(_evaluate(node.right, scope, seen), LIMIT))
        for left, right in itertools.product(lefts, rights):
            if isinstance(left, list) or isinstance(right, list):
                yield _added(left, right)
            elif isinstance(left, str) or isinstance(right, str):
                yield _string(left) + _string(right)
            else:
                yield UNKNOWN
    elif isinstance(node, (nodes.Or, nodes.And)):
        yield from _evaluate(node.left, scope, seen)
        yield from _evaluate(node.right, scope, seen)
    elif isinstance(node, nodes.Filter) and node.node is not None:
        yield from _filter(node, scope, seen)
    elif isinstance(node, nodes.Call):
        # {'a': 'x.yml'}.get(key, 'y.yml')
        target = node.node
        if isinstance(target, nodes.Getattr) and target.attr == "get" and node.args:
            keys = list(_evaluate(node.args[0], scope, seen))
            for container in _evaluate(target.node, scope, seen):
                yield from _members(container, keys, scope, seen, missing=len(node.args) == 1)
            if len(node.args) > 1:
                yield from _evaluate(node.args[1], scope, seen)
        else:
            yield UNKNOWN
    else:
        yield UNKNOWN


class _Choices(list):
    """The alternatives of a literal dictionary's value."""


class _Open(list):
    """A list to which a run adds: UNKNOWN stands for any number of members.

    `known` is the list if the run adds none.
    """

    def __init__(self, members: list[Any], known: list[Any]):
        super().__init__(members)
        self.known = known

    __hash__ = None

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Open) and list.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self == other


def _added(left: Any, right: Any) -> Any:
    """The sum of two values of which one is a list, so the other has to be one too.

    Text beside a list counts as one unknown member. Jinja fails there anyway.
    """
    sides = [side if isinstance(side, list) else [UNKNOWN] for side in (left, right)]
    members = [*sides[0], *sides[1]]
    if not any(side is UNKNOWN or isinstance(side, _Open) for side in (left, right)):
        return members
    known: list[Any] = []
    for side in (left, right):
        known += side.known if isinstance(side, _Open) else side if isinstance(side, list) else []
    return _Open(members, known)


def _members(
    container: Any, keys: list[Any], scope: Scope, seen: tuple[str, ...], missing: bool = True
) -> Iterator[Any]:
    if not isinstance(container, (dict, list)) or isinstance(container, _Choices):
        yield UNKNOWN
        return
    items = container if isinstance(container, dict) else dict(enumerate(container))
    if isinstance(container, _Open):
        keys = [UNKNOWN]  # What a run adds can move every member.
    known = [key for key in keys if key is not UNKNOWN and not isinstance(key, (list, dict))]
    known = [key for key in known if not (isinstance(key, str) and WILD in key)]
    selected = list(items.values()) if len(known) < len(keys) else []
    for key in known:
        if key in items:
            selected.append(items[key])
        elif missing:
            yield UNKNOWN
    for value in selected:
        for choice in value if isinstance(value, _Choices) else [value]:
            yield from _template(choice, scope, seen)


def _filter(node: nodes.Filter, scope: Scope, seen: tuple[str, ...]) -> Iterator[Any]:
    name = node.name.removeprefix("ansible.builtin.")
    values = _evaluate(node.node, scope, seen)
    if name in _TRANSPARENT:
        yield from values
    elif name in ("default", "d") and node.args:
        yield from values
        yield from _evaluate(node.args[0], scope, seen)
    elif name in ("first", "last", "random"):
        for value in values:
            if isinstance(value, list) and value:
                yield from (
                    [value[0]] if name == "first" else [value[-1]] if name == "last" else value
                )
            else:
                yield UNKNOWN
    elif name in ("lower", "upper"):
        for value in values:
            plain = isinstance(value, str) and WILD not in value and ANCHOR not in value
            yield getattr(value, name)() if plain else UNKNOWN
    elif name == "quote":
        for value in values:
            # Splitting the command line removes the quotes again.
            yield value if isinstance(value, str) and " " not in value else UNKNOWN
    elif name == "path_join":
        for value in values:
            is_known = isinstance(value, list) and not isinstance(value, _Open)
            yield "/".join(map(_string, value)) if is_known else UNKNOWN
    elif name == "join":
        separator = node.args[0] if node.args else None
        for value in values:
            # Such a separator keeps the members apart as words, however many there are.
            is_known = isinstance(separator, nodes.Const) and separator.value in _BETWEEN_WORDS
            if is_known and isinstance(value, list):
                yield separator.value.join(map(_string, value))
                if isinstance(value, _Open):
                    yield separator.value.join(map(_string, value.known))
            else:
                yield UNKNOWN
    elif name == "dirname":
        for value in values:
            if not isinstance(value, str):
                yield UNKNOWN
            elif value.endswith(ANCHOR):
                yield value + "/.."
            else:
                yield value.rpartition("/")[0]
    elif name == "basename":
        for value in values:
            yield value.rpartition("/")[2] if isinstance(value, str) else UNKNOWN
    else:
        yield UNKNOWN
