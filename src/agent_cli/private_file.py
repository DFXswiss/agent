"""The check of a secret file of the device owner (cli-bridge token, mailbox file).

It lives outside ``keys.py``: the VM image copies only ``agent_cli/__init__.py`` and ``keys.py`` for the agent tool
(``images/provision/install.sh``), and this check needs ``StoreError`` of ``agent_cli.store``, which imports psycopg.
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
