"""Extracts what each file refers to, whatever it may be read as."""

from __future__ import annotations

import json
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

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> File:
        extracts = {
            content: Extract(tuple(map(Reference.from_json, one["references"])), one.get("error"))
            for content, one in data["extracts"].items()
        }
        return cls(extracts, data.get("looks_like"), tuple(data.get("collections", ())))

    def to_json(self) -> dict[str, Any]:
        return {
            "extracts": {
                content: {
                    "references": [reference.to_json() for reference in one.references],
                    **({"error": one.error} if one.error else {}),
                }
                for content, one in self.extracts.items()
                if one.references or one.error
            },
            **({"looks_like": self.looks_like} if self.looks_like else {}),
            **({"collections": self.collections} if self.collections else {}),
        }

    def read_as(self, content: str) -> Extract:
        return self.extracts.get(content, Extract())


def extract(path: str, data: bytes, anchors: list[str]) -> File:
    """Read the file at the workspace path `path`."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        failed = Extract(error=f"1: {error}")
        return File({content: failed for content in CONTENTS})
    extracts = {content: extract_as(content, path, text, anchors) for content in CONTENTS}
    return File(extracts, *describe(path, text))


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


class Files(dict[str, File]):
    """The references of files by their paths. Those of `plain` files are extracted when needed."""

    def __init__(self, plain: dict[str, Path], anchors: list[str]):
        super().__init__()
        self.plain = plain
        self.anchors = anchors

    def __missing__(self, path: str) -> File:
        if path not in self.plain:
            raise KeyError(path)
        self[path] = extract(path, self.plain[path].read_bytes(), self.anchors)
        return self[path]

    def get(self, path: str, default: Any = None) -> Any:
        try:
            return self[path]
        except KeyError:
            return default


def dump(files: dict[str, File]) -> str:
    return json.dumps({path: file.to_json() for path, file in files.items()}, sort_keys=True)


def read(path: Path) -> dict[str, File]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: File.from_json(file) for name, file in data.items()}
