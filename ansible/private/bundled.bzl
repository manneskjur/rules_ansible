"""The packages that this ruleset locks for itself."""

load("@rules_py//py:defs.bzl", "PyInfo")
load(":libraries.bzl", "merge_libraries", "python_files", "python_library")

_GROUP = "@rules_ansible_packages//dep_group"

# The flag is one for all lock files, so the project may have set it to a group of its own.
_own_group = transition(
    implementation = lambda _settings, _attr: {_GROUP: "rules-ansible"},
    inputs = [],
    outputs = [_GROUP],
)

def _bundled_package_impl(ctx):
    packages = ctx.attr.package
    return merge_libraries([python_library(package) for package in packages]) + [
        DefaultInfo(runfiles = ctx.runfiles(transitive_files = depset(transitive = python_files(packages)))),
    ]

bundled_package = rule(
    implementation = _bundled_package_impl,
    doc = "A package from requirements/uv.lock, whatever lock file the project uses.",
    attrs = {"package": attr.label(cfg = _own_group, mandatory = True, providers = [PyInfo])},
)
