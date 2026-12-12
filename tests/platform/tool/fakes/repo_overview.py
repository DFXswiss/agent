"""The repository overview in the hub fake (ADR-1035; 03-api.md section 4.19, `agent_hub.repos`):

- `GET /v1/orgs/{org}/repo-watches` (members, else `404`): the active entries (`repos(hub).watches`) of the workgroups
  the caller reads, with `max`.
- `POST /v1/orgs/{org}/repo-watches` (admins, else `403`; an ID that exists `409 id_conflict`): a new entry as the
  client sealed it.
- `POST /v1/orgs/{org}/repo-watches/{id}/remove` (admins): ends an active entry (`404` otherwise).
- `GET /v1/orgs/{org}/repo-overview?watch&pulls&release&since&after` (members): the repositories of the active entries
  with the figures and pull requests the test stored for them (`repos(hub).state[watch]`), the totals summed as the hub
  sums them, or with `since` the stored changes (`repos(hub).changes`) after that time (and after the change `after` of
  that time), at most `repos(hub).page` with `more`; any other parameter `400 request_invalid`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request

COUNTS = ("open", "draft", "conflict", "red", "ready", "superseded", "open_issues")


@dataclass
class Repos:
    watches: list[Json] = field(default_factory=list)
    state: dict[str, Json] = field(default_factory=dict)
    """watch -> {private, branches, counts, pulls, read_at, read_error}: what the reader reported."""
    changes: list[Json] = field(default_factory=list)
    page: int = 1000
    """Changes in one answer of `since` (the hub's `CHANGES_MAX`)."""


def repos(hub: HubFake) -> Repos:
    found = getattr(hub, "adr1035_repos", None)
    if found is None:
        found = Repos()
        setattr(hub, "adr1035_repos", found)  # noqa: B010
    return cast(Repos, found)


def install(hub: HubFake) -> None:
    def role(request: Request, org: str) -> str | None:
        state = hub.orgs[org].log.state if org in hub.orgs else None
        user = cast(str, request.user)
        if state is None or state.member(user) is None:
            return None
        return "admin" if state.is_admin(user) else "member"

    def readable(request: Request, org: str) -> list[Json]:
        state = hub.orgs[org].log.state
        user = cast(str, request.user)
        return [item for item in repos(hub).watches if item["org"] == org and state.can_read(user, WG, item["wg_id"])]

    def row(item: Json) -> Json:
        return {name: value for name, value in item.items() if name != "org"}

    def listing(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        return 200, {"watches": [row(item) for item in readable(request, org)], "max": 50}

    def add(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        if any(item["id"] == body["id"] for item in repos(hub).watches):
            return 409, {"error": "id_conflict"}
        repos(hub).watches.append(
            {
                "org": org,
                "id": body["id"],
                "wg_id": body["wg_id"],
                "epoch": body["epoch"],
                "sealed": body["sealed"],
                "added_by": request.user,
                "added_at": "2026-12-12T12:00:00.000Z",
                "read_at": None,
                "read_error": None,
            }
        )
        return 200, {"id": body["id"]}

    def remove(request: Request, body: Any, org: str, watch: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        found = [item for item in repos(hub).watches if item["id"] == watch and item["org"] == org]
        if not found:
            return 404, {"error": "not_found"}
        repos(hub).watches.remove(found[0])
        return 200, {"id": watch, "removed": True}

    def overview(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        query = request.query
        if set(query) - {"watch", "pulls", "release", "since", "after"}:
            return 400, {"error": "request_invalid"}
        listed = [item for item in readable(request, org) if query.get("watch") in (None, item["id"])]
        if "since" in query:
            ids = {item["id"] for item in listed}
            since, after = query["since"], query.get("after")

            def later(item: Json) -> bool:
                # as the hub: strictly after `since`, or after the change `after` of that time (`store.changes`)
                return item["at"] > since if after is None else (item["at"], item["id"]) > (since, after)

            changed = sorted(
                (item for item in repos(hub).changes if item["watch_id"] in ids and later(item)),
                key=lambda item: (item["at"], item["id"]),
            )
            limit = repos(hub).page
            return 200, {"changes": changed[:limit], "more": len(changed) > limit}
        totals: dict[str, int] = dict.fromkeys(COUNTS, 0)
        rows: list[Json] = []
        for item in listed:
            state = repos(hub).state.get(item["id"], {})
            counts = state.get("counts", dict.fromkeys(COUNTS, 0))
            for name in COUNTS:
                totals[name] += counts[name]
            branches = state.get("branches", {"develop": None, "staging": None, "main": None})
            found: Json = {
                **row(item),
                "private": state.get("private"),
                "branches": branches,
                "blocked": "failure" in (branches["develop"], branches["staging"]),
                "counts": counts,
            }
            if query.get("pulls") == "1":
                release = query.get("release") == "1"
                found["pulls"] = [pull for pull in state.get("pulls", []) if pull["release"] == release]
            rows.append(found)
        return 200, {"repos": rows, "totals": totals, "blocked": sum(1 for found in rows if found["blocked"])}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", listing)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", add)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches/(?P<watch>[0-9a-f-]+)/remove", remove)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-overview", overview)
