"""U-HUB-contexts (contracts/changes/PR-LINK-SAME.md): every module that loads the counting rule imports first.

The counting condition reads the watch (`agent_hub.contexts.same.worked`), which reaches `same` through
its own imports (`agent_hub.sessions.failover`, `agent_hub.contexts.store`); a condition built at import
broke the first import of 33 hub modules (Review 1 at `7af7f370`: `ImportError`, a partially initialized
module `agent_hub.contexts.watch`). A file of its own: the file mark of `test_pr_link_same.py`
(`without_auto_fix`) gives every test there the argument `switches`, which this test takes none of."""

from __future__ import annotations

import subprocess
import sys

import pytest

FIRST_IMPORTS = (
    "agent_hub.contexts.same",
    "agent_hub.contexts.watch",
    "agent_hub.contexts.store",
    "agent_hub.contexts.linkstates",
    "agent_hub.contexts.jobs",
    "agent_hub.contexts.routes",
    "agent_hub.contexts.involvement",
    "agent_hub.automerge.store",
    "agent_hub.automerge.routes",
    "agent_hub.tasks.completion",
    "agent_hub.tasks.routes",
    "agent_hub.pulls.routes",
    "agent_hub.pulls.store",
    "agent_hub.webhooks.jobs",
)
"""Modules that load `same` through the watch or the store, each imported first in a new interpreter."""


@pytest.mark.parametrize("name", FIRST_IMPORTS)
def test_a_module_that_loads_the_counting_rule_imports_first(name: str) -> None:
    found = subprocess.run(
        [sys.executable, "-c", f"import {name}"], capture_output=True, text=True, check=False, timeout=120
    )
    assert found.returncode == 0, found.stderr[-2000:]
