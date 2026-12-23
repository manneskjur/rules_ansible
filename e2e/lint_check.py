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
    assert len(one_by_one) == 10, ran

    # An edit reruns the tests of what reaches the file, and no others.
    defaults = workspace.root / "roles/base/defaults/main.yml"
    defaults.write_text(defaults.read_text() + "base_group: nobody\n")
    ran, cached = workspace.test("//...")
    assert cached == {
        f"//:{name}_lint_test" for name in ("inventory", "lint_config", "requirements", "shared")
    }, cached

    # Mistakes in every file are found once, each by the test of the target that has the file.
    for tasks in [workspace.root / "prepare.yml", *workspace.root.glob("**/tasks/*.yml")]:
        tasks.write_text(tasks.read_text() + BAD_TASKS)
    for variables in [
        *workspace.root.glob("roles/*/defaults/main.yml"),
        *workspace.root.glob("**/group_vars/all.yml"),
    ]:
        variables.write_text(variables.read_text() + "BadName: 1\n")
    for playbook in ("site.yml", "database.yml"):
        workspace.replace(playbook, "- name: Install", "- name: install")
    # This one is reported for the role's directory, not for a file.
    workspace.replace(
        "roles/app_db/meta/main.yml", "galaxy_info:\n", "galaxy_info:\n  role_name: App-DB\n"
    )
    written = {
        path
        for path in workspace.files("*.yml", ".ansible-lint", ".yamllint")
        if path != "group_vars/vault.yml"  # The configuration excludes it.
    }
    for path in written:
        file = workspace.root / path
        file.write_text(file.read_text() + "# Spaces end this line.  \n")
    found = findings(workspace, *sorted(one_by_one), everything)
    together = found.pop(everything)
    separate = [finding for part in found.values() for finding in part]
    assert set(separate) == together, set(separate) ^ together
    assert len(separate) == len(together), "a finding is reported by two tests"
    files = {finding[0] for finding in together}
    assert files == written | {"roles/app_db"}, files ^ (written | {"roles/app_db"})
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
    written = tasks.read_text()
    tasks.write_text(
        f"{written}\n- name: Read a file that isn't there\n"
        f"  ansible.builtin.import_tasks: {absent}\n"
    )
    refuses(
        "roles/base/BUILD.bazel",
        "    visibility =",
        f'    runtime_paths = ["tasks/platform.yml::{absent}"],\n    visibility =',
        base,
        "tasks/absent.yml",
    )
    tasks.write_text(written)

    # A rule that crashes finds nothing, and ansible-lint passes.
    rule = "lint_rules/no_shouting.py"
    crash = "Ignored exception from NoShoutingRule.matchtasks"
    for arguments in ([], ["--test_arg=-q"]):
        original = (workspace.root / rule).read_text()
        workspace.replace(
            rule, "return is_loud(", 'raise ValueError("oops")\n        return is_loud('
        )
        output = workspace.fails("test", "--test_output=errors", *arguments, base)
        assert crash in output, output
        assert "a rule of ansible-lint crashed" in output, output
        (workspace.root / rule).write_text(original)

    # Nothing knows what a playbook reads that has no rule of its own.
    refuses(
        "BUILD.bazel",
        '"requirements.yml",\n)',
        '"site.yml",\n)',
        "//:requirements_lint_test",
        "'playbook'",
    )
    refuses(
        "BUILD.bazel",
        '"requirements.yml",\n)',
        '":config",\n)',
        "//:requirements_lint_test",
        "Name its files instead",
    )
    part = '":app.all"'
    refuses("roles/app/BUILD.bazel", part, '":app"', app, "Name the target with all of it")

print("lint: ok")
