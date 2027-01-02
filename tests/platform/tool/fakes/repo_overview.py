"""The repository overview in the hub fake (ADR-1035 and ADR-1137 section 7; 03-api.md sections 4.19 and 4.20):

- `GET /v1/orgs/{org}/repo-watches` (members, else `404`): the active entries (`repos(hub).watches`) of the workgroups
  the caller reads, with `max`.
- `POST /v1/orgs/{org}/repo-watches` (admins, else `403`; an ID that exists `409 id_conflict`): a new entry as the
  client sealed it.
- `POST /v1/orgs/{org}/repo-watches/{id}/remove` (admins): ends an active entry (`404` otherwise).
- `GET /v1/orgs/{org}/pulls/summary` (members; no query but `evidence=all`): the answer the test stored for the org
  (`repos(hub).summaries`), else the empty one.
- `GET /v1/orgs/{org}/pulls?repo&state&class&author&task&release&ignored&after` (members; another parameter
  `400 request_invalid`): the stored pull requests (`repos(hub).pulls`, full rows of `pulls.response.json`) filtered as
  the hub filters them, by ID, at most `repos(hub).page` with `more` and `next`.
- `GET /v1/orgs/{org}/pulls/changes?since|after` (members): the stored changes (`repos(hub).changes`) after the time
  `since` or after the change `after`, oldest first, at most `repos(hub).page` with `more` and `next`.
- `GET /v1/orgs/{org}/pulls/ignores` (members): the caller's rows (`repos(hub).ignores`).
- `POST /v1/orgs/{org}/pulls/ignores` (members; a pull request the fake does not keep in `repos(hub).core` `404`): a new
  row, or the caller's row of that pull request with `added` false.
- `POST /v1/orgs/{org}/pulls/ignores/{id}/remove` (members): ends the caller's own row (`404` otherwise).
- `GET /v1/orgs/{org}/merge-rules` (members): the rules of when the hub merges (`repos(hub).rules`) and the
  repositories one may name (`repos(hub).listed`; ADR-1153, amendment of 2026-12-26).
- `PUT /v1/orgs/{org}/merge-rules` (admins, else `403`): one whole rule; `staging`, a value the base does not take
  (`release_gate` is for `main` alone, `review1` for every other), `admins` with another value than `review1`, the
  repair of ignored test runs for `main`, a repository that is not listed and a new rule beyond `RULES_MAX` are
  `400 params_invalid`, whose pointer `repos(hub).refused` keeps. As in the hub
  (`agent_hub.automerge.mergerules`), the default without a stored rule and an unchanged rule write nothing.
- `GET /v1/orgs/{org}/release-branches` (members) and `PUT` (admins, else `403`): the release branches
  (`repos(hub).releases`; ADR-3800, amendment of 2026-12-29), stored in lower case and by name; a name that stands
  there twice is `400 params_invalid`.
- `GET /v1/orgs/{org}/merge-owners` (members): the persons whose pull requests the hub merges at once
  (`repos(hub).owners`; ADR-695, addendum of 2026-12-28).
- `PUT /v1/orgs/{org}/merge-owners` (admins, else `403`): one person on or off; a person `repos(hub).admins` does not
  name is `400 params_invalid` at `/person_id` when named on, a new person past `OWNERS_MAX` at the empty pointer. As
  in the hub (`agent_hub.automerge.owners`), an unchanged save writes nothing, the answer names the current persons
  first and the newest save before older ones, and a row counts only while its person is an admin.
- `PUT /v1/orgs/{org}/repair-owner` (admins, else `403`): the caller, or nobody with `wg_id` null, owns the repair tasks
  of a repository of `repos(hub).listed`, every other one `404` (ADR-4983); the answer is kept in
  `repos(hub).repair_owners`.
- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` (members) and `PUT` (admins, else `403`): the release
  of one pull request (`repos(hub).released`; ADR-1153, amendment of 2026-12-30). One the test did not name in
  `repos(hub).releasable` is `404 not_found` to read and `409 conflict` with the reason `not_core` to release; a reason
  the test stored there refuses the release.
- `GET /v1/tasks/{task}/merge-release` and `PUT` (admins of the task's organization, else `403`): the release of one
  task (`repos(hub).released`), which counts for no pull request of the fake.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request

COUNTS = ("open", "draft", "conflict", "red", "merge_ready", "superseded", "release", "open_issues")
PULL_QUERY = {"repo", "state", "class", "mergeable", "merge_ready", "release", "author", "task", "ignored", "after"}
RULES_MAX = 100
"""The most merge rules an organization stores (`agent_hub.automerge.mergerules.RULES_MAX`)."""
OWNERS_MAX = 100
"""The most merge owners an organization stores and one answer holds (`agent_hub.automerge.owners.OWNERS_MAX`)."""


@dataclass
class Repos:
    watches: list[Json] = field(default_factory=list)
    summaries: dict[str, Json] = field(default_factory=dict)
    """org -> the answer of `GET /v1/orgs/{org}/pulls/summary`."""
    pulls: list[Json] = field(default_factory=list)
    """The core pull requests as `GET /v1/orgs/{org}/pulls` answers them (ADR-1137 section 7)."""
    changes: list[Json] = field(default_factory=list)
    """The change feed as `GET /v1/orgs/{org}/pulls/changes` answers it."""
    page: int = 1000
    """Rows in one answer of the list and the feed (the hub's 1000)."""
    core: list[Json] = field(default_factory=list)
    """The core pull requests the hub keeps (ADR-1137): {id, repo, alias, number, title, state}."""
    ignores: list[Json] = field(default_factory=list)
    """The active rows of the ignore list: {id, org, user, pull_id, repo, alias, number, title, state, created_at}."""
    listed: list[str] = field(default_factory=list)
    """The repositories a merge rule may name, in lower case."""
    releases: Json = field(
        default_factory=lambda: {
            "branches": ["main", "master", "staging"],
            "set_by": None,
            "set_at": "2026-12-29T12:00:00.000Z",
        }
    )
    """The release branches as `GET /v1/orgs/{org}/release-branches` answers them."""
    rules: list[Json] = field(default_factory=list)
    """The merge rules as `GET /v1/orgs/{org}/merge-rules` answers them."""
    refused: list[str] = field(default_factory=list)
    """The pointer of every merge rule refused with `400`, in order: the tool prints the refusal without it."""
    owners: dict[str, list[Json]] = field(default_factory=dict)
    """org -> the stored rows of its merge owners, each `{person_id, merges, counts, set_by, set_at}`; the answer of
    `GET /v1/orgs/{org}/merge-owners` orders them and asks `counts` anew (`_install_merge_owners`)."""
    saves: list[str] = field(default_factory=list)
    """The person of every save that changed a row, in order: each later save has a later `set_at`."""
    admins: dict[str, list[str]] = field(default_factory=dict)
    """org -> the persons the fake takes as its admins for a merge owner."""
    repair_owners: list[Json] = field(default_factory=list)
    """Each answer of `PUT /v1/orgs/{org}/repair-owner`, in order."""
    releasable: dict[str, str | None] = field(default_factory=dict)
    """`owner/name#number` in lower case -> why the hub refuses its release, None for one an admin may release."""
    released: dict[str, Json] = field(default_factory=dict)
    """The stored release of a pull request (`owner/name#number`) or a task (its ID), as `{merge_after, set_by,
    set_at}`."""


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

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", listing)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", add)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches/(?P<watch>[0-9a-f-]+)/remove", remove)
    _install_pulls(hub, role)
    _install_ignores(hub, role)
    _install_merge_rules(hub, role)
    _install_merge_owners(hub, role)
    _install_release_branches(hub, role)
    _install_repair_owner(hub, role)
    _install_merge_releases(hub, role)


def _install_repair_owner(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The route of the owner of the repair tasks (module docstring)."""

    def put(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        if body["repo"].lower() not in repos(hub).listed:
            return 404, {"error": "not_found"}
        owner = None if body["wg_id"] is None else request.user
        repos(hub).repair_owners.append({"repo": body["repo"], "owner_id": owner, "wg_id": body["wg_id"]})
        return 200, repos(hub).repair_owners[-1]

    hub.add_route("PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/repair-owner", put)


def _install_merge_releases(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The routes of the release of a pull request or a task (module docstring)."""
    unset: Json = {"merge_after": "inherit", "set_by": None, "set_at": None}

    def store(key: str, wanted: str, user: str | None) -> None:
        if wanted != repos(hub).released.get(key, unset)["merge_after"]:
            at = "2026-12-30T12:00:00.000Z"
            repos(hub).released[key] = {"merge_after": wanted, "set_by": user, "set_at": at}

    def of_pull(request: Request, body: Any, org: str, **pull: str) -> tuple[int, Any]:
        repo, number = f"{pull['owner']}/{pull['name']}".lower(), int(pull["number"])
        key, held = f"{repo}#{number}", role(request, org)
        if held is None or (request.method == "GET" and key not in repos(hub).releasable):
            return 404, {"error": "not_found"}
        if request.method == "PUT":
            if held != "admin":
                return 403, {"error": "forbidden"}
            refused = repos(hub).releasable.get(key, "not_core")
            if refused is not None and body["merge_after"] == "review1":
                return 409, {"error": "conflict", "detail": {"reason": refused}}
            store(key, body["merge_after"], request.user)
        own = repos(hub).released.get(key, unset)
        level = "pull" if own["merge_after"] == "review1" else None
        more = {"task": None, "level": level, "releasable": repos(hub).releasable.get(key) is None}
        return 200, {"repo": repo, "number": number, "base": "develop", **own, **more}

    def of_task(request: Request, body: Any, task: str) -> tuple[int, Any]:
        row = hub.tasks.get(task)
        held = None if row is None else role(request, row["task"]["org_id"])
        if held is None:
            return 404, {"error": "not_found"}
        if request.method == "PUT":
            if held != "admin":
                return 403, {"error": "forbidden"}
            store(task, body["merge_after"], request.user)
        return 200, {"task_id": task, **repos(hub).released.get(task, unset)}

    pull = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+)/(?P<number>[0-9]+)"
    for method in ("GET", "PUT"):
        hub.add_route(method, pull + "/merge-release", of_pull)
        hub.add_route(method, r"/v1/tasks/(?P<task>[0-9a-f-]+)/merge-release", of_task)


def _install_release_branches(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The routes of the release branches (module docstring)."""

    def show(request: Request, body: Any, org: str) -> tuple[int, Any]:
        return (404, {"error": "not_found"}) if role(request, org) is None else (200, repos(hub).releases)

    def put(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        names = [name.lower() for name in body["branches"]]
        twice = next((index for index, name in enumerate(names) if name in names[:index]), None)
        if twice is not None:
            return 400, {"error": "params_invalid", "detail": {"pointers": [f"/branches/{twice}"]}}
        if sorted(names) != repos(hub).releases["branches"]:
            at = "2026-12-29T13:00:00.000Z"
            repos(hub).releases = {"branches": sorted(names), "set_by": request.user, "set_at": at}
        return 200, repos(hub).releases

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/release-branches", show)
    hub.add_route("PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/release-branches", put)


def _install_merge_owners(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The routes of the merge owners (module docstring), answered as the hub's statement `owners._LIST` and its save
    `owners.put` answer them, each organization with its own rows, admins and bound: the current persons first, then the
    newest save, then the person's ID; a row counts while it is current and its person an admin (`repos(hub).admins`),
    asked at every answer, not at the save; a new row past `OWNERS_MAX` is `400 params_invalid` at the empty pointer."""

    def answer(org: str) -> Json:
        rows = repos(hub).owners.get(org, [])
        if not (isinstance(rows, list) and all(isinstance(item, dict) for item in rows)):
            return {"owners": rows, "total": len(rows)}  # an answer outside the contract, as a test stores it
        ordered = sorted(rows, key=lambda item: str(item["person_id"]))
        ordered = sorted(ordered, key=lambda item: str(item["set_at"]), reverse=True)
        ordered = sorted(ordered, key=lambda item: not item["merges"])
        admins = repos(hub).admins.get(org, [])
        shown = [{**item, "counts": bool(item["merges"]) and item["person_id"] in admins} for item in ordered]
        return {"owners": shown[:OWNERS_MAX], "total": len(rows)}

    def owners(request: Request, body: Any, org: str) -> tuple[int, Any]:
        return (404, {"error": "not_found"}) if role(request, org) is None else (200, answer(org))

    def put(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        person, merges = body["person_id"], body["merges"]
        if merges and person not in repos(hub).admins.get(org, []):
            return 400, {"error": "params_invalid", "detail": {"pointers": ["/person_id"]}}
        rows = repos(hub).owners.get(org, [])
        stored = next((item for item in rows if item["person_id"] == person), None)
        if stored is None and merges and len(rows) >= OWNERS_MAX:
            return 400, {"error": "params_invalid", "detail": {"pointers": [""]}}
        if (stored is None and merges) or (stored is not None and stored["merges"] != merges):
            others = [item for item in rows if item is not stored]
            saved = {
                "person_id": person,
                "merges": merges,
                "counts": merges,
                "set_by": request.user,
                "set_at": f"2026-12-28T12:{len(repos(hub).saves) // 60:02d}:{len(repos(hub).saves) % 60:02d}.000Z",
            }
            repos(hub).saves.append(person)
            repos(hub).owners[org] = [*others, saved]
        return 200, answer(org)

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/merge-owners", owners)
    hub.add_route("PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/merge-owners", put)


def _install_merge_rules(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The routes of when the hub merges (module docstring)."""

    def answer() -> Json:
        return {"rules": repos(hub).rules, "total": len(repos(hub).rules), "repos": repos(hub).listed}

    def rules(request: Request, body: Any, org: str) -> tuple[int, Any]:
        return (404, {"error": "not_found"}) if role(request, org) is None else (200, answer())

    def refuse(pointer: str) -> tuple[int, Any]:
        repos(hub).refused.append(pointer)
        return 400, {"error": "params_invalid", "detail": {"pointers": [pointer]}}

    def put(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) != "admin":
            return 403, {"error": "forbidden"}
        rule = {**body, "repo": body["repo"].lower()}
        taken = ("both", "release_gate") if rule["base"] == "main" else ("review1", "both")
        released = rule["base"] != "main" and rule["base"].lower() in ("staging", "main")
        for pointer, refused in (
            ("/base", released or rule["merge_after"] not in taken),
            ("/pulls", rule["merge_after"] != "review1" and rule["pulls"] != "all"),
            ("/repair_ignores", rule["base"] == "main" and rule.get("repair_ignores") is True),
            ("/verified_rows", rule["base"] == "main" and rule.get("verified_rows") is True),
            ("/database_notice", rule["base"] == "main" and rule.get("database_notice") is True),
            ("/merge_result", rule["base"] == "main" and rule.get("merge_result") is True),
            ("/repo", rule["repo"] not in repos(hub).listed),
        ):
            if refused:
                return refuse(pointer)
        key = (rule["repo"], rule["base"])
        stored = next((item for item in repos(hub).rules if (item["repo"], item["base"]) == key), None)
        flags = dict.fromkeys(("repair_ignores", "verified_rows", "database_notice", "merge_result"), False)
        before = {"merge_after": "both", "pulls": "all", **flags} if stored is None else stored
        rule = {**{name: before[name] for name in flags}, **rule}
        if any(rule[name] != before[name] for name in ("merge_after", "pulls", *flags)):
            if stored is None and len(repos(hub).rules) >= RULES_MAX:
                return refuse("")
            others = [item for item in repos(hub).rules if item is not stored]
            saved = {**rule, "set_by": request.user, "set_at": "2026-12-26T12:00:00.000Z"}
            repos(hub).rules = sorted([*others, saved], key=lambda item: (item["repo"], item["base"]))
        return 200, answer()

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/merge-rules", rules)
    hub.add_route("PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/merge-rules", put)


def _install_pulls(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The reads of the core pull requests (module docstring)."""

    def summary(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        if request.query not in ({}, {"evidence": "all"}):
            return 400, {"error": "request_invalid"}
        empty = {"repos": [], "totals": dict.fromkeys(COUNTS, 0), "blocked": 0, "ignored": 0}
        return 200, repos(hub).summaries.get(org, empty)

    def pulls(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        query = request.query
        if set(query) - PULL_QUERY:
            return 400, {"error": "request_invalid"}
        release = query.get("release") == "1" or query.get("class") == "release"

        def kept(item: Json) -> bool:
            # as the hub (`agent_hub.pulls.read.pulls`): open, release or not, the caller's ignore list, the filters
            return (
                item["state"] == query.get("state", "open")
                and item["release"] is release
                and item["ignored"] is (query.get("ignored") == "1")
                and str(query.get("repo", item["repo"])).lower() in (item["repo"], item["alias"])
                and query.get("class", item["class"]) == item["class"]
                and query.get("author", item["author"]) == item["author"]
                and (query.get("task") != "none" or item["task"] is None)
                and item["id"] > query.get("after", "")
            )

        found = sorted((item for item in repos(hub).pulls if kept(item)), key=lambda item: str(item["id"]))
        page = found[: repos(hub).page]
        more = len(found) > len(page)
        return 200, {"pulls": page, "more": more, "next": page[-1]["id"] if more else None}

    def changes(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        query = request.query
        if set(query) - {"since", "after", "ignored"} or ("since" in query and "after" in query):
            return 400, {"error": "request_invalid"}
        ordered = sorted(repos(hub).changes, key=lambda item: (item["at"], item["id"]))
        if "after" in query:
            known = [index for index, item in enumerate(ordered) if item["id"] == query["after"]]
            if not known:
                return 400, {"error": "request_invalid"}
            found = ordered[known[0] + 1 :]
        else:
            found = [item for item in ordered if item["at"] > query.get("since", "")]
        page = found[: repos(hub).page]
        more = len(found) > len(page)
        return 200, {"changes": page, "more": more, "next": page[-1]["id"] if more else None}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/summary", summary)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/changes", changes)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls", pulls)


def _install_ignores(hub: HubFake, role: Callable[[Request, str], str | None]) -> None:
    """The routes of the ignore list (module docstring)."""

    def ignores(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        rows = [
            {name: value for name, value in item.items() if name not in ("org", "user")}
            for item in repos(hub).ignores
            if item["org"] == org and item["user"] == request.user
        ]
        return 200, {"ignores": rows, "max": 500}

    def ignore(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if role(request, org) is None:
            return 404, {"error": "not_found"}
        name = body["repo"].lower()
        pull = next(
            (
                item
                for item in repos(hub).core
                if name in (item["repo"], item["alias"]) and item["number"] == body["number"]
            ),
            None,
        )
        if pull is None:
            return 404, {"error": "not_found"}
        for item in repos(hub).ignores:
            if (item["user"], item["pull_id"]) == (request.user, pull["id"]):
                return 200, {"id": item["id"], "pull_id": pull["id"], "added": False}
        row = {
            "id": f"01a273ee-0000-7000-8000-{len(repos(hub).ignores) + 1:012d}",
            "org": org,
            "user": request.user,
            "pull_id": pull["id"],
            **{key: pull[key] for key in ("repo", "alias", "number", "title", "state")},
            "created_at": "2026-12-14T12:00:00.000Z",
        }
        repos(hub).ignores.append(row)
        return 200, {"id": row["id"], "pull_id": pull["id"], "added": True}

    def unignore(request: Request, body: Any, org: str, row: str) -> tuple[int, Any]:
        found = [item for item in repos(hub).ignores if item["id"] == row and item["user"] == request.user]
        if role(request, org) is None or not found:
            return 404, {"error": "not_found"}
        repos(hub).ignores.remove(found[0])
        return 200, {"id": row, "pull_id": found[0]["pull_id"], "removed": True}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/ignores", ignores)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/ignores", ignore)
    hub.add_route("POST", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/ignores/(?P<row>[0-9a-f-]+)/remove", unignore)
