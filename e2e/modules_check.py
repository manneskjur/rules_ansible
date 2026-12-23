"""Which settings of the module extensions are refused."""

from harness import Workspace

MODULE = "dependency/MODULE.bazel"
NAME = '    name = "dependency_collections",\n'
CONTROLLER = """
controller = use_extension("@rules_ansible//ansible:extensions.bzl", "controller")
controller.python(version = "3.12")
"""

with Workspace("modules") as workspace:

    def refuses(path: str, old: str, new: str, message: str, *command: str) -> None:
        original = (workspace.root / path).read_text()
        workspace.replace(path, old, new)
        output = workspace.fails(*(command or ("build", "--nobuild", "//:collections_test")))
        assert message in output, f"expected {message!r} in:\n{output}"
        (workspace.root / path).write_text(original)

    # The extension's repositories are shared, so a dependency could take the root's name.
    refuses(MODULE, NAME, "", "Only the root module can use")
    refuses(
        "MODULE.bazel",
        "ansible.collections(\n",
        'ansible.collections(\n    name = "dependency_collections",\n',
        "e2e_modules and dependency both name a collections repository",
    )
    # A role of another module is checked like the project's own.
    role = "external/dependency+/roles/greet"
    refuses(
        "dependency/roles/greet/BUILD.bazel",
        '            "templates/greeting.j2",\n',
        "",
        f"reads {role}/templates/greeting.j2, which is not in its `edges`",
        "build",
        "//:play",
    )
    refuses(
        "dependency/roles/greet/BUILD.bazel",
        '            "//roles/common",\n',
        "",
        f"Ansible looks for it at {role.removesuffix('greet')}common",
        "build",
        "//:play",
    )
    refuses(
        "BUILD.bazel",
        "    supplies = {",
        "    supplies = {} and {",
        "@@dependency+//roles/greet:tasks/main.yml::{{ greet_footer }}",
        "build",
        "//:play",
    )
    refuses(MODULE, "\nansible = ", f"{CONTROLLER}\nansible = ", "only the root module can set")

with Workspace("older_python") as workspace:
    # The project has this Python, but the default toolchain has no packages for it.
    module = workspace.root / "MODULE.bazel"
    module.write_text(module.read_text() + CONTROLLER)
    output = workspace.fails("build", "--nobuild", "//:ansible-playbook_test")
    assert "rules_ansible+//ansible:toolchain_type" in output, output

print("modules: ok")
