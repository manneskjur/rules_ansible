# rules_ansible

Bazel rules for Ansible: roles, playbooks, inventories and collections as Bazel targets, with cacheable lint, syntax and test actions.

**Status:** under construction. This page documents what is on this branch.

## Set up

```starlark
# MODULE.bazel
bazel_dep(name = "rules_ansible", version = "...")
```

Until the module is in the Bazel Central Registry, point an `archive_override` at a [release](https://github.com/manneskjur/rules_ansible/releases).

It needs Bazel 8.6 or later. Linux and macOS can run a controller. Ansible has no Windows controller, so on Windows the targets that need one are skipped as incompatible.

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

- Files are staged with mode 0644, or 0755 if listed in `executables`. The checkout's modes, its owner and the umask don't matter. A file system that can't keep modes fails the test, unless it sets `require_modes = False`.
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

### One target for each file

| Label | What depends on it |
| --- | --- |
| `//roles/web` | A play that runs the role |
| `//roles/web:web.tasks/install.yml` | A task that includes this file by its path |
| `//roles/web:web.context` and `//roles/web:web.tasks/install.yml` | A task that runs the role with `tasks_from: install` |
| `//roles/web:web.all` | Something that reads the whole role |

`web.context` is what the role loads whichever task file runs: its main defaults, vars, handlers and meta, and its plugins. Two roles may run each other's task files, as long as no task file ends up needing itself. If one does, Bazel reports the cycle.

`bazel query 'tests(rdeps(//..., //roles/web:tasks/install.yml))'` lists the tests that an edit of a file reruns.

### Edges are checked

Each build compares `edges` with the content, in the order that ansible-core searches for files. It fails, with the file and line, on a file that is read but not listed, a listed label that nothing refers to, and an include that names no file.

It works out literal names, every branch of a conditional between literals, lookups in a literal dictionary, loops over literal lists, `fileglob`, `first_found`, and names with a literal prefix or suffix such as `os-{{ ansible_system }}.yml`. It uses the `vars` of tasks and blocks, but not those of roles, plays or inventories, because something else can override them.

Declare what it can't work out. The error message gives the text to copy:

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

If a variable holds a directory of the repository, name it in `anchors`, as in `anchors = {"repo_root": ""}`. The build then follows `{{ repo_root }}/files/x`. A path joined to an anchor, `role_path` or `playbook_dir` counts wherever it appears, command lines and templates included. A directory counts as every file in it. The anchor alone doesn't count.

`data` adds what a target needs without referring to it. The check doesn't look for a reason. A `py_library` there brings its dependencies and data, and an `ansible_test` can import it, so a role can name the libraries that its own plugins use.

Encrypted files are staged as they are. Nothing here decrypts them or needs a password.

**Known limit:** a role's check sees the role's own files and those in its edges. If you add a file elsewhere that Ansible would find first, the check can't tell.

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

The check of `edges` always uses its own Python 3.13 with PyYAML and Jinja. For everything else, by default you get ansible-core 2.22.1 and ansible-lint 26.11.1, on Python 3.13, whatever your project's own version is. To use your own lock file, register a toolchain, and name the Python that its packages are for:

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

The packages can be any targets with rules_python's `PyInfo`. Packages from aspect_rules_py have a different provider. Wrap them in its `py_library` and set `--@aspect_rules_py//py:emit_rules_python_providers`, as [e2e/own_lock](e2e/own_lock) does.

`@rules_ansible//ansible:current` is the registered controller as a Python library, and `:current_lint` adds ansible-lint. A Python target of your own that uses them needs the same `python_version`.

## Develop

```shell
bazel test //...
(cd e2e/toolchain && bazel test //...)
(cd e2e/own_lock && bazel test //...)
(cd e2e/graph && bazel test //...)
(cd e2e/older_python && bazel test //...)
(cd e2e/modules && bazel test //...)
python3 e2e/toolchain_check.py
python3 e2e/graph_check.py
python3 e2e/modules_check.py
```

To update the bundled packages, edit `requirements/requirements.in` and run:

```shell
cd requirements
uv pip compile --universal --python-version 3.13 --generate-hashes --no-annotate --no-strip-markers --upgrade requirements.in -o lock.txt
```

Pushing a tag such as `v0.1.0` tests it and publishes the archive, with the version written into its `MODULE.bazel`. `.bcr/` has the templates for the Bazel Central Registry.

`e2e/` holds one consumer module per feature. The `*_check.py` scripts edit a copy of one, and check what fails and what stays cached.

## Licence

[Apache-2.0](LICENSE)
