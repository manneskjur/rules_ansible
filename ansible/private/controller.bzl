"""The configuration of what the controller imports."""

load("@rules_ansible_settings//:settings.bzl", "PYTHON_VERSION")
load("//ansible:providers.bzl", "AnsibleInfo")
load(":libraries.bzl", "is_library")

_VERSION = "@rules_py//py:python_version"

# rules_py keeps this one the same as its own, for what still selects on it.
_RULES_PYTHON_VERSION = "@rules_python//python/config_settings:python_version"

def _controller_python_impl(_settings, _attr):
    return {
        _RULES_PYTHON_VERSION: PYTHON_VERSION,
        _VERSION: PYTHON_VERSION,
    }

# Only Python libraries go through it. Content does not depend on the version,
# and would be checked once for each configuration it is built in.
controller_python = transition(
    implementation = _controller_python_impl,
    inputs = [],
    outputs = [_RULES_PYTHON_VERSION, _VERSION],
)

def refuse_libraries(label, attribute, targets):
    """Fails if a Python library is where nothing makes it importable.

    Args:
      label: the label of the target that has them.
      attribute: the name of the attribute.
      targets: its targets. Programs, and Ansible content that brings libraries, are fine.
    """
    for target in targets:
        if is_library(target) and AnsibleInfo not in target and not target[DefaultInfo].files_to_run.executable:
            fail(("%s: %s in `%s` is a Python library, which nothing could import from there. Name it in the `deps` " +
                  "of the role, playbook, task files or `ansible_config` that needs it, or in the `python_deps` of a " +
                  "test. To stage its files without importing them, name a `filegroup` of them") % (label, target.label, attribute))
