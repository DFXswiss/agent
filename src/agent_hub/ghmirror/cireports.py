"""What the CI controller of a device reported on a commit, as the hub's mirror of GitHub holds it (ADR-4550, KONZEPT
E-93): the App's check runs `agent/<check>`, `agent/ci` and `agent/migrations`, and its commit statuses of these names;
and what the controller does about a creation of a check run whose answer never came (KONZEPT E-76).

The controller asks where its own file cannot tell: after a creation whose answer never came, after a lost file, and
for the statuses that stand beside its check runs (`agent_runner.ci.github`). It never asks GitHub.

`GET /v1/device/github-mirror/{owner}/{name}/ci-reports?head_sha=<sha>` answers in one statement, so in one snapshot:

- `kept` false: the hub does not mirror the checks of the repository, reads it only for the overview (`coordinated`
  false), or it is none of an organization whose workgroups the device is assigned to.
- `kept` true: `check_runs` (`id`, `name`, `status`, `conclusion` and `as_of`, GitHub's time of that fact), newest first
  and at most `RUNS_MAX`, and the newest state of each context (`statuses`), at most `STATUSES_MAX`. Only what the App
  itself wrote: a check run by the App's ID, a status by its account. What is named here GitHub has.
- `current`: whether what is **not** named is missing at GitHub as well, as far as GitHub delivered. The mirror cannot
  say that by itself, since a delivery may wait or be lost. So it is true only while all of this holds: the projector
  took every event of the checks and no stored delivery of the repository waits for it (`AHEAD`), no rebuild runs, no
  open reason names the commit, the delivery ledger was compared with GitHub's own list within `COMPARED`, it names no
  lost delivery of `EVENTS` of the last `LOST_WITHIN`, and both lists are whole. A delivery that is still under way to
  the hub nobody can see: whoever draws a conclusion from `current` waits `SETTLED` for it. That a creation made no run
  also needs that no delivery sent since that creation is lost, also one of more than `LOST_WITHIN` ago (`missing`).

`POST` of the same path is what a controller sends since that conclusion is the hub's: the commit (`head_sha`), how long
the controller runs (`age`) and its creations without an answer (`creations`), and it answers the same with `settled`
(the record is whole for everything the App wrote before the controller began) and one decision per creation:

| `decision` | The controller |
|---|---|
| `adopt` | takes `run` as the check run of that creation |
| `wait` | creates nothing and asks again |
| `create` | may send it once more; `reason` `absent`: the record proves that it made none; `unproven`: it does not |
| `stop` | creates nothing and asks again; the report it names had its creation without a proof |
| `done` | the same, after `LATE`; a controller that no longer follows the commit may forget the creation |

**Who may ask** (`SERVED`): a device assigned to a workgroup of the organization that lists the repository and has the
hub coordinate it. For every other one the answer is `403 forbidden` before anything is stored, so nothing is ever
granted to it. That is another thing than `kept` false, which says that the mirror cannot tell.

The controller holds no time and no rule of its own: `SETTLED`, `GIVEN_UP`, `LATE` and `SKEW` are only here. Each
creation is a row of `hub.ci_creation` under the ID the controller gave it before it sent it. It keeps that ID until
the hub answers `adopt` or a creation GitHub answered: also a report that says something else by now (`report`) goes out
only on a `create` for that ID. So an authorization outlasts a restart of either side and an answer that is lost: while
the controller names the attempts the hub knows, the same `create` is answered again, and it is spent when the
controller names one attempt more. `unproven` is granted once per report (`REPORTS`), a bounded number for good. After
it only a proof lets the same report be sent again.

A controller that names fewer attempts than the hub knows works from an older file: it gets `wait` with the hub's
number (`attempts`), which it goes on with, and never a grant that was spent. A creation of another device of the same
organization, as after a new enrollment over the same file, belongs to the device that asks from then on (`HEAR`); the
row before it stays in `hub.row_history`."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import ci_checks, display
from agent_hub.errors import HubError
from agent_hub.ghmirror import losses

MIGRATIONS, APPROVAL = "agent/migrations", "agent/approval"
RUNS_MAX = 200
"""The check runs of one answer: the 21 names of a full definition with about ten each. One takes at most 190 bytes and
a status 90, so the answer fits the runner's socket line of 65536 bytes with the decisions of `CREATIONS_MAX`."""
STATUSES_READ, STATUSES_MAX = 300, 100
"""The statuses read, of which the newest of each context is answered: `agent/ci` alone may have one per check."""
CREATIONS_MAX = 50
"""The creations of one question: at most two per name on a commit, one that waits and one that was given up."""
UNFINISHED = ("queued", "in_progress")
REPORTS = (*UNFINISHED, "success", "failure", "cancelled", "neutral")
"""What a check run of a controller says: that it waits, that it runs, or how it ended."""
EVENTS = ("check_run", "status")
COMPARED = timedelta(seconds=90)
"""How old the ledger's last comparison may be (`agent_hub.deliveryledger.ledger.COMPARED_SECONDS`)."""
LOST_WITHIN = timedelta(hours=1)
"""How far back a lost delivery counts for `current`; for a creation it counts since that one was sent (`missing`)."""
AHEAD = 200
"""The waiting deliveries looked at for one of the repository; when so many wait the mirror counts as behind."""
SETTLED = timedelta(seconds=120)
"""How long GitHub's delivery of a creation is waited for before a record that does not name it proves anything
(`missing`). For a device's controller it counts from when the hub first heard of that attempt, which is after it was
sent; for the hub's own from when its request had ended (`agent_hub.cicontrol.checkruns`)."""
GIVEN_UP = timedelta(seconds=600)
"""After this a creation may be sent once more although nothing proves that it made no check run: a head without any
report would wait for good."""
LATE = timedelta(days=1)
"""How long the run of a creation nothing settled is looked for."""
SKEW = timedelta(seconds=60)
"""How far GitHub's time of a check run may lie before the creation was sent."""
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
WHOLE = (
    "COALESCE(p.replay_until IS NULL AND NOT p.clearing AND p.rebuild_requested_at IS NULL"
    " AND p.checks_through = p.seq AND p.checks_since = 0, false)"
    " AND (SELECT count(*) < %(ahead)s AND NOT COALESCE(bool_or(n.repository IS NULL OR n.repository = r.full_name),"
    " false) FROM (SELECT w.repository FROM hub.github_delivery_raw w WHERE w.seq > p.seq ORDER BY w.seq"
    " LIMIT %(ahead)s) n)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = g.id AND s.head_sha = %(sha)s"
    " AND s.head_sha IS NOT NULL AND (s.closed_at IS NULL OR s.kind = 'delivery')"
    " AND (s.owner = g.owner OR s.owner IS NULL))"
    f" AND COALESCE({losses.COMPARED} >= %(compared)s, false)"
)
"""Whether the mirror holds every delivery of the commit the hub took: `p` the projector's position, `r` the repository
the hub coordinates, `g` the mirror's row of it, the values of `whole`. The hub's own controller asks the same
(`agent_hub.cicontrol.checkruns`)."""
LOST_AT = f"(SELECT max({losses.newest('g.id', 'e.event')}) FROM unnest(%(events)s::text[]) e (event))"
"""When GitHub sent the newest delivery of `EVENTS` of `g` that the hub never took, NULL without one (`missing`)."""
READ = (
    f"SELECT {WHOLE},"
    " (SELECT jsonb_agg(jsonb_build_array(f.id, f.name, f.status, f.conclusion, f.as_of) ORDER BY f.id DESC) FROM"
    " (SELECT c.id, c.name, c.status, c.conclusion, c.as_of FROM hub.gh_check_run c"
    " WHERE c.repository_id = g.id AND c.head_sha = %(sha)s AND c.owner = g.owner AND c.app_id = %(app)s"
    " ORDER BY c.id DESC LIMIT %(runs)s) f),"
    " (SELECT jsonb_agg(jsonb_build_array(f.context, f.state) ORDER BY f.id DESC) FROM (SELECT t.id, t.context,"
    " t.state FROM hub.gh_status t WHERE t.repository_id = g.id AND t.sha = %(sha)s AND t.owner = g.owner"
    f" AND t.creator_login = %(login)s ORDER BY t.id DESC LIMIT %(statuses)s) f), {LOST_AT}"
    " FROM hub.core_repo r JOIN hub.gh_repo g ON g.full_name = r.full_name AND g.owner = %(owner)s AND NOT g.deleted"
    " CROSS JOIN hub.gh_position p"
    " WHERE r.full_name = %(repo)s AND r.org_id = ANY(%(orgs)s::uuid[]) AND r.unlisted_at IS NULL"
    " AND r.coordinated AND p.name = 'projector' ORDER BY g.as_of DESC LIMIT 1"
)
"""`WHOLE`, the App's check runs and its statuses on the commit, and `LOST_AT`, by the indexes
`gh_check_run_head`, `gh_status_sha`, `gh_sync_reason_head` and `gh_delivery_gap_lost`."""
SERVED = (
    "SELECT r.org_id FROM hub.core_repo r WHERE r.full_name = %(repo)s AND r.org_id = ANY(%(orgs)s::uuid[])"
    " AND r.unlisted_at IS NULL AND r.coordinated ORDER BY r.org_id LIMIT 1"
)
"""The organization for which the device may ask about the repository (module docstring, "Who may ask")."""
HEAR = (
    "INSERT INTO hub.ci_creation AS c (id, org_id, device_id, repo, head_sha, name, sent_at, attempts, attempted_at,"
    " granted) SELECT a.id, %(org)s, %(device)s, %(repo)s, %(sha)s, a.name, %(now)s - make_interval(secs => a.age),"
    " a.attempts, %(now)s, a.attempts"
    " FROM unnest(%(ids)s::uuid[], %(names)s::text[], %(ages)s::bigint[], %(attempts)s::integer[])"
    " AS a (id, name, age, attempts) ORDER BY a.id"
    " ON CONFLICT (id) DO UPDATE SET device_id = excluded.device_id,"
    " attempts = greatest(c.attempts, excluded.attempts),"
    " attempted_at = CASE WHEN c.attempts < excluded.attempts THEN excluded.attempted_at ELSE c.attempted_at END,"
    " granted = greatest(c.granted, excluded.attempts)"
    " WHERE (c.attempts < excluded.attempts OR c.device_id <> excluded.device_id)"
    " AND (c.org_id, c.repo, c.head_sha, c.name) = (excluded.org_id, excluded.repo, excluded.head_sha, excluded.name)"
)
"""Keep every creation of the question, in the order of their IDs, and lock its row until the answer is committed: a
second question for the same creation then decides on what the first one wrote. The device that asks owns it."""
HEARD = (
    "SELECT id, org_id, repo, head_sha, name, sent_at, attempts, attempted_at, granted, reason, unproven"
    " FROM hub.ci_creation WHERE id = ANY(%(ids)s::uuid[])"
)
GRANT = (
    "UPDATE hub.ci_creation c SET granted = c.attempts + 1, reason = g.reason,"
    " unproven = CASE WHEN g.reason = 'unproven' THEN c.unproven || g.report ELSE c.unproven END"
    " FROM unnest(%(ids)s::uuid[], %(reasons)s::text[], %(reports)s::text[]) AS g (id, reason, report)"
    " WHERE c.id = g.id"
)
STATEMENTS = (READ, SERVED, HEAR, HEARD, GRANT)
"""`tests/platform/hub/contexts/test_mirror_ci_reports_timing.py` times them."""


@dataclass(frozen=True)
class Asked:
    """A creation of the controller whose answer never came."""

    id: UUID
    name: str
    age: int
    """Seconds since it was first sent, by the controller's own clock at both ends."""
    attempts: int
    """How often it was sent."""
    known: int
    """The newest check run of the name the controller knows, 0 for none: the one it looks for is newer."""
    given_up: bool
    """Another check run was created since: only the end of the search is asked for."""
    sent: str | None
    """What the newest attempt said (`REPORTS`), None where the controller does not know."""
    report: str
    """What the controller has to say now (`REPORTS`)."""


@dataclass(frozen=True)
class Heard:
    """What the hub keeps of a creation (`hub.ci_creation`)."""

    sent_at: datetime
    attempts: int
    attempted_at: datetime
    granted: int
    reason: str | None
    unproven: Sequence[str]
    """The reports a creation without a proof was granted for."""


@dataclass(frozen=True)
class Record:
    """What the mirror holds of the App on the commit; `kept` false without anything."""

    kept: bool = False
    current: bool = False
    runs: tuple[tuple[int, str, str, str | None, datetime], ...] = ()
    """`id`, `name`, `status`, `conclusion` and `as_of`, newest first."""
    statuses: tuple[tuple[str, str], ...] = ()
    lost_at: datetime | None = None
    """When GitHub sent the newest delivery the hub never took (`LOST_AT`)."""

    def body(self) -> dict[str, Any]:
        if not self.kept:
            return {"kept": False}
        return {
            "kept": True,
            "current": self.current,
            "check_runs": [
                {"id": number, "name": name, "status": status, "conclusion": conclusion, "as_of": format_time(as_of)}
                for number, name, status, conclusion, as_of in self.runs
            ],
            "statuses": [{"context": context, "state": state} for context, state in self.statuses],
        }


def reported(name: object) -> bool:
    """Whether the CI controller of a device reports under `name`: as the hub's own (`ci_checks.reports`), and
    `agent/migrations`, which that one writes in the form of its other reports."""
    return name == MIGRATIONS or (ci_checks.reports(name) and name != APPROVAL)


def whole(now: datetime) -> dict[str, Any]:
    """The values `WHOLE` and `LOST_AT` take beside the commit (`sha`)."""
    return {"ahead": AHEAD, "compared": now - COMPARED, "events": list(EVENTS)}


def missing(current: bool, lost_at: datetime | None, *, sent_at: datetime, waited: timedelta) -> bool:
    """Whether a record that does not name the run of a creation proves that GitHub made none: it is `current`, the
    creation was `waited` for long enough, and no delivery the hub never took is younger than the creation, first sent
    at `sent_at`, however long ago that was. The one rule for a device's controller and for the hub's own."""
    return current and waited >= SETTLED and (lost_at is None or lost_at < sent_at - SKEW)


def record(
    connection: psycopg.Connection[Any], repo: str, sha: str, orgs: Sequence[str], now: datetime, *, enabled: bool
) -> Record:
    """The record of the commit (module docstring); `repo` in lower case, `orgs` the organizations the device is
    assigned to a workgroup of."""
    if not enabled or not orgs:
        return Record()
    app_id, slug = display.app()
    asked = {
        "repo": repo,
        "owner": repo.split("/", 1)[0],
        "orgs": list(orgs),
        "sha": sha,
        "app": app_id,
        "login": f"{slug}[bot]",
        **whole(now),
        "runs": RUNS_MAX + 1,
        "statuses": STATUSES_READ + 1,
    }
    row = connection.execute(READ, asked).fetchone()
    if row is None:
        return Record()
    runs, statuses, lost_at = list(row[1] or []), list(row[2] or []), row[3]
    current = bool(row[0]) and (lost_at is None or lost_at < now - LOST_WITHIN)
    newest: dict[str, str] = {}
    for context, state in statuses[:STATUSES_READ]:  # newest first
        if reported(context):
            newest.setdefault(context, state)
    uncut = len(runs) <= RUNS_MAX and len(statuses) <= STATUSES_READ and len(newest) <= STATUSES_MAX
    return Record(
        True,
        current and uncut,
        tuple(
            (number, name, status, conclusion, datetime.fromisoformat(as_of))
            for number, name, status, conclusion, as_of in runs[:RUNS_MAX]
            if reported(name)
        ),
        tuple(list(newest.items())[:STATUSES_MAX]),
        lost_at,
    )


def answer(
    connection: psycopg.Connection[Any], repo: str, sha: str, orgs: Sequence[str], now: datetime, *, enabled: bool
) -> dict[str, Any]:
    """The answer of the `GET` (module docstring)."""
    return record(connection, repo, sha, orgs, now, enabled=enabled).body()


def decide(asked: Asked, heard: Heard, found: Record, now: datetime) -> tuple[str, int | None, str | None]:
    """The hub's decision on one creation: `decision`, `run` and `reason` (module docstring). A `create` that `heard`
    does not grant yet is a new authorization, which the caller keeps.

    A run that ended otherwise than the newest attempt said is not taken up: it is one from before a lost file, or
    somebody else ended it. The record names it, so it stands against no proof that the report is not there."""
    waited = now - heard.attempted_at
    proven = missing(found.current, found.lost_at, sent_at=heard.sent_at, waited=waited)
    if asked.given_up:
        return ("done" if proven or waited >= LATE else "wait"), None, None
    since = heard.sent_at - SKEW
    for number, name, status, conclusion, as_of in found.runs:  # newest first
        said = status != "completed" or conclusion == asked.sent
        if name == asked.name and number > asked.known and as_of >= since and said:
            return "adopt", number, None
    return _again(asked, heard, waited, proven=proven)


def _again(asked: Asked, heard: Heard, waited: timedelta, *, proven: bool) -> tuple[str, None, str | None]:
    """Whether a creation whose run the record does not name may be sent once more (`decide`)."""
    if asked.attempts < heard.attempts:
        return "wait", None, None  # an older file: the grant it asks for may be spent
    if heard.granted > heard.attempts:
        return "create", None, heard.reason
    if proven:
        return "create", None, "absent"
    if waited < GIVEN_UP:
        return "wait", None, None
    if asked.report not in heard.unproven:
        return "create", None, "unproven"
    return ("done" if waited >= LATE else "stop"), None, None


def _served(connection: psycopg.Connection[Any], repo: str, orgs: Sequence[str]) -> UUID:
    """The organization for which the device may ask (`SERVED`); `403 forbidden` for every other device, the same for a
    repository the hub does not know."""
    row = connection.execute(SERVED, {"repo": repo, "orgs": list(orgs)}).fetchone()
    if row is None:
        raise HubError("forbidden")
    found: UUID = row[0]
    return found


def _hear(
    connection: psycopg.Connection[Any],
    of: tuple[UUID, UUID],
    commit: tuple[str, str],
    asked: Sequence[Asked],
    now: datetime,
) -> dict[UUID, Heard]:
    """Keep the creations of the question and lock their rows; `of` is the organization and the device that asks. An ID
    that stands for another creation, or for one of another organization, is `409 id_conflict`."""
    (org, device), (repo, sha) = of, commit
    named = {
        "org": org,
        "device": device,
        "repo": repo,
        "sha": sha,
        "now": now,
        "ids": [one.id for one in asked],
        "names": [one.name for one in asked],
        "ages": [one.age for one in asked],
        "attempts": [one.attempts for one in asked],
    }
    connection.execute(HEAR, named)
    rows = connection.execute(HEARD, named).fetchall()
    known = {row[0]: tuple(row[1:5]) for row in rows}
    if any(known.get(one.id) != (org, repo, sha, one.name) for one in asked):
        raise HubError("id_conflict")
    return {row[0]: Heard(*row[5:]) for row in rows}


def judged(
    connection: psycopg.Connection[Any],
    device: UUID,
    commit: tuple[str, str],
    orgs: Sequence[str],
    now: datetime,
    *,
    age: int,
    creations: Sequence[Asked],
    enabled: bool,
) -> dict[str, Any]:
    """The answer of the `POST` for `commit`, the repository in lower case and the SHA (module docstring), in the
    caller's transaction: the right first (`_served`), then the rows of the creations, locked before the mirror is read,
    so what is decided is decided on a record that is no older."""
    repo, sha = commit
    org = _served(connection, repo, orgs)
    kept = _hear(connection, (org, device), commit, creations, now) if creations else {}
    found = record(connection, repo, sha, orgs, now, enabled=enabled)
    decisions, granted = list[dict[str, Any]](), list[tuple[UUID, str, str]]()
    for one in creations:
        heard = kept[one.id]
        decision, run, reason = decide(one, heard, found, now)
        if decision == "create" and heard.granted <= heard.attempts and reason is not None:
            granted.append((one.id, reason, one.report))
        decisions.append(
            {"id": str(one.id), "attempts": heard.attempts, "decision": decision, "run": run, "reason": reason}
        )
    if granted:
        ids, reasons, reports = zip(*granted, strict=True)
        connection.execute(GRANT, {"ids": list(ids), "reasons": list(reasons), "reports": list(reports)})
    settled = found.current and age >= SETTLED.total_seconds()
    return {**found.body(), "settled": settled, "creations": decisions}
