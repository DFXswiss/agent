"""ADR-657: a coding agent a session installs in the work VM writes no co-author trailer and no attribution.

The work image installs managed settings (`/etc/claude-code/managed-settings.json`) that bind every installation; the
session VMs get the same two keys in their own managed settings (`agent_guest.sandbox.settings`).
"""

from __future__ import annotations

import json
from pathlib import Path

from agent_guest.sandbox import settings

FILES = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files"
MANAGED = FILES / "etc" / "claude-code" / "managed-settings.json"
PROVISION = FILES.parent / "provision.sh"


def test_the_work_image_settings_turn_attribution_off() -> None:
    assert json.loads(MANAGED.read_text(encoding="utf-8")) == {
        "attribution": {"commit": "", "pr": ""},
        "includeCoAuthoredBy": False,
    }


def test_the_work_image_settings_match_the_session_vms() -> None:
    managed = json.loads(MANAGED.read_text(encoding="utf-8"))
    session = settings.build_settings()
    assert {key: session[key] for key in managed} == managed


def test_provisioning_installs_the_settings_before_the_packages() -> None:
    text = PROVISION.read_text(encoding="utf-8")
    install = 'install -m 0644 "$FILES/etc/claude-code/managed-settings.json" /etc/claude-code/managed-settings.json'
    assert install in text
    assert text.index(install) < text.index("apt-get update")
