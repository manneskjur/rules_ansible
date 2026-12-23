"""Finds modules of the standard library that are read without the build's bytecode."""

import importlib
import sys
from importlib.machinery import SourceFileLoader

# Neither Ansible nor Python has loaded these, and `json` is loaded before `json.tool`.
MODULES = ("colorsys", "json.tool", "mailbox", "wave")

# Python loads these before any program can say where the library is.
STARTUP = ("__future__", "encodings", "site", "sitecustomize")


def without_bytecode(_=None):
    """Modules that Python compiles now, and loaded ones that came from another directory."""
    compiled = []
    compile_source = SourceFileLoader.source_to_code

    def source_to_code(self, data, path, **options):
        compiled.append(self.name)
        return compile_source(self, data, path, **options)

    for name in MODULES:
        sys.modules.pop(name, None)
    SourceFileLoader.source_to_code = source_to_code
    try:
        for name in MODULES:
            importlib.import_module(name)
    finally:
        SourceFileLoader.source_to_code = compile_source
    # Bytecode elsewhere can only be left over from another run.
    elsewhere = [
        name
        for name, module in list(sys.modules.items())
        if name.partition(".")[0] in sys.stdlib_module_names
        and name.partition(".")[0] not in STARTUP
        and (path := getattr(getattr(module, "__spec__", None), "origin", None) or "").endswith(
            ".py"
        )
        and ".runfiles" not in path
    ]
    return sorted({*compiled, *elsewhere})


class FilterModule:
    def filters(self):
        return {"without_bytecode": without_bytecode}


if __name__ == "__main__":
    print(*without_bytecode())
