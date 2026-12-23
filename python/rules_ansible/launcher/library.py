"""Makes Python read the bytecode of its standard library.

It is in the runfiles, beside links to the sources. Python follows the links of
its own executable and looks for the library in the repository that has it, where
there is no bytecode. This runs before other imports, so it needs few itself.
"""

import os
import sys


def find() -> tuple[str, str] | None:
    """The directory that Python takes for its library, and the one that has bytecode."""
    name = os.path.join("lib", f"python{sys.version_info.major}.{sys.version_info.minor}")
    current = os.path.join(sys.base_prefix, name)
    program = os.path.abspath(sys.executable)
    while os.path.islink(program):
        directory = os.path.dirname(program)
        program = os.path.normpath(os.path.join(directory, os.readlink(program)))
        library = os.path.join(os.path.dirname(os.path.dirname(program)), name)
        if os.path.isdir(os.path.join(library, "__pycache__")):
            return None if library == current else (current, library)
    return None


def use(current: str, library: str) -> None:
    """Import from `library` instead of `current`, in packages that are already loaded too."""

    def moved(paths: list[str]) -> list[str]:
        return [library + path[len(current) :] if is_below(path) else path for path in paths]

    def is_below(path: str) -> bool:
        return path == current or path.startswith(current + os.sep)

    # Extension modules stay where they are.
    sys.path[:] = [library if path == current else path for path in sys.path]
    for module in list(sys.modules.values()):
        paths = getattr(module, "__path__", None)
        if isinstance(paths, list):
            paths[:] = moved(paths)
