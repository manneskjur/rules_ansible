"""What the controller imports: its configuration and its files."""

load("@rules_ansible_settings//:settings.bzl", "PYTHON_VERSION")
load("@rules_python//python:defs.bzl", "PyInfo")
load("//ansible:providers.bzl", "AnsibleInfo")

_BOOTSTRAP = "@rules_python//python/config_settings:bootstrap_impl"
_VERSION = "@rules_python//python/config_settings:python_version"

def _controller_python_impl(_settings, _attr):
    return {
        # As in run.bzl, so that a library is not configured once more.
        _BOOTSTRAP: "script",
        _VERSION: PYTHON_VERSION,
    }

# Only Python libraries go through it. Content does not depend on the version,
# and would be checked once for each configuration it is built in.
controller_python = transition(
    implementation = _controller_python_impl,
    inputs = [],
    outputs = [_BOOTSTRAP, _VERSION],
)

def python_files(targets):
    """The files that Python libraries need when they are imported.

    A library's runfiles need not have its own sources: some rules leave those
    to PyInfo.

    Args:
      targets: targets that provide PyInfo.

    Returns:
      A list of depset of File.
    """
    return [target[DefaultInfo].default_runfiles.files for target in targets] + [
        target[PyInfo].transitive_sources
        for target in targets
    ]

def refuse_libraries(label, attribute, targets):
    """Fails if a Python library is where nothing makes it importable.

    Args:
      label: the label of the target that has them.
      attribute: the name of the attribute.
      targets: its targets. Programs, and Ansible content that brings libraries, are fine.
    """
    for target in targets:
        if PyInfo in target and AnsibleInfo not in target and not target[DefaultInfo].files_to_run.executable:
            fail(("%s: %s in `%s` is a Python library, which nothing could import from there. Name it in the `deps` " +
                  "of the role, playbook, task files or `ansible_config` that needs it, or in the `python_deps` of a " +
                  "test. To stage its files without importing them, name a `filegroup` of them") % (label, target.label, attribute))
