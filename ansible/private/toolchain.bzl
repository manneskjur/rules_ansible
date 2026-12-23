"""The Ansible toolchain."""

load("@rules_python//python:defs.bzl", "PyInfo")
load("@rules_python//python/api:api.bzl", "py_common")
load(":controller.bzl", "python_files")

TOOLCHAIN_TYPE = Label("//ansible:toolchain_type")

def _merge_python(ctx, targets):
    """DefaultInfo and PyInfo of the union of Python `targets`."""
    api = py_common.get(ctx)
    return [
        DefaultInfo(
            files = depset(transitive = [t[DefaultInfo].files for t in targets]),
            runfiles = ctx.runfiles(transitive_files = depset(transitive = python_files(targets))).merge_all(
                # For their symlinks.
                [t[DefaultInfo].default_runfiles for t in targets],
            ),
        ),
        api.merge_py_infos([t[PyInfo] for t in targets]),
    ]

def _toolchain_impl(ctx):
    return [platform_common.ToolchainInfo(
        controller = [ctx.attr.ansible_core] + ctx.attr.deps,
        lint = ctx.attr.ansible_lint,
    )]

ansible_toolchain_rule = rule(
    implementation = _toolchain_impl,
    attrs = {
        "ansible_core": attr.label(mandatory = True, providers = [PyInfo]),
        "ansible_lint": attr.label(providers = [PyInfo]),
        "deps": attr.label_list(providers = [PyInfo]),
    },
)

def _current_impl(ctx):
    toolchain = ctx.toolchains[TOOLCHAIN_TYPE]
    targets = list(toolchain.controller)
    if ctx.attr.lint:
        if not toolchain.lint:
            fail("The registered Ansible toolchain has no `ansible_lint`; name one in `ansible_toolchain`.")
        targets.append(toolchain.lint)
    return _merge_python(ctx, targets)

current_ansible = rule(
    implementation = _current_impl,
    doc = "The registered toolchain's packages, as a Python library.",
    attrs = {"lint": attr.bool(doc = "Also include ansible-lint.")} | py_common.API_ATTRS,
    toolchains = [TOOLCHAIN_TYPE],
)
