"""Lists the plugins, roles and playbooks of one collection."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml


@dataclass(frozen=True)
class Index:
    name: str
    modules: frozenset[str] = frozenset()
    actions: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()
    playbooks: frozenset[str] = frozenset()
    #: Module or action plugin -> the full name it has moved to.
    redirects: dict[str, str] = field(default_factory=dict)
    #: Module -> the full name of the action plugin that runs it.
    action_plugins: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Index:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            **{
                key: frozenset(value) if isinstance(value, list) else value
                for key, value in data.items()
            }
        )

    def has(self, module: str) -> bool:
        return module in self.modules or module in self.actions or module in self.redirects


def describe(name: str, files: list[str], runtime: str) -> dict[str, Any]:
    """The index of a collection with these files, relative to its directory."""
    found: dict[str, set[str]] = {
        "modules": set(),
        "actions": set(),
        "roles": set(),
        "playbooks": set(),
    }
    for file in files:
        parts = PurePosixPath(file).parts
        plugin = ".".join(PurePosixPath(*parts[2:]).with_suffix("").parts) if len(parts) > 2 else ""
        if parts[:2] == ("plugins", "modules") and not plugin.endswith("__init__"):
            found["modules"].add(plugin.removeprefix("_"))
        elif parts[:2] == ("plugins", "action") and not plugin.endswith("__init__"):
            found["actions"].add(plugin)
        elif parts[0] == "roles" and len(parts) > 3:
            # `roles/a/b/tasks/main.yml` is the role `a.b`.
            for index, part in enumerate(parts):
                if index > 1 and part in ("tasks", "defaults", "vars", "handlers", "meta"):
                    found["roles"].add(".".join(parts[1:index]))
                    break
        elif parts[0] == "playbooks" and file.endswith((".yml", ".yaml")):
            found["playbooks"].add(".".join(PurePosixPath(*parts[1:]).with_suffix("").parts))
    routing = (yaml.safe_load(runtime) or {}).get("plugin_routing") or {}
    redirects, action_plugins = {}, {}
    for section in ("modules", "action"):
        for plugin, entry in (routing.get(section) or {}).items():
            if target := (entry or {}).get("redirect"):
                redirects[plugin] = target if target.count(".") >= 2 else f"{name}.{target}"
            elif target := (entry or {}).get("action_plugin"):
                action_plugins[plugin] = target
    return {
        "name": name,
        **{key: sorted(value) for key, value in found.items()},
        "redirects": dict(sorted(redirects.items())),
        "action_plugins": dict(sorted(action_plugins.items())),
    }
