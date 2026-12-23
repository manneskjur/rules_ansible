"""Describes how to start a Python program without a launcher."""

load("@rules_py//py:defs.bzl", "PyInfo")

_TOOLCHAIN = "@bazel_tools//tools/python:toolchain_type"
_VERSION = "@rules_py//py:python_version"

def _path(ctx, file):
    return file.short_path[3:] if file.short_path.startswith("../") else ctx.workspace_name + "/" + file.short_path

def _python_launch_impl(ctx):
    runtime = ctx.toolchains[_TOOLCHAIN].py3_runtime
    library = ctx.attr.library
    sources = library[PyInfo].transitive_sources
    files = {_path(ctx, source): source.is_directory for source in sources.to_list()}
    roots = {}
    for root in library[PyInfo].imports.to_list():
        for path, is_directory in files.items():
            if is_directory and (root + "/").startswith(path + "/"):
                roots[root] = ""
                break
            if path.startswith(root + "/"):
                # Runfiles may exist only as a manifest of files, so this names one file below the root.
                roots[root] = path.removeprefix(root + "/")
                break
    description = ctx.actions.declare_file(ctx.label.name + ".json")
    ctx.actions.write(description, json.encode(struct(python = _path(ctx, runtime.interpreter), roots = roots)))
    runfiles = ctx.runfiles(
        [description, runtime.interpreter],
        transitive_files = depset(transitive = [runtime.files, sources]),
    )
    return [DefaultInfo(
        files = depset([description]),
        runfiles = runfiles.merge(library[DefaultInfo].default_runfiles),
    )]

python_launch = rule(
    implementation = _python_launch_impl,
    cfg = transition(
        implementation = lambda _settings, attr: {_VERSION: attr.python_version},
        inputs = [],
        outputs = [_VERSION],
    ),
    doc = "A JSON file with the runfiles paths of an interpreter and of a file in each import root of a library.",
    attrs = {
        "library": attr.label(mandatory = True, providers = [PyInfo]),
        "python_version": attr.string(mandatory = True),
    },
    toolchains = [_TOOLCHAIN],
)
