"""Describes a staged tree to the launcher."""

load("//ansible:providers.bzl", "AnsibleInfo")

def _runfile(file):
    # The path below the runfiles root: `<repository>/<path>`, or `/<path>` for
    # the main repository, whose directory name the launcher knows.
    return file.short_path[3:] if file.short_path.startswith("../") else "/" + file.short_path

def _collections_directory(file):
    return _runfile(file).partition("/ansible_collections/")[0]

def _root(root):
    return "%s\t%s" % root

def merge_ansible_infos(infos, files = [], executables = [], roots = []):
    """The AnsibleInfo of `infos` with more content of its own.

    Args:
      infos: AnsibleInfo providers.
      files: Files, or depsets of them, to add.
      executables: the members of `files` to stage with mode 0755.
      roots: (source directory, staged directory) pairs to add.

    Returns:
      An AnsibleInfo.
    """
    return AnsibleInfo(
        files = depset(files, transitive = [i.files for i in infos]),
        executables = depset(executables, transitive = [i.executables for i in infos]),
        collections = depset(transitive = [i.collections for i in infos]),
        roots = depset(roots, transitive = [i.roots for i in infos]),
    )

def _ansible_tree_impl(ctx):
    info = merge_ansible_infos(
        [dep[AnsibleInfo] for dep in ctx.attr.deps],
        files = ctx.files.srcs + ctx.files.executables,
        executables = ctx.files.executables,
    )
    lines = ctx.actions.args()
    lines.set_param_file_format("multiline")
    lines.add_all(info.files, map_each = _runfile, format_each = "file\t%s")
    lines.add_all(info.executables, map_each = _runfile, format_each = "executable\t%s")
    lines.add_all(info.collections, map_each = _collections_directory, format_each = "collections\t%s", uniquify = True)
    lines.add_all(info.roots, map_each = _root, format_each = "root\t%s")
    manifest = ctx.actions.declare_file(ctx.label.name + ".tree")
    ctx.actions.write(manifest, lines)
    return [
        info,
        DefaultInfo(
            files = depset([manifest]),
            runfiles = ctx.runfiles([manifest], transitive_files = depset(transitive = [info.files, info.collections])),
        ),
    ]

ansible_tree = rule(
    implementation = _ansible_tree_impl,
    doc = """Ansible content that the launcher stages as a tree of ordinary files.

The tree keeps the workspace's layout. Every file has mode 0644, or 0755 if a
target declares it executable, so nothing depends on the checkout's modes, its
owner or the umask. List it in the `data` of any test; `ansible_test` and
`ansible_binary` make their own.""",
    attrs = {
        "deps": attr.label_list(
            doc = "Ansible targets whose files to stage.",
            providers = [AnsibleInfo],
        ),
        "executables": attr.label_list(
            allow_files = True,
            doc = "More files to stage, with mode 0755.",
        ),
        "srcs": attr.label_list(
            allow_files = True,
            doc = "More files to stage, with mode 0644.",
        ),
    },
    provides = [AnsibleInfo],
)
