"""Imports the libraries of the content and the controller, and checks what is staged."""

import os

import ansible.release
import from_rules_py
import from_rules_python
import yaml

assert ansible.release.__version__ == "2.21.3"
assert yaml.safe_load("a: 1") == {"a": 1}
assert from_rules_py.NAME == "from_rules_py"
assert from_rules_python.NAME == "from_rules_python"

with open(os.environ["TREE"], encoding="utf-8") as manifest:
    staged = {line.split("/", 1)[1].strip() for line in manifest if line.startswith("file\t")}
assert staged == {
    "libraries.yml",
    "shared.yml",
    "src/above/above_program.py",
    "src/below/below_rules_py.py",
    "src/play/from_rules_py.py",
    "src/play/from_rules_python.py",
    "src/programs/rules_py_program.py",
    "src/programs/rules_py_program.txt",
    "src/programs/rules_python_program.py",
    "src/programs/rules_python_program.txt",
    "src/tasks/from_tasks.py",
    "src/tools/runs_program.py",
    "tools/names.py",
}, staged
