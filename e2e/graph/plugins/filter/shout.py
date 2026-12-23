"""A filter that imports a library of the repository."""

from lib.loud import loud


class FilterModule:
    def filters(self):
        return {"shout": loud}
