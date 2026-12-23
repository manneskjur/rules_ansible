"""Imports the libraries of the content and the controller."""

import ansible.release
import from_rules_py
import from_rules_python
import yaml

assert ansible.release.__version__ == "2.21.3"
assert yaml.safe_load("a: 1") == {"a": 1}
print(from_rules_py.NAME, from_rules_python.NAME)
