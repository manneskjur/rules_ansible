from ansible.module_utils.basic import AnsibleModule
from lib.helpers import NAME

try:
    import optional_thing
except ImportError:
    optional_thing = None
