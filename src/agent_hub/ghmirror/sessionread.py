"""The reads of a session's GitHub operations answered from the hub's own state (ADR-2032 packages S9b and S9c,
docs/platform/github-request-inventory/session-reads.md): one pull request with its text, its comments and its reviews.

**Who is answered** (`GATE`, one statement of keyed reads): a session of the core organization
(`AGENT_HUB_CORE_REPOS_ORG`) placed on the asking device, for an operation of exactly this session whose type the read
serves and that has not finished (`reason` `session`, `access`), and a listed, coordinated repository of that
organization (`scope`), the rule of `agent_hub.pulls.device_pull`. Two more proofs, each missing one `access`:

- **the target**: the registration of the operation named what it reads, as the digest of the repository and of the
  number or the ref (`target`, `hub.operation.mirror_target`), and it is what the device asks for now. So an operation
  reads the one object it was registered for;
- **the right**: GitHub itself answered the read this answer replaces to the operation's identity in this repository
  (`right_age`, the seconds since then), at most `RIGHT_S` ago. That an identity may see a repository says nothing about
  its pull requests, checks or workflow runs: a token may lack each of these rights. The hub holds no token and the
  device names what GitHub answered it (`agent_runner.github.rights`); without a proof the device reads GitHub, which
  refuses it or gives the next proof. A right taken away at GitHub so ends here `RIGHT_S` later at the latest.

**When the hub answers** (`why`): every fact has two witnesses, the mirror (`hub.gh_*`, written from GitHub's
deliveries) and the pull reader (`hub.core_*`), which compares the repository with GitHub every 60 seconds and is the
anchor of the mirror (plan section 5.4):

- the reader is `ok`, and the newer of its read of the pull request and of its last complete reconciliation is at most
  `device_pull.FRESH_S` old (`not_current`);
- the projector is not rebuilding the mirror, no stored delivery waits longer than `ci.LAG_SECONDS` for it
  (`not_current`), and none of the waiting ones is an event of the read (`PULL_EVENTS`) of the repository. Else the
  answer is `projecting` with `through`, the last such delivery; the device asks again shortly and names it, and the
  read then waits only for the deliveries up to it: everything that had arrived when the operation first asked is in
  the answer, as in one GitHub gives, however many deliveries of a busy repository follow;
- the mirror holds the repository under its owner, by its present name, not deleted and without an open reason `moved`
  (`incomplete`);
- the session's task has no write running, nor one that finished after the reader's time less `device_pull.SKEW_S`
  (`written`);
- the mirror's row of the pull request has no open reason, names the state, draft, head and base the reader found, and
  the newest delivery of the pull request the mirror holds (its own, a comment's, a review's, a thread's) arrived no
  earlier than GitHub's time of the last change the reader saw, less `SLACK_S` (`not_current`): a change whose delivery
  was lost so sends the read to GitHub until a later one arrives;
- no delivery that GitHub lists and the hub never stored (`agent_hub.ghmirror.losses`) may have changed the answer
  (`incomplete`): one of the read's own event, since the state the text comes from, or for a list since the pull request
  was created. A later delivery hides such a gap from the rule before, and nothing brings a lost text back;
- the ledger compared the webhooks with GitHub's list after the newest delivery of the pull request the mirror holds
  arrived (`losses.COMPARED`, `not_current`): until then a delivery lost just before it is in no list the hub has. The
  ledger compares every 30 seconds, so a pull request that just changed is read at GitHub that long.

**The pull request** (`pull`): the object GitHub sent in the delivery the mirror's row names (`gh_pull.text_seq`),
reduced to `PULL_FIELDS`, so the answer is one GitHub gave; `mergeable` is the reader's, for exactly the present head,
null while GitHub computes it, and `ci` the reader's word for the checks of that head. The title must be the reader's
(`not_current`).

**The comments** (`comments`): each comment as its newest delivery holds it (`gh_comment.text_seq`), oldest first, in
pages of at most `PAGE` comments and about `PAGE_BYTES` of stored deliveries. Complete when the mirror holds as many
undeleted comments as the reader counted at GitHub, else `incomplete`. **The reviews** (`reviews`): the same from
`hub.gh_review`; complete when the mirror holds the delivery that opened the pull request, so every review came after
the hook did. A list with an edited review (`gh_review.edited`) is not answered (`not_current`): GitHub keeps the
submission time of an edited review, so nothing says which of its deliveries holds the present text.

A text is read from the stored delivery and no table keeps a copy of it (ADR-2032 section 3.8). Nothing is written.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.ghmirror import losses
from agent_hub.ghmirror.ci import LAG_SECONDS
from agent_hub.pulls import device_pull
from agent_hub.pulls.graphql import MAX_TITLE_CHARS

Connection = psycopg.Connection[Any]
SLACK_S = 1
"""How much earlier than GitHub's time of a change its delivery may seem to arrive: GitHub's clock, which names whole
seconds, against the hub's. A change this soon after a delivered one is not seen while its own delivery is late."""
RIGHT_S = 600
"""How long GitHub's own answer to the operation's identity proves its right to a read (module docstring)."""
AHEAD = 200
"""The stored deliveries after the projector's position that are looked through for the read's events; while that many
wait, all of them count."""
PULL_EVENTS = (
    "pull_request",
    "issue_comment",
    "pull_request_review",
    "pull_request_review_comment",
    "pull_request_review_thread",
)
"""The events that change what the reads of this module answer."""
PAGE = 100
PAGE_BYTES = 512 * 1024
"""The stored deliveries one page parses at most, beside its first; a delivery holds at most 1 MiB."""
PULL_TYPES = ("github.get_pull_request", "github.list_reviews")
COMMENT_TYPES = ("github.get_pull_request",)
REVIEW_TYPES = ("github.list_reviews",)
REASONS = ("session", "access", "scope", "not_current", "projecting", "incomplete", "written")
_GATE = (
    "SELECT s.org_id, EXISTS (SELECT 1 FROM hub.operation o WHERE o.id = %(operation)s AND o.session_id = s.id"
    " AND o.type = ANY(%(types)s) AND o.mirror_target = %(target)s AND o.finished_at IS NULL), r.github_id,"
    " r.reader = 'ok' AND r.read_error IS NULL,"
    " p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " (SELECT w.received_at FROM hub.github_delivery_raw w WHERE w.seq > p.seq ORDER BY w.seq LIMIT 1),"
    " (SELECT CASE WHEN count(*) = %(ahead)s THEN max(n.seq) ELSE max(n.seq) FILTER (WHERE n.repository = %(name)s"
    " AND n.event = ANY(%(events)s)) END FROM (SELECT w.seq, w.repository, w.event FROM hub.github_delivery_raw w"
    " WHERE w.seq > p.seq AND w.seq <= COALESCE(%(through)s::bigint, w.seq) ORDER BY w.seq LIMIT %(ahead)s) n),"
    " EXISTS (SELECT 1 FROM hub.gh_repo g WHERE g.id = r.github_id AND g.owner = %(owner)s"
    " AND g.full_name = %(name)s AND NOT g.deleted) AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason m"
    " WHERE m.kind = 'repository' AND m.object_id = r.github_id AND (m.owner = %(owner)s OR m.owner IS NULL)"
    " AND m.cause = 'moved' AND m.closed_at IS NULL) AND c.head_sha IS NOT NULL,"
    " GREATEST(c.read_at, r.reconciled_at),"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.created_at > %(from)s"
    " AND o.type = ANY(%(writes)s) AND (o.state = ANY(%(open)s)"
    " OR o.finished_at > GREATEST(c.read_at, r.reconciled_at) - make_interval(secs => %(skew)s))),"
    " p.seq, {columns}"
    " FROM hub.session s CROSS JOIN hub.gh_position p"
    " LEFT JOIN hub.core_repo r ON r.org_id = %(org)s AND r.full_name = %(name)s AND r.unlisted_at IS NULL"
    " AND r.coordinated LEFT JOIN {anchor}"
    " WHERE s.id = %(session)s AND s.device_id = %(device)s AND p.name = 'projector'"
)
FACTS = 11
"""The columns of `_GATE` before those of a read's own anchor."""


def gate_of(columns: str, anchor: str) -> str:
    """The gate of a read whose reader's row is `anchor` (`c`, with `head_sha` and `read_at`), with its `columns`."""
    return _GATE.format(columns=columns, anchor=anchor)


GATE = gate_of(
    "c.state, c.draft, c.head_sha, c.base, c.comments, c.updated_at, c.mergeable, c.mergeable_current"
    " AND c.mergeable_head_sha = c.head_sha, c.ci, c.title",
    "hub.core_pull c ON c.repo_id = r.id AND c.number = %(number)s",
)
"""Everything `why` decides by, in one statement: the session and the operation by their keys, the listed repository by
`core_repo_listed_name`, the reader's row by `(repo_id, number)`, the projector's row, the stored deliveries after it by
their key, the mirror's repository by its key, its reason by `gh_sync_reason_open` and the task's writes by
`operation_task`. No row for another device's or an unknown session."""
ARRIVED = (
    "GREATEST(g.written_at,"
    " (SELECT max(x.written_at) FROM hub.gh_comment x WHERE x.repository_id = g.repository_id AND x.number = g.number"
    " AND x.owner = g.owner),"
    " (SELECT max(x.written_at) FROM hub.gh_review x WHERE x.repository_id = g.repository_id AND x.number = g.number"
    " AND x.owner = g.owner),"
    " (SELECT max(x.written_at) FROM hub.gh_review_thread x WHERE x.repository_id = g.repository_id"
    " AND x.number = g.number AND x.owner = g.owner))"
)
"""When the newest delivery of the pull request the mirror holds arrived."""
_LOST = "COALESCE(" + losses.newest("g.repository_id", "%(event)s") + " >= {since}, false)"
"""Whether GitHub lists a delivery of the event of the repository since a time that the hub never stored."""
_HELD = (
    "SELECT g.id, g.state, g.merged, g.draft, g.head_sha, g.base_ref, g.as_of, " + ARRIVED + ","
    " EXISTS (SELECT 1 FROM hub.gh_sync_reason m WHERE m.kind = 'pull' AND m.object_id = g.id AND m.owner = g.owner"
    " AND m.closed_at IS NULL), EXISTS (SELECT 1 FROM hub.gh_pull_event e WHERE e.pull_id = g.id AND e.owner = g.owner"
    " AND e.action = 'opened'),{more}"
    " CASE WHEN %(text)s THEN (SELECT w.body FROM hub.github_delivery_raw w WHERE w.seq = g.text_seq) END"
    " FROM hub.gh_pull g WHERE g.repository_id = %(repository)s AND g.number = %(number)s AND g.owner = %(owner)s"
)
HELD = _HELD.format(more="")
"""The mirror's row of the pull request by its unique key, with the stored delivery of its text where asked."""
WITNESSED = _HELD.format(
    more=" "
    + _LOST.format(since="CASE WHEN %(text)s THEN g.as_of ELSE g.created_at END")
    + ", "
    + losses.COMPARED
    + ","
)
"""`HELD` with what the ledger says of the read's event; a build of merge facts asks the ledger on its own
(`agent_hub.automerge.mirrored`)."""
_LIST = (
    "WITH l AS (SELECT x.id, x.{seq} AS seq, x.as_of, {changed} OR EXISTS (SELECT 1 FROM hub.gh_sync_reason m"
    " WHERE m.kind = '{kind}' AND m.object_id = x.id AND m.owner = x.owner AND m.closed_at IS NULL) AS open"
    " FROM hub.{table} x WHERE x.repository_id = %(repository)s AND x.number = %(number)s AND x.owner = %(owner)s"
    "{where}), s AS (SELECT count(*) AS total, max(seq) AS version, COALESCE(bool_or(open OR seq IS NULL), false)"
    " AS open, max(as_of) AS as_of, max(id) AS last FROM l),"
    " n AS (SELECT l.id, l.seq, w.size FROM l JOIN hub.github_delivery_raw w ON w.seq = l.seq"
    " WHERE l.id > %(after)s ORDER BY l.id LIMIT %(page)s),"
    " b AS (SELECT n.id, n.seq, sum(n.size) OVER (ORDER BY n.id) - n.size AS before FROM n)"
    " SELECT s.total, s.version, s.open, s.as_of, s.last, t.id, t.body FROM s LEFT JOIN LATERAL (SELECT b.id, w.body"
    " FROM b JOIN hub.github_delivery_raw w ON w.seq = b.seq WHERE b.before < %(bytes)s) t ON true ORDER BY t.id"
)
COMMENTS = _LIST.format(seq="text_seq", changed="false", kind="comment", table="gh_comment", where=" AND NOT x.deleted")
REVIEWS = _LIST.format(seq="seq", changed="x.edited", kind="pull_review", table="gh_review", where="")
"""A page of the list's stored deliveries with the list's count, its newest delivery and whether an object of it has an
open reason, a text that may be older than its row or no stored delivery, by the index of the repository and the number;
one row without an object for an empty page."""
STATEMENTS = (GATE, WITNESSED, COMMENTS, REVIEWS)
"""`tests/platform/hub/contexts/test_mirror_session_read_timing.py` times each."""
PULL_FIELDS = ("number", "title", "body", "state", "draft", "html_url", "changed_files")


def target(repo: str, key: str, value: object = "") -> bytes:
    """What an operation reads, as its registration names it (`mirror_target`, `agent_runner.github.rights.target`):
    the SHA-256 of the repository in lower case, `key` (`number`, `ref`, or `repository` for a list of it) and the
    value, so the hub keeps no name of a repository it does not serve."""
    return hashlib.sha256(f"{repo.lower()}\n{key}\n{value}".encode()).digest()


class Asked(NamedTuple):
    """What a device asks: the repository `owner/name` in lower case, the number, the session and the operation."""

    repo: str
    number: int
    session: UUID
    operation: UUID
    through: int | None = None
    """The delivery an earlier answer `projecting` named: later ones are not waited for."""
    target: bytes = b""
    """What is asked, as the operation's registration must have named it (`target`)."""
    right_age: int | None = None
    """The seconds since GitHub answered this read to the operation's identity, None: never as far as known."""

    @property
    def owner(self) -> str:
        return self.repo.partition("/")[0]


@dataclass(frozen=True)
class Anchor:
    """The reader's facts of the pull request (`GATE`) with GitHub's ID of the repository."""

    repository: int
    state: str
    draft: bool
    head_sha: str
    base: str
    comments: int
    updated_at: datetime
    mergeable: bool | None
    ci: str
    title: str


@dataclass(frozen=True)
class Held:
    """The mirror's row of the pull request (`WITNESSED`)."""

    as_of: datetime
    opened: bool
    body: bytes | None


@dataclass(frozen=True)
class Waiting:
    """The refusal `projecting` with the last delivery the read waits for."""

    through: int


def refused(reason: str | Waiting) -> dict[str, Any]:
    if isinstance(reason, Waiting):
        return {"kept": False, "reason": "projecting", "through": reason.through}
    return {"kept": False, "reason": reason}


def why(row: Sequence[Any] | None, core_org: str, now: datetime, right_age: int | None) -> str | None:
    """Why the hub does not answer (module docstring), None when it may; `row` is `GATE`'s."""
    if row is None:
        return "session"
    org, operation, repository, reader, rebuilding, waiting, ahead, held, as_of, written = row[: FACTS - 1]
    old = as_of is None or now - as_of > timedelta(seconds=device_pull.FRESH_S)
    late = waiting is not None and now - waiting > timedelta(seconds=LAG_SECONDS)
    ordered = (
        ("scope", str(org) != core_org),
        ("access", not operation or right_age is None or right_age > RIGHT_S),
        ("scope", repository is None),
        ("incomplete", not held),
        ("not_current", not reader or old or rebuilding or late),
        ("written", written),
        ("projecting", ahead is not None),
    )
    return next((reason for reason, applies in ordered if applies), None)


class Read(NamedTuple):
    """What a read is served for and by: its gate, the operation types, the events that change its answer and the
    writes of the session's task after which the hub may not know it yet."""

    gate: str
    types: Sequence[str]
    events: Sequence[str] = PULL_EVENTS
    writes: Sequence[str] = device_pull.FACT_WRITES


PULL = Read(GATE, PULL_TYPES)
PULL_COMMENTS = Read(GATE, COMMENT_TYPES)
PULL_REVIEWS = Read(GATE, REVIEW_TYPES)


class Asking(NamedTuple):
    """Who asks and when: the device with its view, the core organization and the hub's time."""

    view: DeviceView
    device: UUID
    core_org: str | None
    now: datetime


def allowed(
    connection: Connection, read: Read, asked: Asked, asking: Asking, values: Mapping[str, Any]
) -> tuple[Any, ...] | Waiting | str:
    """`read.gate`'s row when the hub may answer, else the reason (module docstring); `values` are those of the read's
    own anchor."""
    core_org, now = asking.core_org, asking.now
    org = None if core_org is None else asking.view.org(core_org)
    if core_org is None or org is None or not org.wgs:
        return "scope"
    row = connection.execute(
        read.gate,
        {
            "session": asked.session,
            "device": asking.device,
            "operation": asked.operation,
            "types": list(read.types),
            "target": asked.target,
            "org": core_org,
            "name": asked.repo,
            "owner": asked.owner,
            "ahead": AHEAD,
            "events": list(read.events),
            "through": asked.through,
            "from": now - device_pull.WINDOW,
            "writes": list(read.writes),
            "open": list(device_pull.OPEN),
            "skew": device_pull.SKEW_S,
            **values,
        },
    ).fetchone()
    reason = why(row, core_org, now, asked.right_age)
    if row is None or reason is not None:
        return Waiting(int(row[6])) if row is not None and reason == "projecting" else str(reason)
    return tuple(row)


def gate(connection: Connection, read: Read, asked: Asked, asking: Asking) -> Anchor | Waiting | str:
    """The reader's facts of the pull request when the hub may answer, else the reason."""
    row = allowed(connection, read, asked, asking, {"number": asked.number})
    if isinstance(row, Waiting | str):
        return row
    state, draft, head_sha, base, comments, updated_at, mergeable, current, ci, title = row[FACTS:]
    known = state == "open" and current and mergeable is not None
    clean = (mergeable == "clean") if known else None
    return Anchor(int(row[2]), state, draft, head_sha, base, comments, updated_at, clean, ci, title)


def held(connection: Connection, asked: Asked, anchor: Anchor, event: str, *, text: bool = False) -> Held | str:
    """The mirror's row of the pull request while both witnesses agree on it and no delivery of `event` is lost, else
    the reason (module docstring)."""
    named = {"repository": anchor.repository, "number": asked.number, "owner": asked.owner}
    row = connection.execute(WITNESSED, {**named, "text": text, "event": event}).fetchone()
    if row is None:
        return "incomplete"
    _id, state, merged, draft, head_sha, base, as_of, arrived, open_reason, opened, lost, compared, body = row
    found = ("merged" if merged else state, draft, head_sha, base)
    late = arrived < anchor.updated_at - timedelta(seconds=SLACK_S)
    if open_reason or late or found != (anchor.state, anchor.draft, anchor.head_sha, anchor.base):
        return "not_current"
    if lost:
        return "incomplete"
    if compared is None or compared < arrived:
        return "not_current"
    return Held(as_of, opened, None if body is None else bytes(body))


def _object(body: bytes, key: str) -> Mapping[str, Any]:
    """The object `key` of a stored delivery the projector read before."""
    found: Mapping[str, Any] = json.loads(body)[key]
    return found


def _branch(value: Mapping[str, Any]) -> dict[str, Any]:
    return {"ref": value["ref"], "sha": str(value["sha"]).lower()}


def _login(value: Mapping[str, Any]) -> dict[str, Any] | None:
    user = value.get("user")
    return None if user is None else {"login": user["login"]}


def pull(connection: Connection, asked: Asked, anchor: Anchor) -> dict[str, Any]:
    """The pull request (module docstring)."""
    found = held(connection, asked, anchor, "pull_request", text=True)
    if isinstance(found, str):
        return refused(found)
    if found.body is None:
        return refused("incomplete")
    item = _object(found.body, "pull_request")
    if item["title"][:MAX_TITLE_CHARS] != anchor.title:
        return refused("not_current")
    fields = {name: item.get(name) for name in PULL_FIELDS}
    fields.update(head=_branch(item["head"]), base=_branch(item["base"]), mergeable=anchor.mergeable, ci=anchor.ci)
    return {"kept": True, "as_of": format_time(found.as_of), "pull": fields}


def _page(connection: Connection, statement: str, asked: Asked, anchor: Anchor, after: int) -> list[Any]:
    values = {"repository": anchor.repository, "number": asked.number, "owner": asked.owner, "after": after}
    return connection.execute(statement, {**values, "page": PAGE, "bytes": PAGE_BYTES}).fetchall()


def _answer(name: str, rows: Sequence[Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """A kept page: `total` and `version` (the newest delivery of the list) let the device see a list that changed
    between two pages; `next` is the ID the next page starts after, null at the end."""
    total, version, _open, as_of, last = rows[0][:5]
    more = bool(entries) and entries[-1]["id"] != last
    answer: dict[str, Any] = {
        "kept": True,
        "total": total,
        "version": version or 0,
        "next": entries[-1]["id"] if more else None,
        name: entries,
    }
    return answer if as_of is None else {**answer, "as_of": format_time(as_of)}


def comments(connection: Connection, asked: Asked, anchor: Anchor, after: int) -> dict[str, Any]:
    """A page of the pull request's comments (module docstring)."""
    found = held(connection, asked, anchor, "issue_comment")
    if isinstance(found, str):
        return refused(found)
    rows = _page(connection, COMMENTS, asked, anchor, after)
    if rows[0][2]:
        return refused("not_current")
    if rows[0][0] != anchor.comments:
        return refused("incomplete")
    entries = []
    for row in rows:
        if row[5] is not None:
            item = _object(bytes(row[6]), "comment")
            entry = {"id": row[5], "user": _login(item), "created_at": item["created_at"], "body": item.get("body")}
            entries.append(entry)
    return _answer("comments", rows, entries)


def reviews(connection: Connection, asked: Asked, anchor: Anchor, after: int) -> dict[str, Any]:
    """A page of the pull request's reviews (module docstring)."""
    found = held(connection, asked, anchor, "pull_request_review")
    if isinstance(found, str):
        return refused(found)
    if not found.opened:
        return refused("incomplete")
    rows = _page(connection, REVIEWS, asked, anchor, after)
    if rows[0][2]:
        return refused("not_current")
    entries = []
    for row in rows:
        if row[5] is not None:
            item = _object(bytes(row[6]), "review")
            facts = {name: item.get(name) for name in ("commit_id", "submitted_at", "body")}
            entries.append({"id": row[5], "user": _login(item), "state": str(item["state"]).upper(), **facts})
    return _answer("reviews", rows, entries)
