"""Write a lock file for the collections a requirements file asks for.

ansible-galaxy chooses the versions, including those of dependencies. The lock
records where each archive is and its SHA-256, so that Bazel can fetch it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

import yaml

from rules_ansible.launcher import programs

LOCK_VERSION = 1
GALAXY = "https://galaxy.ansible.com"


def significant_lines(text: str) -> list[str]:
    """The lines the module extension compares; keep in step with collections.bzl."""
    lines = [line.rstrip() for line in text.replace("\r", "").split("\n")]
    return [line for line in lines if line and line != "---" and not line.lstrip().startswith("#")]


def check_requirements(text: str) -> None:
    """Refuse what a lock of Galaxy archives cannot express."""
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or set(data) != {"collections"}:
        sys.exit("The requirements must have one section, `collections`. Roles can't be locked")
    for entry in data["collections"] or []:
        if isinstance(entry, str):
            entry = {"name": entry}
        kind = entry.get("type", "galaxy")
        name = str(entry.get("name", ""))
        if kind != "galaxy" or not re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", name):
            sys.exit(f"{name or entry}: only collections named on a Galaxy server can be locked")
        if "source" in entry:
            sys.exit(f"{name}: `source` is not supported; pass --server instead")


def read_archive(path: Path) -> tuple[str, str, list[str]]:
    """An archive's collection name, version and dependencies."""
    with tarfile.open(path) as archive:
        member = archive.extractfile("MANIFEST.json")
        assert member is not None
        info = json.load(member)["collection_info"]
    return (
        f"{info['namespace']}.{info['name']}",
        info["version"],
        sorted(info.get("dependencies") or {}),
    )


def fetch(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "rules_ansible"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def collections_api(server: str) -> str:
    """Where a server has its collections, found as ansible-galaxy finds it."""
    for root in (server + "/", server + "/api/"):
        try:
            versions = fetch(root).get("available_versions", {})
        except (urllib.error.HTTPError, ValueError):
            continue
        if "v3" in versions:
            return urljoin(root, versions["v3"].rstrip("/") + "/collections/")
    sys.exit(f"{server} has no Galaxy API of version 3")


def published(api: str, name: str, version: str) -> tuple[str, str]:
    """An archive's URL and SHA-256 according to the server."""
    url = f"{api}{name.replace('.', '/')}/versions/{version}/"
    data = fetch(url)
    return urljoin(url, data["download_url"]), data["artifact"]["sha256"]


def lock(requirements: Path, server: str) -> dict:
    text = requirements.read_text(encoding="utf-8")
    check_requirements(text)
    with tempfile.TemporaryDirectory(prefix="lock-collections-") as scratch:
        root = Path(scratch)
        archives = root / "archives"
        environment = os.environ | programs.private_environment(root)
        programs.ensure_utf8(environment)
        galaxy = programs.write_programs(root / "bin") / "ansible-galaxy"
        # fmt: off
        command = [
            galaxy, "collection", "download", "--no-cache", "--server", server,
            "--requirements-file", requirements, "--download-path", archives,
        ]
        # fmt: on
        subprocess.run(command, env=environment, check=True, stdout=sys.stderr)
        api = collections_api(server)
        collections = {}
        for archive in sorted(archives.glob("*.tar.gz")):
            name, version, dependencies = read_archive(archive)
            url, sha256 = published(api, name, version)
            actual = hashlib.sha256(archive.read_bytes()).hexdigest()
            if actual != sha256:
                sys.exit(f"{name} {version}: downloaded {actual}, but the server says {sha256}")
            collections[name] = {
                "version": version,
                "urls": [url],
                "sha256": sha256,
                "dependencies": dependencies,
            }
    return {
        "version": LOCK_VERSION,
        "requirements": significant_lines(text),
        "collections": dict(sorted(collections.items())),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("requirements", type=Path, help="the requirements.yml to read")
    parser.add_argument("lock", type=Path, help="the lock file to write")
    parser.add_argument("--server", default=GALAXY, help="the Galaxy server (default: %(default)s)")
    options = parser.parse_args()
    # `bazel run` starts in the runfiles; paths are relative to the caller.
    os.chdir(os.environ.get("BUILD_WORKING_DIRECTORY", "."))
    content = lock(options.requirements.resolve(), options.server.rstrip("/"))
    options.lock.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {options.lock}: {len(content['collections'])} collections")


if __name__ == "__main__":
    main()
