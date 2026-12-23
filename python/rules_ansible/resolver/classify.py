"""Says what the files and directories of a repository are, for the Gazelle extension."""

from __future__ import annotations

import configparser
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from rules_ansible import config
from rules_ansible.resolver.check import SECTIONS, content_of, task_kind
from rules_ansible.resolver.documents import ContentError, is_vault, load
from rules_ansible.resolver.extract import describe
from rules_ansible.resolver.paths import Listing, join

YAML = (".yml", ".yaml")
#: What an inventory plugin or Ansible itself skips in a directory of inventories,
#: and what a repository keeps beside them.
_NOT_INVENTORY = re.compile(
    r"\..*|.*~|BUILD|.*\.(pyc|pyo|swp|bak|rpm|md|txt|rst|orig|cfg|retry|bazel|bzl)", re.DOTALL
)
_HOSTS = re.compile(r"(hosts|inventory)(\.ini|\.yml|\.yaml)?")
_PLAY_WORD = re.compile(r"\b(hosts|import_playbook)\b")
_COLLECTION_PART = re.compile(r"[A-Za-z_]\w*")


def playbooks(root: str, directory: str, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """The playbooks among some files, and the YAML files that certainly aren't any."""
    found, others = [], []
    for name in names:
        if not name.endswith(YAML) or name.startswith("."):
            continue
        path = join(directory, name)
        try:
            text = Path(root, path).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if is_vault(text):
            continue
        # Most YAML files have neither word, and needn't be parsed.
        look = describe(path, text)[0] if _PLAY_WORD.search(text) else "other"
        if look:
            (found if look == "playbook" else others).append(name)
    return found, others


def is_role(directory: str, listing: Listing) -> bool:
    """Whether a directory where roles are is one: it has something that Ansible loads."""
    return any(
        content_of(path, directory, {})
        for section in (*SECTIONS, "meta")
        for path in listing.below(join(directory, section))
    )


def inventory_files(names: Iterable[str]) -> list[str]:
    """Those that Ansible reads if it is given their directory."""
    return [name for name in names if not _NOT_INVENTORY.fullmatch(name)]


def host_lists(names: Iterable[str]) -> list[str]:
    """Those that say by their names that they are inventories."""
    return [name for name in names if _HOSTS.fullmatch(name)]


def kinds(rule: str, package: str, files: list[str], variables: list[str]) -> dict[str, str]:
    """What the files of a rule hold where their place doesn't say, as the rule itself has it."""
    found = dict.fromkeys(variables, "vars")
    if rule == "ansible_playbook":
        found[files[0]] = "playbook"
    elif rule == "ansible_inventory":
        found |= {path: "vars" for path in files if path.endswith(YAML)}
    elif rule == "ansible_tasks":
        prefix = f"{package}/" if package else ""
        found |= {path: kind for path in files if (kind := task_kind(path.removeprefix(prefix)))}
    return found


def configuration(root: str, directory: str) -> dict[str, Any]:
    """The directories of the repository that an `ansible.cfg` names."""
    try:
        parser = config.read(Path(root, directory, "ansible.cfg"))
    except (configparser.Error, UnicodeDecodeError) as error:
        return {"error": " ".join(str(error).split())}
    settings = dict(parser["defaults"]) if parser.has_section("defaults") else {}
    roles = settings.pop("roles_path", None)
    plugins = [
        found
        for key, value in sorted(settings.items())
        if key in ("library", "module_utils") or key.endswith("_plugins")
        for found in _directories(directory, value)
    ]
    return {
        "roles_path": _directories(directory, roles) if roles else None,
        "plugins": list(dict.fromkeys(plugins)),
    }


def _directories(start: str, value: str) -> list[str]:
    """Those of a path setting that are in the repository."""
    found = []
    for one in value.strip().strip("'\"").split(":"):
        one = one.strip().removeprefix("{{CWD}}/")
        if one and not one.startswith(("~", "/")) and "$" not in one:
            path = join(start, one)
            if path != ".." and not path.startswith("../"):
                found.append(path)
    return list(dict.fromkeys(found))


def galaxy(root: str, directory: str) -> dict[str, Any]:
    """The name and the dependencies in a `galaxy.yml`."""
    path = join(directory, "galaxy.yml")
    try:
        data = load(Path(root, path).read_text(encoding="utf-8"), path)
    except (ContentError, UnicodeDecodeError) as error:
        return {"error": str(error).removeprefix(f"{path}:")}
    data = data if isinstance(data, dict) else {}
    parts = [str(data.get(key) or "") for key in ("namespace", "name")]
    if not all(map(_COLLECTION_PART.fullmatch, parts)):
        return {"error": "it has no valid `namespace` and `name`"}
    dependencies = data.get("dependencies")
    return {
        "namespace": parts[0],
        "name": parts[1],
        "dependencies": sorted(map(str, dependencies)) if isinstance(dependencies, dict) else [],
    }
