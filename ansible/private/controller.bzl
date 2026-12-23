"""The configuration of what the controller imports."""

load("@rules_ansible_settings//:settings.bzl", "PYTHON_VERSION")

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
