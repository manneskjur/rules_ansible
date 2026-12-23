"""A Gazelle language that isn't built everywhere."""

load("@rules_go//go:def.bzl", "GoArchive", "GoInfo")

def _limited_language_impl(ctx):
    library = ctx.attr.library
    return [library[DefaultInfo], library[GoArchive], library[GoInfo], library[OutputGroupInfo]]

# With `target_compatible_with`, no gazelle_binary that has it is built elsewhere,
# nor the `_main` that the macro adds.
limited_language = rule(
    implementation = _limited_language_impl,
    attrs = {"library": attr.label(mandatory = True, providers = [GoArchive, GoInfo])},
)
