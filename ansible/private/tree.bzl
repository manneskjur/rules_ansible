"""Describes a staged tree to the launcher."""

load("@rules_python//python:defs.bzl", "PyInfo")
load("@rules_python//python/api:api.bzl", "py_common")
load("//ansible:providers.bzl", "AnsibleInfo")
load(":content.bzl", "ansible_infos", "merge_ansible_infos", "require_met", "supply", "supply_targets")

def _runfile(file, workspace):
    return file.short_path[3:] if file.short_path.startswith("../") else workspace + "/" + file.short_path

def _root(root):
    return "%s\t%s" % root

def _ansible_tree_impl(ctx):
    config = [ctx.attr.config] if ctx.attr.config else []
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.deps + ctx.attr.srcs + config),
        files = ctx.files.executables,
        executables = ctx.files.executables,
    )
    info = supply(info, ctx.attr.supplies)
    require_met(ctx.label, info)
    workspace = ctx.workspace_name

    def runfile(file):
        return _runfile(file, workspace)

    # A library's own packages stay importable where Bazel puts them.
    def own_runfile(file):
        return None if file.short_path.startswith("../") else _runfile(file, workspace)

    def collections_directory(file):
        return _runfile(file, workspace).partition("/ansible_collections/")[0]

    lines = ctx.actions.args()
    lines.set_param_file_format("multiline")
    lines.add(workspace, format = "workspace\t%s")
    lines.add_all(info.files, map_each = runfile, format_each = "file\t%s", allow_closure = True)
    lines.add_all(info.runfiles, map_each = own_runfile, format_each = "file\t%s", allow_closure = True)
    lines.add_all(info.executables, map_each = runfile, format_each = "executable\t%s", allow_closure = True)
    lines.add_all(info.collections, map_each = collections_directory, format_each = "collections\t%s", uniquify = True, allow_closure = True)
    lines.add_all(info.roots, map_each = _root, format_each = "root\t%s")
    manifest = ctx.actions.declare_file(ctx.label.name + ".tree")
    ctx.actions.write(manifest, lines)
    libraries = [target for target in config if PyInfo in target]
    runfiles = ctx.runfiles([manifest], transitive_files = depset(transitive = [info.files, info.collections, info.runfiles]))
    return [
        info,
        py_common.get(ctx).merge_py_infos([target[PyInfo] for target in libraries] + info.python.to_list()),
        DefaultInfo(
            files = depset([manifest]),
            runfiles = runfiles.merge_all([target[DefaultInfo].default_runfiles for target in libraries]),
        ),
    ]

ansible_tree_rule = rule(
    implementation = _ansible_tree_impl,
    attrs = {
        "config": attr.label(allow_single_file = True),
        "deps": attr.label_list(providers = [AnsibleInfo]),
        "executables": attr.label_list(allow_files = True),
        "srcs": attr.label_list(allow_files = True),
        "supplies": attr.label_list(),
    } | py_common.API_ATTRS,
    provides = [AnsibleInfo, PyInfo],
)

def ansible_tree(name, deps = [], srcs = [], executables = [], config = None, supplies = {}, **kwargs):
    """Ansible content that the launcher stages as a tree of ordinary files.

    The tree keeps the workspace's layout. Every file has mode 0644, or 0755 if a
    target declares it executable, so nothing depends on the checkout's modes, its
    owner or the umask. List it in both the `data` and the `deps` of a Python
    test: `deps` brings the libraries that the plugins in `config` import.
    `ansible_test` and `ansible_binary` make their own.

    Args:
      name: the target's name.
      deps: Ansible targets whose files to stage.
      srcs: more files to stage, with mode 0644.
      executables: more files to stage, with mode 0755.
      config: an `ansible_config`, or an `ansible.cfg` file.
      supplies: `//<package>:<file>::<reference>` of a role or task file in `deps` -> the files it reads here.
      **kwargs: attributes of any target, such as `visibility`.
    """
    ansible_tree_rule(
        name = name,
        srcs = srcs,
        config = config,
        executables = executables,
        supplies = supply_targets(name, supplies, testonly = kwargs.get("testonly", False)),
        deps = deps,
        **kwargs,
    )
