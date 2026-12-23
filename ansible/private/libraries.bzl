"""Python libraries of rules_py and rules_python, as one."""

load("@rules_py//py:defs.bzl", "PyInfo", "PyWheelsInfo")
load("@rules_python//python:defs.bzl", RulesPythonInfo = "PyInfo")

# For the `providers` of an attribute.
PYTHON_LIBRARY = [[PyInfo], [RulesPythonInfo]]

def is_library(target):
    return PyInfo in target or RulesPythonInfo in target

def python_library(target):
    """What a target that provides either rule set's PyInfo brings.

    Args:
      target: the target.

    Returns:
      A struct of depsets: `imports`, `transitive_sources`, `virtual_dependencies`, `virtual_resolutions` and `wheels`.
    """
    info = target[PyInfo] if PyInfo in target else target[RulesPythonInfo]
    return struct(
        imports = info.imports,
        transitive_sources = info.transitive_sources,
        virtual_dependencies = getattr(info, "virtual_dependencies", depset()),
        virtual_resolutions = getattr(info, "virtual_resolutions", depset()),
        wheels = target[PyWheelsInfo].wheels if PyWheelsInfo in target else depset(),
    )

def merge_libraries(libraries):
    """The providers of the union of `libraries`, for the `deps` of either rule set's targets.

    Args:
      libraries: what `python_library` returned for each.

    Returns:
      A list of providers.
    """
    imports = depset(transitive = [library.imports for library in libraries])
    sources = depset(transitive = [library.transitive_sources for library in libraries], order = "postorder")
    return [
        PyInfo(
            imports = imports,
            pyi_imports = depset(),
            transitive_pyi_files = depset(),
            transitive_sources = sources,
            virtual_dependencies = depset(transitive = [library.virtual_dependencies for library in libraries], order = "postorder"),
            virtual_resolutions = depset(transitive = [library.virtual_resolutions for library in libraries], order = "postorder"),
        ),
        PyWheelsInfo(wheels = depset(transitive = [library.wheels for library in libraries], order = "postorder")),
        RulesPythonInfo(imports = imports, transitive_sources = sources),
    ]

_ProgramInfo = provider(
    doc = "What a Python program brings to those that import it.",
    fields = {"files": "list of depset of File: its sources and data and those of its libraries, or None if it isn't known."},
)

def python_files(targets):
    """The files that Python libraries need when they are imported.

    A library's runfiles need not have its own sources: some rules leave those
    to PyInfo. Those of a program also have its launcher and virtual
    environment, which are left out where the attribute has the aspect
    `python_programs`.

    Args:
      targets: targets that `is_library` holds for.

    Returns:
      A list of depset of File.
    """
    files = []
    for target in targets:
        files.append(python_library(target).transitive_sources)
        is_program = target[DefaultInfo].files_to_run.executable and _ProgramInfo in target
        if is_program and target[_ProgramInfo].files != None:
            files.extend(target[_ProgramInfo].files)
        else:
            files.append(target[DefaultInfo].default_runfiles.files)
    return files

def _listed(value):
    return value if type(value) == "list" else [value] if value else []

def _python_programs_impl(_target, ctx):
    rule = ctx.rule.attr
    if not hasattr(rule, "deps") and not hasattr(rule, "venv"):
        return [_ProgramInfo(files = None)]
    files = python_files([dep for dep in _listed(getattr(rule, "deps", None)) if is_library(dep)])
    for target in _listed(getattr(rule, "data", None)):
        files += [target[DefaultInfo].files, target[DefaultInfo].default_runfiles.files]

    # rules_py's programs have their libraries in a target of their own.
    for venv in _listed(getattr(rule, "venv", None)):
        if venv[_ProgramInfo].files == None:
            return [_ProgramInfo(files = None)]
        files += venv[_ProgramInfo].files
    return [_ProgramInfo(files = files)]

python_programs = aspect(
    implementation = _python_programs_impl,
    attr_aspects = [
        "deps",
        "venv",
    ],
)
