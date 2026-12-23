"""Ansible content as targets, one for each file that others can name.

A macro works out what each file reaches inside its own target, so includes may
form a cycle there. Between targets the graph is Bazel's.
"""

load("//ansible:providers.bzl", "AnsibleCollectionInfo", "AnsibleEntryInfo", "AnsibleInfo")
load(":controller.bzl", "controller_python", "refuse_libraries")
load(":libraries.bzl", "PYTHON_LIBRARY", "python_files", "python_library", "python_programs")
load(":resolver.bzl", "RESOLVER", "index_collection", "join", "run_resolver", "staged_path")

# What a role loads whichever of its task files runs.
_CONTEXT_FILES = ["defaults/main", "vars/main", "handlers/main", "meta/main", "meta/argument_specs"]

# `agreement_test` compares it with ansible-core's.
PLUGIN_DIRECTORIES = [
    "action_plugins",
    "become_plugins",
    "cache_plugins",
    "callback_plugins",
    "cliconf_plugins",
    "connection_plugins",
    "doc_fragments",
    "filter_plugins",
    "httpapi_plugins",
    "inventory_plugins",
    "library",
    "lookup_plugins",
    "module_utils",
    "netconf_plugins",
    "shell_plugins",
    "strategy_plugins",
    "terminal_plugins",
    "test_plugins",
    "vars_plugins",
]
_EXTENSIONS = [".yml", ".yaml", ".json", ""]

_SupplyInfo = provider(
    doc = "Files that settle one unmet reference.",
    fields = {
        "files": "list of struct(file, checked, role, kinds): the files, and what checks them.",
        "info": "AnsibleInfo of the files.",
        "key": "The reference.",
    },
)

def merge_ansible_infos(infos, files = [], executables = [], python = [], readers = [], roles = [], roots = [], unmet = []):
    """The AnsibleInfo of `infos` with more content of its own.

    Args:
      infos: AnsibleInfo providers.
      files: Files to add.
      executables: the members of `files` to stage with mode 0755.
      python: Python libraries, as targets, that the content imports.
      readers: struct(key, references) for each member of `unmet`.
      roles: (name, staged directory) pairs to add.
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
        python = depset([python_library(target) for target in python], transitive = [i.python for i in infos]),
        readers = depset(readers, transitive = [i.readers for i in infos]),
        roles = depset(roles, transitive = [i.roles for i in infos]),
        roots = depset(roots, transitive = [i.roots for i in infos]),
        runfiles = depset(transitive = [i.runfiles for i in infos] + python_files(python)),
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
            runfiles = depset(transitive = [target[DefaultInfo].default_runfiles.files for target in others]),
        ))
    return infos

def supply(ctx, info, supplies, anchors = []):
    """Settles the unmet references that `supplies` has files for.

    Args:
      ctx: the context of a rule with the attributes `RESOLVER`.
      info: an AnsibleInfo.
      supplies: targets that `supply_targets` declared.
      anchors: the variables that hold a directory in the files of `supplies`.

    Returns:
      An AnsibleInfo with those files and with the other references unmet, and
      the outputs of the actions that check the files.
    """
    offered = {s[_SupplyInfo].key: s[_SupplyInfo].info for s in supplies}
    settled = {}
    merged = info

    # A supplied file may have unmet references of its own.
    for _ in offered:
        found = {key: offered[key] for key in merged.unmet if key in offered and key not in settled}
        if not found:
            break
        settled.update(found)
        merged = merge_ansible_infos([merged] + found.values())
    if not settled:
        return info, []
    files = {s[_SupplyInfo].key: s[_SupplyInfo].files for s in supplies}
    markers = [
        _check_supplied(ctx, "%s.supplied.%d" % (ctx.label.name, index), reader, files[reader.key], anchors)
        for index, reader in enumerate(merged.readers.to_list())
        if reader.key in settled and files[reader.key]
    ]
    return AnsibleInfo(
        files = merged.files,
        executables = merged.executables,
        collections = merged.collections,
        python = merged.python,
        readers = merged.readers,
        roles = merged.roles,
        roots = merged.roots,
        runfiles = merged.runfiles,
        unmet = [key for key in merged.unmet if key not in settled],
    ), markers

def _check_supplied(ctx, name, reader, files, anchors):
    """Registers the action that compares how a reference reads files with what checks them."""
    specification = ctx.actions.declare_file(name + ".json")
    ctx.actions.write(specification, json.encode(struct(
        label = str(ctx.label).replace("@@//", "//"),
        reference = reader.key.partition("::")[2],
        anchors = anchors,
        files = [
            struct(path = staged_path(one.file), checked = one.checked, role = one.role, kinds = one.kinds)
            for one in files
        ],
    )))
    marker = ctx.actions.declare_file(name + ".checked")
    arguments = ctx.actions.args()
    arguments.add("supplied")
    arguments.add(marker)
    arguments.add(specification)
    inputs = [reader.references] + [one.file for one in files]
    arguments.add_all(inputs, expand_directories = False)
    run_resolver(ctx, "AnsibleSupplies", marker, [specification] + inputs, arguments, "Checking the supplies of %{label}")
    return marker

def require_met(label, info):
    if info.unmet:
        fail(("%s: nothing says which files these references of a shared role or task file read:\n  %s\n" +
              "Name them in `supplies`, with an empty list for a path that is not a source file.") % (
            label,
            "\n  ".join([key.removeprefix("@@") if key.startswith("@@//") else key for key in info.unmet]),
        ))

def _supply_impl(ctx):
    files = []
    for target in ctx.attr.files:
        entry = target[AnsibleEntryInfo] if AnsibleEntryInfo in target else None
        for file in entry.files if entry else target[DefaultInfo].files.to_list():
            files.append(struct(
                file = file,
                checked = entry != None,
                role = entry.role if entry else None,
                kinds = entry.kinds if entry else {},
            ))
    return [_SupplyInfo(
        files = files,
        key = ctx.attr.key,
        info = merge_ansible_infos(ansible_infos(ctx.attr.files)),
    )]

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
        label, separator, reference = key.partition("::")
        if not separator:
            fail("%s: `supplies` takes `//<package>:<file>::<reference>`, not %r" % (name, key))
        _supply(
            name = "%s.supplies.%d" % (name, index),
            files = [own.get(file, file) for file in files],
            key = "%s::%s" % (native.package_relative_label(label), reference),
            tags = ["manual"],
            visibility = ["//visibility:private"],
            **kwargs,
        )
        labels.append(":%s.supplies.%d" % (name, index))
    return labels

_ReferencesInfo = provider(
    doc = "What one file refers to.",
    fields = {"file": "The File.", "references": "The File that says it."},
)

def _references_impl(ctx):
    file = ctx.file.src
    references = ctx.actions.declare_file(ctx.label.name + ".json")
    arguments = ctx.actions.args()
    arguments.add("extract")
    arguments.add(references)
    arguments.add(staged_path(file))
    arguments.add(file)
    arguments.add_all(ctx.attr.anchors)
    run_resolver(ctx, "AnsibleReferences", references, [file], arguments, "Reading %{input}")
    return [_ReferencesInfo(file = file, references = references)]

_references = rule(
    implementation = _references_impl,
    attrs = {
        "anchors": attr.string_list(),
        "src": attr.label(allow_single_file = True, mandatory = True),
    } | RESOLVER,
)

def _is_structured(file):
    """Whether Ansible is likely to load a file, which is then read once for all checks."""
    return file.endswith((".yml", ".yaml", ".json", ".j2")) or "templates/" in file

_UnitInfo = provider(
    doc = "What the check of each target of a role, playbook or inventory needs to know about the whole. All paths are in the staged tree.",
    fields = {
        "anchors": "dict: variable -> directory.",
        "collection": "The collection it belongs to, or None.",
        "declared": "dict: attribute -> references it declares.",
        "dynamic": "dict: reference -> labels.",
        "edges": "dict: file -> labels.",
        "files": "list of string: every file.",
        "kinds": "dict: file -> what it holds.",
        "own_entries": "dict: label of the role itself -> files.",
        "own_files": "dict: label -> file.",
        "role": "The role's directory, or None.",
        "roles_path": "list of string: directories.",
    },
)

def _unit_impl(ctx):
    root = ctx.label.workspace_root
    package = join(root, ctx.label.package)

    def place(file):
        return join(package, file)

    return [_UnitInfo(
        anchors = {variable: join(root, directory) for variable, directory in ctx.attr.anchors.items()},
        collection = ctx.attr.collection or None,
        declared = {
            attribute: [place(key) for key in getattr(ctx.attr, attribute)]
            for attribute in ["caller_supplied", "runtime_paths"]
        },
        dynamic = {place(key): labels for key, labels in ctx.attr.dynamic.items()},
        edges = {place(file): labels for file, labels in ctx.attr.edges.items()},
        files = [place(file) for file in ctx.attr.files],
        kinds = {place(file): kind for file, kind in ctx.attr.kinds.items()},
        own_entries = {label: [place(file) for file in files] for label, files in ctx.attr.own_entries.items()},
        own_files = {label: place(file) for label, file in ctx.attr.own_files.items()},
        role = join(package, ctx.attr.directory) if ctx.attr.is_role else None,
        roles_path = [join(root, directory) for directory in ctx.attr.roles_path],
    )]

_unit = rule(
    implementation = _unit_impl,
    attrs = {
        "anchors": attr.string_dict(),
        "caller_supplied": attr.string_list(),
        "collection": attr.string(),
        "directory": attr.string(),
        "dynamic": attr.string_list_dict(),
        "edges": attr.string_list_dict(),
        # Names, not labels: a target depends on the unit, but not on every file in it.
        "files": attr.string_list(),
        "is_role": attr.bool(),
        "kinds": attr.string_dict(),
        "own_entries": attr.string_list_dict(),
        "own_files": attr.string_dict(),
        "roles_path": attr.string_list(),
        "runtime_paths": attr.string_list(),
    },
)

def _outside_edge(label, target):
    if AnsibleEntryInfo in target:
        entry = target[AnsibleEntryInfo]
        return struct(
            label = label,
            paths = [staged_path(file) for file in entry.files],
            role = entry.role,
            context = entry.context,
            role_name = entry.role_name,
            collection = entry.collection,
            kinds = entry.kinds,
            unit = entry.unit.name,
        )
    if AnsibleCollectionInfo in target:
        return struct(label = label, collections = target[AnsibleCollectionInfo].names.to_list())
    return struct(
        label = label,
        paths = [staged_path(file) for file in target[DefaultInfo].files.to_list()],
        checked = False,
    )

def _own_edge(label, unit):
    if label in unit.own_files:
        return struct(label = label, paths = [unit.own_files[label]])
    return struct(
        label = label,
        paths = unit.own_entries[label],
        role = unit.role,
        context = True,
        collection = unit.collection,
    )

def _check(ctx):
    """Registers the action that compares the declared edges of `srcs` with their content.

    It covers the files this target reaches and no others. A check of the whole
    role would need everything that any of its files names, so two roles that
    run each other's task files would need each other.
    """
    unit = ctx.attr.unit[_UnitInfo]
    covered = {staged_path(file): file for file in ctx.files.srcs}
    outside = {
        label: _outside_edge(label, target)
        for target, labels in ctx.attr.reads.items()
        for label in json.decode(labels)
    }

    def edges(declared):
        return {
            key: [
                outside[label] if label in outside else _own_edge(label, unit)
                for label in labels
            ]
            for key, labels in declared.items()
            if key.partition("::")[0] in covered
        }

    described = [target[_ReferencesInfo] for target in ctx.attr.references]
    is_described = {staged_path(one.file): True for one in described}
    plain = {path: file for path, file in covered.items() if path not in is_described}
    references = depset(
        [one.references for one in described],
        transitive = [
            depset(target[AnsibleEntryInfo].references)
            for target in ctx.attr.reads
            if AnsibleEntryInfo in target
        ],
    ).to_list()
    indexes = depset(transitive = [
        target[AnsibleCollectionInfo].indexes
        for target in ctx.attr.reads
        if AnsibleCollectionInfo in target and AnsibleEntryInfo not in target
    ]).to_list()
    units = [target[AnsibleEntryInfo].unit for target in ctx.attr.reads if AnsibleEntryInfo in target]
    specification = ctx.actions.declare_file(ctx.label.name + ".check.json")
    ctx.actions.write(specification, json.encode(struct(
        label = str(ctx.label).replace("@@//", "//"),
        role = unit.role,
        kinds = unit.kinds,
        entry = staged_path(ctx.files.entries[0]) if ctx.attr.is_file else None,
        package = join(ctx.label.workspace_root, ctx.label.package),
        files = unit.files,
        covered = covered.keys(),
        edges = edges(unit.edges),
        dynamic = edges(unit.dynamic),
        anchors = unit.anchors,
        roles_path = unit.roles_path,
        collection = unit.collection,
        references = len(references),
        plain = plain.keys(),
        units = {one.name: one.files for one in units},
        **{
            attribute: [key for key in keys if key.partition("::")[0] in covered]
            for attribute, keys in unit.declared.items()
        },
    )))
    marker = ctx.actions.declare_file(ctx.label.name + ".checked")
    arguments = ctx.actions.args()
    arguments.add("check")
    arguments.add(marker)
    arguments.add(specification)
    inputs = references + indexes + plain.values()
    arguments.add_all(inputs, expand_directories = False)
    run_resolver(ctx, "AnsibleCheck", marker, [specification] + inputs, arguments, "Checking what %{label} reads")
    return marker

def _content_impl(ctx):
    refuse_libraries(ctx.label, "data", ctx.attr.data)
    unit = ctx.attr.unit[_UnitInfo]
    root = ctx.label.workspace_root

    # Another repository's role is not where Ansible searches, so it needs a name.
    role_name = None
    if unit.role and root:
        role_name = ctx.attr.unit.label.name.removesuffix(".unit") if unit.role == root else unit.role.rpartition("/")[2]
    supplied = [key.partition("::") for key in ctx.attr.caller_supplied]
    unmet = {"%s::%s" % (ctx.label.same_package_label(file), key): file for file, _, key in supplied}
    known = {staged_path(one.file): one.references for one in [t[_ReferencesInfo] for t in ctx.attr.references]}
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.reads),
        files = ctx.files.srcs,
        executables = ctx.files.executables,
        python = ctx.attr.deps,
        roles = [(role_name, unit.role)] if role_name and not unit.collection else [],
        readers = [struct(key = key, references = known[join(root, ctx.label.package, file)]) for key, file in unmet.items()],
        unmet = unmet.keys(),
    )
    info, checked = supply(ctx, info, ctx.attr.supplies, unit.anchors.keys())
    if ctx.attr.complete:
        require_met(ctx.label, info)
    collections = [t[AnsibleCollectionInfo] for t in ctx.attr.reads if AnsibleCollectionInfo in t]
    entries = {staged_path(file): True for file in ctx.files.entries}
    return [
        info,
        AnsibleEntryInfo(
            files = ctx.files.entries,
            role = unit.role,
            role_name = role_name,
            unit = struct(name = str(ctx.attr.unit.label), files = unit.files),
            context = ctx.attr.context,
            collection = unit.collection,
            kinds = {file: kind for file, kind in unit.kinds.items() if file in entries},
            references = [
                target[_ReferencesInfo].references
                for target in ctx.attr.references
                if staged_path(target[_ReferencesInfo].file) in entries
            ],
        ),
        AnsibleCollectionInfo(
            indexes = depset(transitive = [c.indexes for c in collections]),
            names = depset(transitive = [c.names for c in collections]),
        ),
        DefaultInfo(files = depset(ctx.files.entries), runfiles = ctx.runfiles(transitive_files = depset(transitive = [info.files, info.runfiles]))),
        OutputGroupInfo(_validation = depset([_check(ctx)] + checked)),
    ]

_content = rule(
    implementation = _content_impl,
    attrs = {
        "caller_supplied": attr.string_list(),
        "complete": attr.bool(),
        "context": attr.bool(),
        # Those of `reads` that no reference has to name.
        "data": attr.label_list(allow_files = True),
        "deps": attr.label_list(aspects = [python_programs], cfg = controller_python, providers = PYTHON_LIBRARY),
        "entries": attr.label_list(allow_files = True),
        "executables": attr.label_list(allow_files = True),
        "is_file": attr.bool(),
        "reads": attr.label_keyed_string_dict(allow_files = True),
        "references": attr.label_list(providers = [_ReferencesInfo]),
        "srcs": attr.label_list(allow_files = True),
        "supplies": attr.label_list(providers = [_SupplyInfo]),
        "unit": attr.label(mandatory = True, providers = [_UnitInfo]),
    } | RESOLVER,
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
        directory = None,
        context = [],
        edges = {},
        dynamic = {},
        runtime_paths = [],
        caller_supplied = [],
        supplies = {},
        executables = [],
        data = [],
        deps = [],
        anchors = {},
        roles_path = [],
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
      directory: the role's directory below this package, if it is a role.
      context: names of `entries` that bring the role's context.
      edges: file -> what it reads.
      dynamic: reference -> what it may read.
      runtime_paths: references that never name a source file.
      caller_supplied: references whose files the caller names.
      supplies: unmet reference of something this reads -> files.
      executables: files staged with mode 0755.
      data: what every file of the unit needs besides its edges.
      deps: Python libraries that its plugins, modules and programs import.
      anchors: variable -> the workspace directory it holds.
      roles_path: workspace directories that roles are searched for in.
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
    own_entries, own_files = {}, {}
    package = native.package_relative_label(":" + name)

    # What each file reads, inside the unit and outside it.
    inside, outside = {}, {}
    declared = {file: list(labels) for file, labels in edges.items()}
    for key, labels in dynamic.items():
        file = key.partition("::")[0]
        declared[file] = declared.get(file, []) + list(labels)
    for file, labels in declared.items():
        for label in labels:
            resolved = native.package_relative_label(label)
            target = resolved.name if resolved == package.same_package_label(resolved.name) else None
            if target in context:
                own_entries[label] = entries[target]
                inside.setdefault(file, []).extend(entries[target])
            elif target in is_source:
                own_files[label] = target
                inside.setdefault(file, []).append(target)
            else:
                outside.setdefault(file, []).append(label)

    nodes = {source: "%s.%s" % (name, source[len(node_prefix):]) for source in srcs}
    supplied = supply_targets(name, supplies, own = {k: ":" + v for k, v in nodes.items()}, testonly = testonly)

    _unit(
        name = name + ".unit",
        anchors = anchors,
        caller_supplied = caller_supplied,
        collection = collection,
        directory = directory,
        dynamic = dynamic,
        edges = edges,
        files = srcs,
        is_role = directory != None,
        kinds = kinds,
        own_entries = own_entries,
        own_files = own_files,
        roles_path = roles_path,
        runtime_paths = runtime_paths,
        tags = tags + ["manual"],
        testonly = testonly,
        visibility = ["//visibility:private"],
    )
    references = {}
    asks_caller = {key.partition("::")[0]: True for key in caller_supplied}
    for source, target in nodes.items():
        if _is_structured(source) or source in asks_caller:
            references[source] = ":%s.references" % target
            _references(
                name = target + ".references",
                src = source,
                anchors = anchors.keys(),
                tags = tags + ["manual"],
                testonly = testonly,
                visibility = ["//visibility:private"],
            )

    # It names the collections that every task file of the role starts with.
    meta = [source for source in references if source in [node_prefix + "meta/main" + e for e in _EXTENSIONS]] if directory != None else []

    is_executable = {file: True for file in executables}

    # These can't need the supplies in turn. What reaches them settles theirs.
    is_supplied = {nodes[file]: True for files in supplies.values() for file in files if file in nodes}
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
            data = data,
            deps = deps,
            entries = files,
            executables = [file for file in reached if file in is_executable],
            is_file = target not in entries,
            reads = {label: json.encode(labels) for label, labels in external.items()},
            references = [references[file] for file in _unique(reached + meta) if file in references],
            supplies = supplied if external and target not in is_supplied else [],
            # `...` checks what `<name>` and `<name>.all` reach, which is every file.
            tags = tags if target in [name, name + ".all"] else tags + ["manual"],
            testonly = testonly,
            unit = ":%s.unit" % name,
            visibility = visibility,
        )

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
        deps = [],
        anchors = {},
        roles_path = [],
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
      data: files or Ansible targets that every file of the role needs, though none refers to them.
      deps: Python libraries that the role's plugins and modules import, or a program that it starts with `ansible_playbook_python`. They are built for the controller's Python.
      anchors: variable -> the directory it holds, relative to the repository's root, for paths such as `{{ repo_root }}/files/x`. `role_path` is known. `playbook_dir` can be given.
      roles_path: directories, relative to the repository's root, where the role's own dependencies are searched for, as in `ansible.cfg`. Those beside the role are always found.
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
           path.partition("/")[0] in PLUGIN_DIRECTORIES and "/" in path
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
        deps = deps,
        dynamic = dynamic,
        edges = edges,
        entries = {
            name: context + main,
            name + ".all": srcs,
            name + ".context": context,
        },
        executables = executables,
        node_prefix = prefix,
        directory = directory,
        roles_path = roles_path,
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
        deps = [],
        anchors = {},
        roles_path = [],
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
      deps: Python libraries for the playbook's own tasks, as for `ansible_role`.
      anchors: variable -> the workspace directory it holds. `playbook_dir` is known.
      roles_path: directories, relative to the repository's root, where roles are searched for, as in `ansible.cfg`. The playbook's own and its `roles` are always searched.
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
        deps = deps,
        dynamic = dynamic,
        edges = edges,
        entries = {name: [playbook] + vars},
        executables = executables,
        kinds = {playbook: "playbook"} | {file: "vars" for file in vars},
        roles_path = roles_path,
        runtime_paths = runtime_paths,
        supplies = supplies,
        **kwargs,
    )

def task_kind(file):
    """What a file beside task files holds, by its directory.

    `agreement_test` compares it with check.py.

    Args:
      file: its path in the package.

    Returns:
      `tasks`, `vars`, `template`, or None for a plain file.
    """
    directory = file.partition("/")[0]
    if directory == "templates":
        return "template" if file.endswith(".j2") else None
    if directory == "files" or not file.endswith((".yml", ".yaml")):
        return None
    return "vars" if directory == "vars" else "tasks"

def ansible_tasks(
        name,
        srcs,
        edges = {},
        dynamic = {},
        runtime_paths = [],
        caller_supplied = [],
        supplies = {},
        data = [],
        deps = [],
        anchors = {},
        roles_path = [],
        **kwargs):
    """Task files outside any role, for several playbooks to include.

    `<name>.<file>` is one task file and what it reads, and `<name>` is all of
    them. The attributes work as they do for `ansible_role`.

    Args:
      name: the target's name.
      srcs: the task files, and other files beside them that they read. YAML files are task files, except in `vars`, `templates` and `files`.
      edges: file -> labels of what it includes, templates, copies, looks up or runs.
      dynamic: reference -> labels of the files it may name when it runs.
      runtime_paths: references that only ever name files that aren't sources.
      caller_supplied: references whose files the caller names in its `supplies`.
      supplies: `//<package>:<file>::<reference>` of a role this runs -> the files it reads.
      data: files or Ansible targets that every file needs, though none refers to them.
      deps: Python libraries for these tasks, as for `ansible_role`.
      anchors: variable -> the workspace directory it holds. `playbook_dir` can be given.
      roles_path: directories, relative to the repository's root, where roles are searched for, as in `ansible.cfg`.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    ansible_content(
        name = name,
        srcs = srcs,
        anchors = anchors,
        caller_supplied = caller_supplied,
        data = data,
        deps = deps,
        dynamic = dynamic,
        edges = edges,
        entries = {name: srcs},
        kinds = {file: task_kind(file) for file in srcs if task_kind(file)},
        roles_path = roles_path,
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
      anchors: variable -> the workspace directory it holds. `inventory_dir` is known if all of `srcs` are in one directory.
      **kwargs: `tags`, `testonly` and `visibility` of every target.
    """
    directories = _unique([source.rpartition("/")[0] for source in srcs])
    if len(directories) == 1:
        anchors = {"inventory_dir": join(native.package_name(), directories[0])} | anchors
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
    directory = join(ctx.label.workspace_root, ctx.label.package, ctx.attr.directory)
    name = "%s.%s" % (ctx.attr.namespace, ctx.attr.collection)
    info = merge_ansible_infos(
        [dep[AnsibleInfo] for dep in ctx.attr.deps],
        files = ctx.files.srcs + ctx.files.executables,
        executables = ctx.files.executables,
        roots = [(directory, "ansible_collections/%s/%s" % (ctx.attr.namespace, ctx.attr.collection))],
    )
    return [
        info,
        AnsibleCollectionInfo(
            indexes = depset(
                [index_collection(ctx, name, directory, ctx.files.srcs + ctx.files.executables)],
                transitive = [d[AnsibleCollectionInfo].indexes for d in ctx.attr.deps],
            ),
            names = depset([name], transitive = [d[AnsibleCollectionInfo].names for d in ctx.attr.deps]),
        ),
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
    } | RESOLVER,
    provides = [AnsibleInfo, AnsibleCollectionInfo],
)

def _ansible_config_impl(ctx):
    info = merge_ansible_infos(
        ansible_infos(ctx.attr.data),
        files = [ctx.file.src] + ctx.files.plugins,
        python = ctx.attr.deps,
    )
    collections = [d[AnsibleCollectionInfo] for d in ctx.attr.data if AnsibleCollectionInfo in d]
    return [
        info,
        AnsibleCollectionInfo(
            indexes = depset(transitive = [c.indexes for c in collections]),
            names = depset(transitive = [c.names for c in collections]),
        ),
        DefaultInfo(
            files = depset([ctx.file.src]),
            runfiles = ctx.runfiles(transitive_files = depset(transitive = [info.files, info.runfiles])),
        ),
    ]

ansible_config = rule(
    implementation = _ansible_config_impl,
    doc = "An `ansible.cfg` with the plugins it loads and the Python libraries they import.",
    attrs = {
        "data": attr.label_list(doc = "Ansible targets every run needs, such as a collection with a callback.", providers = [AnsibleInfo]),
        "deps": attr.label_list(aspects = [python_programs], cfg = controller_python, doc = "Python libraries the plugins import, built for the controller's Python.", providers = PYTHON_LIBRARY),
        "plugins": attr.label_list(allow_files = True, doc = "The files of the plugin directories."),
        "src": attr.label(allow_single_file = True, doc = "The `ansible.cfg`.", mandatory = True),
    },
    provides = [AnsibleInfo],
)
