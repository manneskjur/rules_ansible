# Gazelle extension for Ansible

It writes and updates the BUILD files of [rules_ansible](../README.md): roles, playbooks, task files, inventories, collections and `ansible.cfg`. It works out what each file reads with the same code that checks `edges` in the build.

## Set up

```starlark
# MODULE.bazel
bazel_dep(name = "gazelle", version = "0.55.0")
bazel_dep(name = "rules_ansible_gazelle_plugin", version = "...")
```

```starlark
# BUILD.bazel
load("@gazelle//:def.bzl", "DEFAULT_LANGUAGES", "gazelle", "gazelle_binary")

gazelle_binary(
    name = "gazelle_binary",
    # After those for other languages, so that it knows their Python libraries.
    languages = DEFAULT_LANGUAGES + ["@rules_ansible_gazelle_plugin//:gazelle"],
)

gazelle(
    name = "gazelle",
    gazelle = ":gazelle_binary",
)
```

Then `bazel run //:gazelle`. In CI, a second `gazelle` target with `mode = "diff"` fails if a BUILD file is out of date.

It works on Linux, macOS and Windows. It brings its own Python, and starts it in every repository where the extension is enabled. Nothing is fetched or run while Bazel loads packages.

## What it writes

| Content | Rule |
| --- | --- |
| A directory below `roles` or a directory of `roles_path`, with YAML files in `tasks`, `handlers`, `defaults`, `vars` or `meta` | `ansible_role`, in a BUILD file of the role's own |
| A YAML list with `hosts` or `import_playbook` | `ansible_playbook`, in the playbook's directory |
| `files`, `handlers`, `tasks`, `templates` and `vars` beside a playbook, and other task files there that playbooks include | One `ansible_tasks` named `shared` |
| `ansible.cfg` | `ansible_config`, with the plugins it names and those beside it |
| A directory with `group_vars`, `host_vars`, or a file named `hosts` or `inventory`, below the playbooks | `ansible_inventory`, in the playbooks' package. `inventories/dev` becomes `inventories_dev` |
| `galaxy.yml` | `ansible_collection` |

A playbook inside a role, such as `tests/test.yml` or `molecule/default/converge.yml`, gets no rule. Ansible never loads those directories when it runs the role; only its test tools do.

If a rule is removed and nothing else is left in its BUILD file, the file goes too, so that the directory belongs to the package above again.

It fills in these attributes, and keeps them current:

- **`edges`**. A file of another package is named by the target that its rule has for it, or else as a plain file. If its package has a `filegroup` with the file and doesn't export it, or not to this package, the label is that of the filegroup. A file that is only read as text, as by the `file` lookup, is named as a plain file if its target needs more than the file: one of the roles that a playbook runs, say, may be what reads it. If you run Gazelle on part of the repository, it judges that for the other packages by their BUILD files, so the result is that of a full run only while those are current.
- **`deps`**: the Python libraries that plugins and modules import, and those of a program that `command` or `shell` starts by its path. If a Python rule has the file in its `srcs`, that rule is the dependency, and brings its own.
- **`anchors`** and **`roles_path`**, as far as the content uses them.
- **`plugins`** of `ansible_config`, and **`data`** of a playbook that has plugins beside it but no `ansible.cfg`.

Everything else stays as you write it: `dynamic`, `runtime_paths`, `caller_supplied`, `supplies`, `executables`, names, `srcs` that differ, and visibility. What the declarations settle is left out of `edges`. An entry or attribute marked `# keep` is never changed.

## References that it can't settle

These are errors. The run names the file and line, and stops before it writes anything:

- A literal file or role that doesn't exist.
- A Python import of a plugin, module or program that no rule is known to have, unless the code catches the `ImportError`. Name the library with `# gazelle:resolve py`. If only the target host has it, put `# gazelle:ignore boto3` in the Python file, as for the Python extension.
- A Python module that several rules have. Name one with `# gazelle:resolve py`.
- An `ansible_playbook` with several `srcs` whose playbook is gone or is no playbook. One with a single file in `srcs` is removed.

So is what Bazel or the check would refuse in another package:

- A target whose `visibility` leaves out the package that needs it.
- A file that its package doesn't export. If there are several in a directory, a `filegroup` is shorter than `exports_files`. A `default_visibility` is only that of the files that some rule names.
- A file whose package has an `exports_files` that Gazelle can't read, such as one with a comprehension, unless it is known to be visible anyway. This is only a warning. A `filegroup` that has the file and is visible to the reader goes first.
- A template, task or variables file that refers to other files, if no Ansible target there has it. Add an `ansible_tasks` with the file in its `srcs`.

If another extension writes that package for the first time in the same run, give it the visibility by its own directive, such as `# gazelle:python_visibility`.

A reference that depends on the run needs a declaration, which only you can write. The run prints a warning with the text to paste, and goes on. Until you add it, the build of that target fails.

The build checks some things that this extension can't see, because it doesn't fetch collections: a module of a collection may have moved, or may have an action plugin that needs a declaration.

## Directives

They apply to a directory and those below it. A wrong value stops the run.

| Directive | Meaning |
| --- | --- |
| `# gazelle:ansible_extension disabled` | Leave this directory alone. `enabled` turns it on again |
| `# gazelle:ansible_anchor repo_root path/to/dir` | The variable `repo_root` holds this directory, relative to the repository's root. Leave out the directory for the root itself |
| `# gazelle:ansible_roles_path shared/roles` | Where roles are, relative to the repository's root. The default is `roles_path` in the nearest `ansible.cfg` above. Put it in the root BUILD file if the roles are outside the directory of the `ansible.cfg` |
| `# gazelle:ansible_collections_repo name` | The repository of fetched collections. The default is `ansible_collections` |
| `# gazelle:ansible_visibility //a:__pkg__,//b:__pkg__` | The visibility of new rules. The default is that of the package, or else public |
| `# gazelle:ansible_validate_references warn` | Go on after an error. `none` prints nothing |
| `# gazelle:ansible_lint_config //:lint_config` | Write an [`ansible_lint_test`](../README.md#run-ansible-lint) with this `ansible_lint_config` for each role, playbook, inventory and `ansible_tasks`, and for the configuration itself. Without a label, stop doing so. There are none by default |
| `# gazelle:resolve ansible NAME LABEL` | The label for a role's name, a collection's name, or a file's path in the repository |
| `# gazelle:resolve py MODULE LABEL` | The label for a Python module that a plugin imports |

In a role, `playbook_dir` is the nearest directory above it with a playbook or an `ansible.cfg`. If its playbooks are elsewhere, name their directory with `ansible_anchor playbook_dir`.

`map_kind` works for all the rules.

### Lint tests

`ansible_lint_config` writes one test beside each rule, such as `web_lint_test`. It finds a test that is there by its `target`, whatever its name, changes only its `config`, and removes it with the rule it was for. To keep another `config`, mark it `# keep`.

To leave out a role, put the directive without a label in its BUILD file. To leave out one playbook of several, add `tags = ["manual"]` to its test. A test that is already there stays when the directive goes.

Write the `ansible_lint_config` yourself, and make it visible to the packages below.

## In a sandboxed test

`mode = "diff"` runs on the checkout. A test of your own that runs Gazelle in a sandbox has to give it everything that it reads. If something is missing, it isn't there for Gazelle either: without the YAML files it wants to delete the rules, and without other packages it reports the references into them. These are enough:

- the BUILD files and Python sources of the repository, and `MODULE.bazel`,
- the source tree of every package with Ansible content,
- the roles and playbooks in the `data` of the test. They bring the files that their `edges` name in other packages.

A `filegroup` in each package with `srcs = glob(["**"])` has its source tree. Without the roles and playbooks in `data`, the test needs the source trees of the other packages that the content reads from too.

A new reference into another package has no edge yet, so the test reports the file as missing although it is in the checkout. Run Gazelle in the checkout to add the edge.

## Beside the Python extension

The Python extension makes a package of each directory with Python files, which would take plugins and scripts away from the role they belong to. Turn it off where the Ansible content is:

```starlark
# gazelle:python_extension disabled
```

A role whose `tasks`, `handlers`, `defaults`, `vars` or `meta` has a BUILD file of its own is an error.
