"""The repository overview in the hub fake (ADR-1035; 03-api.md section 4.19, `agent_hub.repos`):

- `GET /v1/orgs/{org}/repo-watches` (members, else `404`): the active entries (`repos(hub).watches`) of the workgroups
  the caller reads, with `max`.
- `POST /v1/orgs/{org}/repo-watches` (admins, else `403`; an ID that exists `409 id_conflict`): a new entry as the
  client sealed it.
- `POST /v1/orgs/{org}/repo-watches/{id}/remove` (admins): ends an active entry (`404` otherwise).
- `GET /v1/orgs/{org}/repo-overview?watch&pulls&release&since&after` (members): the repositories of the active entries
  with the figures and pull requests the test stored for them (`repos(hub).state[watch]`), the totals summed as the hub
  sums them, or with `since` the stored changes (`repos(hub).changes`) after that time (and after the change `after` of
  that time), at most `repos(hub).page` with `more`; any other parameter `400 request_invalid`. The pull requests the
  caller ignores leave `pulls` (`ignored=1`: only they, release or not) and are counted in `ignored`; the stored figures
  stay as the test stored them.
- `GET /v1/orgs/{org}/repo-ignores` (members): the caller's rows (`repos(hub).ignores`) of the entries they read.
- `POST /v1/orgs/{org}/repo-ignores` (members; an entry the caller does not read `404`): a new row, or the caller's row
  of that pull request with `added` false.
- `POST /v1/orgs/{org}/repo-ignores/{id}/remove` (members): ends the caller's own row (`404` otherwise).
"""

from __future__ import annotations

from collections.abc import Callable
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
    ignores: list[Json] = field(default_factory=list)
    """The active rows of the ignore list: {id, org, user, watch_id, tag, created_at}."""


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
        if set(query) - {"watch", "pulls", "release", "since", "after", "ignored"}:
            return 400, {"error": "request_invalid"}
        mine = {(item["watch_id"], item["tag"]) for item in repos(hub).ignores if item["user"] == request.user}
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
                "ignored": sum(1 for pull in state.get("pulls", []) if (item["id"], pull["tag"]) in mine),
            }
            if query.get("pulls") == "1":
                release, only = query.get("release") == "1", query.get("ignored") == "1"
                found["pulls"] = [
                    {**pull, "ignored": only}
                    for pull in state.get("pulls", [])
                    if ((item["id"], pull["tag"]) in mine) == only and (only or pull["release"] == release)
                ]
            rows.append(found)
        return 200, {"repos": rows, "totals": totals, "blocked": sum(1 for found in rows if found["blocked"])}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", listing)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", add)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches/(?P<watch>[0-9a-f-]+)/remove", remove)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-overview", overview)
    _install_ignores(hub, role, readable)


def _install_ignores(
    hub: HubFake, role: Callable[[Request, str], str | None], readable: Callable[[Request, str], list[Json]]
) -> None:
    """The routes of the ignore list (module docstring)."""

    def ignores(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        watches = {item["id"] for item in readable(request, org)}
        rows = [
            {name: item[name] for name in ("id", "watch_id", "tag", "created_at")}
            for item in repos(hub).ignores
            if item["org"] == org and item["user"] == request.user and item["watch_id"] in watches
        ]
        return 200, {"ignores": rows, "max": 500}

    def ignore(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 403, {"error": "forbidden"}
        if body["watch_id"] not in {item["id"] for item in readable(request, org)}:
            return 404, {"error": "not_found"}
        for item in repos(hub).ignores:
            if (item["user"], item["watch_id"], item["tag"]) == (request.user, body["watch_id"], body["tag"]):
                return 200, {"id": item["id"], "added": False}
        row = {
            "id": f"01a273ee-0000-7000-8000-{len(repos(hub).ignores) + 1:012d}",
            "org": org,
            "user": request.user,
            "watch_id": body["watch_id"],
            "tag": body["tag"],
            "created_at": "2026-12-14T12:00:00.000Z",
        }
        repos(hub).ignores.append(row)
        return 200, {"id": row["id"], "added": True}

    def unignore(request: Request, body: Any, org: str, row: str) -> tuple[int, Any]:
        found = [item for item in repos(hub).ignores if item["id"] == row and item["user"] == request.user]
        if role(request, org) is None or not found:
            return 404, {"error": "not_found"}
        repos(hub).ignores.remove(found[0])
        return 200, {"id": row, "removed": True}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-ignores", ignores)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-ignores", ignore)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-ignores/(?P<row>[0-9a-f-]+)/remove", unignore)
