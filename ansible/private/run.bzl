"""Targets that run an Ansible program."""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":controller.bzl", "refuse_libraries")
load(":tree.bzl", "ansible_tree")

NOT_WINDOWS = select({
    # Ansible has no Windows controller.
    Label("@platforms//os:windows"): [Label("@platforms//:incompatible")],
    "//conditions:default": [],
})

_LAUNCHER = Label("//python/rules_ansible/launcher:run")
_LINT_LAUNCHER = Label("//python/rules_ansible/launcher:run_lint")

def _program_impl(ctx):
    launcher = ctx.attr.launcher[DefaultInfo]
    executable = ctx.actions.declare_file(ctx.label.name)
    ctx.actions.symlink(output = executable, target_file = launcher.files_to_run.executable, is_executable = True)
    data = ctx.attr.data
    refuse_libraries(ctx.label, "data", data)
    return [
        DefaultInfo(
            executable = executable,
            runfiles = ctx.runfiles(ctx.files.data).merge_all(
                [launcher.default_runfiles] + [target[DefaultInfo].default_runfiles for target in data],
            ),
        ),
        RunEnvironmentInfo(
            environment = {name: ctx.expand_location(value, data) for name, value in ctx.attr.env.items()},
            inherited_environment = ctx.attr.env_inherit,
        ),
    ]

# The launcher configures itself. If the program did, the content would be built
# and checked in a second configuration.
_PROGRAM_ATTRS = {
    "data": attr.label_list(allow_files = True),
    "env": attr.string_dict(),
    "env_inherit": attr.string_list(),
    "launcher": attr.label(mandatory = True),
}

ansible_program = rule(implementation = _program_impl, attrs = _PROGRAM_ATTRS, executable = True)
ansible_program_test = rule(implementation = _program_impl, attrs = _PROGRAM_ATTRS, test = True)

def _program(rule, name, tool, deps, srcs, executables, config, supplies, options, tool_args, kwargs):
    ansible_tree(
        name = name + ".files",
        srcs = srcs,
        config = config,
        executables = executables,
        python_deps = kwargs.pop("python_deps", []),
        supplies = supplies,
        deps = deps,
        tags = ["manual"],
        testonly = rule == ansible_program_test or kwargs.get("testonly", False),
        visibility = ["//visibility:private"],
        target_compatible_with = NOT_WINDOWS,
    )
    if config:
        options = options + ["--config=$(rlocationpath %s)" % config]
    run_tree(rule, name, tool, ":%s.files" % name, [config] if config else [], options, tool_args, kwargs)

def run_tree(rule, name, tool, tree, data, options, tool_args, kwargs):
    """Declares a target that runs a program on a staged tree.

    Args:
      rule: `ansible_program` or `ansible_program_test`.
      name: the target's name.
      tool: the program.
      tree: the label of the tree.
      data: labels that `options` need.
      options: options of the launcher.
      tool_args: the program's arguments.
      kwargs: other attributes of the target.
    """
    rule(
        name = name,
        args = ["--tool=" + tool, "--tree=$(rlocationpath %s)" % tree] + options + ["--"] + tool_args,
        data = [tree] + data + kwargs.pop("data", []),
        launcher = _LINT_LAUNCHER if tool == "ansible-lint" else _LAUNCHER,
        target_compatible_with = kwargs.pop("target_compatible_with", []) + NOT_WINDOWS,
        **kwargs,
    )

def ansible_binary(name, tool = "ansible-playbook", deps = [], config = None, args = [], **kwargs):
    """A runnable Ansible program with its interpreter, packages and collections from Bazel.

    `bazel run` starts it in the directory it was called from, on the files
    there, with the caller's home directory and environment. Collections come
    only from `deps`: those installed for the user or the system are hidden.

    Args:
      name: the target's name.
      tool: the program, such as `ansible-playbook`, `ansible-galaxy` or `ansible-lint`.
      deps: Ansible targets, such as fetched collections.
      config: the `ansible_config` or `ansible.cfg` to use. Without one, Ansible searches for its own.
      args: arguments put before those given to `bazel run`.
      **kwargs: `data`, `env`, `env_inherit`, the attributes of any target, and `python_deps`, more Python libraries for the controller.
    """
    _program(ansible_program, name, tool, deps, [], [], config, {}, ["--mode=run"], args, kwargs)

def without_network(tags):
    """Adds the tag that blocks the network, unless `tags` say otherwise."""
    return tags if "requires-network" in tags or "block-network" in tags else tags + ["block-network"]

def ansible_test(name, args, tool = "ansible-playbook", deps = [], srcs = [], executables = [], config = None, supplies = {}, directory = None, require_modes = None, tags = [], **kwargs):
    """Runs an Ansible program on a staged tree; it passes if the program succeeds.

    The program sees only the files declared here, staged with fixed modes, an
    empty home directory and the collections in `deps`. It uses no `ansible.cfg`
    but `config`, and none of the inventories, roles and plugins that Ansible
    looks for in `/etc/ansible` and `/usr/share/ansible`. Modules run under the
    toolchain's Python, unless the inventory, a variable,
    `ANSIBLE_PYTHON_INTERPRETER` in `env` or a path in `config` names another.
    The network is blocked where Bazel's sandbox can.

    Args:
      name: the target's name.
      args: the program's arguments. Paths are relative to `directory`.
      tool: the program.
      deps: Ansible targets to stage, including collections.
      srcs: more files to stage.
      executables: more files to stage with mode 0755.
      config: the `ansible_config` or `ansible.cfg` to use.
      supplies: files for the unmet references of `deps`, as for `ansible_tree`.
      directory: the staged directory to start in, relative to the workspace. Defaults to this package.
      require_modes: whether the test's file system has to keep file modes. By default, it only has to keep
        which files are executable, because some remote workers keep no more. `True` asks for exact modes, for a
        test that depends on them, as `mode: preserve` does. `False` asks for nothing.
      tags: Bazel tags. Add `requires-network` to allow the network.
      **kwargs: `data`, `env`, `env_inherit`, the attributes of any test, and `python_deps`, more Python libraries for the controller.
    """
    options = [
        "--mode=test",
        "--directory=" + shell.quote(native.package_name() if directory == None else directory),
    ]
    if require_modes != False:
        options.append("--modes=" + ("ALL" if require_modes else "EXECUTABLE"))
    kwargs["tags"] = without_network(tags)
    _program(ansible_program_test, name, tool, deps, srcs, executables, config, supplies, options, args, kwargs)
