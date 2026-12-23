"""A filter of a collection in this repository."""


class FilterModule:
    def filters(self):
        return {"twice": lambda text: text * 2}
