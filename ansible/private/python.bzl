"""Chooses the Python version that Ansible's own targets run on."""

# One that requirements/uv.lock has packages for.
_BUNDLED = "3.13"

def _settings_impl(rctx):
    rctx.file("BUILD.bazel", "")
    rctx.file("settings.bzl", "PYTHON_VERSION = %s\n" % json.encode(rctx.attr.python_version))
    return rctx.repo_metadata(reproducible = True)

_settings = repository_rule(
    implementation = _settings_impl,
    attrs = {"python_version": attr.string(mandatory = True)},
)

def _controller_impl(module_ctx):
    version = _BUNDLED
    for module in module_ctx.modules:
        if not module.tags.python:
            continue
        if not module.is_root:
            fail(("%s: only the root module can set `controller.python`. If it is for the module's own tests, " +
                  "use `use_extension(..., dev_dependency = True)`.") % module.name)
        if len(module.tags.python) > 1:
            fail("`controller.python` can be given once")
        version = module.tags.python[0].version
    _settings(name = "rules_ansible_settings", python_version = version)
    return module_ctx.extension_metadata(reproducible = True)

controller = module_extension(
    implementation = _controller_impl,
    doc = "Settings of the Ansible controller, for the root module.",
    tag_classes = {
        "python": tag_class(
            attrs = {
                "version": attr.string(
                    doc = "A version that the registered toolchain's packages support, such as `3.12`. There must be an interpreter toolchain for it.",
                    mandatory = True,
                ),
            },
            doc = "The Python that controllers run on, whatever the project's default is. Set it with an `ansible_toolchain` of your own; the default suits the bundled packages.",
        ),
    },
)
