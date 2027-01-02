"""Helpers of the suites of the general GitHub request (ADR-5867): a person with a confirmed GitHub account, their own
agent with full access, a central executor, and what the hub keeps of a request."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import b64u_decode
from tests.platform.hub.agents.own import OwnAgent, own_agent
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.personacts.support import ACCOUNT, Acts

KIND = "github.request"
PATH = "/repos/dfxswiss/services/issues/7/comments"
SECRET = "the-text-of-the-request"


class Requests:
    """The scene's writer, whose account GitHub confirmed, with an agent of full access (`own`)."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.acts = Acts(checkpoints)
        self.acts.announce(["central.requests", KIND])
        self.checkpoints, self.hub, self.desk = checkpoints, self.acts.hub, self.acts.desk
        self.writer, self.device, self.sealer = self.acts.writer, self.acts.device, self.acts.sealer
        self.own = own_agent(self.hub, self.writer, [])

    @property
    def device_id(self) -> UUID:
        return UUID(self.device.id)

    @property
    def signature(self) -> bytes:
        """The signature of the record the executor opened."""
        return b64u_decode(self.acts.record["sig"], 64)

    def sealed(self, by: Actor | None = None, to: Actor | None = None, **options: Any) -> Any:
        body = {"method": "POST", "path": PATH, "body": {"body": SECRET}}
        return self.sealer.request(by or self.own.actor, to or self.device, KIND, body=body, **options)

    def create(self, envelope: Any = None, *, client: Any = None, slot: str | None = None) -> tuple[int, Any]:
        sent = {"envelope": envelope or self.sealed()} | ({} if slot is None else {"slot": slot})
        return error((client or self.own.actor.client).post("/v1/device-requests", json=sent))

    def created(self, **options: Any) -> str:
        envelope = self.sealed(**options)
        answer = self.create(envelope)
        assert answer[0] == 200, answer
        return str(envelope["header"]["id"])

    def permit(
        self,
        request: str,
        *,
        device: Actor | None = None,
        method: str = "POST",
        path: str = PATH,
        account: int = ACCOUNT,
        record: Any = None,
    ) -> tuple[int, Any]:
        """The executor's question directly before it sends."""
        body = {
            "method": method,
            "path": path,
            "account_id": account,
            "record_sig": (record or self.acts.record)["sig"],
        }
        client = self.checkpoints.client(device or self.device)
        return error(client.post(f"/v1/device/requests/{request}/github-request", json=body))

    def answer(self, request: str, outcome: str | None, *, final: bool = True, seq: int = 1) -> tuple[int, Any]:
        client = self.checkpoints.client(self.device)
        envelope = self.sealer.response(self.device, self.own.actor, request, KIND, final=final, seq=seq)
        body = {"envelope": envelope} | ({} if outcome is None else {"outcome": outcome})
        return error(client.post(f"/v1/device/requests/{request}/responses", json=body))

    def revoke(self, own: OwnAgent | None = None) -> None:
        sent = self.writer.browser.delete(f"/v1/me/agents/{(own or self.own).agent.agent_id}")
        assert sent.status_code == 200, sent.text

    def of_a_session(self, own: OwnAgent | None = None) -> None:
        """The agent belongs to an ordinary session from now on."""
        _task, session = scene(self.checkpoints)
        self.desk.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            session,
            self.checkpoints.outbox.device.id,
            secrets.token_bytes(64),
            (own or self.own).agent.agent_id,
        )

    def audit(self) -> list[dict[str, Any]]:
        """The `github.request` rows: who, through which agent and device, and the detail."""
        found = self.desk.rows(
            "SELECT actor_kind, actor_id::text, agent_id::text, device_id::text, target_id, detail FROM hub.audit"
            " WHERE action = 'github.request' ORDER BY seq"
        )
        names = ("kind", "person", "agent", "device", "target", "detail")
        return [dict(zip(names, row, strict=True)) for row in found]
