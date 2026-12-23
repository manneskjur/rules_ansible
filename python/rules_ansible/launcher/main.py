"""The entry point of `ansible_binary` and `ansible_test`."""

from __future__ import annotations

import sys

from rules_ansible.launcher import library

sys.dont_write_bytecode = True
if LIBRARY := library.find():
    library.use(*LIBRARY)

import argparse
import os
import tempfile
from pathlib import Path

from python.runfiles import Runfiles

from rules_ansible.launcher import lint, programs
from rules_ansible.launcher.tree import Modes, Tree


def main() -> None:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--tool", required=True, choices=sorted(programs.PROGRAMS))
    parser.add_argument("--tree", required=True)
    parser.add_argument("--mode", required=True, choices=("run", "test", "lint"))
    parser.add_argument("--config")
    parser.add_argument("--directory", default="")
    parser.add_argument("--modes", choices=[one.name for one in Modes], default="NONE")
    split = sys.argv.index("--")
    options = parser.parse_args(sys.argv[1:split])
    arguments = sys.argv[split + 1 :]

    runfiles = Runfiles.Create() or sys.exit("no runfiles")

    def find(path: str) -> Path:
        found = runfiles.Rlocation(path)
        if not found or not os.path.exists(found):
            sys.exit(f"{path} is not in the runfiles")
        return Path(found)

    tree = Tree.load(find(options.tree))
    # After the toolchain's own packages, so that these can't replace them.
    imports = [str(runfiles.Rlocation(path)) for path in tree.imports]
    sys.path += [path for path in imports if path not in sys.path and os.path.isdir(path)]
    collections = [find(path) for path in tree.collections]
    if options.mode != "run":
        _test(options, tree, find, collections, arguments)
    elif tree.roots:
        sys.exit(
            "`ansible_binary` runs on the caller's files, so it can't use an `ansible_collection`"
            " of this repository. Use `ansible_test`"
        )
    else:
        _run(options, find, collections, arguments)


def _run(options, find, collections: list[Path], arguments: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix="ansible-") as scratch:
        programs.use_private_python(Path(scratch) / "python", LIBRARY)
        os.environ.update(programs.collections_environment(collections, Path(scratch)))
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        if options.config:
            os.environ["ANSIBLE_CONFIG"] = str(find(options.config))
        _add_programs(Path(scratch))
        programs.ensure_utf8(os.environ)
        if directory := os.environ.get("BUILD_WORKING_DIRECTORY"):
            os.chdir(directory)
        programs.run(options.tool, arguments)


def _test(options, tree: Tree, find, collections: list[Path], arguments: list[str]) -> None:
    if "ANSIBLE_CONFIG" in os.environ:
        sys.exit("Name the `ansible.cfg` in `config`, not as ANSIBLE_CONFIG in `env`")
    programs.require_supported_version()
    scratch = Path(tempfile.mkdtemp(prefix="ansible-", dir=os.environ.get("TEST_TMPDIR")))
    stage = scratch / "workspace"
    kept = tree.stage(find, stage)
    if kept < Modes.ALL and options.mode == "test":
        what = "keeps only whether a file is executable, not the rest of its mode"
        message = f"{scratch} {what if kept else 'does not keep which files are executable'}"
        if kept < Modes[options.modes]:
            sys.exit(f"{message}. If this test doesn't need that, set `require_modes = False`")
        print(f"rules_ansible: {message}", file=sys.stderr)
    if any(root.startswith("ansible_collections/") for root in tree.roots.values()):
        collections = [stage, *collections]
    options.config = options.config or tree.config
    config = stage / tree.staged_path(options.config) if options.config else None
    programs.use_private_python(scratch / "python", LIBRARY)
    interpreter, reason = programs.choose_interpreter(os.environ, config)
    print(f"rules_ansible: modules run under {reason}", file=sys.stderr)
    os.environ.update(programs.private_environment(scratch, os.environ, config))
    os.environ.update(programs.collections_environment(collections, scratch / "collections"))
    if roles := tree.link_roles(stage, scratch / "roles"):
        os.environ["ANSIBLE_ROLES_PATH"] = programs.roles_path(os.environ, config, roles)
    if interpreter:
        os.environ["ANSIBLE_PYTHON_INTERPRETER"] = interpreter
    if config:
        os.environ["ANSIBLE_CONFIG"] = str(config)
    _add_programs(scratch)
    programs.ensure_utf8(os.environ)
    if options.mode == "lint":
        lint.run(tree, stage, arguments)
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
