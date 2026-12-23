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
    doc = "What a Python program or library brings to those that import it.",
    fields = {
        "files": "list of depset of File: its sources and data and those of its libraries, or None if it isn't known.",
        "has_program": "bool: whether it is a program, or depends on one or has one in its data.",
        "tools": "list of depset of File: the programs in its data and that of its libraries, with all that they need to run.",
    },
)

def python_files(targets):
    """The files that Python libraries need when they are imported.

    A library's runfiles need not have its own sources: some rules leave those
    to PyInfo. Those of a program, and of a library that depends on one or has
    one in its data, also have the program's launcher and virtual environment.
    They are left out where the attribute has the aspect `python_programs`.

    Args:
      targets: targets that `is_library` holds for.

    Returns:
      A list of depset of File.
    """
    files = []
    for target in targets:
        files.append(python_library(target).transitive_sources)
        info = target[_ProgramInfo] if _ProgramInfo in target else None
        if info and info.has_program and info.files != None:
            files.extend(info.files)
        else:
            files.append(target[DefaultInfo].default_runfiles.files)
    return files

def python_tools(targets):
    """The files of the programs that Python libraries run, which they find in the runfiles.

    Args:
      targets: targets that `is_library` holds for.

    Returns:
      A list of depset of File. What a program shares with a library is in `python_files` too.
    """
    return [tools for target in targets if _ProgramInfo in target for tools in target[_ProgramInfo].tools]

def _targets(value):
    if type(value) == "dict":
        value = value.keys()
    return [one for one in (value if type(value) == "list" else [value]) if type(one) == "Target"]

def _python_programs_impl(target, ctx):
    rule = ctx.rule.attr
    deps = _targets(getattr(rule, "deps", None))
    data = _targets(getattr(rule, "data", None))
    below = [dep[_ProgramInfo] for dep in deps if _ProgramInfo in dep]
    run = [one for one in data if is_library(one) and _ProgramInfo in one and one[_ProgramInfo].has_program]
    is_program = target[DefaultInfo].files_to_run.executable and is_library(target)
    has_program = bool(is_program or run) or any([info.has_program for info in below])
    tools = [files for info in below for files in info.tools]
    for one in run:
        tools += [one[DefaultInfo].files, one[DefaultInfo].default_runfiles.files]
    unknown = [_ProgramInfo(files = None, has_program = has_program, tools = tools)]
    if not hasattr(rule, "deps") and not hasattr(rule, "venv"):
        return unknown
    files = python_files([dep for dep in deps if is_library(dep)] + run)
    files += [dep[DefaultInfo].default_runfiles.files for dep in deps if not is_library(dep)]
    for one in data:
        if one not in run:
            files += [one[DefaultInfo].files, one[DefaultInfo].default_runfiles.files]

    # rules_py's programs have their libraries in a target of their own.
    for venv in _targets(getattr(rule, "venv", None)):
        if venv[_ProgramInfo].files == None:
            return unknown
        files += venv[_ProgramInfo].files
        tools += venv[_ProgramInfo].tools
    return [_ProgramInfo(files = files, has_program = has_program, tools = tools)]

python_programs = aspect(
    implementation = _python_programs_impl,
    attr_aspects = [
        "data",
        "deps",
        "venv",
    ],
)
