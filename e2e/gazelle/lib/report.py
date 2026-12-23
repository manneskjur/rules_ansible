"""A program that a task starts by its path."""

import sys

from lib.greeting import greet

print(greet(sys.argv[1]))
