"""A rule that makes a directory, of which Bazel knows only the name."""

def _directory_impl(ctx):
    directory = ctx.actions.declare_directory(ctx.label.name)
    ctx.actions.run_shell(
        outputs = [directory],
        command = 'mkdir "$1/below" && echo made > "$1/below/file.txt" && ln -s below/file.txt "$1/link.txt"' +
                  (' && ln -s /etc/hosts "$1/hosts"' if ctx.attr.escapes else ""),
        arguments = [directory.path],
    )
    return DefaultInfo(files = depset([directory]), runfiles = ctx.runfiles([directory]))

directory = rule(
    implementation = _directory_impl,
    attrs = {"escapes": attr.bool(doc = "Whether it has a link to a file of the host.")},
)
