import sys

from built_for import VERSION


class FilterModule:
    def filters(self):
        return {"is_built_for_this_python": lambda _: sys.version_info[:2] == VERSION}
