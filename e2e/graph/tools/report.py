"""A program that a task runs. It imports a library that a role has in `deps`."""

import sys

from lib.quiet import quiet

print(quiet(sys.argv[1]))
