"""The public rules."""

load("//ansible/private:run.bzl", _ansible_binary = "ansible_binary", _ansible_test = "ansible_test")
load("//ansible/private:tree.bzl", _ansible_tree = "ansible_tree")

ansible_binary = _ansible_binary
ansible_test = _ansible_test
ansible_tree = _ansible_tree
