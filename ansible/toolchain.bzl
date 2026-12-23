"""Defines an Ansible toolchain."""

load("//ansible/private:run.bzl", "NOT_WINDOWS")
load("//ansible/private:toolchain.bzl", "ansible_toolchain_rule")

def ansible_toolchain(name, ansible_core, ansible_lint = None, deps = [], tags = [], visibility = None, **kwargs):
    """A controller made of Python packages, usually from your own lock file.

    Register it in `MODULE.bazel` with `register_toolchains("//<package>:<name>")`.
    The packages may come from any rules that provide the `PyInfo` of rules_py or
    rules_python.

    Args:
      name: the toolchain's name.
      ansible_core: the `ansible-core` package.
      ansible_lint: the `ansible-lint` package, needed only by lint targets.
      deps: more packages for the controller, such as a strategy plugin's.
      tags: tags of both targets.
      visibility: visibility of the toolchain.
      **kwargs: other `toolchain` attributes, such as `target_settings`.
    """
    ansible_toolchain_rule(
        name = name + ".packages",
        ansible_core = ansible_core,
        ansible_lint = ansible_lint,
        deps = deps,
        tags = tags + ["manual"],
        target_compatible_with = NOT_WINDOWS,
        visibility = ["//visibility:private"],
    )
    native.toolchain(
        name = name,
        toolchain = ":%s.packages" % name,
        toolchain_type = Label("//ansible:toolchain_type"),
        tags = tags,
        visibility = visibility,
        **kwargs,
    )
