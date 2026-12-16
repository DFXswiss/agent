"""The rule of what an export into the hub's storage leaves out (`EXCLUDE`, `exclude` of the section `contexts` of
`GET /v1/device/state`, `agent_hub.contexts.device_state`; `contracts/guest/objects.json#/$defs/context_exclude`).

The hub stores no pictures (owner decision of 2026-12-12, ADR-072 addendum of that day); it decides the rule, the
runner passes it on with every export order and the guest applies it (`agent_guest.contexts.Exclude`). The rule lives in
a module of its own that imports nothing, so the guest's tests read the hub's very rule without the hub's database
stack: the Linux guest tests (`tests/platform/guest_linux`, job `guest-linux`) install only the extra `platform-test`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

EXCLUDE: Mapping[str, Any] = {
    "screenshot_dirs": [".browser/screenshots", ".workvm/screenshots"],
    "download_dir": ".browser/downloads",
    "picture_suffixes": [
        ".apng",
        ".avif",
        ".bmp",
        ".gif",
        ".heic",
        ".heif",
        ".ico",
        ".jpeg",
        ".jpg",
        ".png",
        ".svg",
        ".tif",
        ".tiff",
        ".webp",
    ],
    "screenshot_tools": ["browser_screenshot", "workvm_browse"],
    "image_placeholder": "[image not stored: the hub stores no pictures]",
}
"""The rule of what an export into the hub's storage leaves out (module docstring)."""
