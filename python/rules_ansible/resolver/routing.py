"""What ansible-core calls its own plugins, and where it sends the names that moved."""

from __future__ import annotations

import functools
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml

_FILE = Path(__file__).with_name("routing.json")
_KINDS = {"modules": "modules", "lookup": "lookup", "filter": "filter", "test": "test"}


def describe(ansible: Path) -> dict[str, Any]:
    """The table for the ansible-core in the directory `ansible`."""
    text = (ansible / "config" / "ansible_builtin_runtime.yml").read_text(encoding="utf-8")
    routing = yaml.safe_load(text)["plugin_routing"]
    moved: dict[str, dict[str, Any]] = {}
    for kind, section in _KINDS.items():
        # An action plugin can move without a module of the same name.
        names = {**(routing["action"] if kind == "modules" else {}), **routing[section]}
        for name, entry in names.items():
            target = entry.get("redirect", "")
            if not target or target.startswith(("ansible.builtin.", "testns.")):
                continue
            collection, _, plugin = target.rpartition(".")
            members = moved.setdefault(kind, {}).setdefault(collection, [])
            members.append(name if plugin == name else f"{name}={plugin}")
    return {
        "modules": sorted(
            path.stem for path in (ansible / "modules").glob("*.py") if path.stem != "__init__"
        ),
        "moved": {
            kind: {name: " ".join(sorted(members)) for name, members in sorted(targets.items())}
            for kind, targets in sorted(moved.items())
        },
    }


@functools.cache
def _table() -> dict[str, Any]:
    return json.loads(_FILE.read_text(encoding="utf-8"))


@functools.cache
def modules() -> frozenset[str]:
    """The names of ansible-core's own modules."""
    return frozenset(_table()["modules"])


@functools.cache
def _moved(kind: str) -> dict[str, str]:
    result = {}
    for collection, members in _table()["moved"].get(kind, {}).items():
        for member in members.split():
            name, _, plugin = member.partition("=")
            result[name] = f"{collection}.{plugin or name}"
    return result


def moved(kind: str, name: str) -> str | None:
    """The full name that ansible-core gives a short one it no longer has itself."""
    return _moved(kind).get(name)


def main() -> None:
    import ansible

    root = Path(os.environ.get("BUILD_WORKSPACE_DIRECTORY", "."))
    target = root / "python/rules_ansible/resolver/routing.json"
    table = describe(Path(ansible.__file__).parent)
    target.write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {target}", file=sys.stderr)


if __name__ == "__main__":
    main()
