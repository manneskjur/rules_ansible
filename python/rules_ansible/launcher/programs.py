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


def collections_environment(directories: Sequence[Path], empty: Path) -> dict[str, str]:
    """Settings that make `directories` the only place collections come from."""
    return {
        "ANSIBLE_COLLECTIONS_PATH": os.pathsep.join(map(str, directories or [empty])),
        "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "False",
    }


def private_environment(scratch: Path) -> dict[str, str]:
    """Settings that keep a program's state in `scratch`, away from the user's and the host's.

    A setting in the caller's own `ansible.cfg` loses to these.
    """
    home = scratch / "home"
    config = scratch / "ansible.cfg"
    home.mkdir(parents=True, exist_ok=True)
    config.touch()
    return {
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "ANSIBLE_HOME": str(home / ".ansible"),
        # By default modules are copied below the account's home, not `HOME`.
        "ANSIBLE_REMOTE_TEMP": str(home / ".ansible" / "tmp"),
        # An empty file, so Ansible does not go on to look in /etc/ansible.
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
