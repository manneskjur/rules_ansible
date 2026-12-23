"""What ansible-core calls its own plugins, where it looks for others, and which names moved."""

from __future__ import annotations

import functools
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

_FILE = Path(__file__).with_name("routing.json")
_KINDS = {"modules": "modules", "lookup": "lookup", "filter": "filter", "test": "test"}


def describe(ansible: Path) -> dict[str, Any]:
    """The table for the ansible-core in the directory `ansible`."""
    # Importing the loader reads the settings and makes directories, by default in the user's home.
    with tempfile.TemporaryDirectory() as scratch:
        settings = Path(scratch, "ansible.cfg")
        settings.touch()
        os.environ.update(
            ANSIBLE_CONFIG=str(settings), ANSIBLE_HOME=scratch, ANSIBLE_LOCAL_TEMP=f"{scratch}/tmp"
        )
        from ansible.plugins import loader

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
        # Those that it loads from a role, or from beside a playbook.
        "directories": sorted(
            {one.subdir for _, one in loader.get_all_plugin_loaders() if one.subdir}
        ),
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


def plugin_directories() -> list[str]:
    """The directories of plugins and modules in a role or beside a playbook."""
    return _table()["directories"]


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
