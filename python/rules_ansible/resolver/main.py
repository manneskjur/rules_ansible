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


def _supplied(marker: str, specification: str, references: str, *inputs: str) -> None:
    """Compare how a reference reads the files in `supplies` with who checks them.

    `references` are those of the file that has the reference.
    """
    data = json.loads(Path(specification).read_text(encoding="utf-8"))
    ((reader, file),) = extract.read(Path(references)).items()
    contents = check.contents_of(file, f"{reader}::{data['reference']}")
    problems = []
    for one, source in zip(data["files"], map(Path, inputs), strict=True) if contents else ():
        below = sorted(path for path in source.rglob("*") if path.is_file())
        for path in below if source.is_dir() else [source]:
            name = one["path"]
            if path != source:
                name = f"{name}/{path.relative_to(source).as_posix()}"
            found = extract.extract(name, path.read_bytes(), data["anchors"])
            taken = None
            if one["checked"]:
                taken = check.content_of(name, one["role"], one["kinds"]) or check.guess_content(
                    name, one["role"], found
                )
            problems += [
                f"{name} is read as {check.noun(content)}"
                for content in contents
                if check.is_unchecked(found, content, taken)
            ]
    if problems:
        sys.exit(
            f"`supplies` of {data['label']}, for {data['reference']!r} in {reader}:\n  "
            + "\n  ".join(sorted(problems))
            + "\nNothing checks what that refers to. Name the target of the rule that has the file"
            " in its `srcs`, and put it where its directory or its name says what it is, such as"
            " `templates`"
        )
    Path(marker).touch()


COMMANDS = {"check": _check, "extract": _extract, "index": _index, "supplied": _supplied}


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
