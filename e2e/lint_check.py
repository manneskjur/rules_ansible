"""What the tests of ansible-lint find, one target at a time, and what they refuse."""

from __future__ import annotations

import re
import shutil
from concurrent.futures import ThreadPoolExecutor

from harness import E2E, Workspace

BAD_TASKS = """
- ansible.builtin.command: echo {{not_spaced}}

- name: SHOUTED
  ansible.builtin.debug:
    msg: loud
"""
# By themselves, their names say something else to ansible-lint, so `everything_test` leaves them out.
MISJUDGED = {
    "helpers/my_playbook_steps.yml",
    "includes/templates/steps.yml",
    "roles/app/tasks/templates/render.yml",
}
FINDING = re.compile(r"^([\w./-]+):(\d+(?::\d+)?): (\S+?): ", re.MULTILINE)
WARNING = re.compile(r"^([\w./-]+):.*\(warning\)$", re.MULTILINE)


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


def keeps_settings(workspace: Workspace) -> None:
    """Every setting of a project's `.ansible-lint` counts, whichever ansible-lint reads it.

    Without any one of them, the findings would differ.
    """
    workspace.test("//lint:calm_lint_test")
    names = ("calm_lint_test", "loud_lint_test", "site_lint_test", "together_test")
    labels = [f"//lint:{name}" for name in names]
    found = findings(workspace, *labels)
    warned = {
        name: WARNING.findall(
            (workspace.root / "bazel-testlogs/lint" / name / "test.log").read_text()
        )
        for name in names
    }
    # Nothing of `skip_list`, `exclude_paths` or a stricter `profile`.
    expected = {
        "calm_lint_test": {("tasks/calm.yml", "5", "command-instead-of-module")},  # `warn_list`
        "loud_lint_test": {("tasks/loud.yml", "2", "no-shouting")},  # `rulesdir`, `enable_list`
        "site_lint_test": {("settings/names.yml", "2:1", "var-naming[pattern][/]")},  # `kinds`
    }
    expected["together_test"] = set().union(*expected.values())
    assert found == {f"//lint:{name}": lines for name, lines in expected.items()}, found
    calm = ["tasks/calm.yml"]
    assert warned == {
        "calm_lint_test": calm,
        "loud_lint_test": [],
        "site_lint_test": [],
        "together_test": calm,
    }, warned


def keeps_settings_with_own_lock() -> None:
    with Workspace("own_lock") as workspace:
        keeps_settings(workspace)


def finds() -> None:
    with Workspace("lint") as workspace:
        everything = "//:everything_test"
        ran, _ = workspace.test("//...")
        one_by_one = ran - {everything}
        assert len(one_by_one) == 12, ran

        # An edit reruns the tests of what reaches the file, and no others.
        defaults = workspace.root / "roles/base/defaults/main.yml"
        defaults.write_text(defaults.read_text() + "base_group: nobody\n")
        ran, cached = workspace.test("//...")
        assert cached == {
            f"//:{name}_lint_test"
            for name in ("hooks", "inventory", "lint_config", "requirements", "shared", "steps")
        }, cached

        # Mistakes in every file are found once, each by the test of the target that has the file.
        task_files = {workspace.root / path for path in {"prepare.yml", *MISJUDGED}}
        lengths = {}
        for tasks in task_files | {*workspace.root.glob("**/tasks/*.yml")}:
            path = tasks.relative_to(workspace.root).as_posix()
            lengths[path] = len(tasks.read_text().splitlines())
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
            for path in workspace.files("*.yml", "*.yaml", ".ansible-lint", ".yamllint")
            if path != "group_vars/vault.yml"  # The configuration excludes it.
        }
        for path in written:
            file = workspace.root / path
            file.write_text(file.read_text() + "# Spaces end this line.  \n")
        found = findings(workspace, *sorted(one_by_one), everything)
        together = found.pop(everything)
        separate = [finding for part in found.values() for finding in part]
        misjudged = {finding for finding in separate if finding[0] in MISJUDGED}
        # The rule, and the line among those that were added.
        added = {
            path: {
                (rule, int(line.partition(":")[0]) - length)
                for file, line, rule in separate
                if file == path
            }
            for path, length in lengths.items()
        }
        expected = added["shared/tasks/announce.yml"]
        assert ("no-shouting", 4) in expected, expected
        for path in MISJUDGED:
            assert added[path] == expected, (path, added[path], expected)
        separate = [finding for finding in separate if finding not in misjudged]
        written -= MISJUDGED
        assert set(separate) == together, set(separate) ^ together
        assert len(separate) == len(together), "a finding is reported by two tests"
        files = {finding[0] for finding in together}
        assert files == written | {"roles/app_db"}, files ^ (written | {"roles/app_db"})
        assert any(rule == "no-shouting" for _, _, rule in together), together


def refuses_mistakes() -> None:
    with Workspace("lint") as workspace:
        shutil.copytree(E2E / "own_lock/lint", workspace.root / "lint")
        keeps_settings(workspace)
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
        refuses("roles/app/BUILD.bazel", f'"//:shared.{announce}",', "", app, announce)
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
            "site.yml: this looks like",
        )
        # Nor what a file reads that only looks like tasks, unless the project says what it is.
        steps = workspace.root / "misc/steps.yml"
        steps.parent.mkdir()
        steps.write_text("---\n- name: Say it\n  ansible.builtin.debug:\n    msg: Said\n")
        named = ("BUILD.bazel", '"requirements.yml",\n)', '"misc/steps.yml",\n)')
        refuses(*named, "//:requirements_lint_test", "misc/steps.yml: this looks like tasks")
        workspace.replace(".ansible-lint", "profile:", "kinds:\n  - yaml: '**/steps.yml'\nprofile:")
        workspace.replace(*named)
        workspace.test("//:requirements_lint_test")
        workspace.replace(named[0], named[2], named[1])
        # A list can also be of a kind that ansible-lint knows.
        (workspace.root / "requirements.yml").write_text(
            "---\n- name: a.role\n  src: https://example.com/role.tar.gz\n"
        )
        workspace.test("//:requirements_lint_test")
        refuses(
            "BUILD.bazel",
            '"requirements.yml",\n)',
            '":config",\n)',
            "//:requirements_lint_test",
            "Name its files instead",
        )
        part = '":app.all"'
        refuses("roles/app/BUILD.bazel", part, '":app"', app, "Name the target with all of it")


# Each has a copy of the project and a Bazel server of its own.
with ThreadPoolExecutor() as pool:
    for part in [*map(pool.submit, (finds, refuses_mistakes, keeps_settings_with_own_lock))]:
        part.result()

print("lint: ok")
