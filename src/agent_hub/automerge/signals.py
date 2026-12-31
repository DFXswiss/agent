"""After-commit work of the auto-merge area on internal signals (ADR-027 section 4 `<area>/signals.py:SUBSCRIBERS`).

- `rules.released` (`repo`, `org`): a hosted orchestrator passed on the release of a rules pull request
  (`agent_hub.personacts.rulesops`, ADR-4767). As after the route of the same release, the hub decides the repository's
  waiting pull requests again (`hubdecide.again`, in memory only) and the organization's pages read them again.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.automerge import hubdecide
from agent_hub.personacts.rulesops import RELEASED
from agent_hub.pulls import frames


def on_released(_name: str, ids: Mapping[str, Any]) -> None:
    """`rules.released`: what waited for the release alone is decided at once (module docstring)."""
    hubdecide.again(repo=UUID(str(ids["repo"])))
    frames.send([ids["org"]])


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {RELEASED: [on_released]}
