"""Extracts what each file refers to, whatever it may be read as."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rules_ansible.resolver.documents import ContentError, load
from rules_ansible.resolver.references import CONTENTS, Extractor, Reference, _short

#: The keys that only a play has.
_PLAY = ("hosts", "import_playbook")


@dataclass(frozen=True)
class Extract:
    """The references of one file, if it is read as one kind of content."""

    references: tuple[Reference, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class File:
    """One file's references for each kind of content."""

    extracts: dict[str, Extract]
    #: What its content looks like: `playbook`, `tasks`, `vars` or nothing in particular.
    looks_like: str | None = None
    #: The `collections` of a role's `meta/main.yml`.
    collections: tuple[str, ...] = ()

    def read_as(self, content: str) -> Extract:
        return self.extracts.get(content, Extract())


class LazyFile:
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


@functools.lru_cache(maxsize=1024)
def extract(path: str, data: bytes, anchors: tuple[str, ...]) -> File | LazyFile:
    """The file at the workspace path `path`. A worker keeps it for the next check that reads it."""
    try:
        return LazyFile(path, data.decode("utf-8"), anchors)
    except UnicodeDecodeError as error:
        failed = Extract(error=f"1: {error}")
        return File({content: failed for content in CONTENTS})


def extract_as(content: str, path: str, text: str, anchors: list[str]) -> Extract:
    """Read a file as one kind of content."""
    try:
        return Extract(tuple(Extractor(path, anchors).extract(content, text)))
    except ContentError as error:
        return Extract(error=str(error).removeprefix(f"{path}:"))
    except RecursionError:
        return Extract(error="1: nested too deeply")


def describe(path: str, text: str) -> tuple[str | None, tuple[str, ...]]:
    """What a file's content looks like, and its `collections`."""
    try:
        document = load(text, path)
    except ContentError:
        return None, ()
    if isinstance(document, list) and document and all(isinstance(t, dict) for t in document):
        is_playbook = any(_short(key) in _PLAY for item in document for key in item)
        return "playbook" if is_playbook else "tasks", ()
    if isinstance(document, dict):
        listed = document.get("collections") or ()
        names = listed if isinstance(listed, list) else [listed] if listed else []
        return "vars", tuple(str(name) for name in names)
    return None, ()


class Files(dict[str, File | LazyFile]):
    """The files that a check can read, by their paths. Each is read when it is needed."""

    def __init__(self, sources: dict[str, tuple[Path, tuple[str, ...]]]):
        """`sources` has where each file is, and the anchors of the target that has it."""
        super().__init__()
        self.sources = sources

    def __missing__(self, path: str) -> File | LazyFile:
        source, anchors = self.sources[path]
        self[path] = extract(path, source.read_bytes(), anchors)
        return self[path]

    def get(self, path: str, default: Any = None) -> Any:
        return self[path] if path in self.sources else default
