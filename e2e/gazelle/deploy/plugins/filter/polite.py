from lib.greeting import greet


class FilterModule:
    def filters(self):
        return {"polite": greet}
