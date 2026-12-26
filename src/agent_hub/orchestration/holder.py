"""Who holds a claim or a lead: an orchestrator of a user.

- A local orchestrator is the agent whose key signs the request plus the name its session declares in the header
  `Agent-Lead` (`agent-platform --as <name>`, `AGENT_PLATFORM_LEAD`): several sessions of one computer share one agent.
- The hosted orchestrator is `HOSTED`, without an agent: its agent changes with a replaced session. The hub knows it by
  its key (`agents.scope.orchestrator_agent`); a name it sends is ignored, and no local agent may use its name.

The name is no proof and the header is not signed: it coordinates the orchestrators of one user, who all have that user's
rights anyway. A request without a name, a browser session and the agent of an ordinary session have no holder.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.agents.scope import orchestrator_agent, session_paired
from agent_hub.auth.keys import Principal
from agent_hub.errors import HubError

HEADER = b"agent-lead"
HOSTED_NAME = "hosted"
NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")


@dataclass(frozen=True)
class Holder:
    """An orchestrator of a user (module docstring)."""

    agent: UUID | None
    name: str

    def view(self) -> dict[str, Any]:
        return {"agent_id": None if self.agent is None else str(self.agent), "name": self.name}


HOSTED = Holder(None, HOSTED_NAME)


def declared(headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """The name the request declares, None without the header; a name of another form, a repeated header or the hosted
    orchestrator's name is `400 request_invalid`."""
    found = [value for name, value in headers if name.lower() == HEADER]
    if not found:
        return None
    name = found[0].decode("latin-1")
    if len(found) > 1 or NAME_RE.fullmatch(name) is None or name == HOSTED_NAME:
        raise HubError("request_invalid")
    return name


def holder_of(principal: Principal, headers: Iterable[tuple[bytes, bytes]]) -> Holder | None:
    """The orchestrator a request acts as, None for every other caller (module docstring)."""
    if orchestrator_agent(principal):
        return HOSTED
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    if not isinstance(agent, UUID) or session_paired(principal):
        return None
    name = declared(headers)
    return None if name is None else Holder(agent, name)
