"""A rules_py library, with a dependency of its own."""

import below_rules_py

NAME = below_rules_py.NAME.replace("below", "from")
