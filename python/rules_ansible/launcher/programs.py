"""Starts Ansible's programs in this interpreter, with declared state only."""

from __future__ import annotations

import configparser
import importlib
import importlib.util
import locale
import os
import re
import shlex
import sys
import sysconfig
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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

#: The releases of ansible-core that content is checked for. How it searches for
#: files can change with each.
SUPPORTED = ("2.21", "2.22")

_INTERPRETER = "ANSIBLE_PYTHON_INTERPRETER"

#: A place on the host in a setting's default, such as `/usr/share/ansible/roles`.
_HOST_PATH = re.compile(r"/(?:etc|usr/share)/(?:ansible/)?([\w./-]+)")


@dataclass(frozen=True)
class HostPaths:
    """A setting of ansible-core whose default names places on the host."""

    variables: tuple[str, ...]
    #: Its (section, key) pairs in an `ansible.cfg`.
    keys: tuple[tuple[str, str], ...]
    #: The same places, relative to a directory that stands for the host's.
    paths: tuple[str, ...]


def host_paths(definitions: Mapping[str, Any]) -> list[HostPaths]:
    """Find these settings in the definitions of ansible-core's `config/base.yml`."""
    found = []
    for name, definition in definitions.items():
        paths = _HOST_PATH.findall(str(definition.get("default")))
        if not paths:
            continue
        variables = tuple(entry["name"] for entry in definition.get("env") or ())
        if not variables:
            sys.exit(
                f"This ansible-core reads {name} from the host ({definition['default']}), and no"
                " environment variable can change that. This version of rules_ansible can't run it"
            )
        keys = tuple((entry["section"], entry["key"]) for entry in definition.get("ini") or ())
        found.append(HostPaths(variables, keys, tuple(dict.fromkeys(paths))))
    return found


def _definitions() -> dict[str, Any]:
    """The setting definitions of the ansible-core that will run."""
    import yaml  # Ansible brings it; `ansible_binary` has no use for it.

    # Importing Ansible's own reader would fix the settings before they are made.
    spec = importlib.util.find_spec("ansible")
    if spec is None or not spec.submodule_search_locations:
        sys.exit("The Ansible toolchain has no ansible-core")
    path = Path(spec.submodule_search_locations[0]) / "config" / "base.yml"
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load(path.read_bytes(), Loader=loader)


def require_supported_version() -> None:
    from ansible.release import __version__ as version

    if ".".join(version.split(".")[:2]) not in SUPPORTED:
        sys.exit(
            f"The Ansible toolchain has ansible-core {version}. This version of rules_ansible"
            f" checks content for {' and '.join(SUPPORTED)}"
        )


def roles_path(environ: Mapping[str, str], config: Path | None, last: Path) -> str:
    """The configured search path for roles, with `last` at its end."""
    value = environ.get("ANSIBLE_ROLES_PATH")
    if value is None:
        listed = (configured(config, "defaults", "roles_path") or "").strip("'\"")
        # A file's paths are relative to it; those of the environment are not.
        value = os.pathsep.join(
            path
            if config is None or path.startswith(("/", "~", "$", "{{"))
            else f"{config.parent}/{path}"
            for path in listed.split(os.pathsep)
            if path
        )
    return os.pathsep.join(filter(None, [value, str(last)]))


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
    settings = {}
    for setting in host_paths(_definitions()):
        if not _is_set(setting.variables, setting.keys, environ, config):
            value = os.pathsep.join(str(ansible_home / path) for path in setting.paths)
            settings[setting.variables[0]] = value
    # By default modules are copied below the account's home, not `HOME`. The
    # target's shell expands this, so it is right for a remote host as well.
    remote = ("ANSIBLE_REMOTE_TEMP", "ANSIBLE_REMOTE_TMP")
    if not _is_set(remote, (("defaults", "remote_tmp"),), environ, config):
        settings[remote[0]] = "${HOME}/.ansible/tmp"
    if config is None:
        # An empty file, so Ansible does not go on to look in /etc/ansible.
        config = scratch / "ansible.cfg"
        config.touch()
    return settings | {
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "ANSIBLE_HOME": str(ansible_home),
        "ANSIBLE_CONFIG": str(config),
        # Bytecode would be written beside the declared inputs.
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _is_set(
    variables: Sequence[str],
    keys: Iterable[tuple[str, str]],
    environ: Mapping[str, str],
    config: Path | None,
) -> bool:
    """Whether the environment or an `ansible.cfg` has a setting, even an empty one."""
    return any(name in environ for name in variables) or any(
        configured(config, *key) is not None for key in keys
    )


def configured(config: Path | None, section: str, key: str) -> str | None:
    """The value of a setting in an `ansible.cfg`, read as Ansible reads it."""
    if config is None:
        return None
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    parser.read(config, encoding="utf-8")
    value = parser.get(section, key, fallback=None)
    return None if value is None else value.strip()


def use_private_python(directory: Path) -> None:
    """Make `sys.executable` a Python that imports what this process can.

    Ansible starts modules with it, and names it `ansible_playbook_python`. It
    is a virtual environment, not a PYTHONPATH, so that any other Python that a
    task starts is left alone.
    """
    program = directory / "bin" / "python3"
    program.parent.mkdir(parents=True)
    program.symlink_to(os.path.abspath(sys._base_executable))
    home = Path(sys.base_prefix).absolute() / "bin"
    (directory / "pyvenv.cfg").write_text(
        f"home = {home}\ninclude-system-site-packages = false\n", encoding="utf-8"
    )
    packages = Path(sysconfig.get_path("purelib", "venv", {"base": str(directory)}))
    packages.mkdir(parents=True)
    paths = "".join(f"{os.path.abspath(path)}\n" for path in sys.path if path)
    (packages / "rules_ansible.pth").write_text(paths, encoding="utf-8")
    sys.executable = str(program)


def choose_interpreter(environ: Mapping[str, str], config: Path | None) -> tuple[str | None, str]:
    """The Python to run modules with when nothing names one, and why.

    A worker need not have a Python where Ansible looks for one, so discovery is
    replaced by the interpreter that runs Ansible. A path in the environment or
    the configuration stays, as do inventory and play variables, which Ansible
    reads ahead of this setting.
    """
    if value := environ.get(_INTERPRETER):
        return None, f"{value} (from {_INTERPRETER})"
    value = configured(config, "defaults", "interpreter_python")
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
