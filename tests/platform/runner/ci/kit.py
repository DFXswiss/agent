"""Shared values of the CI tests (spec 16 section 18): IDs, a configuration, pull requests (no real names, no
secrets)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_runner import vm_size
from agent_runner.ci.area import Owner
from agent_runner.ci.repos import CiConfig, parse

SIZES = sorted(vm_size.catalogue())
"""Every VM size of the package catalogue (`contracts/vm/packages.json` through `vm_size`): the CI takes each."""

ORG = "0193000c-0000-7000-8000-0000000000c1"
WG = "0193000c-0000-7000-8000-0000000000c2"
FIXED_TASK = "0193000c-0000-7000-8000-0000000000c3"
FIXED_SESSION = "0193000c-0000-7000-8000-0000000000c4"
PR_TASK = "0193000c-0000-7000-8000-0000000000d3"
PR_SESSION = "0193000c-0000-7000-8000-0000000000d4"
OTHER_TASK = "0193000c-0000-7000-8000-0000000000e3"
OTHER_SESSION = "0193000c-0000-7000-8000-0000000000e4"
REPO = "example-org/example-repo"
SHA = "a" * 40
FIXED = Owner(ORG, WG, FIXED_TASK, FIXED_SESSION)
PR_OWNER = Owner(ORG, WG, PR_TASK, PR_SESSION)
OTHER_OWNER = Owner(ORG, WG, OTHER_TASK, OTHER_SESSION)


def config_data(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "api_url": "https://api.github.test",
        "app": {"client_id": "Iv23-test", "key_file": "/nonexistent/app.pem"},
        "socket": "/nonexistent/ci.sock",
        "spool": "/nonexistent/spool",
        "repositories": [
            {
                "repo": REPO,
                "installation_id": 11,
                "org_id": ORG,
                "wg_id": WG,
                "task_id": FIXED_TASK,
                "session_id": FIXED_SESSION,
            }
        ],
    }
    data.update(changes)
    return data


def config(**changes: Any) -> CiConfig:
    return parse(config_data(**changes))


def write_config(path: Path, **changes: Any) -> Path:
    path.write_text(json.dumps(config_data(**changes)), encoding="utf-8")
    return path


def pull_item(number: int = 7, sha: str = SHA, base: str = "develop", **changes: Any) -> dict[str, Any]:
    """An open pull request as `GET /repos/{repo}/pulls` lists it."""
    item: dict[str, Any] = {
        "number": number,
        "state": "open",
        "draft": False,
        "head": {"sha": sha, "ref": "feature"},
        "base": {"ref": base},
    }
    item.update(changes)
    return item
