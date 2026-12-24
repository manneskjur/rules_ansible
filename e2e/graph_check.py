"""What each edit reruns, and which wrong targets fail, in e2e/graph."""

import json

from harness import Workspace

WEB, DB, RENDER, GREET = "//:web_test", "//:db_test", "//:render_test", "//:greet_test"
WEB_BUILD, WEB_MAIN = "roles/web/BUILD.bazel", "roles/web/tasks/main.yml"

with Workspace("graph") as workspace:

    def reruns(path: str, old: str, new: str, *expected: str) -> None:
        workspace.replace(path, old, new)
        ran, _ = workspace.test("//:all")
        assert ran == set(expected), f"an edit of {path} reran {ran}"

    def refuses(path: str, old: str, new: str, *messages: str) -> None:
        original = (workspace.root / path).read_text()
        workspace.replace(path, old, new)
        output = workspace.fails("build", "//:all")
        for message in messages:
            assert message in output, f"expected {message!r} in:\n{output}"
        (workspace.root / path).write_text(original)

    ran, _ = workspace.test("//:all")
    assert ran == {WEB, DB, RENDER, GREET}, ran

    # A query for a file's dependents finds the same tests as an edit reruns.
    query = "tests(rdeps(//..., //roles/web:tasks/install/posix.yml))"
    assert workspace.query(query) == {WEB}

    # Each target is checked once, though tests and Python libraries have a
    # configuration of their own.
    lines = workspace.aquery("mnemonic('AnsibleCheck', deps(//...))").splitlines()
    targets = [line.strip() for line in lines if line.startswith("  Target: ")]
    assert targets, f"no check in {lines}"
    assert len(targets) == len(set(targets)), f"a check runs more than once: {targets}"

    # The packages of the checks and the controller are locked for workers that
    # are not like this machine. Tests for one also need its C++ toolchain, for
    # Bazel's own tools, so this builds only the libraries.
    resolver = "@rules_ansible//python/rules_ansible/resolver"
    controller = "@rules_ansible//ansible:current_lint"
    for system, cpu, libc, version, *targets in (
        ("linux", "aarch64", "glibc", "2.28", resolver, controller),
        ("linux", "x86_64", "glibc", "2.28", resolver, controller),
        ("macos", "aarch64", "libsystem", "14.0", resolver, controller),
        # cryptography has no wheel for it.
        ("macos", "x86_64", "libsystem", "14.0", resolver),
        ("windows", "x86_64", "msvc", "0.0", resolver),
    ):
        name = f"{system}_{cpu}"
        constraints = json.dumps([f"@platforms//os:{system}", f"@platforms//cpu:{cpu}"])
        flags = json.dumps(
            [
                f"--@rules_py//py:platform_libc={libc}",
                f"--@rules_py//py:platform_version={version}",
            ]
        )
        with (workspace.root / "lib/BUILD.bazel").open("a") as file:
            file.write(
                f'\nplatform(name = "{name}", constraint_values = {constraints}, flags = {flags})\n'
            )
        completed = workspace.bazel("build", "--nobuild", f"--platforms=//lib:{name}", *targets)
        assert completed.returncode == 0, completed.stderr

    # One leaf task file of a role that two plays use, each through other files.
    reruns("roles/web/tasks/install/posix.yml", "Install", "Install it", WEB)
    reruns("roles/web/tasks/facts.yml", "Set a", "Set one", DB)
    # What a role always loads.
    reruns("roles/web/handlers/main.yml", "ansible.builtin.set_fact", "set_fact", WEB, DB)
    reruns("inventory/group_vars/databases.yml", "5432", "5433", DB)
    reruns("inventory/group_vars/vaulted.yml", "6162", "6163")
    reruns("templates/motd.j2", "Welcome to", "{# #}Welcome to", RENDER)
    reruns("collection/plugins/filter/twice.py", "text * 2", "2 * text", RENDER, GREET)
    reruns("lib/loud.py", "def", "# Loud.\ndef", WEB, DB, RENDER, GREET)
    # Behind one role's `deps`.
    reruns("lib/lower.py", "def", "# Lower.\ndef", DB)

    refuses(
        WEB_BUILD,
        '            "templates/web.conf.j2",\n',
        "",
        "tasks/main.yml:5: reads roles/web/templates/web.conf.j2, which is not in its `edges`",
    )
    refuses(
        WEB_MAIN,
        "script: probe.sh",
        "command: 'true'",
        "nothing refers to 'files/probe.sh'; remove it from `edges`",
    )
    refuses(
        WEB_MAIN,
        "- name: Probe\n",
        "- ansible.builtin.include_tasks: '{{ another }}'\n\n- name: Probe\n",
        "what '{{ another }}' names depends on the run",
        "Declare 'tasks/main.yml::{{ another }}'",
    )
    refuses(
        WEB_MAIN,
        "script: probe.sh",
        "command: sh {{ role_path }}/files/gone.sh",
        "names {{ role_path }}/files/gone.sh, which neither",
        "declare 'tasks/main.yml::{{ role_path }}/files/gone.sh' in `runtime_paths`",
    )
    # The playbook doesn't reach this file, and nothing says what it reads.
    refuses(
        "BUILD.bazel",
        """        "templates/motd.j2",
    ],
    # Every file of the playbook gets it, the one in `supplies` too.
    data = ["ansible.cfg"],
    edges = {
""",
        """        "templates/motd.j2",
        "tools/report.py",
    ],
    data = ["ansible.cfg"],
    edges = {
        "tools/report.py": ["templates/motd.j2"],
""",
        "tools/report.py: nothing refers to 'templates/motd.j2'; remove it from `edges`",
    )
    # A label for a file whose own references no target checks.
    refuses(
        "BUILD.bazel",
        '"//shared:shared.stamp.yml"',
        '"//shared:stamp.yml"',
        "reads shared/stamp.yml as tasks, but nothing checks what that refers to",
    )
    # A file of the role is in the edges, so the check knows the rest of the directory.
    refuses(
        "db.yml",
        "    - name: Include a shared task file\n",
        "    - ansible.builtin.copy: {src: '{{ repo_root }}/roles/web/tasks/', dest: /x}\n\n"
        "    - name: Include a shared task file\n",
        "reads roles/web/tasks/main.yml, which is not in its `edges`",
    )
    # The role renders it, whatever its name says.
    for name in ("bare.j2", "bare.tmpl"):
        refuses(
            "BUILD.bazel",
            '["templates/motd.j2"]}',
            f'["//shared:{name}"]}}',
            f"shared/{name} is read as a template",
            "Nothing checks what that refers to",
        )
    # The role that has the file and the reference knows what `pages` holds. This playbook doesn't.
    refuses(
        "anchored.yml",
        "ansible.builtin.copy:",
        "ansible.builtin.template:",
        "roles/anchored/files/page.yml as a template, but //roles/anchored:anchored.files/page.yml"
        " checks it as plain data",
    )
    refuses(
        "BUILD.bazel",
        '["//shared:shared.stamp.j2"]}',
        '["//shared:bare.j2"]}',
        "shared/bare.j2 is read as a template",
        "Nothing checks what that refers to",
    )
    # A library is importable from `deps` alone.
    refused = "Python library, which nothing could import"
    refuses("roles/db/BUILD.bazel", "    deps = [", "    data = [", refused)
    refuses("BUILD.bazel", 'data = ["ansible.cfg"]', 'data = ["//lib:quiet"]', refused)
    refuses(WEB_MAIN, "src: web.conf.j2", "src: gone.j2", "names gone.j2, which neither")
    refuses(
        WEB_MAIN,
        "ansible.builtin.meta: flush_handlers",
        "ansible.posix.mount: {path: /x, state: mounted}",
        "uses the collection ansible.posix, which is not in its `edges`",
    )
    refuses(
        "BUILD.bazel",
        '    supplies = {"//roles/render:tasks/main.yml::{{ render_template }}": ["templates/motd.j2"]},\n',
        "",
        "//roles/render:tasks/main.yml::{{ render_template }}",
        "Name them in `supplies`",
    )
    # The settings in the README leave the checks to `bazel test`.
    settings, edges = workspace.root / ".bazelrc", workspace.root / WEB_BUILD
    before = settings.read_text(), edges.read_text()
    try:
        workspace.replace(WEB_BUILD, '            "templates/web.conf.j2",\n', "")
        message = "reads roles/web/templates/web.conf.j2, which is not in its `edges`"
        assert message in workspace.fails("build", "//...")
        with settings.open("a") as file:
            file.write("\nbuild --norun_validations\ntest --run_validations\n")
        completed = workspace.bazel("build", "//...")
        assert completed.returncode == 0, completed.stderr
        assert message in workspace.fails("test", WEB)
    finally:
        settings.write_text(before[0])
        edges.write_text(before[1])

    # A role that really needs itself: listen.yml would run register.yml, which runs it.
    refuses(
        "roles/db/BUILD.bazel",
        '"tasks/main.yml": [',
        '"tasks/listen.yml": ["//roles/web:web.tasks/register.yml"],\n        "tasks/main.yml": [',
        "cycle in dependency graph",
        "//roles/db:db.tasks/listen.yml",
    )

print("graph: ok")
