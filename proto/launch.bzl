"""Describes how to start a Python program without rules_python's launcher."""

load("@rules_python//python:defs.bzl", "PyInfo")
load("@rules_python//python:py_runtime_info.bzl", "PyRuntimeInfo")

def _path(ctx, file):
    return file.short_path[3:] if file.short_path.startswith("../") else ctx.workspace_name + "/" + file.short_path

def _impl(ctx):
    program = ctx.attr.program[0]
    runtime = program[PyRuntimeInfo]
    sources = program[PyInfo].transitive_sources.to_list()
    roots = {}
    for root in program[PyInfo].imports.to_list():
        # Runfiles may exist only as a manifest of files, so name one file below each.
        for source in sources:
            path = _path(ctx, source)
            if path.startswith(root + "/"):
                roots[root] = path[len(root) + 1:]
                break
    out = ctx.actions.declare_file(ctx.label.name + ".json")
    ctx.actions.write(out, json.encode(struct(python = _path(ctx, runtime.interpreter), roots = roots)))
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles([out, runtime.interpreter], transitive_files = depset(transitive = [runtime.files, program[PyInfo].transitive_sources])))]

launch = rule(
    implementation = _impl,
    attrs = {"program": attr.label_list(providers = [PyInfo, PyRuntimeInfo])},
)
