"""The orchestrators of one user in a test: two named sessions of one computer, one of a second computer, the hosted
orchestrator, an agent without a name, the agent of an ordinary session and the person in the web."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import b64u_decode, format_time
from tests.platform.hub.agents.support import certificate, stored_agent
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import hosted_client, session_client

PATH = "/v1/me/orchestration"
NO_CONTRACT = {"contract": False}


@dataclass
class Caller:
    """A client that declares `name` with every request (None: it declares none)."""

    client: Any
    name: str | None = None
    agent: str | None = None

    def send(self, method: str, path: str, body: Any = None, *, contract: bool = True) -> tuple[int, Any]:
        options: dict[str, Any] = {} if contract else {"extensions": NO_CONTRACT}
        if self.name is not None:
            options["headers"] = {"Agent-Lead": self.name}
        if body is not None:
            options["json"] = body
        response = self.client.request(method, path, **options)
        return response.status_code, response.json()

    def read(self, query: str = "") -> dict[str, Any]:
        status, answer = self.send("GET", PATH + query)
        assert status == 200, answer
        return dict(answer)

    def claim(self, action: str, **fields: Any) -> tuple[int, Any]:
        return self.send("POST", f"{PATH}/claim", {"action": action, **fields})

    def lead(self, action: str, target: dict[str, Any], **fields: Any) -> tuple[int, Any]:
        return self.send("POST", f"{PATH}/leads", {"action": action, "target": target, **fields})

    def watch(self, action: str, task: str) -> tuple[int, Any]:
        return self.send("POST", f"{PATH}/watched", {"action": action, "task_id": task})

    @property
    def holder(self) -> dict[str, Any]:
        return {"agent_id": self.agent, "name": self.name or "hosted"}


class Crew:
    """The callers of the module docstring, all of the scene's writer."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.checkpoints = checkpoints
        self.hub = checkpoints.outbox.hub
        self.user = str(checkpoints.scene.writer.id)
        first, second = stored_agent(self.hub, UUID(self.user)), stored_agent(self.hub, UUID(self.user))
        client = first.client(self.hub)
        self.main = Caller(client, "orchestrator", str(first.agent_id))
        self.release = Caller(client, "release-lead", str(first.agent_id))
        self.away = Caller(second.client(self.hub), "orchestrator", str(second.agent_id))
        self.unnamed = Caller(client, None, str(first.agent_id))
        self.hosted = Caller(hosted_client(checkpoints, self.user))
        self.session = Caller(session_client(checkpoints, self.user), "orchestrator")
        self.person = Caller(checkpoints.scene.writer.browser)

    def limited(self, name: str = "orchestrator") -> Caller:
        """A further named agent of the user whose certificate names the limits of a session (ADR-4880): an
        orchestrator by its name, and no agent with full access."""
        agent = stored_agent(self.hub, UUID(self.user))
        cert = certificate(agent, self.user, self.checkpoints.scene.writer.identity, 1, access="session")
        with self.hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.agent SET own_identity = true, gen = 1, cert = %s, user_ct = %s, bundle_ct = NULL"
                " WHERE id = %s",
                (b64u_decode(cert), bytes(64), agent.agent_id),
            )
        return Caller(agent.client(self.hub), name, str(agent.agent_id))

    def told(self) -> list[str]:
        """What the user was told of the own agents' acts, oldest first (`agent_hub.agents.notify`)."""
        rows = self.checkpoints.outbox.desk.rows(
            "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change'"
            " ORDER BY created_at, id",
            self.user,
        )
        return [str(row[0]) for row in rows]

    def task(self) -> str:
        task, _session = self.checkpoints.outbox.session()
        return str(task)

    def later(self, **delta: float) -> str:
        return format_time(self.hub.clock() + timedelta(**delta))

    def audited(self, action: str) -> list[dict[str, Any]]:
        rows = self.checkpoints.outbox.desk.rows("SELECT detail FROM hub.audit WHERE action = %s ORDER BY seq", action)
        return [dict(row[0]) for row in rows]


def refusal(answer: tuple[int, Any]) -> tuple[int, Any, Any]:
    """The status, the reason and the holder of a refusal."""
    status, body = answer
    detail = body.get("detail") or {}
    return status, detail.get("reason"), detail.get("holder")
