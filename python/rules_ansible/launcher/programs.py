"""Starts Ansible's programs in this interpreter, with declared state only."""

from __future__ import annotations

import configparser
import importlib
import locale
import os
import shlex
import sys
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path

#: Each program's entry point.
PROGRAMS = {
    "ansible": "ansible.cli.adhoc:main",
    "ansible-config": "ansible.cli.config:main",
    "ansible-console": "ansible.cli.console:main",
    "ansible-doc": "ansible.cli.doc:main",
    "ansible-galaxy": "ansible.cli.galaxy:main",
    "ansible-inventory": "ansible.cli.inventory:main",
    "ansible-lint": "ansiblelint.__main__:_run_cli_entrypoint",
    "ansible-playbook": "ansible.cli.playbook:main",
    "ansible-pull": "ansible.cli.pull:main",
    "ansible-vault": "ansible.cli.vault:main",
}

_INTERPRETER = "ANSIBLE_PYTHON_INTERPRETER"

#: Settings that default to a place in /etc/ansible or /usr/share/ansible: the
#: variable, the key in `ansible.cfg`, and a place below ANSIBLE_HOME instead.
_HOST_PATHS = {
    "ANSIBLE_INVENTORY": ("inventory", "hosts"),
    "ANSIBLE_ROLES_PATH": ("roles_path", "roles"),
    "ANSIBLE_LIBRARY": ("library", "plugins/modules"),
    "ANSIBLE_MODULE_UTILS": ("module_utils", "plugins/module_utils"),
    "ANSIBLE_DOC_FRAGMENT_PLUGINS": ("doc_fragment_plugins", "plugins/doc_fragments"),
    **{
        f"ANSIBLE_{kind.upper()}_PLUGINS": (f"{kind}_plugins", f"plugins/{kind}")
        for kind in (
            "action",
            "become",
            "cache",
            "callback",
            "cliconf",
            "connection",
            "filter",
            "httpapi",
            "inventory",
            "lookup",
            "netconf",
            "strategy",
            "terminal",
            "test",
            "vars",
        )
    },
}


def collections_environment(directories: Sequence[Path], empty: Path) -> dict[str, str]:
    """Settings that make `directories` the only place collections come from."""
    return {
        "ANSIBLE_COLLECTIONS_PATH": os.pathsep.join(map(str, directories or [empty])),
        "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "False",
    }


def private_environment(
    scratch: Path, environ: Mapping[str, str] | None = None, config: Path | None = None
) -> dict[str, str]:
    """Settings that keep a program's state in `scratch`, away from the user's and the host's.

    A path that `environ` or the `ansible.cfg` at `config` sets stays.
    """
    environ = environ or {}
    home = scratch / "home"
    ansible_home = home / ".ansible"
    ansible_home.mkdir(parents=True, exist_ok=True)
    (ansible_home / "hosts").touch()
    paths = {name: (key, str(ansible_home / path)) for name, (key, path) in _HOST_PATHS.items()}
    # By default modules are copied below the account's home, not `HOME`. The
    # target's shell expands this, so it is right for a remote host as well.
    paths["ANSIBLE_REMOTE_TEMP"] = ("remote_tmp", "${HOME}/.ansible/tmp")
    if "ANSIBLE_REMOTE_TMP" in environ:
        del paths["ANSIBLE_REMOTE_TEMP"]
    if config is None:
        # An empty file, so Ansible does not go on to look in /etc/ansible.
        config = scratch / "ansible.cfg"
        config.touch()
    return {
        name: path
        for name, (key, path) in paths.items()
        if name not in environ and not configured(config, key)
    } | {
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "ANSIBLE_HOME": str(ansible_home),
        "ANSIBLE_CONFIG": str(config),
        # Bytecode would be written beside the declared inputs.
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def configured(config: Path | None, key: str) -> str:
    """The value of a `[defaults]` setting in an `ansible.cfg`, read as Ansible reads it."""
    if config is None:
        return ""
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    parser.read(config, encoding="utf-8")
    return parser.get("defaults", key, fallback="").strip()


def choose_interpreter(environ: Mapping[str, str], config: Path | None) -> tuple[str | None, str]:
    """The Python to run modules with when nothing names one, and why.

    A worker need not have a Python where Ansible looks for one, so discovery is
    replaced by the interpreter that runs Ansible. A path in the environment or
    the configuration stays, as do inventory and play variables, which Ansible
    reads ahead of this setting.
    """
    if value := environ.get(_INTERPRETER):
        return None, f"{value} (from {_INTERPRETER})"
    value = configured(config, "interpreter_python")
    if config is not None and value and not value.startswith("auto"):
        return None, f"{value} (from {config.name})"
    return sys.executable, f"{sys.executable} (the toolchain's; nothing names another)"


def ensure_utf8(environ: MutableMapping[str, str]) -> None:
    """Pick a UTF-8 locale if the environment has none, since Ansible refuses to start without."""
    for name in (None, "C.UTF-8", "en_US.UTF-8"):
        if name is not None:
            environ["LC_ALL"] = name
        try:
            locale.setlocale(locale.LC_ALL, "")
            encoding = locale.getlocale()[1] or ""
        except (locale.Error, ValueError):
            continue
        if encoding.lower().replace("-", "") == "utf8":
            return


def write_programs(directory: Path) -> Path:
    """Write each program as an executable that uses this interpreter and its packages.

    ansible-lint and Ansible itself start others by name from `PATH`.
    """
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / ".program.py"
    script.write_text(
        "import sys\n"
        f"sys.path[:] = {sys.path!r}\n"
        "from rules_ansible.launcher.programs import run\n"
        "run(sys.argv[1], sys.argv[2:])\n",
        encoding="utf-8",
    )
    for name in PROGRAMS:
        program = directory / name
        command = shlex.join([sys.executable, str(script), name])
        program.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8")
        program.chmod(0o755)
    return directory


def run(tool: str, arguments: Sequence[str]) -> None:
    """Run a program in this process. It ends by raising SystemExit."""
    module, _, function = PROGRAMS[tool].partition(":")
    # Ansible works out which program it is from its name.
    sys.argv = [tool, *arguments]
    sys.exit(getattr(importlib.import_module(module), function)())
