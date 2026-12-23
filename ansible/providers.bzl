"""Providers of the Ansible rules."""

AnsibleInfo = provider(
    doc = """Ansible content and everything it reads.

A file's place in the staged tree is its workspace-relative path, unless one of
`roots` moves the directory it is in.""",
    fields = {
        "collections": "depset of File: files of fetched collections, whose repositories already have the `ansible_collections/<namespace>/<name>` layout.",
        "executables": "depset of File: the members of `files` staged with mode 0755. All others get 0644, whatever their mode in the checkout.",
        "files": "depset of File: the content to stage.",
        "roots": "depset of (source directory, staged directory) pairs, both relative to the workspace.",
    },
)
