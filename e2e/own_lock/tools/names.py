"""Imports the modules it is given, and prints the name that each has."""

import importlib
import sys

print(*(importlib.import_module(module).NAME for module in sys.argv[1:]))
