"""Tests that run ansible-lint on one role, playbook or the like."""

load("@rules_py//py:defs.bzl", "PyInfo")
load("//ansible:providers.bzl", "AnsibleEntryInfo", "AnsibleInfo", "AnsibleLintConfigInfo")
load(":content.bzl", "ansible_infos", "merge_ansible_infos")
load(":controller.bzl", "controller_python")
load(":libraries.bzl", "PYTHON_LIBRARY", "python_programs")
load(":resolver.bzl", "staged_path")
load(":run.bzl", "NOT_WINDOWS", "ansible_program_test", "run_tree", "without_network")
load(":tree.bzl", "runfile_path", "tree_providers")

def _ansible_lint_config_impl(ctx):
    config = [ctx.attr.config] if ctx.attr.config else []
    info = merge_ansible_infos(
        ansible_infos(config + ctx.attr.data),
        files = [ctx.file.src],
        python = ctx.attr.deps,
    )
    return [
        info,
        AnsibleLintConfigInfo(config = ctx.file.config, src = ctx.file.src),
        DefaultInfo(files = depset([ctx.file.src])),
    ]

ansible_lint_config = rule(
    implementation = _ansible_lint_config_impl,
    doc = """How `ansible_lint_test` runs ansible-lint.

The tests use the project's own configuration as it is. ansible-lint starts in
the directory that has it, or in the one above if that is `.config`.""",
    attrs = {
        "config": attr.label(allow_single_file = True, doc = "The `ansible_config` or `ansible.cfg` to use, for settings such as `roles_path`."),
        "data": attr.label_list(allow_files = True, doc = "What the configuration names: `.yamllint`, the files of `rulesdir`, or collections."),
        "deps": attr.label_list(aspects = [python_programs], cfg = controller_python, doc = "Python libraries that rules of the project's own import, built for the controller's Python.", providers = PYTHON_LIBRARY),
        "src": attr.label(allow_single_file = True, doc = "The configuration, such as `.ansible-lint`.", mandatory = True),
    },
    provides = [AnsibleInfo, AnsibleLintConfigInfo],
)

def _ansible_lint_files_impl(ctx):
    target = ctx.attr.target
    entry = target[AnsibleEntryInfo]
    config = ctx.attr.config[AnsibleLintConfigInfo]
    own = {path: None for path in entry.unit.files}
    named = {staged_path(file): file for file in entry.files}
    if entry.role != None and len(named) < len(own):
        fail("%s: %s is a part of the role. Name the target with all of it, which ends in `.all`" % (ctx.label, target.label))
    workspace = ctx.workspace_name

    def own_file(file):
        return runfile_path(file, workspace) if staged_path(file) in own else None

    # Not `require_met`: a shared role is linted without what its callers supply.
    info = merge_ansible_infos([target[AnsibleInfo], ctx.attr.config[AnsibleInfo]])
    return tree_providers(
        ctx,
        info,
        [],
        # ansible-lint says nothing about most files that it doesn't find, so
        # the test can't run unless every reference has its edge.
        inputs = info.checks,
        more = [
            ("own", info.files, own_file),
            ("playbook", [file for path, file in named.items() if entry.kinds.get(path) == "playbook"], None),
            ("lint-config", [config.src], None),
            ("config", [config.config] if config.config else [], None),
        ],
    )

_ansible_lint_files = rule(
    implementation = _ansible_lint_files_impl,
    attrs = {
        "config": attr.label(mandatory = True, providers = [AnsibleInfo, AnsibleLintConfigInfo]),
        "target": attr.label(mandatory = True, providers = [AnsibleInfo, AnsibleEntryInfo]),
    },
    provides = [AnsibleInfo, PyInfo],
)

def ansible_lint_test(name, target, config, args = [], require_modes = True, tags = [], **kwargs):
    """Runs ansible-lint on one role, playbook, inventory or set of task files.

    The test sees everything that `target` reaches, but reports only on the
    target's own files. Give everything that you lint a test of its own.
    ansible-lint also checks the syntax of a playbook or role, so no other test
    has to.

    The test can't run while a reference in what it reaches lacks its edge: a
    file that ansible-lint doesn't find could hide problems.

    Args:
      name: the target's name.
      target: an `ansible_playbook`, `ansible_tasks`, `ansible_inventory`, or the `<name>.all` of an `ansible_role`.
      config: an `ansible_lint_config`.
      args: more arguments for ansible-lint.
      require_modes: as for `ansible_test`.
      tags: as for `ansible_test`.
      **kwargs: `env`, `env_inherit`, and the attributes of any test.
    """
    _ansible_lint_files(
        name = name + ".files",
        config = config,
        tags = ["manual"],
        target = target,
        target_compatible_with = NOT_WINDOWS,
        testonly = True,
        visibility = ["//visibility:private"],
    )
    kwargs["tags"] = without_network(tags)
    options = ["--mode=lint"] + ([] if require_modes else ["--any-modes"])
    run_tree(ansible_program_test, name, "ansible-lint", ":%s.files" % name, [], options, args, kwargs)
