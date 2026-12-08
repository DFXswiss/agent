"""The check of a secret file of the device owner (the cli-bridge token, the mailbox file of a login).

It lives apart from `agent_cli.keys`: that module is part of the agent tool in the VM image (images/provision/install.sh
copies only `agent_cli/__init__.py` and `keys.py`), where `agent_cli.store` and its psycopg do not exist.
"""

from __future__ import annotations

import os
import shlex
import stat
from pathlib import Path

from .store import StoreError


def check_private_file(path: Path, info: os.stat_result) -> None:
    """Refuse a secret file that is not a regular file of the current user or that grants any group or other bit."""
    if not stat.S_ISREG(info.st_mode):
        raise StoreError(f"{path} is not a regular file")
    if info.st_uid != os.geteuid():
        raise StoreError(f"{path} belongs to another user")
    if info.st_mode & 0o077:
        raise StoreError(f"{path} grants group or other permissions; run chmod 600 {shlex.quote(str(path))}")
