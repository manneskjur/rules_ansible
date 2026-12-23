"""Providers of the Ansible rules."""

def _ansible_info(files = None, checks = None, executables = None, collections = None, python = None, readers = None, roles = None, roots = None, runfiles = None, tools = None, unmet = []):
    empty = depset()
    return {
        "checks": checks or empty,
        "collections": collections or empty,
        "executables": executables or empty,
        "files": files or empty,
        "python": python or empty,
        "readers": readers or empty,
        "roles": roles or empty,
        "roots": roots or empty,
        "runfiles": runfiles or empty,
        "tools": tools or empty,
        "unmet": unmet,
    }

# Every field is optional.
AnsibleInfo, _new_ansible_info = provider(
    init = _ansible_info,
    doc = """Ansible content and everything it reads.

A file's place in the staged tree is its workspace-relative path, or
`external/<repository>/<path>` for another repository's, unless one of `roots`
moves the directory it is in.""",
    fields = {
        "checks": "depset of File: the outputs of the actions that check the edges of `files`.",
        "collections": "depset of File: files of fetched collections, whose repositories already have the `ansible_collections/<namespace>/<name>` layout.",
        "executables": "depset of File: the members of `files` staged with mode 0755. All others get 0644, whatever their mode in the checkout.",
        "files": "depset of File: the content to stage.",
        "python": "depset of struct(imports, transitive_sources, virtual_dependencies, virtual_resolutions, wheels): for each library in `deps`, the depsets that its rules_py PyInfo and PyWheelsInfo hold. From a rules_python library, only the first two have anything.",
        "readers": "depset of struct(key, file, anchors): for each reference that a caller supplies, the file that has it, and the variables that hold a directory there.",
        "roles": "depset of (name, staged directory) pairs: the roles of other repositories, which Ansible finds by name.",
        "roots": "depset of (source directory, staged directory) pairs, both relative to the staged tree.",
        "runfiles": "depset of File: what targets of other rules among the content need when they run. The workspace's own are staged.",
        "tools": "depset of File: programs that the Python libraries run, with all that they need. They are in the runfiles, but not staged.",
        "unmet": "list of string: references that a caller has yet to supply files for, as `@@<repository>//<package>:<file>::<reference>`.",
    },
)

AnsibleEntryInfo = provider(
    doc = "What a target stands for when another file names it.",
    fields = {
        "collection": "string: the collection that the role belongs to, or None.",
        "context": "bool: whether it brings what a role always loads: its main defaults, vars, handlers, meta and plugins.",
        "files": "list of File: the files it is an entry to, without what they read.",
        "kinds": "dict: staged path -> what the file holds, where its place doesn't say.",
        "read": "list of File: the members of `files` that Ansible may load, which the checks of what names them read too.",
        "role": "string: the role's directory in the staged tree, or None.",
        "unit": "struct(name, files, anchors): the role, playbook or the like that it belongs to, with the staged paths of all its files, and the variables that hold a directory there.",
        "role_name": "string: the name that finds the role from another repository, or None.",
    },
)

AnsibleLintConfigInfo = provider(
    doc = "How a project runs ansible-lint.",
    fields = {
        "config": "File: the `ansible.cfg`, or None.",
        "own": "list of File: `src` and the plain files that the configuration names, which no other rule describes.",
        "src": "File: the project's configuration of ansible-lint.",
    },
)

AnsibleCollectionInfo = provider(
    doc = "Collections that a target makes available.",
    fields = {
        "indexes": "depset of File: what the check knows about each collection.",
        "names": "depset of string: their full names.",
    },
)
