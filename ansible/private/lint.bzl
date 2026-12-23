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
    own = [ctx.file.src] + [
        file
        for target in ctx.attr.data
        if AnsibleInfo not in target
        for file in target[DefaultInfo].files.to_list()
        if not file.short_path.startswith("../")
    ]
    return [
        info,
        AnsibleLintConfigInfo(config = ctx.file.config, own = own, src = ctx.file.src),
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

def _has_tasks(entry, path):
    if entry.role == None:
        return entry.kinds.get(path) == "tasks"
    below = path.removeprefix(entry.role + "/") if entry.role else path
    return below.startswith(("tasks/", "handlers/")) and below.endswith((".yml", ".yaml"))

def _ansible_lint_files_impl(ctx):
    target = ctx.attr.target
    config = ctx.attr.config[AnsibleLintConfigInfo]
    workspace = ctx.workspace_name
    playbooks = []
    tasks = []
    plain = []
    if AnsibleEntryInfo in target:
        entry = target[AnsibleEntryInfo]
        paths = {path: None for path in entry.unit.files}
        named = {staged_path(file): file for file in entry.files}
        if entry.role != None and len(named) < len(paths):
            fail("%s: %s is a part of the role. Name the target with all of it, which ends in `.all`" % (ctx.label, target.label))
        playbooks = [file for path, file in named.items() if entry.kinds.get(path) == "playbook"]
        tasks = [file for path, file in named.items() if _has_tasks(entry, path)]
    elif AnsibleLintConfigInfo in target:
        paths = {staged_path(file): None for file in target[AnsibleLintConfigInfo].own}
    elif AnsibleInfo in target:
        fail("%s: %s can't be linted as a whole. Name its files instead" % (ctx.label, target.label))
    else:
        plain = target[DefaultInfo].files.to_list()
        paths = {staged_path(file): None for file in plain}

    def own_file(file):
        return runfile_path(file, workspace) if staged_path(file) in paths else None

    # Not `require_met`: a shared role is linted without what its callers supply.
    info = merge_ansible_infos(ansible_infos([target, ctx.attr.config]))
    return tree_providers(
        ctx,
        info,
        [],
        # ansible-lint says nothing about most files that it doesn't find, so
        # the test can't run unless every reference has its edge.
        inputs = info.checks,
        more = [
            ("own", info.files, own_file),
            ("playbook", playbooks, None),
            ("tasks", tasks, None),
            ("plain", plain, None),
            ("lint-config", [config.src], None),
            ("config", [config.config] if config.config else [], None),
        ],
    )

_ansible_lint_files = rule(
    implementation = _ansible_lint_files_impl,
    attrs = {
        "config": attr.label(mandatory = True, providers = [AnsibleInfo, AnsibleLintConfigInfo]),
        "target": attr.label(allow_files = True, mandatory = True),
    },
    provides = [AnsibleInfo, PyInfo],
)

def ansible_lint_test(name, target, config, args = [], tags = [], **kwargs):
    """Runs ansible-lint on one role, playbook, inventory or set of files.

    The test sees everything that `target` reaches, but reports only on the
    target's own files. Give everything that you lint a test of its own.
    ansible-lint also checks the syntax of a playbook or role, so no other test
    has to.

    Name the configuration itself as the target of one test, for its own YAML.
    A file that no rule describes, such as `requirements.yml`, can be a target
    too, or several in a `filegroup`. Playbooks and task files need their rules,
    which know what they read.

    The test can't run while a reference in what it reaches lacks its edge: a
    file that ansible-lint doesn't find could hide problems.

    Args:
      name: the target's name.
      target: an `ansible_playbook`, `ansible_tasks`, `ansible_inventory`, the `<name>.all` of an `ansible_role`, an `ansible_lint_config`, or plain files.
      config: an `ansible_lint_config`.
      args: more arguments for ansible-lint.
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
    run_tree(ansible_program_test, name, "ansible-lint", ":%s.files" % name, [], ["--mode=lint"], args, kwargs)
