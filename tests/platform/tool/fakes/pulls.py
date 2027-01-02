"""The pull-request index of the hub fake as the hub runs it (KOR-48, ADR-084 section 1, 03-api.md section 4.4,
`contracts/changes/KOR-48.md`):

- `GET /v1/workgroups/{wg}/pr-links?task&cursor&limit&state` (`wg:read`; `limit` 1-200, default 100, else `400`;
  `state=open` only the rows without an outcome and without a kept `merged` or `closed`, PR-LIST-OPEN, refused like an
  older hub with `Index.older_list`): the rows
  `{epoch, tag, sealed, task_id, session_id, linked_by, created_at, outcome, outcome_at, watch, untold?}` newest
  first (`watch`: the merge state the platform keeps, ADR-608, set by a test on the row; `untold`: why no session was
  told past the bound, set by a test), `next_cursor` an opaque position;
- `POST /v1/workgroups/{wg}/pr-links {epoch, tag, sealed, task_id}` (`wg:write`, `403 forbidden` otherwise; the task
  in that workgroup, `404`; the current epoch only, `400 epoch_stale`): `201 {created: true, link}`, a tag linked
  under that epoch already `200 {created: false, link}`;
- `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` (`wg:write`): a person's link `{deleted: true}`, a device's
  `409 state_conflict`, none `404`;
- `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` (`wg:read`): the row of the list without `epoch` and `tag`, none
  `404`;
- `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` (`wg:read`, ADR-650): `{link, involved, truncated, tasks,
  tasks_truncated}` - the link (with its `watch`, as the hub) or null, the rows oldest first, the named tasks with
  the sessions of `Index.sessions`;
  neither link nor row: the empty form;
- `POST /v1/workgroups/{wg}/pr-involvement {id, epoch, tag, sealed, task_id, role}` (`wg:write`; the task in that
  workgroup, `400` at `/task_id`; the current epoch, `400 epoch_stale`): `201 {created: true, involvement}`.

- `GET /v1/me/pr-involvement?at=<wg>.<epoch>.<tag>` (ADR-930, repeated `at`, 1-200, `400` at `/at` otherwise):
  `{places, tasks, unread}` - the answer of the workgroup route for every named tag a link or row names in a workgroup
  the caller reads, each named task with its number, state, owner, person (`Index.agent_owners` makes an owner an
  agent of a person) and its newest stored `task.meta` event, and the named workgroups the caller does not read.

The auto-fix routes of ADR-1088 (`install_auto_fix`) exist only while the fake's `features` name
`auto_fix_conflicts` on; they name a pull request by repository and number (`keep_pull`), and a link row carries
nothing of it.

With `Index.older` all three involvement routes answer `404` like a hub before ADR-650, with `Index.older_who` only the
last one (a hub before ADR-930).

`device_link` seeds what a runner registers after `github.create_pull_request` (sealed under the workgroup's key with
`origin = device:<session>`, or without `sealed` like an older runner).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request, User, now_ms_text
from . import repo_overview

ROW_KEYS = ("epoch", "tag", "sealed", "task_id", "session_id", "linked_by", "created_at", "outcome", "outcome_at")
OPEN = {"outcome": None, "outcome_at": None}
"""A link nothing was reported for (a person's link always)."""
INVOLVED_KEYS = ("id", "task_id", "session_id", "user_id", "role", "sealed", "at")


@dataclass
class Index:
    rows: list[Json] = field(default_factory=list)
    """Every link with its `wg`, oldest first."""
    involved: list[Json] = field(default_factory=list)
    """Every involvement row (ADR-650) with its `wg`, `epoch` and `tag`."""
    sessions: dict[str, list[Json]] = field(default_factory=dict)
    """The sessions the hub names for a task in an involvement answer."""
    older: bool = False
    """A hub before ADR-650: the involvement routes answer `404 not_found`."""
    releases: dict[str, Json] = field(default_factory=dict)
    """The auto-merge switch of a workgroup (ADR-695, `hub.auto_merge_release`): `{enabled, identity_id, set_by,
    set_at}`; absent: no row."""
    older_who: bool = False
    """A hub before ADR-930: `GET /v1/me/pr-involvement` answers `404 not_found`."""
    agent_owners: dict[str, str] = field(default_factory=dict)
    """Owners that are agents of a person (`hub.agent`): agent ID -> the person's user ID."""
    who_calls: int = 0
    """How often `GET /v1/me/pr-involvement` was asked."""
    who_edit: Callable[[Json], Json] | None = None
    """Changes the answer of `GET /v1/me/pr-involvement` (a hub that answers other forms)."""
    older_titles: bool = False
    """A hub before PR-LIST-OPEN: the list answers no `titles`."""
    older_responsible: bool = False
    """A hub before PR-LIST-OPEN: the task rows of `GET /v1/me/pr-involvement` carry no `assignee_id` and `opened`."""
    older_person: bool = False
    """A hub before PR-STALE-BY-PERSON, or one with its feature off: the answer to a link's person set by hand carries
    no `person_id`."""
    older_list: bool = False
    """A hub before PR-LIST-OPEN: the list refuses the query parameter `state` (`400 request_invalid`)."""
    older_states: bool = False
    """A hub before PULLS-LINK-STATES: the list refuses `state=unknown` with its pointer."""
    list_queries: list[Json] = field(default_factory=list)
    """The query of every answered list read, in order."""
    pulls: dict[str, Json] = field(default_factory=dict)
    """The pull requests of the hub's central state (ADR-1088 I-1) by `owner/name#n` in lower case: `{key, org, wg,
    auto_fix}` (`keep_pull`)."""
    fix_reads: list[list[str]] = field(default_factory=list)
    """The `pull` parameters of every answered auto-fix read, in order."""
    core: dict[str, list[Json]] = field(default_factory=dict)
    """The core repositories the hub keeps per organization (ADR-1137, `keep_core`): the repository entries of
    `GET /v1/orgs/{org}/pulls/summary` as the hub answers them."""
    core_pulls: dict[tuple[str, str, int], Json] = field(default_factory=dict)
    """The hub's rows of the core pull requests by `(org, owner/name in lower case, number)` (`core_pull`)."""
    core_ignored: set[tuple[str, str, int]] = field(default_factory=set)
    """Rows the caller ignores: the list leaves them out, the single read answers them (ADR-1035 amendment 1)."""
    covered: dict[str, list[Json]] = field(default_factory=dict)
    """The covered, non-core repositories per organization (`keep_covered`), as `repos` of the states route."""
    outside: dict[str, Json] = field(default_factory=dict)
    """What the states route says per organization of the repositories outside its rows (`unreadable_total`,
    `unreadable`, `pending_total`, `pending`); absent: `NOTHING_OUTSIDE`."""
    covered_pulls: dict[tuple[str, str, int], Json] = field(default_factory=dict)
    """Their stored rows by `(org, owner/name in lower case, number)` (`covered_pull`)."""
    older_covered: bool = False
    """A hub before the covered repositories: `GET /v1/orgs/{org}/pulls/states` answers `404 not_found`."""
    states_page: int = 100
    """The page size of `GET /v1/orgs/{org}/pulls/states`."""
    core_page: int = 1000
    """The page size of `GET /v1/orgs/{org}/pulls` (`agent_hub.pulls.read.PULLS_MAX`)."""
    core_reads: list[str] = field(default_factory=list)
    """`summary`, `list`, `pull` or `states` of every answered core read, in order."""


def index(hub: HubFake) -> Index:
    found = getattr(hub, "kor48_pr_index", None)
    if found is None:
        found = Index()
        setattr(hub, "kor48_pr_index", found)  # noqa: B010
    return cast(Index, found)


def device_link(
    hub: HubFake,
    user: User,
    task: str,
    repo: str,
    number: int,
    *,
    sealed: bool = True,
    session: str | None = None,
    adopted: bool = False,
    outcome: str | None = None,
    outcome_at: str | None = None,
) -> Json:
    """A link the device of the task registered under the workgroup's current epoch (`user` holds the key); `adopted`:
    its session found the pull request open already (CI-02); `outcome`/`outcome_at`: what the device reported became
    of it (PR-LINKS)."""
    row = hub.tasks[task]["task"]
    wg, org = row["wg_id"], row["org_id"]
    epoch = hub.orgs[org].log.state.epoch(WG, wg)
    key = hub.org_key(org, user, WG, wg)
    session = session or uuid7()
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), repo, number)
    body = crypto.seal_pr_link(
        crypto.pr_link_body_key(key),
        wg_id=wg,
        epoch=epoch,
        tag=tag,
        task_id=task,
        origin=f"device:{session}",
        repo=repo,
        number=number,
        adopted=adopted,
    )
    link = {
        "wg": wg,
        "epoch": epoch,
        "tag": tag,
        "sealed": body if sealed else None,
        "task_id": task,
        "session_id": session,
        "linked_by": None,
        "created_at": now_ms_text(),
        "outcome": outcome,
        "outcome_at": outcome_at,
    }
    index(hub).rows.append(link)
    return link


def device_involvement(
    hub: HubFake, user: User, task: str, pull: tuple[str, int], role: str, *, session: str, at: str
) -> Json:
    """A row a runner registered for a succeeded operation of `session` (ADR-650), sealed like its link."""
    row = hub.tasks[task]["task"]
    wg, org = row["wg_id"], row["org_id"]
    epoch = hub.orgs[org].log.state.epoch(WG, wg)
    key = hub.org_key(org, user, WG, wg)
    repo, number = pull
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), repo, number)
    body = crypto.seal_pr_link(
        crypto.pr_link_body_key(key),
        wg_id=wg,
        epoch=epoch,
        tag=tag,
        task_id=task,
        origin=f"device:{session}",
        repo=repo,
        number=number,
    )
    found = {
        "wg": wg,
        "epoch": epoch,
        "tag": tag,
        "id": uuid7(),
        "task_id": task,
        "session_id": session,
        "user_id": None,
        "role": role,
        "sealed": body,
        "at": at,
    }
    index(hub).involved.append(found)
    return found


def public(row: Json) -> Json:
    return {key: row[key] for key in ROW_KEYS}


def listed(row: Json) -> Json:
    """A row of the list, of the single read and the `link` of the involvement read: with `watch`, the merge state the
    platform keeps (ADR-608; null before a device reported one), `untold` once a test set it (ADR-608 amendment of
    2026-12-12: past the bound, with the hub's reason; absent like from a hub before it), and `auto_merge` once a test
    or the route below set one (ADR-695; absent like from a hub before it), and `obligation` once a test set it
    (ADR-1153: what the merge left open, as the hub serves it in all three reads; absent like from a hub before
    it). It carries nothing of auto-fix (ADR-1088: read by repository and number)."""
    merge = {"auto_merge": row["auto_merge"]} if "auto_merge" in row else {}
    untold = {"untold": row["untold"]} if "untold" in row else {}
    owed = {"obligation": row["obligation"]} if "obligation" in row else {}
    # the stored state once a test set it (PULLS-LINK-STATES; absent like from a hub before it)
    kept: Json = {key: row[key] for key in ("state", "state_reason", "age") if key in row}
    return {**public(row), "watch": row.get("watch"), **untold, **merge, **owed, **kept}


def selected(found: Index, query: dict[str, str], wg: str) -> list[Json] | tuple[int, Json]:
    """The rows of a list read newest first (`state=open`: the links the hub keeps as open, PR-LIST-OPEN;
    `state=unknown`: those a test gave that state, PULLS-LINK-STATES;
    `state=obligation`: the links whose merge obligation is open, ADR-1153 - as the hub, never a link without an
    outcome), or the refusal of a malformed query (`Index.older_list`: `state` is unknown, as to a hub before
    PR-LIST-OPEN)."""
    limit = int(query.get("limit", "100"))
    known = {"limit", "task", "cursor"} if found.older_list else {"limit", "task", "cursor", "state"}
    if not 1 <= limit <= 200 or set(query) - known:
        return 400, {"error": "request_invalid"}
    state = query.get("state")
    if state not in (None, "open", "obligation") and (state != "unknown" or found.older_states):
        return 400, {"error": "request_invalid", "detail": {"pointers": ["/state"]}}
    task = query.get("task")
    rows = [r for r in reversed(found.rows) if r["wg"] == wg and (task is None or r["task_id"] == task)]
    if state == "open":
        ended = ("merged", "closed")
        rows = [r for r in rows if r["outcome"] is None and (r.get("watch") or {}).get("state") not in ended]
        rows = [r for r in rows if r.get("state") != "unknown"]
    if state == "unknown":
        rows = [r for r in rows if r.get("state") == "unknown"]
    if state == "obligation":
        rows = [r for r in rows if (r.get("obligation") or {}).get("state") in ("review", "fix")]
    return rows


def newest_title(hub: HubFake, task_id: str) -> Json | None:
    """The task's newest `task.meta` event as the double stores it, None without one or for an unknown task."""
    task = hub.tasks.get(task_id)
    if task is None:
        return None
    row = task["task"]
    stored = [
        item
        for item in hub.events.get(row["wg_id"], [])
        if item["event"]["header"]["kind"] == "task.meta" and item["event"]["header"]["task"] == task_id
    ]
    return stored[-1] if stored else None


def sets_as_admin(hub: HubFake, request: Request, wg: str) -> bool:
    """An active admin of the workgroup's organization while the workgroup is not archived: the hub lets them set
    auto-merge and auto-fix without `wg:write` (`agent_hub.merging.grants.may_ask`)."""
    org = hub.org_of_wg(wg)
    member = None if org is None else hub._member(request, org)
    if member is None:
        return False
    state = member.log.state
    return bool(state.is_admin(cast(str, request.user)) and state.writable(wg))


def install(hub: HubFake) -> None:
    found = index(hub)

    def place(request: Request, wg: str, write: bool) -> tuple[int, Json] | None:
        org = hub.org_of_wg(wg)
        member = None if org is None else hub._member(request, org)
        if member is None or member.log.state.wg_access(cast(str, request.user), wg) is None:
            return 404, {"error": "not_found"}
        if write and not member.log.state.can_write_wg(cast(str, request.user), wg):
            return 403, {"error": "forbidden"}
        return None

    def find(wg: str, epoch: str, tag: str) -> Json | None:
        return next((r for r in found.rows if (r["wg"], str(r["epoch"]), r["tag"]) == (wg, epoch, tag)), None)

    def listing(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        refused = place(request, wg, False)
        if refused is not None:
            return refused
        rows = selected(found, request.query, wg)
        if isinstance(rows, tuple):
            return rows
        found.list_queries.append(dict(request.query))
        start, limit = int(request.query.get("cursor", "0")), int(request.query.get("limit", "100"))
        page = rows[start : start + limit]
        following = str(start + limit) if start + limit < len(rows) else None
        answer: Json = {"items": [listed(r) for r in page], "next_cursor": following}
        if not found.older_titles:  # PR-LIST-OPEN: the newest stored title event of each listed task
            answer["titles"] = {r["task_id"]: newest_title(hub, r["task_id"]) for r in page}
        return 200, answer

    def create(request: Request, body: Json, wg: str) -> tuple[int, Any]:
        refused = place(request, wg, True)
        if refused is not None:
            return refused
        if set(body) != {"epoch", "tag", "sealed", "task_id"}:
            return 400, {"error": "request_invalid"}
        task = hub.tasks.get(body["task_id"])
        if task is None or task["task"]["wg_id"] != wg:
            return 404, {"error": "not_found"}
        org = cast(str, hub.org_of_wg(wg))
        if body["epoch"] != hub.orgs[org].log.state.epoch(WG, wg):
            return 400, {"error": "epoch_stale"}
        known = find(wg, str(body["epoch"]), body["tag"])
        if known is not None:
            return 200, {"created": False, "link": public(known)}
        row = {"wg": wg, **body, "session_id": None, "linked_by": request.user, "created_at": now_ms_text(), **OPEN}
        found.rows.append(row)
        return 201, {"created": True, "link": public(row)}

    def delete(request: Request, body: Any, wg: str, epoch: str, tag: str) -> tuple[int, Any]:
        refused = place(request, wg, True)
        if refused is not None:
            return refused
        known = find(wg, epoch, tag)
        if known is None:
            return 404, {"error": "not_found"}
        if known["linked_by"] is None:
            return 409, {"error": "state_conflict"}
        found.rows.remove(known)
        return 200, {"deleted": True}

    def single(request: Request, body: Any, wg: str, epoch: str, tag: str) -> tuple[int, Any]:
        refused = place(request, wg, False)
        if refused is not None:
            return refused
        known = find(wg, epoch, tag)
        if known is None:
            return 404, {"error": "not_found"}
        return 200, {key: value for key, value in listed(known).items() if key not in ("epoch", "tag")}

    links = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-links"
    hub.add_route("GET", links, listing)
    hub.add_route("POST", links, create)
    hub.add_route("DELETE", links + r"/(?P<epoch>[0-9]+)/(?P<tag>[A-Za-z0-9_-]+)", delete)
    hub.add_route("GET", links + r"/(?P<epoch>[0-9]+)/(?P<tag>[A-Za-z0-9_-]+)", single)
    extras = (install_involvement, install_auto_merge, install_assignee, install_auto_fix, install_core, install_states)
    for extra in extras:
        extra(hub, place, find)


READ_AT = "2026-12-15T10:00:00.000Z"


def keep_core(
    hub: HubFake,
    org: str,
    repo: str,
    *,
    reader: str = "ok",
    reset_at: str | None = None,
    read_error: str | None = None,
) -> Json:
    """A core repository the hub keeps for `org` (ADR-1137) with the state of its reader (`ok` every 60 s, `throttled`
    until `reset_at`, `not_configured`) and its `read_error`, as an entry of the summary."""
    entry: Json = {
        "id": uuid7(),
        "repo": repo.lower(),
        "alias": None,
        "read_at": READ_AT,
        "read_error": read_error,
        "reader": {
            "state": reader,
            "reconcile_seconds": 60 if reader == "ok" else None,
            "reset_at": reset_at,
        },
        "counts": {},
    }
    index(hub).core.setdefault(org, []).append(entry)
    return entry


def core_pull(hub: HubFake, org: str, repo: str, number: int, **changes: Any) -> Json:
    """The hub's row of a core pull request (`agent_hub.pulls.read._pull`, the fields the tool reads and a few more):
    an open conflict whose merge state is current, changed by `changes`."""
    row: Json = {
        "id": uuid7(),
        "repo": repo.lower(),
        "alias": None,
        "number": number,
        "title": "Add the login",
        "author": "octo-user",
        "draft": False,
        "labels": [],
        "state": "open",
        "base": "develop",
        "head": "feature/login",
        "head_sha": "a" * 40,
        "mergeable": "conflict",
        "mergeable_current": True,
        "ci": "success",
        "class": "conflict",
        "read_at": READ_AT,
        "written_by": "read",
    } | changes
    index(hub).core_pulls[(org, repo.lower(), number)] = row
    return row


STATE_KEYS = frozenset(
    {
        "id",
        "repo",
        "number",
        "title",
        "author",
        "state",
        "draft",
        "base",
        "head",
        "head_sha",
        "mergeable",
        "mergeable_current",
        "ci",
        "review1",
        "review2",
        "read_at",
        "task",
        "task_hidden",
        "display_only",
    }
)
"""The keys of a pull request of the states route (contracts/api/pulls-states.response.json)."""


NOTHING_OUTSIDE: Json = {"unreadable_total": 0, "unreadable": None, "pending_total": 0, "pending": None}
"""The answer to a member of an organization whose every repository the hub reads."""


def keep_covered(hub: HubFake, org: str, repo: str, *, reader: str = "ok", read_error: str | None = None) -> Json:
    """A covered repository of `org`: no core one, of a GitHub owner whose webhook reaches the hub."""
    entry: Json = {
        "repo": repo.lower(),
        "display_only": True,
        "reader": reader,
        "read_error": read_error,
        "read_at": READ_AT,
    }
    index(hub).covered.setdefault(org, []).append(entry)
    return entry


def covered_pull(hub: HubFake, org: str, repo: str, number: int, **changes: Any) -> Json:
    """The hub's stored row of a pull request of a covered repository, an open conflict without a task, changed by
    `changes`."""
    row = core_pull(hub, org, repo, number, **changes)
    del index(hub).core_pulls[(org, repo.lower(), number)]
    index(hub).covered_pulls[(org, repo.lower(), number)] = row
    return row


UNANSWERED: Json = {
    **{"base": "unknown", "head": "unknown", "read_at": None},
    **{"mergeable": None, "mergeable_current": False},
}
"""What the hub answers of a covered pull request it does not know to be open, whatever it stored before
(`agent_hub.pulls.states`): `covered_pull(..., **UNANSWERED)`."""


def install_states(
    hub: HubFake,
    _place: Callable[[Request, str, bool], tuple[int, Json] | None],
    _find: Callable[[str, str, str], Json | None],
) -> None:
    """`GET /v1/orgs/{org}/pulls/states?after=` for a member of the organization (`404 not_found` otherwise, and with
    `Index.older_covered`): `{pulls, repos, next, more}`, the open rows of the core and covered repositories,
    `Index.states_page` per page, each with the keys of `STATE_KEYS`, `display_only` true for a covered one; `repos` on
    the first page alone, as what `Index.outside` holds (null on every later one)
    (contracts/api/pulls-states.response.json)."""
    found = index(hub)
    review = {"result": None, "on_head": False}

    def states(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if found.older_covered or hub._member(request, org) is None:
            return 404, {"error": "not_found"}
        if not set(request.query) <= {"after"}:
            return 400, {"error": "request_invalid"}
        found.core_reads.append("states")
        absent: Json = {"task": None, "task_hidden": False, "review1": review, "review2": review}
        rows: list[Json] = [
            {key: value for key, value in (absent | row | {"display_only": only}).items() if key in STATE_KEYS}
            for stored, only in ((found.core_pulls, False), (found.covered_pulls, True))
            for key, row in sorted(stored.items(), key=lambda item: item[0])
            if key[0] == org and row["state"] == "open"
        ]
        after = request.query.get("after")
        start = 0 if after is None else [row["id"] for row in rows].index(after) + 1
        page = rows[start : start + found.states_page]
        more = len(rows) > start + found.states_page
        repos = [
            {
                "repo": r["repo"],
                "display_only": False,
                "reader": r["reader"]["state"],
                "read_error": r["read_error"],
                "read_at": r["read_at"],
            }
            for r in found.core.get(org, [])
            if isinstance(r["reader"], dict)
        ]
        repos = [] if after is not None else [*repos, *found.covered.get(org, [])]
        outside = found.outside.get(org, NOTHING_OUTSIDE) if after is None else dict.fromkeys(NOTHING_OUTSIDE)
        following = page[-1]["id"] if more else None
        return 200, {"pulls": page, "repos": repos, **outside, "more": more, "next": following}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/states", states)


def install_core(
    hub: HubFake,
    _place: Callable[[Request, str, bool], tuple[int, Json] | None],
    _find: Callable[[str, str, str], Json | None],
) -> None:
    """The read routes of the core repositories' pull requests (ADR-1137 section 7, `agent_hub.pulls.routes`) as far as
    the tool reads them, for a member of the organization (`404 not_found` otherwise, as the hub):

    - `GET /v1/orgs/{org}/pulls/summary`: `{repos, totals, blocked, ignored}` with the repositories of `Index.core`;
    - `GET /v1/orgs/{org}/pulls?repo&state&after`: the rows of that repository and state, without those the caller
      ignores, newest number first, `Index.core_page` per page, `next` the ID of the last one while `more`;
    - `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`: the row with its `checks`, `reviews` and `ignored`, else
      `404 not_found`.

    The repository overview's fake (`fakes/repo_overview.py`) serves the same summary and list routes from its own
    store; an organization the overview's store holds and this index does not (`keep_core`, `core_pull`) is answered
    by that fake, as before these routes, so each test reads the store it seeded."""
    found = index(hub)

    def member(request: Request, org: str) -> bool:
        return hub._member(request, org) is not None

    def overview(method: str, pattern: str, own: Callable[..., tuple[int, Any]], org: str) -> Callable[..., Any] | None:
        """The overview fake's handler of the same route while only its store holds `org`, else None."""
        if org in found.core or any(key[0] == org for key in found.core_pulls):
            return None
        if org not in repo_overview.repos(hub).summaries:
            return None
        return next((h for m, p, h in hub.routes if (m, p) == (method, pattern) and h is not own), None)

    def summary(request: Request, body: Any, org: str) -> tuple[int, Any]:
        other = overview("GET", orgs + "/summary", summary, org)
        if other is not None:
            return cast(tuple[int, Any], other(request, body, org=org))
        if not member(request, org):
            return 404, {"error": "not_found"}
        found.core_reads.append("summary")
        return 200, {"repos": found.core.get(org, []), "totals": {}, "blocked": 0, "ignored": 0}

    def listing(request: Request, body: Any, org: str) -> tuple[int, Any]:
        other = overview("GET", orgs, listing, org)
        if other is not None:
            return cast(tuple[int, Any], other(request, body, org=org))
        if not member(request, org):
            return 404, {"error": "not_found"}
        if not set(request.query) <= {"repo", "state", "after"}:
            return 400, {"error": "request_invalid"}
        found.core_reads.append("list")
        repo, state = request.query.get("repo"), request.query.get("state", "open")
        rows = sorted(
            (
                row
                for key, row in found.core_pulls.items()
                if key[0] == org and key[1] == repo and row["state"] == state and key not in found.core_ignored
            ),
            key=lambda row: -int(row["number"]),
        )
        after = request.query.get("after")
        if after is not None:
            ids = [row["id"] for row in rows]
            if after not in ids:
                return 400, {"error": "request_invalid", "detail": {"pointers": ["/after"]}}
            rows = rows[ids.index(after) + 1 :]
        page = rows[: found.core_page]
        more = len(rows) > found.core_page
        return 200, {"pulls": page, "more": more, "next": page[-1]["id"] if more else None}

    def single(request: Request, body: Any, org: str, **pull: str) -> tuple[int, Any]:
        key = (org, f"{pull['owner']}/{pull['name']}".lower(), int(pull["number"]))
        if not member(request, org) or key not in found.core_pulls:
            return 404, {"error": "not_found"}
        found.core_reads.append("pull")
        return 200, {**found.core_pulls[key], "checks": [], "reviews": [], "ignored": key in found.core_ignored}

    orgs = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls"
    hub.add_route("GET", orgs + "/summary", summary)
    hub.add_route("GET", orgs, listing)
    hub.add_route("GET", orgs + r"/(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+)/(?P<number>[0-9]+)", single)


def install_auto_fix(
    hub: HubFake,
    place: Callable[[Request, str, bool], tuple[int, Json] | None],
    _find: Callable[[str, str, str], Json | None],
) -> None:
    """The routes of ADR-1088 sections 7 and 10, served only while `features.auto_fix_conflicts` of `GET /v1/config` is
    on (else `404 not_found`, as a hub without the routes), naming a pull request by repository and number:

    - `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<n>` (a member of the org, `pull` 1 to 50 times, else
      `400 request_invalid` at `/pull`): `{items: [{pull, auto_fix}]}` in the order asked, `pull` in lower case,
      `auto_fix` null for one `Index.pulls` does not hold in that org (counted in `Index.fix_reads`);
    - `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix {setting}` (`wg:write` on the pull request's
      workgroup or `sets_as_admin`, `404` for one `Index.pulls` does not hold in that org): the pull request's
      `auto_fix`, in effect for `on`, an `off` one's order not handed yet outdated."""
    found = index(hub)

    def member(request: Request, org: str) -> bool:
        known = hub._member(request, org)
        return known is not None

    def reading(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if (hub.features or {}).get("auto_fix_conflicts") is not True:
            return 404, {"error": "not_found"}
        if not member(request, org):
            return 404, {"error": "not_found"}
        named = request.lists.get("pull", [])
        refs = [PULL_REF.fullmatch(value) for value in named]
        if not 1 <= len(named) <= 50 or set(request.query) != {"pull"} or not all(refs):
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/pull"]}}
        found.fix_reads.append(list(named))
        items = []
        for value in named:
            key = value.lower()
            known = found.pulls.get(key)
            items.append({"pull": key, "auto_fix": None if known is None or known["org"] != org else known["auto_fix"]})
        return 200, {"items": items}

    def setting(request: Request, body: Json, org: str, **pull: str) -> tuple[int, Any]:
        if (hub.features or {}).get("auto_fix_conflicts") is not True:
            return 404, {"error": "not_found"}
        known = found.pulls.get(f"{pull['owner']}/{pull['name']}#{pull['number']}".lower())
        if known is None or known["org"] != org:
            return 404, {"error": "not_found"}
        refused = None if sets_as_admin(hub, request, known["wg"]) else place(request, known["wg"], True)
        if refused is not None:
            return refused
        if set(body) != {"setting"} or body["setting"] not in ("on", "off"):
            return 400, {"error": "request_invalid"}
        before = known["auto_fix"] or NO_FIX
        order = before["order"]
        if body["setting"] == "off" and order is not None and order["state"] == "ordered":
            order = {**order, "state": "outdated"}
        on = body["setting"] == "on"
        known["auto_fix"] = {
            **before,
            "setting": body["setting"],
            "effective": on,
            "state": before["state"] if on else "idle",
            "reason": before["reason"] if on else None,
            "step": before["step"] if on else None,
            "order": order,
        }
        return 200, known["auto_fix"]

    orgs = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls"
    hub.add_route("GET", orgs + "/auto-fix", reading)
    hub.add_route(
        "PUT",
        orgs + r"/(?P<owner>[A-Za-z0-9-]+)/(?P<name>[A-Za-z0-9._-]+)/(?P<number>[0-9]+)/auto-fix",
        setting,
    )


PULL_REF = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,9}")


def keep_pull(hub: HubFake, link: Json, repo: str, number: int, auto_fix: Json | None = None) -> Json:
    """A pull request `repo#number` of the hub's central state (ADR-1088 I-1) in the org and workgroup of `link`, with
    its `auto_fix` (`NO_FIX` by default); `Index.pulls` holds it under `owner/name#n` in lower case."""
    wg = link["wg"]
    pull = {
        "key": f"{repo.lower()}#{number}",
        "org": hub.org_of_wg(wg),
        "wg": wg,
        "auto_fix": dict(NO_FIX if auto_fix is None else auto_fix),
    }
    index(hub).pulls[pull["key"]] = pull
    return pull


NO_FIX: Json = {
    "setting": "on",
    "effective": True,
    "state": "idle",
    "reason": None,
    "last_ordered_at": None,
    "order": None,
    "step": None,
}
"""The `auto_fix` of a pull request without a row of `hub.pr_fix_setting` (`on`) and without an order (ADR-1088
section 7)."""


def install_assignee(
    hub: HubFake,
    place: Callable[[Request, str, bool], tuple[int, Json] | None],
    find: Callable[[str, str, str], Json | None],
) -> None:
    """`PUT .../pr-links/{epoch}/{tag}/assignee` of PR-AGE-RESPONSIBLE (`task:write`; `{assignee_id}`: a member of the
    organization or null, `400 request_invalid` otherwise; answer `{assignee_id}`, the value the link holds now, with
    `person_id` of PR-STALE-BY-PERSON, the link's responsible person by the hub's rule: the person set by hand, else the
    task's, else its owner, an agent read as its user; absent with `Index.older_person`)."""
    found = index(hub)

    def responsible(link: Json) -> str:
        task = hub.tasks[link["task_id"]]["task"]
        owner = str(task["owner_id"])
        return cast(str, link["assignee_id"] or task.get("assignee_id") or found.agent_owners.get(owner, owner))

    def assignee(request: Request, body: Json, wg: str, epoch: str, tag: str) -> tuple[int, Any]:
        refused = place(request, wg, True)
        if refused is not None:
            return refused
        known = find(wg, epoch, tag)
        if known is None:
            return 404, {"error": "not_found"}
        org = cast(str, hub.org_of_wg(wg))
        person = body.get("assignee_id") if set(body) == {"assignee_id"} else "absent"
        if person is not None and (not isinstance(person, str) or hub.orgs[org].log.state.member(person) is None):
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/assignee_id"]}}
        known["assignee_id"] = person
        named = {} if found.older_person else {"person_id": responsible(known)}
        return 200, {"assignee_id": person, **named}

    hub.add_route(
        "PUT",
        r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-links/(?P<epoch>[0-9]+)/(?P<tag>[A-Za-z0-9_-]+)/assignee",
        assignee,
    )


NO_RELEASE: Json = {"enabled": False, "identity_id": None, "set_by": None, "set_at": None}


def install_auto_merge(
    hub: HubFake,
    place: Callable[[Request, str, bool], tuple[int, Json] | None],
    find: Callable[[str, str, str], Json | None],
) -> None:
    """The routes of ADR-695 (contracts/changes/ADR-695.md): `PUT .../pr-links/{epoch}/{tag}/auto-merge` (`wg:write`
    or `sets_as_admin`; `{setting, conditions?}`, answer the link's `auto_merge`: in effect for `on` while the
    workgroup's switch is on with a merge account, else waiting for `workgroup_off`/`no_merge_account`), `GET`/`PUT
    /v1/workgroups/{wg}/auto-merge` (`wg:read`; the `PUT` an admin of the organization, `403 forbidden` otherwise)."""
    found = index(hub)

    def setting(request: Request, body: Json, wg: str, epoch: str, tag: str) -> tuple[int, Any]:
        refused = None if sets_as_admin(hub, request, wg) else place(request, wg, True)
        if refused is not None:
            return refused
        known = find(wg, epoch, tag)
        if known is None:
            return 404, {"error": "not_found"}
        if not set(body) <= {"setting", "conditions"} or body.get("setting") not in ("on", "off", "inherit"):
            return 400, {"error": "request_invalid"}
        release = found.releases.get(wg, NO_RELEASE)
        reason = "workgroup_off" if not release["enabled"] else None if release["identity_id"] else "no_merge_account"
        effective = body["setting"] == "on" and reason is None
        known["auto_merge"] = {
            "setting": body["setting"],
            "conditions": body.get("conditions"),
            "effective": effective,
            "state": "waiting" if effective else None,
            "reason": "guard" if effective else reason,
            "refusals": 0,
            "updated_at": now_ms_text(),
        }
        return 200, known["auto_merge"]

    def release_get(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        refused = place(request, wg, False)
        return refused or (200, found.releases.get(wg, NO_RELEASE))

    def release_put(request: Request, body: Json, wg: str) -> tuple[int, Any]:
        refused = place(request, wg, False)
        if refused is not None:
            return refused
        org = cast(str, hub.org_of_wg(wg))
        if not hub.orgs[org].log.state.is_admin(cast(str, request.user)):
            return 403, {"error": "forbidden"}
        if set(body) != {"enabled", "identity_id"} or not isinstance(body["enabled"], bool):
            return 400, {"error": "request_invalid"}
        found.releases[wg] = {**body, "set_by": request.user, "set_at": now_ms_text()}
        return 200, found.releases[wg]

    hub.add_route(
        "PUT",
        r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-links/(?P<epoch>[0-9]+)/(?P<tag>[A-Za-z0-9_-]+)/auto-merge",
        setting,
    )
    hub.add_route("GET", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/auto-merge", release_get)
    hub.add_route("PUT", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/auto-merge", release_put)


def install_involvement(
    hub: HubFake,
    place: Callable[[Request, str, bool], tuple[int, Json] | None],
    find: Callable[[str, str, str], Json | None],
) -> None:
    """The involvement routes of ADR-650 (module docstring), with the right check and link lookup of `install`."""
    found = index(hub)

    def involvement(request: Request, body: Any, wg: str, epoch: str, tag: str) -> tuple[int, Any]:
        if found.older:
            return 404, {"error": "not_found"}
        refused = place(request, wg, False)
        if refused is not None:
            return refused
        link = find(wg, epoch, tag)
        rows = [r for r in found.involved if (r["wg"], str(r["epoch"]), r["tag"]) == (wg, epoch, tag)]
        rows.sort(key=lambda r: (r["at"], r["id"]))
        named = list(dict.fromkeys(([] if link is None else [link["task_id"]]) + [r["task_id"] for r in rows]))
        tasks = [
            {
                "task_id": task,
                "state": "working",
                "created_at": now_ms_text(),
                "sessions": found.sessions.get(task, []),
                "sessions_truncated": False,
            }
            for task in named
            if task in hub.tasks
        ]
        return 200, {
            "link": None
            if link is None
            else {key: value for key, value in listed(link).items() if key not in ("epoch", "tag")},
            "involved": [{key: r[key] for key in INVOLVED_KEYS} for r in rows],
            "truncated": False,
            "tasks": tasks,
            "tasks_truncated": False,
        }

    def ask(request: Request, body: Json, wg: str) -> tuple[int, Any]:
        if found.older:
            return 404, {"error": "not_found"}
        refused = place(request, wg, True)
        if refused is not None:
            return refused
        task = hub.tasks.get(body["task_id"])
        if task is None or task["task"]["wg_id"] != wg:
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/task_id"]}}
        org = cast(str, hub.org_of_wg(wg))
        if body["epoch"] != hub.orgs[org].log.state.epoch(WG, wg):
            return 400, {"error": "epoch_stale"}
        row = {"wg": wg, **body, "session_id": None, "user_id": request.user, "at": now_ms_text()}
        found.involved.append(row)
        return 201, {"created": True, "involvement": {key: row[key] for key in INVOLVED_KEYS}}

    involved = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/pr-involvement"
    hub.add_route("GET", involved + r"/(?P<epoch>[0-9]+)/(?P<tag>[A-Za-z0-9_-]+)", involvement)
    hub.add_route("POST", involved, ask)
    install_who(hub, place, involvement)


Handler = Callable[..., tuple[int, Any]]


def install_who(hub: HubFake, place: Callable[[Request, str, bool], tuple[int, Json] | None], read: Handler) -> None:
    """`GET /v1/me/pr-involvement` of ADR-930 (module docstring) over the workgroup route `read`."""
    found = index(hub)

    def metas(task: Json) -> list[Json]:
        """The task's `task.meta` events as stored, oldest first."""
        return [
            item
            for item in hub.events.get(task["wg_id"], [])
            if item["event"]["header"]["kind"] == "task.meta" and item["event"]["header"]["task"] == task["task_id"]
        ]

    def titled(task: Json) -> Json | None:
        """The task's newest `task.meta` event as stored."""
        stored = metas(task)
        return stored[-1] if stored else None

    def task_row(task: Json) -> Json:
        owner = task["owner_id"]
        agent = found.agent_owners.get(owner)
        # PR-LIST-OPEN: the assignee and the oldest title events (at most three); absent like an older hub's
        responsible = (
            {}
            if found.older_responsible
            else {
                "assignee_id": task.get("assignee_id"),
                "opened": metas(task)[:3],
            }
        )
        return {
            **responsible,
            "task_id": task["task_id"],
            "org_id": task["org_id"],
            "wg_id": task["wg_id"],
            "number": task.get("number"),
            "state": task["state"],
            "owner_id": owner,
            "owner_kind": "user" if agent is None else "agent",
            "person_id": owner if agent is None else agent,
            "title": titled(task),
        }

    def who(request: Request, body: Any) -> tuple[int, Any]:
        found.who_calls += 1
        if found.older or found.older_who:
            return 404, {"error": "not_found"}
        named = request.lists.get("at", [])
        if not 1 <= len(named) <= 200 or set(request.query) != {"at"}:
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/at"]}}
        places: list[Json] = []
        tasks: list[Json] = []
        unread: list[str] = []
        for value in dict.fromkeys(named):
            wg, epoch, tag = value.split(".")
            if place(request, wg, False) is not None:
                unread.append(wg)
                continue
            # a test's hook of the workgroup route answers for its place here as well (always as a place)
            hook = hub.hooks.get(("GET", f"/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}"))
            reply = read(request, None, wg, epoch, tag) if hook is None else hook(None, request)
            status, answer = cast(tuple[int, Any], reply)
            if status != 200:
                return status, answer
            if hook is None and answer["link"] is None and not answer["involved"]:
                continue
            org = cast(str, hub.org_of_wg(wg))
            places.append({"wg_id": wg, "org_id": org, "epoch": int(epoch), "tag": tag, "answer": answer})
            listed = [str(t.get("task_id")) for t in answer.get("tasks", []) if isinstance(t, dict)]
            tasks += [task_row(hub.tasks[t]["task"]) for t in listed if t in hub.tasks]
        result: Json = {"places": places, "tasks": tasks, "unread": sorted(set(unread))}
        return 200, result if found.who_edit is None else found.who_edit(result)

    hub.add_route("GET", r"/v1/me/pr-involvement", who)
