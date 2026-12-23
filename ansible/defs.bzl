"""The public rules."""

load(
    "//ansible/private:content.bzl",
    _ansible_collection = "ansible_collection",
    _ansible_config = "ansible_config",
    _ansible_inventory = "ansible_inventory",
    _ansible_playbook = "ansible_playbook",
    _ansible_role = "ansible_role",
    _ansible_tasks = "ansible_tasks",
)
load("//ansible/private:lint.bzl", _ansible_lint_config = "ansible_lint_config", _ansible_lint_test = "ansible_lint_test")
load("//ansible/private:run.bzl", _ansible_binary = "ansible_binary", _ansible_test = "ansible_test")
load("//ansible/private:tree.bzl", _ansible_tree = "ansible_tree")

ansible_binary = _ansible_binary
ansible_collection = _ansible_collection
ansible_config = _ansible_config
ansible_inventory = _ansible_inventory
ansible_lint_config = _ansible_lint_config
ansible_lint_test = _ansible_lint_test
ansible_playbook = _ansible_playbook
ansible_role = _ansible_role
ansible_tasks = _ansible_tasks
ansible_test = _ansible_test
ansible_tree = _ansible_tree
