"""Which files of the controller each module and lookup reads."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    """An option that names a file on the controller."""

    #: The option, and its other spellings.
    options: tuple[str, ...]
    folder: str = "files"
    #: What the file holds, if it can itself refer to files.
    content: str | None = None
    #: The option that says the file is on the target, and its default.
    remote_option: str = "remote_src"
    remote: bool = False
    #: How Ansible looks for it; see `paths.searches`.
    kind: str = "file"
    #: Whether an address is allowed.
    urls: bool = False


_FILE = (Source(("src",)),)
_TEMPLATE = (Source(("src",), "templates", "template"),)
_K8S = (
    Source(("src",), urls=True),
    Source(("template",), "templates", "template"),
    Source(("kubeconfig",)),
)
_KUBECONFIG = (Source(("kubeconfig",)),)

#: Modules that read files of the controller, or whose action plugin could but doesn't.
#: Any other module is copied to the target and sees only its arguments.
MODULES: dict[str, tuple[Source, ...]] = {
    "ansible.builtin.assemble": (Source(("src",), remote=True),),
    "ansible.builtin.copy": _FILE,
    "ansible.builtin.include_vars": (
        Source(("file",), "vars", "vars"),
        Source(("dir",), "vars", "vars", kind="vars_dir"),
    ),
    "ansible.builtin.script": (Source(("cmd",)),),
    "ansible.builtin.template": _TEMPLATE,
    "ansible.builtin.unarchive": _FILE,
    "ansible.builtin.uri": _FILE,
    "amazon.aws.s3_object": _FILE,
    "ansible.netcommon.cli_command": (),
    "ansible.netcommon.net_ping": (),
    "ansible.netcommon.telnet": (),
    "ansible.posix.patch": _FILE,
    "ansible.posix.synchronize": (Source(("src",), kind="relative"),),
    "ansible.utils.fact_diff": (),
    "ansible.utils.update_fact": (),
    "ansible.utils.validate": (),
    "ansible.windows.dsc3": (Source(("config_file",), remote_option="remote_config_file"),),
    "ansible.windows.win_copy": _FILE,
    "ansible.windows.win_powershell": (Source(("path",)),),
    "ansible.windows.win_reboot": (),
    "ansible.windows.win_template": _TEMPLATE,
    "ansible.windows.win_updates": (),
    "community.crypto.openssl_privatekey_pipe": (),
    "community.docker.docker_container_copy_into": (),
    "community.general.iptables_state": (),
    "community.general.shutdown": (),
    "community.sops.load_vars": (Source(("file",), "vars"),),
    "community.windows.win_pssession_configuration": (),
    "kubernetes.core.k8s": _K8S,
    "kubernetes.core.k8s_cluster_info": _KUBECONFIG,
    "kubernetes.core.k8s_cp": (*_KUBECONFIG, Source(("local_path",))),
    "kubernetes.core.k8s_exec": _KUBECONFIG,
    "kubernetes.core.k8s_info": _KUBECONFIG,
    "kubernetes.core.k8s_json_patch": _KUBECONFIG,
    "kubernetes.core.k8s_log": _KUBECONFIG,
    "kubernetes.core.k8s_rollback": _KUBECONFIG,
    "kubernetes.core.k8s_scale": (*_KUBECONFIG, Source(("src",), urls=True)),
    "kubernetes.core.k8s_service": (*_KUBECONFIG, Source(("src",), urls=True)),
    "microsoft.ad.debug_ldap_client": (),
    "microsoft.ad.domain": (),
    "microsoft.ad.domain_child": (),
    "microsoft.ad.domain_controller": (),
    "microsoft.ad.membership": (),
}
#: Lookups that read a file, and the folder they look in.
LOOKUPS = {
    "community.general.binary_file": "files",
    "community.general.filetree": "files",
    "community.sops.sops": "files",
    "csvfile": "files",
    "file": "files",
    "fileglob": "files",
    "first_found": "files",
    "ini": "files",
    "password": "",
    "template": "templates",
    "unvault": "files",
}
#: Lookups that read none. `pipe` and `lines` run commands, whose paths count as any other's do.
FILELESS_LOOKUPS = frozenset(
    [
        "config",
        "dict",
        "env",
        "indexed_items",
        "inventory_hostnames",
        "items",
        "lines",
        "list",
        "nested",
        "pipe",
        "random_choice",
        "sequence",
        "subelements",
        "together",
        "url",
        "varnames",
        "vars",
        "community.general.cartesian",
        "community.general.collection_version",
        "community.general.consul_kv",
        "community.general.dependent",
        "community.general.dig",
        "community.general.dnstxt",
        "community.general.flattened",
        "community.general.merge_variables",
        "community.general.onepassword",
        "community.general.onepassword_raw",
        "community.general.random_pet",
        "community.general.random_string",
        "community.general.random_words",
        "community.general.redis",
        "ansible.utils.get_path",
        "ansible.utils.index_of",
        "ansible.utils.to_paths",
        "ansible.utils.validate",
        "amazon.aws.aws_account_attribute",
        "amazon.aws.aws_collection_constants",
        "amazon.aws.aws_service_ip_ranges",
        "amazon.aws.secretsmanager_secret",
        "amazon.aws.ssm_parameter",
        "community.hashi_vault.hashi_vault",
        "community.hashi_vault.vault_ansible_settings",
        "community.hashi_vault.vault_kv1_get",
        "community.hashi_vault.vault_kv2_get",
        "community.hashi_vault.vault_list",
        "community.hashi_vault.vault_login",
        "community.hashi_vault.vault_read",
        "community.hashi_vault.vault_token_create",
        "community.hashi_vault.vault_write",
        "community.windows.laps_password",
    ]
)

#: Modules handled by one action plugin for each platform, `ios_config` by `ios` for example.
NETWORK_GROUPS = frozenset(
    [
        "eos",
        "nxos",
        "ios",
        "iosxr",
        "junos",
        "enos",
        "ce",
        "vyos",
        "sros",
        "dellos9",
        "dellos10",
        "dellos6",
        "asa",
        "aruba",
        "aireos",
        "bigip",
        "ironware",
        "onyx",
        "netconf",
        "exos",
        "voss",
        "slxos",
    ]
)
