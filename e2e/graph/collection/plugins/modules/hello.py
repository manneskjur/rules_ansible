DOCUMENTATION = """
module: hello
short_description: Says hello
"""

from ansible.module_utils.basic import AnsibleModule


def main():
    AnsibleModule({}).exit_json(changed=False, text="hello")


if __name__ == "__main__":
    main()
