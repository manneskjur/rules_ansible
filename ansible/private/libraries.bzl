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

def python_files(targets):
    """The files that Python libraries need when they are imported.

    A library's runfiles need not have its own sources: some rules leave those
    to PyInfo.

    Args:
      targets: targets that `is_library` holds for.

    Returns:
      A list of depset of File.
    """
    return [target[DefaultInfo].default_runfiles.files for target in targets] + [
        python_library(target).transitive_sources
        for target in targets
    ]
