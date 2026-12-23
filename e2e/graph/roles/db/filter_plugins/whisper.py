"""A role's filter that imports a library from the role's `data`."""

from pathlib import Path

from lib.quiet import quiet


def whisper(text: str) -> str:
    # The library's own data is in the staged tree, beside the content.
    mark = Path(__file__).parents[3] / "lib/quiet.txt"
    return quiet(text) + mark.read_text().strip()


class FilterModule:
    def filters(self):
        return {"whisper": whisper}
