"""What the tests of ansible-lint find, one target at a time, and what they refuse."""

from __future__ import annotations

import re

from harness import Workspace

BAD_TASKS = """
- ansible.builtin.command: echo {{not_spaced}}

- name: SHOUTED
  ansible.builtin.debug:
    msg: loud
"""
FINDING = re.compile(r"^([\w./-]+):(\d+(?::\d+)?): (\S+?): ", re.MULTILINE)


def findings(workspace: Workspace, *targets: str) -> dict[str, set[tuple[str, ...]]]:
    """What each test reports."""
    workspace.bazel("test", "--keep_going", "--test_arg=--format=pep8", *targets)
    logs = workspace.root / "bazel-testlogs"
    labels = workspace.query(f"tests(set({' '.join(targets)}))")
    found = {}
    for label in labels:
        package, _, name = label.removeprefix("//").partition(":")
        text = (logs / package / name / "test.log").read_text()
        assert "files processed" in text, text
        found[label] = {match.groups() for match in FINDING.finditer(text)}
    return found


with Workspace("lint") as workspace:
    everything = "//:everything_test"
    ran, _ = workspace.test("//...")
    one_by_one = ran - {everything}
    assert len(one_by_one) == 7, ran

    # An edit reruns the tests of what reaches the file, and no others.
    defaults = workspace.root / "roles/base/defaults/main.yml"
    defaults.write_text(defaults.read_text() + "base_group: nobody\n")
    ran, cached = workspace.test("//...")
    assert cached == {"//:inventory_lint_test", "//:shared_lint_test"}, cached

    # Mistakes in every file are found once, each by the test of the target that has the file.
    for tasks in workspace.root.glob("**/tasks/*.yml"):
        tasks.write_text(tasks.read_text() + BAD_TASKS)
    for variables in [
        *workspace.root.glob("roles/*/defaults/main.yml"),
        *workspace.root.glob("**/group_vars/all.yml"),
    ]:
        variables.write_text(variables.read_text() + "BadName: 1\n")
    for playbook in ("site.yml", "database.yml"):
        workspace.replace(playbook, "- name: Install", "- name: install")
    found = findings(workspace, *sorted(one_by_one), everything)
    together = found.pop(everything)
    separate = [finding for part in found.values() for finding in part]
    assert set(separate) == together, set(separate) ^ together
    assert len(separate) == len(together), "a finding is reported by two tests"
    files = {finding[0] for finding in together}
    assert {"roles/app/tasks/main.yml", "roles/app_db/tasks/main.yml", "site.yml"} <= files, files
    assert {"group_vars/all.yml", "inventory/group_vars/all.yml"} <= files, files
    assert any(rule == "no-shouting" for _, _, rule in together), together

with Workspace("lint") as workspace:
    app, base = "//roles/app:lint_test", "//roles/base:lint_test"

    def refuses(path: str, old: str, new: str, target: str, *messages: str) -> None:
        original = (workspace.root / path).read_text()
        workspace.replace(path, old, new)
        for flags in ([], ["--norun_validations"]):
            output = workspace.fails("test", "--test_output=errors", *flags, target)
            for message in messages:
                assert message in output, f"expected {message!r} in:\n{output}"
        (workspace.root / path).write_text(original)

    # A missing edge, of the role or of one that it runs. ansible-lint itself says nothing about the first.
    announce = "shared/tasks/announce.yml"
    refuses("roles/app/BUILD.bazel", f'["//:shared.{announce}"]', "[]", app, announce)
    refuses("roles/base/BUILD.bazel", '["tasks/platform.yml"]', "[]", app, "tasks/platform.yml")
    # Nor can a declaration hide a file that the syntax check reads.
    absent = "../../../shared/tasks/absent.yml"
    tasks = workspace.root / "roles/base/tasks/platform.yml"
    tasks.write_text(
        f"{tasks.read_text()}\n- name: Read a file that isn't there\n"
        f"  ansible.builtin.import_tasks: {absent}\n"
    )
    refuses(
        "roles/base/BUILD.bazel",
        "    visibility =",
        f'    runtime_paths = ["tasks/platform.yml::{absent}"],\n    visibility =',
        base,
        "tasks/absent.yml",
    )
    part = '":app.all"'
    refuses("roles/app/BUILD.bazel", part, '":app"', app, "Name the target with all of it")

print("lint: ok")
