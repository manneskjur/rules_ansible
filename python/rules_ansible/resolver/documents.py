"""Reads Ansible YAML, keeping line numbers and what must not be templated."""

from __future__ import annotations

import re
from typing import Any

import yaml

VAULT_HEADER = "$ANSIBLE_VAULT;"


class Opaque(str):
    """A value that says nothing about files: encrypted, or marked `!unsafe`."""


class Mapping(dict):
    """A mapping that knows the line it starts on, and the line of each key."""

    line = 0
    lines: dict[Any, int]


class ContentError(Exception):
    """Content that cannot be read; the message starts with its file and line."""


class _Loader(yaml.SafeLoader):
    pass


def _mapping(loader: _Loader, node: yaml.MappingNode):
    result = Mapping()
    result.line = node.start_mark.line + 1
    result.lines = {}
    yield result
    loader.flatten_mapping(node)
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            result[key] = loader.construct_object(value_node, deep=True)
        except TypeError as error:
            raise yaml.constructor.ConstructorError(
                None, None, f"unhashable key: {error}", key_node.start_mark
            ) from error
        result.lines[key] = key_node.start_mark.line + 1


def _opaque(_: _Loader, __: str, node: yaml.Node) -> Opaque:
    return Opaque(node.value if isinstance(node, yaml.ScalarNode) else "")


_Loader.add_constructor("tag:yaml.org,2002:map", _mapping)
_Loader.add_multi_constructor("!", _opaque)


def is_vault(text: str) -> bool:
    return text.startswith(VAULT_HEADER)


def load(text: str, path: str) -> Any:
    """The document in `text`; None if it is empty or encrypted."""
    if is_vault(text):
        return None
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        line = mark.line + 1 if mark else 1
        problem = getattr(error, "problem", None) or str(error)
        raise ContentError(f"{path}:{line}: {problem}") from error
    except ValueError as error:  # Such as a date that doesn't exist.
        raise ContentError(f"{path}:1: {error}") from error


def split_arguments(text: str) -> tuple[str, dict[str, str]]:
    """The free text and the options of an old-style `module: words key=value` string.

    Quotes and Jinja expressions may hold spaces.
    """
    words, current, quote, depth = [], "", "", 0
    index = 0
    while index < len(text):
        pair = text[index : index + 2]
        if pair in ("{{", "{%"):
            depth += 1
        elif pair in ("}}", "%}") and depth:
            depth -= 1
            current += pair
            index += 2
            continue
        character = text[index]
        if depth == 0 and character in "'\"":
            if not quote:
                quote = character
            elif quote == character:
                quote = ""
            current += character
        elif character.isspace() and not quote and depth == 0:
            if current:
                words.append(current)
            current = ""
        else:
            current += character
        index += 1
    if current:
        words.append(current)
    free, options = [], {}
    for word in words:
        key, equals, value = word.partition("=")
        if equals and re.fullmatch(r"\w+", key):
            options[key] = _unquote(value)
        else:
            free.append(_unquote(word))
    return " ".join(free), options


def _unquote(word: str) -> str:
    if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"":
        return word[1:-1]
    return word
