"""A role's module that imports a library from the role's `deps`."""

from ansible.module_utils.basic import AnsibleModule
from lib.quiet import quiet

module = AnsibleModule({"text": {"required": True}})
module.exit_json(changed=False, text=quiet(module.params["text"]))
