"""Ansible content as targets, one for each file that others can name.

A macro works out what each file reaches inside its own target, so includes may
form a cycle there. Between targets the graph is Bazel's.
"""

load("@rules_python//python:defs.bzl", "PyInfo")
load("@rules_python//python/api:api.bzl", "py_common")
load("//ansible:providers.bzl", "AnsibleCollectionInfo", "AnsibleEntryInfo", "AnsibleInfo")

# What a role loads whichever of its task files runs.
_CONTEXT_FILES = ["defaults/main", "vars/main", "handlers/main", "meta/main", "meta/argument_specs"]
_CONTEXT_DIRECTORIES = ["library/", "module_utils/", "lookup_plugins/", "filter_plugins/", "test_plugins/", "action_plugins/"]
_EXTENSIONS = [".yml", ".yaml", ".json", ""]

_SupplyInfo = provider(
    doc = "Files that settle one unmet reference.",
    fields = {"info": "AnsibleInfo of the files.", "key": "The reference."},
)

def merge_ansible_infos(infos, files = [], executables = [], roots = [], unmet = []):
    """The AnsibleInfo of `infos` with more content of its own.

    Args:
      infos: AnsibleInfo providers.
      files: Files to add.
      executables: the members of `files` to stage with mode 0755.
      roots: (source directory, staged directory) pairs to add.
      unmet: references that callers have to supply.

    Returns:
      An AnsibleInfo.
    """
    keys = {key: None for key in unmet}
    for info in infos:
        for key in info.unmet:
            keys[key] = None
    return AnsibleInfo(
        files = depset(files, transitive = [i.files for i in infos]),
        executables = depset(executables, transitive = [i.executables for i in infos]),
        collections = depset(transitive = [i.collections for i in infos]),
        python = depset(transitive = [i.python for i in infos]),
        roots = depset(roots, transitive = [i.roots for i in infos]),
        runfiles = depset(transitive = [i.runfiles for i in infos]),
        unmet = sorted(keys),
    )

def ansible_infos(targets):
    """The AnsibleInfo of each target, with what others need when they run.

    Args:
      targets: the targets of an attribute.

    Returns:
      A list of AnsibleInfo.
    """
    infos = [target[AnsibleInfo] for target in targets if AnsibleInfo in target]
    others = [target for target in targets if AnsibleInfo not in target]
    if others:
        infos.append(AnsibleInfo(
            files = depset(transitive = [target[DefaultInfo].files for target in others]),
            python = depset([target[PyInfo] for target in others if PyInfo in target]),
            runfiles = depset(transitive = [target[DefaultInfo].default_runfiles.files for target in others]),
        ))
    return infos

def supply(info, supplies):
    """Settles the unmet references that `supplies` has files for.

    Args:
      info: an AnsibleInfo.
      supplies: targets that `supply_targets` declared.

    Returns:
      An AnsibleInfo with those files, and with the other references unmet.
    """
    settled = {s[_SupplyInfo].key: s[_SupplyInfo].info for s in supplies if s[_SupplyInfo].key in info.unmet}
    if not settled:
        return info
    merged = merge_ansible_infos([info] + settled.values())
    return AnsibleInfo(
        files = merged.files,
        executables = merged.executables,
        collections = merged.collections,
        python = merged.python,
        roots = merged.roots,
        runfiles = merged.runfiles,
        unmet = [key for key in merged.unmet if key not in settled],
    )

def require_met(label, info):
    if info.unmet:
        fail(("%s: nothing says which files these references of a shared role or task file read:\n  %s\n" +
              "Name them in `supplies`, with an empty list for a path that is not a source file.") % (
            label,
            "\n  ".join(info.unmet),
        ))

def _supply_impl(ctx):
    return [_SupplyInfo(key = ctx.attr.key, info = merge_ansible_infos(ansible_infos(ctx.attr.files)))]

_supply = rule(
    implementation = _supply_impl,
    attrs = {
        "files": attr.label_list(allow_files = True),
        "key": attr.string(mandatory = True),
    },
)

def supply_targets(name, supplies, own = {}, **kwargs):
    """Declares a target for each member of a `supplies` attribute.

    Args:
      name: the name of the target that has the attribute.
      supplies: reference -> files.
      own: file -> label, for files that the same macro has a target for.
      **kwargs: attributes of every target.

    Returns:
      Their labels.
    """
    labels = []
    for index, (key, files) in enumerate(supplies.items()):
        _supply(
            name = "%s.supplies.%d" % (name, index),
            files = [own.get(file, file) for file in files],
            key = key,
            tags = ["manual"],
            visibility = ["//visibility:private"],
            **kwargs,
        )
        labels.append(":%s.supplies.%d" % (name, index))
    return labels

_UnitInfo = provider(
    doc = "What the check of each target of a role, playbook or inventory needs to know about the whole.",
    fields = {
        "anchors": "dict: variable -> workspace directory.",
        "collection": "The collection it belongs to, or None.",
        "declared": "dict: attribute -> references it declares.",
        "edges": "dict: file -> labels.",
        "files": "list of string: every file.",
        "is_role": "Whether it is a role.",
        "kinds": "dict: file -> what it holds.",
        "own": "dict: label of the role itself -> files.",
        "role": "The role's directory, or None.",
    },
)

def _unit_impl(ctx):
    prefix = ctx.label.package + "/" if ctx.label.package else ""
    return [_UnitInfo(
        anchors = ctx.attr.anchors,
        collection = ctx.attr.collection or None,
        declared = {
            attribute: [prefix + key for key in getattr(ctx.attr, attribute)]
            for attribute in ["caller_supplied", "dynamic", "runtime_paths"]
        },
        edges = {prefix + file: labels for file, labels in ctx.attr.edges.items()},
        files = [prefix + file for file in ctx.attr.files],
        is_role = ctx.attr.is_role,
        kinds = {prefix + file: kind for file, kind in ctx.attr.kinds.items()},
        own = {label: [prefix + file for file in files] for label, files in ctx.attr.own.items()},
        role = ctx.attr.role or None,
    )]

_unit = rule(
    implementation = _unit_impl,
    attrs = {
        "anchors": attr.string_dict(),
        "caller_supplied": attr.string_list(),
        "collection": attr.string(),
        "dynamic": attr.string_list(),
        "edges": attr.string_list_dict(),
        # Names, not labels: a target depends on the unit, but not on every file in it.
        "files": attr.string_list(),
        "is_role": attr.bool(),
        "kinds": attr.string_dict(),
        "own": attr.string_list_dict(),
        "role": attr.string(),
        "runtime_paths": attr.string_list(),
    },
)

def _path(file):
    return file.short_path

def _outside_edge(label, target):
    entry = target[AnsibleEntryInfo] if AnsibleEntryInfo in target else None
    files = entry.files if entry else target[DefaultInfo].files.to_list()
    is_collection = AnsibleCollectionInfo in target and not entry
    return struct(
        label = label,
        paths = [] if is_collection else [_path(file) for file in files],
        role = entry.role if entry else None,
        context = entry.context if entry else False,
        collections = target[AnsibleCollectionInfo].names.to_list() if is_collection else [],
    )

def _own_edge(label, unit, package):
    is_role = label in unit.own
    return struct(
        label = label,
        paths = unit.own[label] if is_role else [role_directory(package, label)],
        role = unit.role if is_role else None,
        context = is_role,
    )

def _check(ctx):
    """Registers the action that compares the declared edges of `srcs` with their content.

    It covers the files this target reaches and no others. A check of the whole
    role would need everything that any of its files names, so two roles that
    run each other's task files would need each other.
    """
    unit = ctx.attr.unit[_UnitInfo]
    paths = {_path(file): file.path for file in ctx.files.srcs}
    outside = {
        label: _outside_edge(label, target)
        for target, labels in ctx.attr.reads.items()
        for label in json.decode(labels)
    }
    specification = ctx.actions.declare_file(ctx.label.name + ".check.json")
    ctx.actions.write(specification, json.encode(struct(
        label = str(ctx.label).replace("@@//", "//"),
        role = unit.role if unit.is_role else None,
        kinds = unit.kinds,
        entry = _path(ctx.files.entries[0]) if ctx.attr.is_file else None,
        files = unit.files,
        paths = paths,
        edges = {
            file: [
                outside[label] if label in outside else _own_edge(label, unit, ctx.label.package)
                for label in labels
            ]
            for file, labels in unit.edges.items()
            if file in paths
        },
        anchors = unit.anchors,
        collection = unit.collection,
        **{
            attribute: [key for key in keys if key.partition("::")[0] in paths]
            for attribute, keys in unit.declared.items()
        },
    )))
    marker = ctx.actions.declare_file(ctx.label.name + ".checked")
    ctx.actions.run(
        executable = ctx.executable._checker,
        arguments = [specification.path, marker.path],
        inputs = [specification] + ctx.files.srcs,
        outputs = [marker],
        mnemonic = "AnsibleCheck",
        progress_message = "Checking what %{label} reads",
    )
    return marker

def _content_impl(ctx):
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.reads),
        files = ctx.files.srcs,
        executables = ctx.files.executables,
        unmet = ["//%s:%s" % (ctx.label.package, key) for key in ctx.attr.caller_supplied],
    )
    info = supply(info, ctx.attr.supplies)
    if ctx.attr.complete:
        require_met(ctx.label, info)
    collections = [t[AnsibleCollectionInfo].names for t in ctx.attr.reads if AnsibleCollectionInfo in t]
    return [
        info,
        AnsibleEntryInfo(files = ctx.files.entries, role = ctx.attr.role or None, context = ctx.attr.context),
        AnsibleCollectionInfo(names = depset(transitive = collections)),
        DefaultInfo(files = depset(ctx.files.entries), runfiles = ctx.runfiles(transitive_files = depset(transitive = [info.files, info.runfiles]))),
        OutputGroupInfo(_validation = depset([_check(ctx)])),
    ]

_content = rule(
    implementation = _content_impl,
    attrs = {
        "caller_supplied": attr.string_list(),
        "complete": attr.bool(),
        "context": attr.bool(),
        "entries": attr.label_list(allow_files = True),
        "executables": attr.label_list(allow_files = True),
        "is_file": attr.bool(),
        "reads": attr.label_keyed_string_dict(allow_files = True),
        "role": attr.string(),
        "srcs": attr.label_list(allow_files = True),
        "supplies": attr.label_list(providers = [_SupplyInfo]),
        "unit": attr.label(mandatory = True, providers = [_UnitInfo]),
        "_checker": attr.label(
            cfg = "exec",
            default = "//python/rules_ansible/resolver:check",
            executable = True,
        ),
    },
    provides = [AnsibleInfo, AnsibleEntryInfo],
)

def _reach(starts, reads):
    """The files reached from `starts` through `reads`, those included."""
    found = {file: None for file in starts}
    pending = list(starts)
    for _ in range(len(reads) + len(starts) + 1):
        if not pending:
            break
        following = []
        for file in pending:
            for read in reads.get(file, []):
                if read not in found:
                    found[read] = None
                    following.append(read)
        pending = following
    return found.keys()

def _unique(items):
    return {item: None for item in items}.keys()

def ansible_content(
        name,
        srcs,
        entries,
        kinds = {},
        node_prefix = "",
        role = None,
        context = [],
        edges = {},
        dynamic = {},
        runtime_paths = [],
        caller_supplied = [],
        supplies = {},
        executables = [],
        data = [],
        anchors = {},
        collection = None,
        complete = False,
        tags = [],
        visibility = None,
        testonly = False):
    """Declares the targets of one unit: a role, a playbook, task files or an inventory.

    Args:
      name: the unit's name, and the prefix of its other targets.
      srcs: its files, as paths below this package.
      entries: name -> files, for targets that stand for several files.
      kinds: what files hold that Ansible loads by themselves.
      node_prefix: the directory that the names of single files leave out.
      role: the role's directory in the workspace.
      context: names of `entries` that bring the role's context.
      edges: file -> what it reads.
      dynamic: reference -> what it may read.
      runtime_paths: references that never name a source file.
      caller_supplied: references whose files the caller names.
      supplies: unmet reference of something this reads -> files.
      executables: files staged with mode 0755.
      data: what every file of the unit needs besides its edges.
      anchors: variable -> the workspace directory it holds.
      collection: the collection the unit belongs to.
      complete: refuse references that nothing supplies.
      tags: tags of every target.
      visibility: visibility of every target.
      testonly: as for any target.
    """
    for source in srcs:
        if ":" in source or source.startswith("/"):
            fail("%s: srcs takes files of this package, not %r" % (name, source))
    is_source = {source: True for source in srcs}
    for attribute, values in [("edges", edges.keys())] + [
        (attribute, [key.partition("::")[0] for key in keys])
        for attribute, keys in [
            ("dynamic", dynamic.keys()),
            ("runtime_paths", runtime_paths),
            ("caller_supplied", caller_supplied),
        ]
    ]:
        for file in values:
            if file not in is_source:
                fail("%s: `%s` describes %r, which is not in `srcs`" % (name, attribute, file))
    own = {":" + entry: files for entry, files in entries.items() if entry in context}

    # What each file reads, inside the unit and outside it.
    inside, outside = {}, {}
    declared = {file: list(labels) for file, labels in edges.items()}
    for key, labels in dynamic.items():
        file = key.partition("::")[0]
        declared[file] = declared.get(file, []) + list(labels)
    for file, labels in declared.items():
        for label in labels:
            if label in own:
                inside.setdefault(file, []).extend(own[label])
            elif label in is_source:
                inside.setdefault(file, []).append(label)
            else:
                outside.setdefault(file, []).append(label)

    nodes = {source: "%s.%s" % (name, source[len(node_prefix):]) for source in srcs}
    supplied = supply_targets(name, supplies, own = {k: ":" + v for k, v in nodes.items()}, testonly = testonly)

    _unit(
        name = name + ".unit",
        anchors = anchors,
        caller_supplied = caller_supplied,
        collection = collection,
        dynamic = dynamic.keys(),
        edges = edges,
        files = srcs,
        is_role = role != None,
        kinds = kinds,
        own = own,
        role = role,
        runtime_paths = runtime_paths,
        tags = tags + ["manual"],
        testonly = testonly,
        visibility = ["//visibility:private"],
    )

    is_executable = {file: True for file in executables}
    targets = {target: files for target, files in entries.items()}
    for source, target in nodes.items():
        targets.setdefault(target, [source])
    for target, files in targets.items():
        reached = _reach(files, inside)
        is_reached = {file: True for file in reached}
        external = {}
        for label in [label for file in reached for label in outside.get(file, [])] + data:
            resolved = native.package_relative_label(label)
            external[resolved] = _unique(external.get(resolved, []) + [label])
        _content(
            name = target,
            srcs = reached,
            caller_supplied = [key for key in caller_supplied if key.partition("::")[0] in is_reached],
            complete = complete and target == name,
            context = target in context,
            entries = files,
            executables = [file for file in reached if file in is_executable],
            is_file = target not in entries,
            reads = {label: json.encode(labels) for label, labels in external.items()},
            role = role,
            supplies = supplied if external else [],
            # `...` checks what `<name>` and `<name>.all` reach, which is every file.
            tags = tags if target in [name, name + ".all"] else tags + ["manual"],
            testonly = testonly,
            unit = ":%s.unit" % name,
            visibility = visibility,
        )

def role_directory(package, directory):
    return "/".join([part for part in [package, directory] if part])

def ansible_role(
        name,
        srcs,
        directory = "",
        edges = {},
        dynamic = {},
        runtime_paths = [],
        caller_supplied = [],
        supplies = {},
        executables = [],
        data = [],
        anchors = {},
        collection = None,
        **kwargs):
    """A role, with a target for each of its files.

    - `<name>` is the role as `roles:` runs it: `tasks/main` and the role's context.
    - `<name>.context` is what the role loads whichever task file runs: its main
      defaults, vars, handlers and meta, and its plugins.
    - `<name>.<file>`, such as `web.tasks/install.yml`, is one file and what it
      reads. A task that runs the role with `tasks_from: install` reads both
      this and `<name>.context`. One that includes the file by its path reads
      only this.
    - `<name>.all` is every file.

    Building any of them checks `edges` against the content. A reference the
    check can't resolve must be in `dynamic`, `runtime_paths` or
    `caller_supplied`, as `"<file>::<reference as written>"`. The error message
    gives the exact text.

    Args:
      name: the role's name, normally that of its directory.
      srcs: every file of the role, usually from `glob`.
      directory: the role's directory below this package, if it isn't the package itself.
      edges: file -> labels of what it includes, templates, copies, looks up or runs.
      dynamic: reference -> labels of the files it may name when it runs.
      runtime_paths: references that only ever name files that aren't sources.
      caller_supplied: references whose files the caller names in its `supplies`.
      supplies: `//<package>:<file>::<reference>` of a role this one runs -> the files it reads for this role.
      executables: the members of `srcs` to stage with mode 0755.
      data: files, Python libraries or Ansible targets that every file of the role needs, though none refers to them. A library's imports reach the controller of an `ansible_test`.
      anchors: variable -> the workspace directory it holds, for paths such as `{{ repo_root }}/files/x`. `role_path` is known. `playbook_dir` can be given.
      collection: the collection the role belongs to, as `<namespace>.<name>`.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    prefix = directory + "/" if directory else ""
    relative = {source: source.removeprefix(prefix) for source in srcs}
    context_names = {file + extension: True for file in _CONTEXT_FILES for extension in _EXTENSIONS}
    context = [
        source
        for source, path in relative.items()
        if path in context_names or
           path.startswith(("defaults/main/", "vars/main/")) or
           any([path.startswith(start) for start in _CONTEXT_DIRECTORIES])
    ]
    main = [source for source, path in relative.items() if path in ["tasks/main" + e for e in _EXTENSIONS]]
    ansible_content(
        name = name,
        srcs = srcs,
        anchors = anchors,
        caller_supplied = caller_supplied,
        collection = collection,
        context = [name, name + ".context"],
        data = data,
        dynamic = dynamic,
        edges = edges,
        entries = {
            name: context + main,
            name + ".all": srcs,
            name + ".context": context,
        },
        executables = executables,
        node_prefix = prefix,
        role = role_directory(native.package_name(), directory),
        runtime_paths = runtime_paths,
        supplies = supplies,
        **kwargs,
    )

def ansible_playbook(
        name,
        srcs,
        playbook = None,
        vars = [],
        edges = {},
        dynamic = {},
        runtime_paths = [],
        supplies = {},
        executables = [],
        data = [],
        anchors = {},
        **kwargs):
    """A playbook and everything its plays can reach.

    `<name>` is the playbook. `<name>.<file>` is one of the other `srcs`, such as
    a task file beside the playbook. `edges`, `dynamic` and `runtime_paths` work
    as they do for `ansible_role`.

    Args:
      name: the target's name.
      srcs: the playbook and the files beside it that it reads.
      playbook: which of `srcs` is the playbook. The default is the only one, or `<name>.yml`.
      vars: the `group_vars` and `host_vars` files beside the playbook, which every play loads.
      edges: file -> labels of what it includes, templates, copies, looks up, imports or runs.
      dynamic: reference -> labels of the files it may name when it runs.
      runtime_paths: references that only ever name files that aren't sources.
      supplies: `//<package>:<file>::<reference>` of a role this runs -> the files it reads for this playbook.
      executables: the members of `srcs` to stage with mode 0755.
      data: files or Ansible targets that the playbook needs, though nothing refers to them.
      anchors: variable -> the workspace directory it holds. `playbook_dir` is known.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    if playbook == None:
        named = [source for source in srcs if source in [name + ".yml", name + ".yaml"]]
        playbook = srcs[0] if len(srcs) == 1 else named[0] if named else fail("%s: name the `playbook` among `srcs`" % name)
    ansible_content(
        name = name,
        srcs = srcs + vars,
        anchors = anchors,
        complete = True,
        data = data,
        dynamic = dynamic,
        edges = edges,
        entries = {name: [playbook] + vars},
        executables = executables,
        kinds = {playbook: "playbook"} | {file: "vars" for file in vars},
        runtime_paths = runtime_paths,
        supplies = supplies,
        **kwargs,
    )

def ansible_tasks(
        name,
        srcs,
        edges = {},
        dynamic = {},
        runtime_paths = [],
        caller_supplied = [],
        supplies = {},
        data = [],
        anchors = {},
        **kwargs):
    """Task files outside any role, for several playbooks to include.

    `<name>.<file>` is one task file and what it reads, and `<name>` is all of
    them. The attributes work as they do for `ansible_role`.

    Args:
      name: the target's name.
      srcs: the task files, and other files beside them that they read.
      edges: file -> labels of what it includes, templates, copies, looks up or runs.
      dynamic: reference -> labels of the files it may name when it runs.
      runtime_paths: references that only ever name files that aren't sources.
      caller_supplied: references whose files the caller names in its `supplies`.
      supplies: `//<package>:<file>::<reference>` of a role this runs -> the files it reads.
      data: files or Ansible targets that every file needs, though none refers to them.
      anchors: variable -> the workspace directory it holds. `playbook_dir` can be given.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    ansible_content(
        name = name,
        srcs = srcs,
        anchors = anchors,
        caller_supplied = caller_supplied,
        data = data,
        dynamic = dynamic,
        edges = edges,
        entries = {name: srcs},
        kinds = {file: "tasks" for file in srcs if file.endswith((".yml", ".yaml"))},
        runtime_paths = runtime_paths,
        supplies = supplies,
        **kwargs,
    )

def ansible_inventory(
        name,
        srcs,
        vars = [],
        edges = {},
        dynamic = {},
        runtime_paths = [],
        executables = [],
        data = [],
        anchors = {},
        **kwargs):
    """An inventory.

    `<name>` is all of it. `<name>.hosts` is `srcs` without the variables, and
    `<name>.<file>`, such as `dev.group_vars/web.yml`, is one variables file, so
    that a test can depend on just the groups it uses. Encrypted files are
    staged as they are, and nothing asks for their password.

    Args:
      name: the target's name.
      srcs: the inventory files.
      vars: its `group_vars` and `host_vars` files.
      edges: file -> labels of what its lookups read.
      dynamic: reference -> labels of the files it may name when it runs.
      runtime_paths: references that only ever name files that aren't sources.
      executables: inventory scripts among `srcs`, to stage with mode 0755.
      data: files that the inventory needs, though nothing refers to them.
      anchors: variable -> the workspace directory it holds.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    ansible_content(
        name = name,
        srcs = srcs + vars,
        anchors = anchors,
        data = data,
        dynamic = dynamic,
        edges = edges,
        entries = {
            name: srcs + vars,
            name + ".hosts": srcs,
        },
        executables = executables,
        kinds = {file: "vars" for file in vars + [s for s in srcs if s.endswith((".yml", ".yaml"))]},
        runtime_paths = runtime_paths,
        **kwargs,
    )

def _ansible_collection_impl(ctx):
    directory = role_directory(ctx.label.package, ctx.attr.directory)
    name = "%s.%s" % (ctx.attr.namespace, ctx.attr.collection)
    info = merge_ansible_infos(
        [dep[AnsibleInfo] for dep in ctx.attr.deps],
        files = ctx.files.srcs + ctx.files.executables,
        executables = ctx.files.executables,
        roots = [(directory, "ansible_collections/%s/%s" % (ctx.attr.namespace, ctx.attr.collection))],
    )
    return [
        info,
        AnsibleCollectionInfo(names = depset([name], transitive = [d[AnsibleCollectionInfo].names for d in ctx.attr.deps])),
        DefaultInfo(files = depset(ctx.files.srcs), runfiles = ctx.runfiles(transitive_files = depset(transitive = [info.files, info.runfiles]))),
    ]

ansible_collection = rule(
    implementation = _ansible_collection_impl,
    doc = """A collection in this repository, staged under its name wherever its directory is.

Its roles can be `ansible_role` targets of their own, which a playbook then
lists beside the collection.""",
    attrs = {
        "collection": attr.string(doc = "The collection's name, without its namespace.", mandatory = True),
        "deps": attr.label_list(
            doc = "Collections it depends on.",
            providers = [AnsibleInfo, AnsibleCollectionInfo],
        ),
        "directory": attr.string(doc = "The collection's directory below this package, if it isn't the package itself."),
        "executables": attr.label_list(allow_files = True, doc = "Files to stage with mode 0755."),
        "namespace": attr.string(doc = "The collection's namespace.", mandatory = True),
        "srcs": attr.label_list(allow_files = True, doc = "`galaxy.yml`, the plugins and the other files."),
    },
    provides = [AnsibleInfo, AnsibleCollectionInfo],
)

def _ansible_config_impl(ctx):
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.data),
        files = [ctx.file.src] + ctx.files.plugins,
    )
    collections = [d[AnsibleCollectionInfo].names for d in ctx.attr.data if AnsibleCollectionInfo in d]
    return [
        info,
        AnsibleCollectionInfo(names = depset(transitive = collections)),
        py_common.get(ctx).merge_py_infos([dep[PyInfo] for dep in ctx.attr.deps]),
        DefaultInfo(
            files = depset([ctx.file.src]),
            runfiles = ctx.runfiles(transitive_files = depset(transitive = [info.files, info.runfiles])).merge_all(
                [dep[DefaultInfo].default_runfiles for dep in ctx.attr.deps],
            ),
        ),
    ]

ansible_config = rule(
    implementation = _ansible_config_impl,
    doc = "An `ansible.cfg` with the plugins it loads and the Python libraries they import.",
    attrs = {
        "data": attr.label_list(doc = "Ansible targets every run needs, such as a collection with a callback.", providers = [AnsibleInfo]),
        "deps": attr.label_list(doc = "Python libraries the plugins import.", providers = [PyInfo]),
        "plugins": attr.label_list(allow_files = True, doc = "The files of the plugin directories."),
        "src": attr.label(allow_single_file = True, doc = "The `ansible.cfg`.", mandatory = True),
    } | py_common.API_ATTRS,
    provides = [AnsibleInfo, PyInfo],
)
