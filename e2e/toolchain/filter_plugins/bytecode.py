"""Finds modules of the standard library that were read without the build's bytecode."""

import os
import sys

# Python loads these before any program can say where the library is.
STARTUP = ("__future__", "encodings", "site", "sitecustomize")


def without_bytecode(_=None):
    specs = [getattr(module, "__spec__", None) for module in list(sys.modules.values())]
    return sorted(
        spec.name
        for spec in specs
        if spec
        and spec.name.partition(".")[0] in sys.stdlib_module_names
        and spec.name.partition(".")[0] not in STARTUP
        and (spec.origin or "").endswith(".py")
        # Elsewhere, bytecode can only be left over from another run.
        and not (".runfiles" in spec.cached and os.path.exists(spec.cached))
    )


class FilterModule:
    def filters(self):
        return {"without_bytecode": without_bytecode}


if __name__ == "__main__":
    import csv  # noqa: F401
    import json.tool  # noqa: F401

    print(*without_bytecode())
