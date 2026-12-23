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

    # A lock older than its requirements is refused, but a comment changes nothing.
    workspace.replace("requirements.yml", "# Exact", "# Still exact")
    workspace.test("//:hermetic_test")
    workspace.replace("requirements.yml", "==6.0.0", "==5.0.0")
    expect(workspace.fails("build", "//:hermetic_test"), "collections.lock.json is out of date")
    workspace.replace("requirements.yml", "==5.0.0", "==6.0.0")

    # An archive that is not the locked one is refused.
    lock = "collections.lock.json"
    workspace.replace(lock, "2ce5d0f1", "00000000")
    expect(workspace.fails("build", "//:hermetic_test"), "Checksum was")

print("toolchain: ok")
