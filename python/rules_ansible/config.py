"""Reads an `ansible.cfg` as Ansible reads it."""

from __future__ import annotations

import configparser
from pathlib import Path


def read(config: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    parser.read(config, encoding="utf-8")
    return parser


def configured(config: Path | None, section: str, key: str) -> str | None:
    """The value of one setting."""
    if config is None:
        return None
    value = read(config).get(section, key, fallback=None)
    return None if value is None else value.strip()
