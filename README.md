# rules_ansible

Bazel rules for Ansible: roles, playbooks, inventories and collections as Bazel targets, with cacheable lint, syntax and test actions.

**Status:** under construction. This page documents what is on this branch.

## Set up

```starlark
# MODULE.bazel
bazel_dep(name = "rules_ansible", version = "...")
```

Until the module is in the Bazel Central Registry, point an `archive_override` at a [release](https://github.com/manneskjur/rules_ansible/releases).

It needs Bazel 8.6 or later, but not 9.0.0. Linux and macOS can run a controller. Ansible has no Windows controller, so on Windows the targets that need one are skipped as incompatible. The checks run there too, if `.bazelrc` has what rules_py needs:

```
startup --windows_enable_symlinks
common --enable_runfiles
```

## Run Ansible

`ansible_test` runs an Ansible program on declared files only. It passes if the program succeeds.

```starlark
load("@rules_ansible//ansible:defs.bzl", "ansible_binary", "ansible_test")

ansible_test(
    name = "converge_test",
    srcs = ["hosts.yml", "site.yml"],
    args = ["-i", "hosts.yml", "site.yml"],
    config = "ansible.cfg",
    executables = ["files/probe.sh"],
    deps = ["@ansible_collections//:ansible.posix"],
)

ansible_binary(
    name = "ansible-playbook",
    deps = ["@ansible_collections//:ansible.posix"],
)
```

In a test:

- Files are staged with mode 0644, or 0755 if listed in `executables`. The checkout's modes, its owner and the umask don't matter. A directory that a rule made gets one of the two for all its files, since Bazel doesn't keep which of them are executable. A link out of it fails the test. Some remote workers, such as Buildbarn's, keep only whether a file is executable. That is enough for Ansible, so the test goes on and its log says so. For a test that depends on exact modes, as `mode: preserve` does, set `require_modes = True`. It then fails on such a worker.
- The home directory is empty, and only the collections in `deps` exist. Without `config`, no `ansible.cfg` is read. Inventories, roles and plugins in `/etc/ansible` and `/usr/share/ansible` are ignored.
- Modules run under the toolchain's Python, because a remote worker may have none of its own. Inventory and play variables, `ANSIBLE_PYTHON_INTERPRETER` in `env`, and a path in `config` take precedence. The test log says which one was chosen.
- The network is blocked where Bazel's sandbox can do so. The `requires-network` tag allows it.

`ansible_binary` is for `bazel run`. It works on the caller's directory, with the caller's home directory and environment. `@rules_ansible//ansible:ansible-playbook` and its siblings are ready-made ones without collections.

## Describe roles, playbooks and inventories

With these rules a test depends on exactly the files its plays can reach, so an edit reruns only the tests it can affect.

```starlark
# roles/web/BUILD.bazel
load("@rules_ansible//ansible:defs.bzl", "ansible_role")

ansible_role(
    name = "web",
    srcs = glob(["**"], exclude = ["BUILD.bazel"]),
    edges = {
        "tasks/main.yml": [
            "tasks/install.yml",
            "templates/web.conf.j2",
            "//roles/common",
            "@ansible_collections//:ansible.posix",
        ],
    },
    executables = ["files/probe.sh"],
    visibility = ["//visibility:public"],
)
```

```starlark
# BUILD.bazel
load("@rules_ansible//ansible:defs.bzl", "ansible_config", "ansible_playbook", "ansible_test")

ansible_config(
    name = "config",
    src = "ansible.cfg",
    plugins = glob(["plugins/**/*.py"]),
    deps = ["//lib:plugin_helpers"],
)

ansible_playbook(
    name = "site",
    srcs = ["site.yml"],
    edges = {"site.yml": ["//roles/web"]},
)

ansible_test(
    name = "site_test",
    args = ["-i", "inventory/hosts.yml", "site.yml"],
    config = ":config",
    deps = [":site", "//inventory"],
)
```

| Rule | What it describes |
| --- | --- |
| `ansible_role` | A role, with a target for each file |
| `ansible_playbook` | A playbook, the task files beside it and its `group_vars` |
| `ansible_tasks` | Task files outside any role |
| `ansible_inventory` | An inventory and its variables, with a target for each file |
| `ansible_collection` | A collection in this repository |
| `ansible_config` | An `ansible.cfg`, its plugins and the Python libraries they import |
| `ansible_tree` | Any of these, staged for a Python test of your own |

You don't have to write these by hand. The [Gazelle extension](gazelle/README.md) writes the BUILD files of a whole repository, `edges` included, and keeps them current.

### One target for each file

| Label | What depends on it |
| --- | --- |
| `//roles/web` | A play that runs the role |
| `//roles/web:web.tasks/install.yml` | A task that includes this file by its path |
| `//roles/web:web.context` and `//roles/web:web.tasks/install.yml` | A task that runs the role with `tasks_from: install` |
| `//roles/web:web.all` | Something that reads the whole role |
| `//:site.all` | Nothing. `bazel build //...` checks all `srcs` of a playbook that has several |

`web.context` is what the role loads whichever task file runs: its main defaults, vars, handlers and meta, and its plugins. Two roles may run each other's task files, as long as no task file ends up needing itself. If one does, Bazel reports the cycle.

`bazel query 'tests(rdeps(//..., //roles/web:tasks/install.yml))'` lists the tests that an edit of a file reruns.

### Edges are checked

Each build compares `edges` with the content, and fails, with the file and line, on:

- a file that is read but not listed, and an include that names no file
- a listed label that nothing refers to, or a plain file whose own target is listed too
- a role that isn't where Ansible searches: the playbook's `roles`, `roles_path`, and beside the role that runs it
- a module whose collection isn't listed, or that nothing says which files it reads
- a path on the controller's own disk, such as `/etc/hosts` or `~/.ssh/id_ed25519`

Files are found in ansible-core's order. Tests compare the two for task files, `copy`, `include_vars`, `lookup`, `fileglob`, `first_found` and template includes. They run against ansible-core 2.21 and 2.22, and `ansible_test` refuses any other release.

It works out literal names, every branch of a conditional between literals, lookups in a literal dictionary, loops over literal lists, `fileglob`, `first_found`, and names with a literal prefix or suffix such as `os-{{ ansible_system }}.yml`. It uses the `vars` of tasks and blocks, but not those of roles, plays or inventories, because something else can override them.

Modules and lookups that read no file of the controller need nothing. Those of ansible-core and the common collections are known. For another collection, the check reads its list of plugins: a module with an action plugin of its own can read any file, so it needs a declaration.

Anything else is an error until you declare it. The error message gives the text to copy:

```starlark
    # The files a reference may name.
    dynamic = {"tasks/main.yml::{{ task_file }}": glob(["tasks/os/*.yml"])},
    # A reference that never names a source file.
    runtime_paths = ["tasks/main.yml::{{ downloaded_wheel }}"],
    # A reference whose file belongs to whoever runs the role.
    caller_supplied = ["tasks/render.yml::{{ item.template }}"],
```

A declaration settles only what the check can't. If a loop has both literal names and a variable, the literal ones are still checked. A literal name that no file has is declared by itself, as in `"tasks/main.yml::{{ role_path }}/out.json"` for a file that a task writes.

The caller of a role with `caller_supplied` names the files. A playbook that leaves one out doesn't build.

```starlark
ansible_playbook(
    name = "site",
    srcs = ["site.yml", "templates/motd.j2"],
    playbook = "site.yml",
    edges = {"site.yml": ["//roles/render"]},
    supplies = {"//roles/render:tasks/render.yml::{{ item.template }}": ["templates/motd.j2"]},
)
```

If roles are neither beside the playbook nor beside the role that runs them, give `roles_path` the same directories as `ansible.cfg` does, relative to the repository's root.

A path joined to `role_path`, `playbook_dir` or `inventory_dir` is a reference wherever it appears in a task, the arguments of `command` and `shell` included. `[python3, "{{ playbook_dir }}/src/report.py"]` needs an edge to that file, and fails if it doesn't exist. A directory counts as every file in it, and the variable alone doesn't count. If it goes through something that the check can't follow, such as `{{ '%s/files/x' | format(role_path) }}`, that needs a declaration. The rest of a command line is not analysed.

`role_path` is always known, as is `playbook_dir` in an `ansible_playbook`. A role or task file that uses `playbook_dir` or `inventory_dir` names its directory in `anchors`, as in `anchors = {"playbook_dir": "playbooks"}`. Any other variable that holds a directory of the repository can be there too: with `{"repo_root": ""}`, the build follows `{{ repo_root }}/files/x` in the same way.

`data` adds what a target needs without referring to it. The check doesn't look for a reason.

Encrypted files are staged as they are. Nothing here decrypts them or needs a password.

A role can come from another Bazel module, as `@other//roles/web`. It is checked like your own, its messages start with `external/other+/`, and an `ansible_test` finds it by its name. A reference of its own that you supply is `@other//roles/web:tasks/main.yml::{{ template }}`.

Any edit of a file, even of a comment, reruns the checks that read it. [If you only test](#if-you-only-test), builds can leave them out.

## Run ansible-lint

`ansible_lint_test` runs ansible-lint on one role, playbook, inventory or set of files, with the project's own configuration as it is:

```starlark
load("@rules_ansible//ansible:defs.bzl", "ansible_lint_config", "ansible_lint_test")

ansible_lint_config(
    name = "lint_config",
    src = ".ansible-lint",
    # For settings such as `roles_path`.
    config = ":config",
    # What the configuration names, such as the files of `rulesdir`.
    data = [".yamllint"] + glob(["lint_rules/*.py"]),
)

ansible_lint_test(
    name = "site_lint_test",
    config = ":lint_config",
    target = ":site",
)

ansible_lint_test(
    name = "web_lint_test",
    config = ":lint_config",
    target = "//roles/web:web.all",
)
```

- **Give each role and playbook a test.** A test sees everything that its target reaches, but reports only on the target's own files. Together, the tests report what one run on the same files would. Each problem is reported once, except in variables that several playbooks list in `vars`: each of those playbooks reports them. The [Gazelle extension](gazelle/README.md#lint-tests) can write them.
- **It includes ansible-lint's syntax check**, so a playbook needs no other. For `--syntax-check`, `--list-tasks` or `--list-hosts` with a certain inventory, tags or variables, use `ansible_test`.
- **An edit reruns the tests of what reaches the file**, and no others. That is more than a target's own files, because the syntax check follows imports and role dependencies however far they go.
- **A missing edge fails the test**, even with `--norun_validations`. ansible-lint says nothing about most files that it doesn't find, so problems could hide.
- ansible-lint starts in the directory of its configuration, or in the one above if that is `.config`. It runs offline, so list collections in `data`, or in the `deps` of the content.
- **A rule that crashes fails the test.** ansible-lint only logs it and passes. If its log no longer says so in the way that the test knows, the test fails too.
- **Playbooks and task files are linted as what their rules say.** By itself, ansible-lint goes by names: `playbook_steps.yml` is a playbook, and nothing below `templates` is parsed. The `kinds` of your configuration still go first.

A plain `ansible-lint` run searches the whole checkout, and the tests report only on the files of their targets. Two kinds of file have no target of their own:

- The configuration, and the plain files in its `data`. Give them a test with `target = ":lint_config"`. The Gazelle extension writes it.
- YAML that no rule describes: `requirements.yml`, a collection's `galaxy.yml` and `meta/runtime.yml`, `.github/workflows`, and variables files that no rule has in its `srcs` or `vars`. Name such a file as a `target`, or a `filegroup` of several. ansible-lint checks some of them against the files beside them, such as `galaxy.yml` against the changelog, so put those in the same `filegroup`. Playbooks and task files need an `ansible_playbook` or `ansible_tasks`, which knows what they read, and a test of a file that looks like either fails. If it is something else, say so in the configuration, such as `kinds: [{yaml: "**/users.yml"}]`.

`args` adds arguments, such as `["--strict"]`. ansible-lint's `--fix` is for the checkout, not for a test.

### If you only test

Ansible content has no build output, so you may only care about these checks when you run tests. They are Bazel validation actions, and `.bazelrc` can leave them out of builds:

```
build --norun_validations
test --run_validations
```

`bazel build //...` then does nothing for this content, while `bazel test` still checks everything that it builds. For `//...`, that is all content, or only what the tests depend on if you use `--build_tests_only`. For a single test, it is what that test depends on. Both lines are needed, because `test` takes over the options of `build`. `bazel build --run_validations //...` runs the checks without the tests.

The settings apply to every ruleset. If another one lints or checks types in validation actions, `bazel build` no longer reports those problems either, and only `bazel test` does.

### Python libraries go in `deps`

`deps` of an `ansible_role`, `ansible_playbook`, `ansible_tasks` or `ansible_config` are the Python libraries that it imports: in its plugins, in its modules, or in a program that a task starts with `{{ ansible_playbook_python }}`. For a library that only one test needs, use the test's `python_deps`. They are built for the controller's Python, whatever the project's own version is. An interpreter that you name yourself doesn't get them.

This is the only way to make a library importable. In `data`, or in the `srcs` of a test, it is refused. A plain `.py` file there is staged, but don't count on importing it.

A rule of your own can read them from the `python` of a target's `AnsibleInfo`, which [providers.bzl](ansible/providers.bzl) describes with its other fields. That provider is public: fields may be added, and the release notes say if one changes.

A `py_binary` works too. Its sources, imports and data are staged, but not its launcher.

Any rule that provides the `PyInfo` of [rules_py](https://github.com/aspect-build/rules_py) or rules_python works.

### What the check can't tell

- A role's check sees the role's own files and those in its edges. If you add a file elsewhere that Ansible would find first, only a run shows it. The same goes for a role that shadows another.
- Ansible also searches the roles that led to a role, through its dependencies. The check doesn't, so such a file is reported as missing.
- What a command runs or reads by any other name. Module names and relative paths in the arguments of `command`, `shell`, `raw` and the like, and of the `pipe` and `lines` lookups, are never guessed at: `python3 -m tools.report` and `sh tools/report.sh` pass without a word. Join the path to one of the directories above, or name the files in `data`.
- A relative path that a module opens on its target, even with `delegate_to: localhost`.
- Nothing checks that what you put in `runtime_paths` is never a source file. If a variable holds names of files in the repository, use `dynamic`.
- Files that `edges` leaves out of a directory in another package, if no role or other rule of this ruleset has them. If a task copies the directory or globs it, the check knows only of the files that you named. Name a `filegroup` that globs the whole directory instead.
- A path below a directory that another file's variable holds. If `set_fact`, a role default or an include's `vars` sets `here` to `{{ role_path }}`, then `{{ here }}/files/x` in a command isn't seen as a path. Join it to `role_path` itself.
- A filter or test plugin that opens files.
- A playbook inside a role, such as the `tests/test.yml` that `ansible-galaxy init` writes. Ansible never loads `tests/` or `molecule/` when it runs the role, so the check skips it. A list of tasks there is checked like any other.
- Whether a handler that `notify` names exists ([#3](https://github.com/manneskjur/rules_ansible/issues/3)).
- Whether `supplies` names the right files, if the caller's `vars` set the name literally ([#4](https://github.com/manneskjur/rules_ansible/issues/4)).
- What a `PYTHONPATH` from the environment adds to the libraries that a task imports ([#9](https://github.com/manneskjur/rules_ansible/issues/9)).
- `ansible_tasks` and `ansible_inventory` don't know which playbook loads them. Give `anchors` a `playbook_dir` if they read files beside it.
- A plain file in `data` or an `ansible_test`'s `srcs`. If it refers to other files, name its own target, such as `:web.templates/web.conf.j2`.

The check asks for more than Ansible reads in two cases: a `first_found` in role defaults ([#5](https://github.com/manneskjur/rules_ansible/issues/5)), and the later alternatives of a nested list in `vars_files` ([#6](https://github.com/manneskjur/rules_ansible/issues/6)).

These mistakes aren't refused yet: a Python library in `edges` ([#7](https://github.com/manneskjur/rules_ansible/issues/7)), and an unsupported release of ansible-core in `ansible_binary` ([#8](https://github.com/manneskjur/rules_ansible/issues/8)).

## Lock collections

```shell
bazel run @rules_ansible//tools:lock_collections -- requirements.yml collections.lock.json
```

```starlark
# MODULE.bazel
ansible = use_extension("@rules_ansible//ansible:extensions.bzl", "ansible")
ansible.collections(
    lock = "//:collections.lock.json",
    requirements = "//:requirements.yml",
)
use_repo(ansible, "ansible_collections")
```

`requirements.yml` stays the source of the versions. The lock adds each archive's URL and SHA-256, dependencies included. Bazel's downloader fetches them, so your mirrors and repository cache apply. If `requirements.yml` changes and the lock doesn't, the build fails and prints the command to run.

Only collections from a Galaxy server can be locked. Pass `--server` for one other than galaxy.ansible.com, with version 3 of the API and no login. A `roles` section is refused.

If other modules depend on yours, give `ansible.collections` a `name` of its own. Only the root module can use `ansible_collections`.

## Choose the controller

The controller can be ansible-core 2.21 or 2.22. The check of `edges` always uses its own Python 3.13 with PyYAML and Jinja. For everything else, by default you get ansible-core 2.22.1 and ansible-lint 26.11.1, on Python 3.13, whatever your project's own version is. To use your own lock file, register a toolchain, and name the Python that its packages are for:

```starlark
# BUILD.bazel
load("@rules_ansible//ansible:toolchain.bzl", "ansible_toolchain")

ansible_toolchain(
    name = "ansible",
    ansible_core = "@pypi//ansible_core",
    ansible_lint = "@pypi//ansible_lint",
    deps = ["@pypi//mitogen"],  # Anything else the controller imports.
)
```

```starlark
# MODULE.bazel
register_toolchains("//:ansible")

controller = use_extension("@rules_ansible//ansible:extensions.bzl", "controller")
controller.python(version = "3.12")
```

The packages can be any targets with the `PyInfo` of rules_py or rules_python, such as those of a rules_py `uv` hub or of `pip.parse`. If the hub has a `dep_group`, set it for the whole build in `.bazelrc`, as [e2e/own_lock](e2e/own_lock) does.

Python 3.13 and 3.14 come with this module, and the default packages work on both. For another version you need packages of your own, and an interpreter:

```starlark
# MODULE.bazel
interpreters = use_extension("@rules_py//py:extensions.bzl", "python_interpreters")
interpreters.toolchain(python_version = "3.12")
use_repo(interpreters, "python_interpreters")

register_toolchains("@python_interpreters//:all")
```

The default packages have no build for Intel Macs, where cryptography has no wheel. Bring your own controller there. The checks work without one.

If a version has no interpreter, or the default packages don't support it, Bazel says only `No matching toolchains found`.

If your build runs actions on another platform than your own, such as remote Linux workers from a Mac, rules_py has to know the workers' C library. Set both flags on the execution platform, with the oldest version that your workers have:

```starlark
platform(
    name = "workers",
    constraint_values = ["@platforms//cpu:x86_64", "@platforms//os:linux"],
    flags = [
        "--@rules_py//py:platform_libc=glibc",
        "--@rules_py//py:platform_version=2.35",
    ],
)
```

Without `platform_libc` and `platform_version`, the checks' own packages are built from source, and fail with `PySdistNativeBuild` and `build_tool failed`. These flags need a `bazel_dep` on `rules_py` in your module.

rules_py had the module name `aspect_rules_py` up to 2.0.0-alpha.10, and that counts as another rule set. If you still use it, set `common --@aspect_rules_py//py:emit_rules_python_providers`, and wrap the packages from its hub in a `py_library`.

Python's standard library is compiled once, in a build action, and every `ansible_test` and `ansible_binary` reads that bytecode. rules_py makes it but [doesn't use it where runfiles are symlinks](https://github.com/aspect-build/rules_py/blob/main/docs/interpreter.md), as in a local sandbox, because Python looks beside the fetched interpreter instead. There, the launcher makes Ansible and its modules import the library from the runfiles. On remote workers that have real files, Python finds the bytecode by itself, and nothing is changed. An interpreter that rules_py didn't fetch has no such bytecode, and compiles what it imports in each run.

`@rules_ansible//ansible:current` is the registered controller as a Python library, and `:current_lint` adds ansible-lint. A Python target of your own that uses them needs the same `python_version`, set on the target or for the whole build.

If your project's Python is also the controller's, set the version of both rule sets in `.bazelrc`. Otherwise the libraries in `deps` are built twice, once for your own targets and once for the controller:

```
common --@rules_py//py:python_version=3.13
common --@rules_python//python/config_settings:python_version=3.13
```

## Develop

```shell
bazel test //...
(cd e2e/toolchain && bazel test //...)
(cd e2e/own_lock && bazel test //... @rules_ansible//python/rules_ansible/resolver:search_test)
(cd e2e/graph && bazel test //...)
(cd e2e/lint && bazel test //...)
(cd e2e/older_python && bazel test //...)
(cd e2e/modules && bazel test //...)
python3 e2e/toolchain_check.py
python3 e2e/graph_check.py
python3 e2e/lint_check.py
python3 e2e/modules_check.py
```

To update the bundled packages, edit `requirements/pyproject.toml` and run:

```shell
uv lock --upgrade --directory requirements
bazel run //python/rules_ansible/resolver:update_routing
```

Another release of ansible-core also needs `SUPPORTED` in [programs.py](python/rules_ansible/launcher/programs.py), once `search_test` passes with it. `e2e/own_lock` runs that test with the oldest.

Pushing a tag such as `v0.1.0` tests it and publishes the archive, with the version written into its `MODULE.bazel`. `.bcr/` has the templates for the Bazel Central Registry.

`e2e/` holds one consumer module per feature. The `*_check.py` scripts edit a copy of one, and check what fails and what stays cached.

## Licence

[Apache-2.0](LICENSE)
