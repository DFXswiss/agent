"""Deploy targets, their mailbox and the release approvals in the hub fake as `agent_hub.deploy.routes`,
`agent_hub.deploy.targets` and the release approval routes answer them (ADR-849 sections 3.5, 3.6 and 4, ADR-1821),
installed by `HubFake.start`:

- `targets` by ID: the hub's plaintext row with the record as stored;
- `POST /v1/workgroups/{wg}/deploy-targets`: a record signed by the caller (the user or its agent) for this workgroup
  under its current epoch, with the row's key lines, stored at version 1 (`400 epoch_stale`, `401 signature_invalid`,
  `400 request_invalid`), answering `{"id"}`;
- `GET /v1/workgroups/{wg}/deploy-targets?before=&limit=` (newest first, `{targets, more}`) and
  `GET /v1/deploy-targets/{id}` (`{target}`, `404` for an unknown one);
- `PUT /v1/deploy-targets/{id}/ask` at the stored version (`409 version_conflict`) and
  `POST /v1/deploy-targets/{id}/retire`;
- `GET /v1/deploy-targets/{id}/entries?after=&limit=`: the entries of `entries[target]` as `{entries, more, next}`;
- `POST /v1/deploy-targets/{id}/signatures`: an entry the hub's own check takes (`agent_hub.deploy.mailbox.check_entry`,
  `400 header_invalid` otherwise) appended to `entries[target]`, answering `201 {"seq"}`; an entry whose `id` the target
  holds already answers its `seq` again with `200` when it is the same entry, `409 event_conflict` when it is another;
- `GET /v1/workgroups/{wg}/release-approvals?repo=&number=`: the requests of `approvals[(wg, number)]` and
  `target`, the ID of the target an operator bound: `bound`, by default the newest target of the workgroup in use;
- `GET /v1/workgroups/{wg}/release-overview?repo=&number=`: `overviews[(wg, number)]`, `404` without one;
- `GET /v1/orgs/{org}/deploy-attention?before=&limit=`: `attention[org]` as one page.

`answers` replaces the answer of a route by its name (`create`, `list`, `get`, `ask`, `retire`, `entries`, `signatures`,
`approvals`, `overview`, `attention`)
with `(status, body)`, and `once` answers the next requests of a route from its list before the route itself (a
`403 confirmation_required` of a step of the person, ADR-1750); every request body is kept in `bodies` and every
query in `queries`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_hub.crypto.errors import CryptoError as HubCryptoError
from agent_hub.deploy.mailbox import check_entry
from agent_platform import deploy
from agent_runner.crypto import signed
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request, now_ms_text

UUID = r"[0-9a-f-]+"


@dataclass
class Deploy:
    targets: dict[str, Json] = field(default_factory=dict)
    entries: dict[str, list[Json]] = field(default_factory=dict)
    approvals: dict[tuple[str, int], list[Json]] = field(default_factory=dict)
    overviews: dict[tuple[str, int], Json] = field(default_factory=dict)
    attention: dict[str, list[Json]] = field(default_factory=dict)
    bound: str | None = "newest"
    answers: dict[str, tuple[int, Any]] = field(default_factory=dict)
    once: dict[str, list[tuple[int, Any]]] = field(default_factory=dict)
    bodies: list[tuple[str, Json]] = field(default_factory=list)
    queries: list[tuple[str, dict[str, str]]] = field(default_factory=list)


def state_of(hub: HubFake) -> Deploy:
    found = getattr(hub, "adr849_deploy", None)
    if found is None:
        found = Deploy()
        setattr(hub, "adr849_deploy", found)  # noqa: B010
    return cast(Deploy, found)


def _org(hub: HubFake, wg: str) -> str | None:
    return next((org.id for org in hub.orgs.values() if wg in org.log.state.workgroups), None)


def install(hub: HubFake) -> None:  # noqa: PLR0915
    found = state_of(hub)

    def answered(name: str) -> tuple[int, Any] | None:
        queued = found.once.get(name)
        if queued:
            return queued.pop(0)
        return found.answers.get(name)

    def readable(request: Request, wg: str) -> bool:
        org = _org(hub, wg)
        return org is not None and hub.orgs[org].log.state.can_read(cast(str, request.user), WG, wg)

    def writable(request: Request, wg: str) -> bool:
        org = _org(hub, wg)
        return org is not None and hub.orgs[org].log.state.can_write_wg(cast(str, request.user), wg)

    def create(request: Request, body: Json, wg: str) -> tuple[int, Any]:
        found.bodies.append(("create", body))
        if (answer := answered("create")) is not None:
            return answer
        if not writable(request, wg):
            return 403, {"error": "forbidden"}
        record = body["record"]
        header = record["header"]
        user = cast(str, request.user)
        key = hub.users[user].identity.sig_public() if header["author"] == user else hub.agents[header["author"]].sig
        try:
            signed.verify(deploy.FORMAT, record, key)
        except CryptoError:
            return 401, {"error": "signature_invalid"}
        org = cast(str, _org(hub, wg))
        if header["wg"] != wg or header["epoch"] != hub.orgs[org].log.state.epoch(WG, wg):
            return 400, {"error": "epoch_stale"}
        if header["id"] in found.targets:
            return 409, {"error": "conflict"}
        now = now_ms_text()
        found.targets[header["id"]] = {
            "id": header["id"],
            "wg": wg,
            "device_sig": body["device_sig"],
            "device_kem": body["device_kem"],
            "reader_kem": body["reader_kem"],
            "ask": body["ask"],
            "version": 1,
            "record": record,
            "created_by": user,
            "created_at": now,
            "updated_by": user,
            "updated_at": now,
            "retired_at": None,
        }
        return 201, {"id": header["id"]}

    def listing(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        found.queries.append(("list", dict(request.query)))
        if (answer := answered("list")) is not None:
            return answer
        if not readable(request, wg):
            return 403, {"error": "forbidden"}
        rows = [row for row in reversed(found.targets.values()) if row["wg"] == wg]
        before = request.query.get("before")
        if before is not None:
            rows = rows[[row["id"] for row in rows].index(before) + 1 :]
        limit = int(request.query.get("limit", "20"))
        return 200, {"targets": rows[:limit], "more": len(rows) > limit}

    def target_of(request: Request, target: str) -> tuple[int, Any] | Json:
        row = found.targets.get(target)
        if row is None or not readable(request, row["wg"]):
            return 404, {"error": "not_found"}
        return row

    def get(request: Request, body: Any, target: str) -> tuple[int, Any]:
        if (answer := answered("get")) is not None:
            return answer
        row = target_of(request, target)
        return row if isinstance(row, tuple) else (200, {"target": row})

    def ask(request: Request, body: Json, target: str) -> tuple[int, Any]:
        found.bodies.append(("ask", body))
        if (answer := answered("ask")) is not None:
            return answer
        row = target_of(request, target)
        if isinstance(row, tuple):
            return row
        if body["expected_version"] != row["version"]:
            return 409, {"error": "version_conflict"}
        row.update(ask=body["ask"], version=row["version"] + 1, updated_by=request.user, updated_at=now_ms_text())
        return 200, {"version": row["version"]}

    def retire(request: Request, body: Json, target: str) -> tuple[int, Any]:
        found.bodies.append(("retire", body))
        if (answer := answered("retire")) is not None:
            return answer
        row = target_of(request, target)
        if isinstance(row, tuple):
            return row
        row["retired_at"] = row["retired_at"] or now_ms_text()
        return 200, {}

    def entries(request: Request, body: Any, target: str) -> tuple[int, Any]:
        found.queries.append(("entries", dict(request.query)))
        if (answer := answered("entries")) is not None:
            return answer
        row = target_of(request, target)
        if isinstance(row, tuple):
            return row
        after, limit = int(request.query["after"]), int(request.query["limit"])
        listed = [
            {"entry": entry, "received": now_ms_text(), "seq": seq}
            for seq, entry in enumerate(found.entries.get(target, []), start=1)
            if seq > after
        ]
        shown = listed[:limit]
        return 200, {"entries": shown, "more": len(listed) > limit, "next": shown[-1]["seq"] if shown else after}

    def signatures(request: Request, body: Json, target: str) -> tuple[int, Any]:
        found.bodies.append(("signature", body))
        if (answer := answered("signatures")) is not None:
            return answer
        row = target_of(request, target)
        if isinstance(row, tuple):
            return row
        if row["retired_at"] is not None:
            return 404, {"error": "not_found"}
        try:
            check_entry(body, kind="signature", target=target)
        except HubCryptoError:  # the hub's own class, which `check_entry` raises
            return 400, {"error": "header_invalid"}
        listed = found.entries.setdefault(target, [])
        for seq, stored in enumerate(listed, start=1):
            if stored["header"]["id"] == body["header"]["id"]:
                # the hub's repeat of an entry ID (`agent_hub.deploy.entries.append`): the same entry answers its seq
                # again, another entry under that ID is refused
                return (200, {"seq": seq}) if stored == body else (409, {"error": "event_conflict"})
        listed.append(body)
        return 201, {"seq": len(listed)}

    def approvals(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        found.queries.append(("approvals", dict(request.query)))
        if (answer := answered("approvals")) is not None:
            return answer
        if not readable(request, wg):
            return 403, {"error": "forbidden"}
        own = [ident for ident, row in found.targets.items() if (row["wg"], row["retired_at"]) == (wg, None)]
        bound = found.bound if found.bound != "newest" else next(reversed(own), None)
        return 200, {"requests": found.approvals.get((wg, int(request.query["number"])), []), "target": bound}

    def overview(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        found.queries.append(("overview", dict(request.query)))
        if (answer := answered("overview")) is not None:
            return answer
        if not readable(request, wg):
            return 403, {"error": "forbidden"}
        kept = found.overviews.get((wg, int(request.query["number"])))
        return (404, {"error": "not_found"}) if kept is None else (200, kept)

    hub.add_route("POST", rf"/v1/workgroups/(?P<wg>{UUID})/deploy-targets", create)
    hub.add_route("GET", rf"/v1/workgroups/(?P<wg>{UUID})/deploy-targets", listing)
    hub.add_route("GET", rf"/v1/deploy-targets/(?P<target>{UUID})", get)
    hub.add_route("PUT", rf"/v1/deploy-targets/(?P<target>{UUID})/ask", ask)
    hub.add_route("POST", rf"/v1/deploy-targets/(?P<target>{UUID})/retire", retire)
    hub.add_route("GET", rf"/v1/deploy-targets/(?P<target>{UUID})/entries", entries)
    hub.add_route("POST", rf"/v1/deploy-targets/(?P<target>{UUID})/signatures", signatures)

    def attention(request: Request, body: Any, org: str) -> tuple[int, Any]:
        found.queries.append(("attention", dict(request.query)))
        if (answer := answered("attention")) is not None:
            return answer
        rows = found.attention.get(org, [])
        return 200, {"items": rows, "next_before": None, "total": len(rows)}

    hub.add_route("GET", rf"/v1/orgs/(?P<org>{UUID})/deploy-attention", attention)
    hub.add_route("GET", rf"/v1/workgroups/(?P<wg>{UUID})/release-approvals", approvals)
    hub.add_route("GET", rf"/v1/workgroups/(?P<wg>{UUID})/release-overview", overview)
