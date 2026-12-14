"""Links between tasks in the agent tool (ADR-455 section 4; twin of the web client's links on the task page):
`task link`, `task unlink` and `task links`.

A link is plaintext metadata at the hub - two task IDs and a code (`relates`, `blocks`, `duplicates`) - so it shows on
both tasks without a scan. `task link --kind` also takes the other sides `blocked-by` and `duplicated-by`: they are
written on the same task with `direction: in` (`A blocked-by B` stores `B blocks A`; the right to write either task
suffices). `POST /v1/tasks/{task}/links {link_id, to_task_id, kind, direction?}` (a new link ID drawn here, so a
repetition of the same request answers the stored link; a hub that does not know `direction` is `hub_outdated`), `DELETE
/v1/tasks/{task}/links/{link}` and `GET /v1/tasks/{task}/links`, whose rows carry `direction` (`out` or `in` seen from
the task); `relation` is the kind as read from the task (`blocks` in, for example, is `blocked-by`).

An older hub has none of the three routes: its `404` on a task this user reads is `hub_refused` with `reason`
`hub_outdated` (the tool reads the task first, so a `404` of the routes cannot mean that the task is unknown; the
unknown link of `task unlink` is told apart by reading the task's links). Two tasks of different organizations are
refused here (`link_other_org`) before the hub's `404` for them could be taken for an older hub.

Every answer carries the task's link `url` and every link the link of its other task `other_url`
(`agent_platform.weblinks`), resolved before anything is written.
"""

from __future__ import annotations

from typing import Any

from agent_platform import weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid, outdated
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.sessions import task_row
from agent_runner.crypto.ids import is_uuid7, uuid7

KINDS = ("relates", "blocks", "duplicates")
INVERSE = {"blocked-by": "blocks", "duplicated-by": "duplicates"}
CHOICES = (*KINDS, *INVERSE)
SEEN_IN = {"relates": "relates", "blocks": "blocked-by", "duplicates": "duplicated-by"}
DIRECTIONS = ("out", "in")
LINK_FIELDS = ("link_id", "from_task_id", "to_task_id", "kind", "created_by", "created_at", "direction")


def _missing_route(error: PlatformError) -> bool:
    return error.fields.get("hub_error") == "not_found"


def refused_link(error: PlatformError) -> PlatformError:
    """A refused new link with the reason its next step names: `link_exists` only for the hub's `conflict` (the same
    pair and kind, or the reverse pair of any kind), `link_limit` only for `quota_exceeded` of the task's bound
    (`detail.quota.scope` `task`); any other refusal (another `409` or `429`, a rate limit) as it came."""
    code, status = error.fields.get("hub_error"), error.fields.get("status")
    quota = error.detail.get("quota")
    scope = quota.get("scope") if isinstance(quota, dict) else None
    reason = None
    if code == "conflict":
        reason = "link_exists"
    elif code == "quota_exceeded" and scope == "task":
        reason = "link_limit"
    if reason is None:
        return error
    return PlatformError("hub_refused", hub_error=code, status=status, reason=reason)


def link_row(row: dict[str, Any], task: str) -> dict[str, Any] | None:
    """A link of the hub seen from `task`: with `other_task_id` and `relation`; None when it does not fit."""
    kind, direction = row.get("kind"), row.get("direction")
    ends = (row.get("from_task_id"), row.get("to_task_id"))
    if kind not in KINDS or direction not in DIRECTIONS or not all(is_uuid7(end) for end in ends):
        return None
    if not is_uuid7(row.get("link_id")) or ends[0 if direction == "out" else 1] != task:
        return None
    other = ends[1] if direction == "out" else ends[0]
    relation = kind if direction == "out" else SEEN_IN[str(kind)]
    return {**{key: row.get(key) for key in LINK_FIELDS}, "other_task_id": other, "relation": relation}


def _listed(account: Account, task: str) -> list[dict[str, Any]]:
    try:
        answer = account.call("GET", f"/v1/tasks/{segment(task)}/links")
    except PlatformError as error:
        if _missing_route(error):
            raise outdated() from None
        raise
    return [found for row in rows_of(answer, "links") if (found := link_row(row, task)) is not None]


def _org(account: Account, row: dict[str, Any]) -> str:
    """The organization of a task row (`task_row` checked its workgroup; `weblinks.org_of`)."""
    return weblinks.org_of(account, row)


def _with_other(account: Account, org: str, link: dict[str, Any]) -> dict[str, Any]:
    """A link with the link of its other task (`other_url`): a link joins two tasks of one organization."""
    return {**link, "other_url": weblinks.task_url(account, org, link["other_task_id"])}


def task_links(account: Account, task: str) -> dict[str, Any]:
    """`task links`: the task's links in both directions, as the hub lists them: newest first, only those whose other
    task the user reads; the task and each link's other task with their links (`url`, `other_url`)."""
    org = _org(account, task_row(account, uuid_argument(task)))
    links = [_with_other(account, org, link) for link in _listed(account, task)]
    return {"task_id": task, "url": weblinks.task_url(account, org, task), "links": links}


def _existing(account: Account, task: str, other: str, kind: str) -> dict[str, str]:
    """The link that makes a new one a `conflict` (ADR-455 section 4: the existing one is shown): of the task's links
    to `other`, the one of the same relation, else any (the reverse pair of a kind); none when it cannot be read."""
    try:
        links = [link for link in _listed(account, task) if link["other_task_id"] == other]
    except PlatformError:
        return {}
    links.sort(key=lambda link: link["relation"] != kind)
    return {"link_id": links[0]["link_id"], "relation": links[0]["relation"]} if links else {}


def task_link(account: Account, task: str, other: str, kind: str) -> dict[str, Any]:
    """`task link`: a link between `task` and `other` of `kind`, always written on `task`: an inverse kind is the
    stored kind with `direction: in` (the link runs from the other task to this one; the right to write either task
    suffices)."""
    if kind not in CHOICES:
        raise invalid("link_kind_invalid")
    if uuid_argument(task) == uuid_argument(other):
        raise invalid("link_self")
    direction = "in" if kind in INVERSE else "out"
    # both tasks in one organization (ADR-455 section 4): the hub answers another organization's task with `404`, which
    # must not read as an older hub
    row = task_row(account, task)
    if row.get("org_id") != task_row(account, other).get("org_id"):
        raise invalid("link_other_org")
    org = _org(account, row)  # resolved before the write, so a failed lookup writes nothing
    body = {"link_id": uuid7(), "to_task_id": other, "kind": INVERSE.get(kind, kind)}
    if direction == "in":
        body["direction"] = direction
    try:
        answer = account.call("POST", f"/v1/tasks/{segment(task)}/links", body)
    except PlatformError as error:
        pointers = error.detail.get("pointers")
        if _missing_route(error) or (isinstance(pointers, list) and "/direction" in pointers):
            raise outdated() from None
        refused = refused_link(error)
        if refused.fields.get("reason") == "link_exists":
            refused.fields.update(_existing(account, task, other, kind))
        raise refused from None
    link = answer.get("link")
    found = link_row({"direction": direction, **link}, task) if isinstance(link, dict) else None
    if found is None or found["link_id"] != body["link_id"] or found["other_task_id"] != other:
        raise unverified("response_invalid")
    return {"task_id": task, "url": weblinks.task_url(account, org, task), "link": _with_other(account, org, found)}


def task_unlink(account: Account, task: str, link: str) -> dict[str, Any]:
    """`task unlink`: removes the link (from either of its tasks); the task's organization is resolved first."""
    org = _org(account, task_row(account, uuid_argument(task)))
    try:
        answer = account.call("DELETE", f"/v1/tasks/{segment(task)}/links/{segment(uuid_argument(link))}")
    except PlatformError as error:
        if _missing_route(error):
            _listed(account, task)  # an older hub: `hub_outdated`; else the link is unknown
            raise PlatformError("not_found", reason="link_unknown") from None
        raise
    if answer.get("link_id") != link:
        raise unverified("response_invalid")
    return {"task_id": task, "url": weblinks.task_url(account, org, task), "link_id": link, "removed": True}


# --- commands ---


def _link(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_link(account, args.task, args.to, args.kind)


def _unlink(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_unlink(account, args.task, args.link)


def _links(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_links(account, args.task)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "link",
        Account.reading(_link),
        "link two tasks: relates, blocks, blocked-by, duplicates or duplicated-by (shown on both tasks)",
        writes=True,
        example="agent-platform task link --task <task_id> --to <other_task_id> --kind blocks",
        words="verknüpfen verbinden blockiert abhängig duplikat beziehung link relate block depends duplicate",
        then="agent-platform task links --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--to", required=True, help="the other task's ID")
    sub.add_argument("--kind", required=True, choices=CHOICES)
    sub = tree.command(
        group,
        "unlink",
        Account.reading(_unlink),
        "remove a link between two tasks",
        writes=True,
        example="agent-platform task unlink --task <task_id> --link <link_id>",
        words="verknüpfung entfernen lösen trennen unlink remove link",
        then="agent-platform task links --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--link", required=True, help="the link's ID (`task links`)")
    sub = tree.command(
        group,
        "links",
        Account.reading(_links),
        "the links of a task in both directions",
        example="agent-platform task links --task <task_id>",
        words="verknüpfungen beziehungen blockiert von abhängigkeiten links relations blocked by dependencies",
        then="agent-platform task show --task <task_id>",
    )
    sub.add_argument("--task", required=True)
