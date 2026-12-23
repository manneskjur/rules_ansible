"""The configuration of what the controller imports."""

load("@rules_ansible_settings//:settings.bzl", "PYTHON_VERSION")
load("//ansible:providers.bzl", "AnsibleInfo")
load(":libraries.bzl", "is_library")

_VERSION = "@rules_py//py:python_version"

# rules_py keeps this one the same as its own, for what still selects on it.
_RULES_PYTHON_VERSION = "@rules_python//python/config_settings:python_version"

def _controller_python_impl(_settings, _attr):
    return {
        _RULES_PYTHON_VERSION: PYTHON_VERSION,
        _VERSION: PYTHON_VERSION,
    }

# Only Python libraries go through it. Content does not depend on the version,
# and would be checked once for each configuration it is built in.
controller_python = transition(
    implementation = _controller_python_impl,
    inputs = [],
    outputs = [_RULES_PYTHON_VERSION, _VERSION],
)

_PRECOMPILE = "@rules_py//py:precompile"

def _controller_bytecode_impl(settings, attr):
    return _controller_python_impl(settings, attr) | {_PRECOMPILE: "pycache"}

_controller_bytecode = transition(
    implementation = _controller_bytecode_impl,
    inputs = [],
    outputs = [_PRECOMPILE, _RULES_PYTHON_VERSION, _VERSION],
)

_PYTHON_TOOLCHAIN = "@bazel_tools//tools/python:toolchain_type"

def _standard_library_bytecode_impl(ctx):
    toolchain = ctx.toolchains[_PYTHON_TOOLCHAIN]
    runtime = getattr(toolchain, "py3_runtime", None) if toolchain else None
    files = runtime.files.to_list() if runtime and runtime.files else []
    bytecode = [file for file in files if file.extension == "pyc"]

    # Only the toolchains of rules_py have this field. For any other
    # interpreter, compiling the library in each run is all there is.
    if not bytecode and hasattr(toolchain, "interpreter_symlinks"):
        fail(("rules_py made no bytecode of the standard library for %s, so every run of Ansible would compile it again. " +
              "It needs an interpreter of the same version for the platform that runs build actions. " +
              "Register the interpreters of `python_interpreters` for that platform too") % (
            runtime.interpreter.short_path if runtime and runtime.interpreter else "its interpreter"
        ))
    return [DefaultInfo(files = depset(bytecode))]

# rules_py compiles it only if a flag is set, which would build everything that
# depends on the flag's configuration a second time. This takes the files alone.
standard_library_bytecode = rule(
    implementation = _standard_library_bytecode_impl,
    cfg = _controller_bytecode,
    toolchains = [config_common.toolchain_type(_PYTHON_TOOLCHAIN, mandatory = False)],
)

def refuse_libraries(label, attribute, targets):
    """Fails if a Python library is where nothing makes it importable.

    Args:
      label: the label of the target that has them.
      attribute: the name of the attribute.
      targets: its targets. Programs, and Ansible content that brings libraries, are fine.
    """
    for target in targets:
        if is_library(target) and AnsibleInfo not in target and not target[DefaultInfo].files_to_run.executable:
            fail(("%s: %s in `%s` is a Python library, which nothing could import from there. Name it in the `deps` " +
                  "of the role, playbook, task files or `ansible_config` that needs it, or in the `python_deps` of a " +
                  "test. To stage its files without importing them, name a `filegroup` of them") % (label, target.label, attribute))
