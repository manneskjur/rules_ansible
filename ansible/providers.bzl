"""Providers of the Ansible rules."""

def _ansible_info(files = None, executables = None, collections = None, python = None, roots = None, runfiles = None, unmet = []):
    empty = depset()
    return {
        "collections": collections or empty,
        "executables": executables or empty,
        "files": files or empty,
        "python": python or empty,
        "roots": roots or empty,
        "runfiles": runfiles or empty,
        "unmet": unmet,
    }

# Every field is optional.
AnsibleInfo, _new_ansible_info = provider(
    init = _ansible_info,
    doc = """Ansible content and everything it reads.

A file's place in the staged tree is its workspace-relative path, unless one of
`roots` moves the directory it is in.""",
    fields = {
        "collections": "depset of File: files of fetched collections, whose repositories already have the `ansible_collections/<namespace>/<name>` layout.",
        "executables": "depset of File: the members of `files` staged with mode 0755. All others get 0644, whatever their mode in the checkout.",
        "files": "depset of File: the content to stage.",
        "python": "depset of PyInfo: libraries among the content, for the controller to import.",
        "roots": "depset of (source directory, staged directory) pairs, both relative to the workspace.",
        "runfiles": "depset of File: what targets of other rules among the content need when they run. The workspace's own are staged.",
        "unmet": "list of string: references that a caller has yet to supply files for, as `//<package>:<file>::<reference>`.",
    },
)

AnsibleEntryInfo = provider(
    doc = "What a target stands for when another file names it.",
    fields = {
        "context": "bool: whether it brings what a role always loads: its main defaults, vars, handlers, meta and plugins.",
        "files": "list of File: the files it is an entry to, without what they read.",
        "role": "string: the role's directory, or None.",
    },
)

AnsibleCollectionInfo = provider(
    doc = "The collections a target makes available.",
    fields = {"names": "depset of string: names such as `ansible.posix`."},
)
