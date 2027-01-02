"""The step confirmation as the hub fake plays it for the rotation of the credential key (ADR-5858): the decision of
`agent_hub.stepconfirm.gate` by the exact body, the state of one confirmation and the list of the open ones, and the
person who decides."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, Json, Request, User
from .teams import assign, private_org

ROTATE = ("POST", "/v1/me/credentials/rotate")
STATES = "/v1/me/step-confirmations"


@dataclass
class Row:
    """One stored confirmation."""

    body: bytes
    expires: datetime
    id: str = field(default_factory=uuid7)
    decided: str | None = None
    used: bool = False

    @property
    def state(self) -> str:
        if self.used:
            return "used"
        if datetime.now(UTC) >= self.expires:
            return "expired"
        return self.decided or "open"

    def shown(self) -> Json:
        return {"confirmation_id": self.id, "state": self.state, "expires_at": format_time(self.expires)}


class Confirming:
    """The gate in front of the rotation, installed on `hub`; `old` plays a hub from before the read of one state."""

    def __init__(self, hub: HubFake, *, old: bool = False) -> None:
        self.hub = hub
        self.rows: list[Row] = []
        hub.hooks[ROTATE] = self.gate
        hub.add_route("GET", STATES, self.listed)
        if not old:
            hub.add_route("GET", STATES + r"/(?P<ident>[0-9a-f-]+)", self.one)

    def gate(self, body: Json | None, request: Request) -> tuple[Any, ...] | None:
        found = next((row for row in self.rows if row.body == request.raw and row.state not in ("used", "expired")), None)
        if found is None:
            found = Row(request.raw, datetime.now(UTC) + timedelta(minutes=5))
            self.rows.append(found)
        if found.state == "confirmed":
            found.used = True
            return None
        if found.state == "declined":
            return 403, {"error": "forbidden", "detail": {"reason": "confirmation_declined"}}
        detail = {"confirmation_id": found.id, "expires_at": format_time(found.expires)}
        return 403, {"error": "confirmation_required", "detail": detail}

    def one(self, request: Request, body: Any, ident: str) -> tuple[int, Any]:
        found = next((row for row in self.rows if row.id == ident), None)
        return (404, {"error": "not_found"}) if found is None else (200, found.shown())

    def listed(self, request: Request, body: Any) -> tuple[int, Any]:
        return 200, {"confirmations": [row.shown() for row in self.rows if row.state == "open"], "cut": False}

    def decide(self, decision: str) -> None:
        """The person confirms or declines the newest confirmation."""
        self.rows[-1].decided = decision

    def expire(self) -> None:
        self.rows[-1].expires = datetime.now(UTC)

    @property
    def sent(self) -> list[bytes]:
        """The bodies of every rotation the hub received."""
        return [request.raw for request in self.hub.requests if (request.method, request.path) == ROTATE]


def owe_a_rotation(tool: Tool, hub: HubFake, user: User) -> tuple[str, str, datetime]:
    """A device holding the credential key is unassigned while the hub refuses the rotation, so each later command owes
    one: the workgroup, the device and the signed time of its loss."""
    org = private_org(hub, user)
    wg = str(hub.orgs[org].log.state.default_wg)
    device, _ = assign(tool, hub, wg)
    assert any(w["scope"] == "cred" and w["recipient_id"] == device for w in hub.wraps)
    hub.hooks[ROTATE] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("device", "unassign", "--wg", wg, "--device", device)[1]["error"] == "partly_refused"
    del hub.hooks[ROTATE]
    hub.requests.clear()
    last: Any = hub.orgs[org].log.entries[-1]["body"]
    return wg, device, parse_time(last["ts"])
