"""Fetches the collections of a lock file."""

load("//ansible:providers.bzl", "AnsibleCollectionInfo", "AnsibleInfo")
load(":resolver.bzl", "RESOLVER", "index_collection", "join")

LOCK_VERSION = 1

_DEFAULT_HUB = "ansible_collections"

def _fetched_collection_impl(ctx):
    files = depset(ctx.files.srcs, transitive = [d[AnsibleInfo].collections for d in ctx.attr.deps])
    names, indexes = [], []
    if ctx.attr.collection:
        directory = join(ctx.label.workspace_root, "ansible_collections", ctx.attr.collection.replace(".", "/"))
        names.append(ctx.attr.collection)
        indexes.append(index_collection(ctx, ctx.attr.collection, directory, ctx.files.srcs))
    return [
        AnsibleInfo(collections = files),
        AnsibleCollectionInfo(
            indexes = depset(indexes, transitive = [d[AnsibleCollectionInfo].indexes for d in ctx.attr.deps]),
            names = depset(names, transitive = [d[AnsibleCollectionInfo].names for d in ctx.attr.deps]),
        ),
        DefaultInfo(files = files, runfiles = ctx.runfiles(transitive_files = files)),
    ]

fetched_collection = rule(
    implementation = _fetched_collection_impl,
    doc = """Fetched collections.

`srcs` are in a repository with the `ansible_collections/<namespace>/<name>`
layout, so Ansible reads them where they are and nothing copies them.""",
    attrs = {
        "collection": attr.string(),
        "deps": attr.label_list(providers = [AnsibleInfo, AnsibleCollectionInfo]),
        "srcs": attr.label_list(allow_files = True),
    } | RESOLVER,
    provides = [AnsibleInfo, AnsibleCollectionInfo],
)

_COLLECTION_BUILD = """\
load("@rules_ansible//ansible/private:collections.bzl", "fetched_collection")

package(default_visibility = ["//visibility:public"])

fetched_collection(
    name = "collection",
    collection = "{collection}",
    srcs = glob(
        ["{directory}/**"],
        # Never read by a controller.
        exclude = ["{directory}/" + unused + "/**" for unused in ["changelogs", "docs", "tests"]],
    ),
)
"""

def _collection_repository_impl(rctx):
    directory = "ansible_collections/" + rctx.attr.collection.replace(".", "/")
    rctx.download_and_extract(url = rctx.attr.urls, output = directory, sha256 = rctx.attr.sha256)

    # A BUILD file inside a collection would hide the files beside it.
    pending = [rctx.path(directory)]
    for _ in range(100000):
        if not pending:
            break
        for path in pending.pop().readdir():
            if path.is_dir:
                pending.append(path)
            elif path.basename in ["BUILD", "BUILD.bazel"]:
                rctx.delete(path)
    rctx.file("BUILD.bazel", _COLLECTION_BUILD.format(
        collection = rctx.attr.collection,
        directory = directory,
    ))
    return rctx.repo_metadata(reproducible = True)

_collection_repository = repository_rule(
    implementation = _collection_repository_impl,
    attrs = {
        "collection": attr.string(mandatory = True),
        "sha256": attr.string(mandatory = True),
        "urls": attr.string_list(mandatory = True),
    },
)

def _hub_impl(rctx):
    lines = [
        'load("@rules_ansible//ansible/private:collections.bzl", "fetched_collection")',
        'package(default_visibility = ["//visibility:public"])',
    ]
    for name, repositories in rctx.attr.collections.items():
        deps = ["@%s//:collection" % repository for repository in repositories]
        lines.append("fetched_collection(name = %s, deps = %s)" % (json.encode(name), json.encode(deps)))
    rctx.file("BUILD.bazel", "\n".join(lines) + "\n")
    return rctx.repo_metadata(reproducible = True)

_hub = repository_rule(
    implementation = _hub_impl,
    attrs = {"collections": attr.string_list_dict()},
)

def _with_dependencies(name, collections):
    """`name` and what it depends on. Collections may depend on each other."""
    found = [name]
    index = 0
    for _ in collections:
        if index >= len(found):
            break
        for dependency in collections[found[index]].get("dependencies", []):
            if dependency not in collections:
                fail("%s depends on %s, which the lock lacks" % (found[index], dependency))
            if dependency not in found:
                found.append(dependency)
        index += 1
    return found

def significant_lines(text):
    """The lines of a requirements file, without comments, blank lines and the document marker."""
    lines = [line.rstrip() for line in text.replace("\r", "").split("\n")]
    return [line for line in lines if line and line != "---" and not line.lstrip().startswith("#")]

def _read_lock(module_ctx, tag):
    lock = json.decode(module_ctx.read(tag.lock))
    if lock.get("version") != LOCK_VERSION:
        fail("%s: lock format %s is not supported; write it again" % (tag.lock, lock.get("version")))
    if lock["requirements"] != significant_lines(module_ctx.read(tag.requirements)):
        fail(("%s is out of date: %s has changed. Write it again:\n" +
              "    bazel run @rules_ansible//tools:lock_collections -- %s %s") % (
            tag.lock,
            tag.requirements,
            tag.requirements.package + ("/" if tag.requirements.package else "") + tag.requirements.name,
            tag.lock.package + ("/" if tag.lock.package else "") + tag.lock.name,
        ))
    for name, collection in lock["collections"].items():
        if len(collection.get("sha256", "")) != 64:
            fail("%s: %s has no SHA-256" % (tag.lock, name))
    return lock["collections"]

def _ansible_impl(module_ctx):
    hubs = {}
    for module in module_ctx.modules:
        for tag in module.tags.collections:
            # Every module shares the extension's repository names. Only the root
            # module may take the default, or a dependency could take it first.
            if tag.name == _DEFAULT_HUB and not module.is_root:
                fail("%s: set a `name` of its own in `ansible.collections`, such as %r. Only the root module can use %r." % (
                    module.name,
                    module.name + "_collections",
                    _DEFAULT_HUB,
                ))
            if "." in tag.name:
                fail("%s: a collections repository's name can't have a dot: %r" % (module.name, tag.name))
            if tag.name in hubs:
                fail("%s and %s both name a collections repository %r" % (hubs[tag.name], module.name, tag.name))
            hubs[tag.name] = module.name
            collections = _read_lock(module_ctx, tag)
            for name, collection in collections.items():
                _collection_repository(
                    name = "%s-%s" % (tag.name, name),
                    collection = name,
                    sha256 = collection["sha256"],
                    urls = collection["urls"],
                )
            _hub(
                name = tag.name,
                collections = {
                    name: ["%s-%s" % (tag.name, member) for member in _with_dependencies(name, collections)]
                    for name in collections
                },
            )
    return module_ctx.extension_metadata(reproducible = True)

_collections = tag_class(
    attrs = {
        "lock": attr.label(
            doc = "The lock file that `@rules_ansible//tools:lock_collections` writes.",
            mandatory = True,
        ),
        "name": attr.string(
            default = _DEFAULT_HUB,
            doc = "The repository whose targets are the collections, such as `@ansible_collections//:ansible.posix`. A module that others depend on must set its own.",
        ),
        "requirements": attr.label(
            doc = "The `requirements.yml` the lock was made from. Fetching fails if it has changed since.",
            mandatory = True,
        ),
    },
    doc = "Fetches each collection of a lock file as its own repository, checked by SHA-256.",
)

ansible = module_extension(
    implementation = _ansible_impl,
    tag_classes = {"collections": _collections},
)
