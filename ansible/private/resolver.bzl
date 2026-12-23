"""Actions of the resolver that others build on."""

def staged_path(file):
    """Where a file is in the staged tree, before any of `AnsibleInfo.roots` moves it."""
    path = file.short_path
    return "external/" + path[3:] if path.startswith("../") else path

def join(*parts):
    return "/".join([part for part in parts if part])

RESOLVER = {
    "_resolver": attr.label(
        cfg = "exec",
        default = "//python/rules_ansible/resolver:actions",
        executable = True,
    ),
}

def run_resolver(ctx, mnemonic, output, inputs, arguments, message):
    """Runs one command of the resolver.

    The arguments name files as Files, so that the action's key does not depend
    on the configuration they were built in.

    Args:
      ctx: the context of a rule with the attributes `RESOLVER`.
      mnemonic: the action's.
      output: the File it writes.
      inputs: the Files it reads.
      arguments: an Args.
      message: what to show while it runs.
    """
    arguments.set_param_file_format("multiline")
    arguments.use_param_file("@%s", use_always = True)
    ctx.actions.run(
        executable = ctx.executable._resolver,
        arguments = [arguments],
        inputs = inputs,
        outputs = [output],
        mnemonic = mnemonic,
        progress_message = message,
        execution_requirements = {
            "requires-worker-protocol": "json",
            "supports-path-mapping": "1",
            "supports-workers": "1",
        },
    )

def index_collection(ctx, name, directory, files):
    """Lists what a collection has, for the checks of what uses it.

    Args:
      ctx: the context of a rule with the attributes `RESOLVER`.
      name: the collection's full name.
      directory: its directory in the staged tree.
      files: its Files.

    Returns:
      A File.
    """
    lines = ctx.actions.args()
    lines.set_param_file_format("multiline")
    lines.add_all(files, map_each = staged_path, expand_directories = False)
    listing = ctx.actions.declare_file(ctx.label.name + ".files")
    ctx.actions.write(listing, lines)
    runtime = [file for file in files if staged_path(file) == join(directory, "meta/runtime.yml")]
    index = ctx.actions.declare_file(ctx.label.name + ".index.json")
    arguments = ctx.actions.args()
    arguments.add("index")
    arguments.add(index)
    arguments.add(name)
    arguments.add(directory or ".")  # Bazel leaves empty lines out of a worker's arguments.
    arguments.add(listing)
    arguments.add_all(runtime)
    run_resolver(ctx, "AnsibleIndex", index, [listing] + runtime, arguments, "Listing the collection %{label}")
    return index
