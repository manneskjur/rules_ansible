"""The build actions that check Ansible content."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

from rules_ansible.resolver import check, extract, index


def _lines(path: str) -> list[str]:
    return Path(path).read_text(encoding="utf-8").splitlines()


def _extract(output: str, name: str, file: str, *anchors: str) -> None:
    """Write the references of `file`, whose place in the staged tree is `name`."""
    found = extract.extract(name, Path(file).read_bytes(), list(anchors))
    Path(output).write_text(extract.dump({name: found}), encoding="utf-8")


def _index(output: str, name: str, directory: str, files: str, runtime: str = "") -> None:
    """Write the index of the collection `name`, whose `files` are listed below `directory`."""
    prefix = "" if directory == "." else f"{directory}/"
    listed = [line.removeprefix(prefix) for line in _lines(files) if line.startswith(prefix)]
    text = Path(runtime).read_text(encoding="utf-8") if runtime else ""
    data = index.describe(name, listed, text)
    Path(output).write_text(json.dumps(data), encoding="utf-8")


def _check(marker: str, specification: str, *inputs: str) -> None:
    """Compare the edges of `specification` with what the content refers to.

    `inputs` are the references of files, then the indexes of collections, then
    the files that `plain` names. Those are only read if something loads them.
    """
    data = json.loads(Path(specification).read_text(encoding="utf-8"))
    end = len(inputs) - len(data["plain"])
    plain = dict(zip(data["plain"], map(Path, inputs[end:]), strict=True))
    files = extract.Files(plain, list(data["anchors"]))
    for path in inputs[: data["references"]]:
        files.update(extract.read(Path(path)))
    indexes = {
        one.name: one for one in map(index.Index.load, map(Path, inputs[data["references"] : end]))
    }
    problems = check.Checker(check.Unit.load(data), files, indexes).check()
    if problems:
        sys.exit(
            f"{data['label']}: the declared files differ from what the content reads.\n  "
            + "\n  ".join(sorted(problems))
        )
    Path(marker).touch()


def _bare(marker: str, name: str, file: str) -> None:
    """Refuse a file that no rule checks, if it refers to anything."""
    path = Path(file)
    if path.is_file():
        found = extract.extract(name, path.read_bytes(), [])
        kind = check.guess_content(name, None, found)
        content = found.read_as(kind) if kind else extract.Extract()
        if content.references or content.error:
            sys.exit(
                f"{name} is a plain file in `supplies`, so nothing checks what it refers to. Name"
                " the target of the rule that has it in its `srcs`"
            )
    Path(marker).touch()


COMMANDS = {"bare": _bare, "check": _check, "extract": _extract, "index": _index}


def _run(arguments: list[str]) -> str | None:
    """Run one command. Return what is wrong with the content, if anything is."""
    if arguments[0].startswith("@"):
        arguments = _lines(arguments[0][1:])
    command, *rest = arguments
    try:
        COMMANDS[command](*rest)
    except SystemExit as error:
        return str(error)
    return None


def _work() -> None:
    """Run commands for Bazel until it closes the input, instead of a process for each."""
    for line in sys.stdin:
        request = json.loads(line)
        try:
            problem = _run(request["arguments"])
        except Exception:  # noqa: BLE001 - Bazel shows it, and the worker goes on.
            problem = traceback.format_exc()
        response = {
            "exitCode": 0 if problem is None else 1,
            "output": f"{problem}\n" if problem else "",
            "requestId": request.get("requestId", 0),
        }
        print(json.dumps(response), flush=True)


def main() -> None:
    if "--persistent_worker" in sys.argv:
        _work()
    else:
        sys.exit(_run(sys.argv[1:]))


if __name__ == "__main__":
    main()
