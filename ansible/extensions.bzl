"""The module extension that fetches Ansible collections."""

load("//ansible/private:collections.bzl", _ansible = "ansible")

ansible = _ansible
