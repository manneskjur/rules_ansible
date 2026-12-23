"""The entry point of `ansible_binary` and `ansible_test`."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from python.runfiles import Runfiles

from rules_ansible.launcher import programs
from rules_ansible.launcher.tree import Tree


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--tool", required=True, choices=sorted(programs.PROGRAMS))
    parser.add_argument("--tree", required=True)
    parser.add_argument("--mode", required=True, choices=("run", "test"))
    parser.add_argument("--config")
    parser.add_argument("--directory", default="")
    parser.add_argument("--require-modes", action="store_true")
    split = sys.argv.index("--")
    options = parser.parse_args(sys.argv[1:split])
    arguments = sys.argv[split + 1 :]

    manifest = _runfile(options.tree)
    workspace = options.tree.partition("/")[0]
    # A manifest is `<repository>/<package>/<name>`, so this is the runfiles root.
    runfiles = Path(str(manifest)[: -len(options.tree)])
    tree = Tree.load(manifest)
    collections = [
        runfiles / (workspace + path if path.startswith("/") else path) for path in tree.collections
    ]
    if options.mode == "test":
        _test(options, tree, runfiles, workspace, collections, arguments)
    else:
        _run(options, runfiles / workspace, collections, arguments)


def _runfile(path: str) -> Path:
    found = (Runfiles.Create() or sys.exit("no runfiles")).Rlocation(path)
    if not found or not os.path.exists(found):
        sys.exit(f"{path} is not in the runfiles")
    return Path(found)


def _run(options, files: Path, collections: list[Path], arguments: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix="ansible-") as scratch:
        os.environ.update(programs.collections_environment(collections, Path(scratch)))
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        sys.dont_write_bytecode = True
        if options.config:
            os.environ["ANSIBLE_CONFIG"] = str(files / options.config)
        _add_programs(Path(scratch))
        programs.ensure_utf8(os.environ)
        if directory := os.environ.get("BUILD_WORKING_DIRECTORY"):
            os.chdir(directory)
        programs.run(options.tool, arguments)


def _test(options, tree, runfiles, workspace, collections, arguments) -> None:
    scratch = Path(tempfile.mkdtemp(prefix="ansible-", dir=os.environ.get("TEST_TMPDIR")))
    stage = scratch / "workspace"
    if not tree.stage(runfiles, workspace, stage):
        message = f"{scratch} does not keep file modes"
        if options.require_modes:
            sys.exit(f"{message}, which this test requires")
        print(f"rules_ansible: {message}", file=sys.stderr)
    if any(root.startswith("ansible_collections/") for root in tree.roots.values()):
        collections = [stage, *collections]
    config = stage / tree.staged_path("/" + options.config) if options.config else None
    interpreter, reason = programs.choose_interpreter(os.environ, config)
    print(f"rules_ansible: modules run under {reason}", file=sys.stderr)
    os.environ.update(programs.private_environment(scratch))
    os.environ.update(programs.collections_environment(collections, scratch / "collections"))
    if interpreter:
        os.environ["ANSIBLE_PYTHON_INTERPRETER"] = interpreter
    if config:
        os.environ["ANSIBLE_CONFIG"] = str(config)
    sys.dont_write_bytecode = True
    _add_programs(scratch)
    programs.ensure_utf8(os.environ)
    directory = stage / options.directory
    directory.mkdir(parents=True, exist_ok=True)
    os.chdir(directory)
    sys.stderr.flush()
    programs.run(options.tool, arguments)


def _add_programs(scratch: Path) -> None:
    directory = programs.write_programs(scratch / "bin")
    os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH') or os.defpath}"


if __name__ == "__main__":
    main()
