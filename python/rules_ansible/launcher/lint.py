"""Runs ansible-lint on a part of a staged tree."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from rules_ansible.launcher import programs
from rules_ansible.launcher.tree import Tree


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
    sys.stderr.flush()
    programs.run("ansible-lint", [*options, *arguments, "--", *lintables])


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

    The directories are for the roles among them, which are checked as a whole.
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
