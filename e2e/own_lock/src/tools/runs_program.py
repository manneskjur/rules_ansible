"""A library that runs a program, which it finds in the runfiles."""

import subprocess

from python.runfiles import Runfiles

PROGRAM = Runfiles.Create().Rlocation("_main/rules_py_program")
NAME = subprocess.run([PROGRAM], check=True, text=True, capture_output=True).stdout.strip()
