"""What must fail, and what must not matter, in e2e/toolchain."""

from harness import Workspace


def expect(output: str, text: str) -> None:
    assert text in output, f"expected {text!r} in:\n{output}"


with Workspace("toolchain") as workspace:
    ran, _ = workspace.test("//:hermetic_test")
    assert ran == {"//:hermetic_test"}, ran

    # The checkout's modes are not inputs.
    for path in (workspace.root / "files/probe.sh", workspace.root / "hermetic.yml"):
        path.chmod(0o600)
    ran, cached = workspace.test("//:hermetic_test")
    assert (ran, cached) == (set(), {"//:hermetic_test"}), (ran, cached)
    ran, _ = workspace.test("//:hermetic_test", "--nocache_test_results")
    assert ran == {"//:hermetic_test"}, ran

    # A playbook that fails, fails the test.
    workspace.replace("hermetic.yml", "'probed'", "'something else'")
    expect(workspace.fails("test", "//:hermetic_test"), "Assertion failed")
    workspace.replace("hermetic.yml", "'something else'", "'probed'")

    # A lock older than its requirements is refused, but a comment changes nothing.
    workspace.replace("requirements.yml", "# Exact", "# Still exact")
    workspace.test("//:hermetic_test")
    workspace.replace("requirements.yml", "==6.0.0", "==5.0.0")
    expect(workspace.fails("build", "//:hermetic_test"), "collections.lock.json is out of date")
    # The command that the message gives has to work in this state.
    help_text = workspace.bazel("run", "@rules_ansible//tools:lock_collections", "--", "--help")
    assert help_text.returncode == 0, help_text.stderr
    workspace.replace("requirements.yml", "==5.0.0", "==6.0.0")

    # The other Python that comes with the module. One without an interpreter says so.
    module = workspace.root / "MODULE.bazel"
    text = module.read_text()
    controller = (
        'controller = use_extension("@rules_ansible//ansible:extensions.bzl", "controller")\n'
        'controller.python(version = "%s")\n'
    )
    module.write_text(text + controller % "3.14")
    ran, _ = workspace.test("//:version_test")
    assert ran == {"//:version_test"}, ran
    module.write_text(text + controller % "3.15")
    expect(workspace.fails("build", "//:version_test"), "No matching toolchains found")
    module.write_text(text)

    # An archive that is not the locked one is refused.
    lock = "collections.lock.json"
    workspace.replace(lock, "2ce5d0f1", "00000000")
    expect(workspace.fails("build", "//:hermetic_test"), "Checksum was")

with Workspace("own_lock") as workspace:
    # A rule's directory can't bring files of the host into the tree.
    expect(
        workspace.fails("test", "--test_output=errors", "//:escaping_test"),
        "escaping/hosts links to",
    )

print("toolchain: ok")
