"""Describes a staged tree to the launcher."""

load("@rules_py//py:defs.bzl", "PyInfo")
load("//ansible:providers.bzl", "AnsibleInfo")
load(":content.bzl", "ansible_infos", "merge_ansible_infos", "require_met", "supply", "supply_targets")
load(":controller.bzl", "controller_python", "refuse_libraries")
load(":libraries.bzl", "PYTHON_LIBRARY", "merge_libraries", "python_programs")
load(":resolver.bzl", "RESOLVER")

def runfile_path(file, workspace):
    return file.short_path[3:] if file.short_path.startswith("../") else workspace + "/" + file.short_path

def _pair(pair):
    return "%s\t%s" % pair

def tree_providers(ctx, info, checked, inputs = depset(), more = []):
    """Writes the manifest of a staged tree.

    Args:
      ctx: the context of the rule.
      info: the AnsibleInfo to stage.
      checked: outputs of the actions that check it.
      inputs: depset of other files to have in the runfiles.
      more: (kind, Files or strings, function that gives the text for each or None for its runfiles path) for other lines.

    Returns:
      The providers of a target that the launcher takes as its tree.
    """
    workspace = ctx.workspace_name

    def runfile(file):
        return runfile_path(file, workspace)

    # A library's own packages stay importable where Bazel puts them.
    def own_runfile(file):
        return None if file.short_path.startswith("../") else runfile_path(file, workspace)

    def collections_directory(file):
        return runfile_path(file, workspace).partition("/ansible_collections/")[0]

    lines = ctx.actions.args()
    lines.set_param_file_format("multiline")
    lines.add(workspace, format = "workspace\t%s")

    # The launcher lists the files of a directory itself, and refuses links out of it.
    lines.add_all(info.files, map_each = runfile, format_each = "file\t%s", expand_directories = False, allow_closure = True)
    lines.add_all(info.runfiles, map_each = own_runfile, format_each = "file\t%s", expand_directories = False, allow_closure = True)
    lines.add_all(info.executables, map_each = runfile, format_each = "executable\t%s", expand_directories = False, allow_closure = True)
    lines.add_all(info.collections, map_each = collections_directory, format_each = "collections\t%s", uniquify = True, allow_closure = True)
    lines.add_all(info.roots, map_each = _pair, format_each = "root\t%s")
    lines.add_all(info.roles, map_each = _pair, format_each = "role\t%s")
    libraries = info.python.to_list()
    lines.add_all(depset(transitive = [library.imports for library in libraries]), format_each = "import\t%s")
    for kind, values, map_each in more:
        lines.add_all(values, map_each = map_each or runfile, format_each = kind + "\t%s", allow_closure = True)
    manifest = ctx.actions.declare_file(ctx.label.name + ".tree")
    ctx.actions.write(manifest, lines)
    return [
        info,
        OutputGroupInfo(_validation = depset(checked)),
        DefaultInfo(
            files = depset([manifest]),
            runfiles = ctx.runfiles([manifest], transitive_files = depset(transitive = [inputs, info.files, info.collections, info.runfiles, info.tools])),
        ),
    ] + merge_libraries(libraries)

def _ansible_tree_impl(ctx):
    refuse_libraries(ctx.label, "srcs", ctx.attr.srcs)
    config = [ctx.attr.config] if ctx.attr.config else []
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.deps + ctx.attr.srcs + config),
        files = ctx.files.executables,
        executables = ctx.files.executables,
        python = ctx.attr.python_deps,
    )
    info, checked = supply(ctx, info, ctx.attr.supplies)
    require_met(ctx.label, info)
    return tree_providers(ctx, info, checked)

ansible_tree_rule = rule(
    implementation = _ansible_tree_impl,
    attrs = {
        "config": attr.label(allow_single_file = True),
        "deps": attr.label_list(providers = [AnsibleInfo]),
        "executables": attr.label_list(allow_files = True),
        "python_deps": attr.label_list(aspects = [python_programs], cfg = controller_python, providers = PYTHON_LIBRARY),
        "srcs": attr.label_list(allow_files = True),
        "supplies": attr.label_list(),
    } | RESOLVER,
    provides = [AnsibleInfo, PyInfo],
)

def ansible_tree(name, deps = [], srcs = [], executables = [], config = None, supplies = {}, python_deps = [], **kwargs):
    """Ansible content that the launcher stages as a tree of ordinary files.

    The tree keeps the workspace's layout. Every file has mode 0644, or 0755 if a
    target declares it executable, so nothing depends on the checkout's modes, its
    owner or the umask. List it in both the `data` and the `deps` of a Python
    test: `deps` brings the libraries that plugins import, built for the version
    of Python that `controller.python` names.
    `ansible_test` and `ansible_binary` make their own.

    Args:
      name: the target's name.
      deps: Ansible targets whose files to stage.
      srcs: more files to stage, with mode 0644.
      executables: more files to stage, with mode 0755.
      config: an `ansible_config`, or an `ansible.cfg` file.
      supplies: `//<package>:<file>::<reference>` of a role or task file in `deps` -> the files it reads here.
      python_deps: more Python libraries for the controller.
      **kwargs: attributes of any target, such as `visibility`.
    """
    ansible_tree_rule(
        name = name,
        srcs = srcs,
        config = config,
        executables = executables,
        python_deps = python_deps,
        supplies = supply_targets(name, supplies, testonly = kwargs.get("testonly", False)),
        deps = deps,
        **kwargs,
    )
