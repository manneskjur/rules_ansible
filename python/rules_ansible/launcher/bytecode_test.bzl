"""Tests `standard_library_bytecode` with interpreters that have no bytecode."""

load("@bazel_skylib//lib:unittest.bzl", "analysistest", "asserts")
load("//ansible/private:controller.bzl", "standard_library_bytecode")  # buildifier: disable=bzl-visibility

_PYTHON = "@bazel_tools//tools/python:toolchain_type"

def _interpreter_impl(ctx):
    fields = {"interpreter_symlinks": {}} if ctx.attr.from_rules_py else {}
    return [platform_common.ToolchainInfo(
        py3_runtime = struct(files = depset(), interpreter = None),
        **fields,
    )]

_interpreter = rule(implementation = _interpreter_impl, attrs = {"from_rules_py": attr.bool()})

def _refused_impl(ctx):
    env = analysistest.begin(ctx)
    asserts.expect_failure(env, "rules_py made no bytecode of the standard library")
    return analysistest.end(env)

def _accepted_impl(ctx):
    env = analysistest.begin(ctx)
    asserts.equals(env, [], analysistest.target_under_test(env)[DefaultInfo].files.to_list())
    return analysistest.end(env)

def _settings(name):
    return {"//command_line_option:extra_toolchains": [str(Label("//python/rules_ansible/launcher:" + name))]}

_refused_test = analysistest.make(
    _refused_impl,
    config_settings = _settings("rules_py_without_bytecode_toolchain"),
    expect_failure = True,
)
_accepted_test = analysistest.make(
    _accepted_impl,
    config_settings = _settings("other_without_bytecode_toolchain"),
)

def bytecode_tests(name):
    """Declares the tests.

    Args:
      name: the name of a suite with all of them.
    """
    standard_library_bytecode(
        name = name + ".subject",
        tags = ["manual"],
    )
    for interpreter in ["rules_py", "other"]:
        _interpreter(
            name = interpreter + "_without_bytecode",
            from_rules_py = interpreter == "rules_py",
            tags = ["manual"],
        )
        native.toolchain(
            name = interpreter + "_without_bytecode_toolchain",
            tags = ["manual"],
            toolchain = interpreter + "_without_bytecode",
            toolchain_type = _PYTHON,
        )
    _refused_test(
        name = name + "_refused_test",
        size = "small",
        target_under_test = name + ".subject",
    )
    _accepted_test(
        name = name + "_accepted_test",
        size = "small",
        target_under_test = name + ".subject",
    )
    native.test_suite(
        name = name,
        tests = [name + "_refused_test", name + "_accepted_test"],
    )
