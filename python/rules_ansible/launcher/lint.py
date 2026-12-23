"""Runs ansible-lint on a part of a staged tree."""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rules_ansible.launcher import programs
from rules_ansible.launcher.tree import Tree, TreeError


def run(tree: Tree, stage: Path, arguments: Sequence[str]) -> None:
    """Lint the files that `tree` calls its own. It ends by raising SystemExit."""
    # ansible-lint compares absolute paths, and the working directory has no links.
    stage = stage.resolve()
    staged = {tree.staged_path(runfile) for runfile in tree.files}
    own = {tree.staged_path(runfile) for runfile in tree.own}
    config = stage / tree.staged_path(tree.lint_config)
    project = config.parent.parent if config.parent.name == ".config" else config.parent
    os.chdir(project)
    playbooks = [tree.staged_path(runfile) for runfile in tree.playbooks]
    lintables = [os.path.relpath(stage / path, project) for path in to_lint(own, playbooks)]
    options = ["--offline", "--config-file", str(config)]
    for path in others(staged, own):
        options += ["--exclude", exactly(str(stage / path))]
    refuse_undescribed([tree.staged_path(runfile) for runfile in tree.plain], stage, config)
    tasks = [tree.staged_path(runfile) for runfile in tree.tasks]
    command = [*options, *arguments, "--", *lintables]
    told = tell_kinds(
        [("playbook", path) for path in playbooks] + [("tasks", path) for path in tasks], stage
    )
    crashes = Crashes()
    logger = logging.getLogger("ansiblelint._internal.rules")
    # Options such as `-q` set the level of its parents, and would hide the warnings.
    logger.setLevel(logging.DEBUG if {"-v", "-vv"} & {*arguments} else logging.WARNING)
    crashes.watch(logger, config)
    sys.stderr.flush()
    try:
        with require_kinds(told, stage, config):
            programs.run("ansible-lint", command)
    finally:
        if crashes.messages:
            print(
                "rules_ansible: a rule of ansible-lint crashed, so problems could be missing."
                " `--test_arg=-vv` shows where:",
                *crashes.messages,
                sep="\n  ",
                file=sys.stderr,
            )
            sys.exit(1)


def tell_kinds(kinds: Iterable[tuple[str, str]], stage: Path) -> dict[str, str]:
    """Have ansible-lint take files for what the rules say they are.

    It goes by a file's name and directories, so it takes `playbook_steps.yml`
    for a playbook, and doesn't parse what is below `templates`. The project's
    own `kinds` still go first.

    Returns the kind of each path.
    """
    from ansiblelint.config import BASE_KINDS, DEFAULT_KINDS
    from ansiblelint.file_utils import find_project_root
    from wcmatch.glob import escape

    told: dict[str, str] = {}
    default, base = [], []
    for kind, path in kinds:
        file = stage / path
        # Handlers have rules of their own.
        if kind == "tasks" and file.parent.name == "handlers":
            kind = "handlers"
        pattern = escape(os.path.relpath(file, find_project_root([str(file.parent)])[0]))
        told[path] = kind
        default.append({kind: pattern})
        base.append({"text/yaml": pattern})
    DEFAULT_KINDS[:0] = default
    BASE_KINDS[:0] = base
    return told


@contextmanager
def require_kinds(told: Mapping[str, str], stage: Path, config: Path) -> Iterator[None]:
    """Fail unless ansible-lint, run in this context, takes each file for what it was told.

    This checks what ansible-lint itself reads from the configuration. To read it
    here as well would change the run: ansible-lint 26.8 takes the settings out
    of a cached copy, so whoever is second gets few of them.
    """
    from ansiblelint import cli
    from ansiblelint.config import options
    from ansiblelint.file_utils import kind_from_path

    read = cli.get_config
    was_read = False

    def get_config(arguments: list[str]) -> Any:
        nonlocal was_read
        was_read = True
        settings = read(arguments)
        options.kinds = _own_kinds(config)
        decided = {path for path in told if kind_from_path(stage / path)}
        options.kinds = settings.kinds
        for path, kind in told.items():
            taken = kind_from_path(stage / path)
            base = kind_from_path(stage / path, base=True)
            if base != "text/yaml" or (taken != kind and path not in decided):
                raise TreeError(
                    f"{path}: this version of ansible-lint takes the file for {taken!r} ({base!r}),"
                    f" though its rule says {kind!r}, so problems could be missing"
                )
        return settings

    cli.get_config = get_config
    try:
        yield
    finally:
        cli.get_config = read
        if not was_read:
            raise TreeError(
                "this version of ansible-lint doesn't read its configuration in the way that"
                " rules_ansible knows, so problems could be missing"
            )


def holds_steps(path: Path) -> bool:
    """Whether a file is a list of mappings, as task files and playbooks are."""
    import yaml

    try:
        document = yaml.compose(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return False
    return (
        isinstance(document, yaml.SequenceNode)
        and bool(document.value)
        and all(isinstance(item, yaml.MappingNode) for item in document.value)
    )


class Crashes(logging.Handler):
    """Notes the rules that raised. ansible-lint only logs that, and passes."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if str(record.msg).startswith("Ignored exception from"):
            self.messages.append(record.getMessage())

    def watch(self, logger: logging.Logger, path: Path) -> None:
        """Start, once a rule that raises has shown that this ansible-lint logs it so.

        `path` is any file.
        """
        from ansiblelint._internal.rules import BaseRule
        from ansiblelint.file_utils import Lintable

        def crash(*_):
            raise RuntimeError("a trial")

        methods = ("matchlines", "matchtasks", "matchyaml")
        members = {"version_changed": "1.0.0", **dict.fromkeys(methods, crash)}
        rule = type("Trial", (BaseRule,), members)()
        logger.addHandler(self)
        propagate, logger.propagate = logger.propagate, False
        try:
            rule.getmatches(Lintable(path))
        except RuntimeError:
            self.messages.clear()
        finally:
            logger.propagate = propagate
        if len(self.messages) != len(methods):
            raise TreeError(
                "this version of ansible-lint doesn't report a rule that crashes in the way that"
                " rules_ansible knows, so problems could be missing"
            )
        self.messages.clear()


def refuse_undescribed(paths: Iterable[str], stage: Path, config: Path) -> None:
    """Fail for plain files that read others, since nothing says whether those are here."""
    if not paths:
        return
    from ansiblelint.config import DEFAULT_KINDS, options
    from ansiblelint.file_utils import kind_from_path

    # The project's `kinds` can say that a file is only YAML. The defaults say it of any other.
    options.kinds = _own_kinds(config) + [
        {"any": pattern} if kind == "yaml" and pattern.startswith(("**/*.", "**/.*.")) else entry
        for entry in DEFAULT_KINDS
        for kind, pattern in entry.items()
    ]
    for path in paths:
        kind = kind_from_path(stage / path)
        if kind in ("playbook", "tasks", "handlers"):
            looks = f"ansible-lint takes this for a file of the kind {kind!r}"
        elif kind == "any" and holds_steps(stage / path):
            looks = "this looks like tasks or a playbook"
        else:
            continue
        raise TreeError(
            f"{path}: {looks}, which can read other files. Describe it with an `ansible_playbook`"
            " or `ansible_tasks`, and lint that. If it is something else, say so under `kinds` in"
            f" the configuration of ansible-lint, such as `- yaml: '**/{Path(path).name}'`"
        )


def _own_kinds(config: Path) -> list[dict[str, str]]:
    import yaml

    try:
        settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return []  # ansible-lint reports it.
    kinds = settings.get("kinds") if isinstance(settings, dict) else None
    return kinds if isinstance(kinds, list) else []


def to_lint(own: Iterable[str], playbooks: Sequence[str]) -> list[str]:
    """The playbooks, and the directories that have the other files.

    A file that is named is linted even if the project's configuration excludes
    it. One that is found in a directory isn't.
    """
    directories = {os.path.dirname(path) for path in {*own} - {*playbooks}}
    outermost = {
        directory
        for directory in directories
        if not any(parent in directories for parent in _parents(directory))
    }
    return [*playbooks, *sorted(directory or "." for directory in outermost)]


def others(staged: Iterable[str], own: Iterable[str]) -> list[str]:
    """Every staged file that isn't ours, and every directory without a file of ours.

    The directories are for the roles among them, which ansible-lint also checks
    as a whole if a file of ours is in a directory above.
    The files are there one by one, so that ansible-lint still reports one that is missing.
    """
    own = {*own}
    theirs = {*staged} - own
    kept = {parent for path in own for parent in _parents(path)}
    return sorted(theirs | {parent for path in theirs for parent in _parents(path)} - kept - {""})


def _parents(path: str) -> list[str]:
    parents = []
    while path:
        path = os.path.dirname(path)
        parents.append(path)
    return parents


def exactly(path: str) -> str:
    """A pattern for this path alone.

    ansible-lint excludes whatever starts with a pattern, so `roles/a` would
    exclude `roles/a_b` too. Nothing starts with a pattern that ends in brackets.
    """
    escaped = re.sub(r"([*?[])", r"[\1]", path[:-1])
    return f"{escaped}[{path[-1]}]"
