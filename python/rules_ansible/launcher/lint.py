"""Runs ansible-lint on a part of a staged tree."""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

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
    refuse_undescribed([tree.staged_path(runfile) for runfile in tree.plain], stage)
    tell_kinds([tree.staged_path(runfile) for runfile in tree.tasks], stage)
    crashes = Crashes()
    logger = logging.getLogger("ansiblelint._internal.rules")
    # Options such as `-q` set the level of its parents, and would hide the warnings.
    logger.setLevel(logging.DEBUG if {"-v", "-vv"} & {*arguments} else logging.WARNING)
    logger.addHandler(crashes)
    sys.stderr.flush()
    try:
        programs.run("ansible-lint", [*options, *arguments, "--", *lintables])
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


def tell_kinds(tasks: Iterable[str], stage: Path) -> None:
    """Have ansible-lint take files for tasks that it would take for any YAML.

    It knows a file outside a `tasks` directory as tasks only if it comes from
    the playbook that includes it. The project's own `kinds` go first, and so
    does every default but the one for any YAML.
    """
    from ansiblelint.config import DEFAULT_KINDS
    from ansiblelint.file_utils import find_project_root
    from wcmatch.glob import escape

    any_yaml = next(
        i for i, kind in enumerate(DEFAULT_KINDS) if kind.get("yaml", "")[:5] == "**/*."
    )
    DEFAULT_KINDS[any_yaml:any_yaml] = [
        {
            "tasks": escape(
                os.path.relpath(stage / path, find_project_root([str((stage / path).parent)])[0])
            )
        }
        for path in tasks
    ]


class Crashes(logging.Handler):
    """Notes the rules that raised. ansible-lint only logs that, and passes."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if str(record.msg).startswith("Ignored exception from"):
            self.messages.append(record.getMessage())


def refuse_undescribed(paths: Iterable[str], stage: Path) -> None:
    """Fail for plain files that read others, since nothing says whether those are here."""
    if not paths:
        return
    from ansiblelint.file_utils import Lintable

    for path in paths:
        kind = Lintable(stage / path).kind
        if kind in ("playbook", "tasks", "handlers"):
            raise TreeError(
                f"{path}: ansible-lint takes this for a file of the kind {kind!r}, which can read"
                " others. Describe it with an `ansible_playbook` or `ansible_tasks`, and lint that"
            )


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
