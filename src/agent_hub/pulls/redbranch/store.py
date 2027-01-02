"""The rows of the red branches (ADR-4679): the state of a listed branch, its red phases and their causes.

- `standings` reads everything the judge needs of any number of branches in the same few statements, without a lock and
  without writing; `news` says whether the verdict on a branch differs from what is stored.
- `step` judges one branch (`rules.decide`) in the caller's transaction and writes what changed: its state on
  `hub.core_branch`, the kinds of cause of its head, and the red phase - opened, its causes begun and ended, closed.
  The job calls it for a branch with news alone; it reads the branch again under its lock. The same facts judged twice
  write nothing. Every opening, change of the causes and closing is one audit row `branch.red` with its reason.
- `close_unlisted` ends the red phases of branches the hub no longer follows.
- `notices` writes in the same transaction whom the hub tells of the begin and the end of a phase (ADR-4979).
- `block` keeps `hub.core_repo.blocked` as the branches of a repository have it, for the repositories `unsettled` finds.
- `lights` and `episodes` read what is stored; a request computes nothing. `episodes` is how another part of the hub
  gets the open red phases with their causes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.github_access import IN_EFFECT
from agent_hub.http import maximum
from agent_hub.pulls import owner
from agent_hub.pulls.derive import ROLLUP_KINDS
from agent_hub.pulls.lists import BRANCHES as LIST_BRANCHES
from agent_hub.pulls.lists import LISTS, mark
from agent_hub.pulls.redbranch import notices, origin, rules
from agent_hub.pulls.sync import new_id

AUDIT_ACTION = "branch.red"
ENTRIES_MAX = 200
"""The rows of the lists a cause names; it counts all of them."""
SHOWN_MAX = 10
"""The checks, rows and pull requests a page that shows anything else as well gets of each list (06-web.md section
12.3c, C3); the answer names the number of all of them."""
BLOCKING = ("develop", "staging")
"""The branches whose red state makes a repository `blocked` (ADR-1035 section 6): a note for people, no merge waits for
it."""

_FOLLOWED = "r.unlisted_at IS NULL AND b.unlisted_at IS NULL AND b.head_sha IS NOT NULL AND " + IN_EFFECT
FOLLOWED = (
    "SELECT b.id, b.org_id, b.repo_id, b.name, b.head_sha, b.light_state, h.seen_at, h.green_at, h.kinds, h.unsure,"
    " h.green_kinds, r.github_id, lower(split_part(r.full_name, '/', 1)), u.id IS NOT NULL, u.tests_check,"
    " u.times_check, u.list_branches, u.carriers, u.stuck_minutes, u.ignored_checks, u.lists_after_checks"
    " FROM hub.core_repo r JOIN hub.core_branch b ON b.repo_id = r.id"
    " LEFT JOIN hub.core_branch_head h ON h.branch_id = b.id AND h.head_sha = b.head_sha"
    " LEFT JOIN LATERAL (SELECT q.* FROM hub.core_branch_rule q WHERE q.repo = lower(r.full_name)"
    " AND (q.org_id = r.org_id OR q.org_id IS NULL) ORDER BY q.org_id NULLS LAST LIMIT 1) u ON true"
    " WHERE " + _FOLLOWED + " AND (%(repos)s::uuid[] IS NULL OR r.id = ANY(%(repos)s::uuid[]))"
    " AND (%(branch)s::uuid IS NULL OR b.id = %(branch)s::uuid) ORDER BY r.listed_at, r.id, b.name"
)
"""The branches the hub judges - every listed one of a listed repository in effect - with their head and with what the
check names of their repository mean: the organization's own row, else the one for every organization."""
LOCK: LiteralString = "SELECT id FROM hub.core_branch WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED"
"""One branch for its judgement. A delivery that writes it at this moment is not waited for: it announces the branch
where it changes it, and the job asks again in any case."""
CHECKS: LiteralString = (
    "SELECT b.id, c.kind, c.workflow, c.name, c.github_id, c.conclusion, COALESCE(c.completed_at, c.updated_at),"
    " c.started_at FROM hub.core_branch b JOIN hub.core_check c ON c.repo_id = b.repo_id AND c.head_sha = b.head_sha"
    " WHERE b.id = ANY(%s::uuid[]) AND c.kind = ANY(%s::text[]) ORDER BY b.id, c.kind, c.workflow, c.name"
)
RUNS: LiteralString = (
    "SELECT a.id, w.workflow_name, w.status = 'completed',"
    " CASE WHEN w.attempt = 1 THEN COALESCE(w.created_at, w.as_of) ELSE w.as_of END"
    " FROM unnest(%(ids)s::uuid[], %(githubs)s::bigint[], %(owners)s::text[], %(heads)s::text[])"
    " AS a(id, github, owner, head)"
    " JOIN hub.gh_workflow_run w ON w.repository_id = a.github AND w.head_sha = a.head AND w.owner = a.owner"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run n WHERE n.id = w.id AND n.owner = w.owner"
    " AND n.attempt > w.attempt)"
)
"""The newest attempt of each workflow run of the heads, whether it ended and when it began: between two of its jobs no
check says that it goes on. Only the mirror rows of the repository's own GitHub owner count (`agent_hub.ghmirror.store`,
"The binding"). GitHub gives a later attempt the creation time of the first, so its last change stands for its begin."""
KNOWN: LiteralString = (
    "SELECT b.id, f.list, f.seen_sha, f.blob_sha FROM hub.core_branch b"
    " JOIN hub.core_list f ON f.repo_id = b.repo_id AND f.branch = b.name"
    " WHERE b.id = ANY(%s::uuid[]) AND b.lists_sha = b.head_sha AND f.failed_at IS NULL AND f.seen_at IS NOT NULL"
    " AND (f.seen_sha IS NULL OR f.blob_sha IS NOT NULL)"
)
"""The lists of this very head with the ID of the file there, None for a head without it, and the mark of the one the
hub took over last: it knows the list when that is the mark of this file (`lists.mark`)."""
ENTRIES: LiteralString = (
    "WITH listed AS MATERIALIZED (SELECT r.* FROM hub.core_repo r WHERE r.id = ANY(%(repos)s::uuid[])), "
    + owner.JUDGED.replace(
        "{where}",
        "AND b.id = ANY(%(ids)s::uuid[]) AND b.lists_sha = b.head_sha AND EXISTS (SELECT 1 FROM hub.core_list f"
        " WHERE f.repo_id = e.repo_id AND f.branch = e.branch AND f.list = e.list AND f.failed_at IS NULL"
        " AND (f.seen_sha, f.blob_sha) IN (SELECT * FROM unnest(%(files)s::text[], %(marks)s::text[])))",
    )
    + " SELECT repo_id, branch, list, entry, reason, at, ignored_until FROM judged"
    " WHERE verdict IN ('red', 'due') OR invalid ORDER BY repo_id, branch, list, entry"
)
"""The rows of the lists that do not pass now, only of a list the hub took over as this head has it: one of `files` with
its mark of `marks` (`KNOWN`)."""


# --- what is stored ---


@dataclass(frozen=True)
class Cause:
    """One open cause of a red phase; `entries` are the first rows of the lists it names - one that did not come with it
    has the mark `late` -, `checks` the red checks that named it, `before_lists` and `late_checks` as in `rules.Cause`,
    `came` is where it came in, `pulls_total` the stored number of its pull requests (null while they are unknown)."""

    id: UUID
    kind: str
    reason: str
    since: datetime
    entries: tuple[Mapping[str, Any], ...]
    entries_total: int
    came: origin.Origin
    checks: tuple[str, ...] = ()
    before_lists: bool = False
    late_checks: tuple[str, ...] = ()
    pulls_total: int | None = None

    def held(self, here: bool) -> rules.Held:
        """The cause as the judge takes it; `here`: the newest head named or kept it before."""
        return rules.Held(
            self.kind,
            self.reason,
            self.since,
            tuple(rules.Entry(one["list"], one["entry"], late=bool(one.get("late"))) for one in self.entries),
            self.checks,
            before_lists=self.before_lists,
            unbrought=self.came.first_red_sha is None,
            more=self.entries_total > len(self.entries),
            here=here,
            late_checks=self.late_checks,
        )


@dataclass(frozen=True)
class Episode:
    """One open red phase of a branch, with its open causes, the oldest first; `checks_total` is the stored number of
    its checks."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    repo: str | None
    branch_id: UUID
    branch: str
    since: datetime
    head_sha: str
    checks: tuple[str, ...]
    causes: tuple[Cause, ...]
    checks_total: int


@dataclass(frozen=True)
class Light:
    """The last verdict on a branch, `red` with its open red phase."""

    repo_id: UUID
    branch: str
    state: str
    since: datetime
    red: Episode | None


_READ: LiteralString = (
    "SELECT b.repo_id, b.name, b.light_state, b.light_since, r.full_name, b.id, b.org_id, e.id, e.since, e.head_sha,"
    " e.checks, c.id, c.kind, c.reason, c.since, c.entries, c.entries_total, c.first_red_sha, c.last_good_sha,"
    " c.unjudged, c.pulls, c.pulls_unnamed, c.checks, c.before_lists, c.late_checks,"
    " c.pulls_total, e.checks_total"
    " FROM hub.core_repo r JOIN hub.core_branch b ON b.repo_id = r.id"
    " LEFT JOIN hub.core_branch_red e ON e.branch_id = b.id AND e.ended_at IS NULL"
    " LEFT JOIN hub.core_branch_red_cause c ON c.red_id = e.id AND c.ended_at IS NULL"
    " WHERE b.light_state IS NOT NULL AND {where} ORDER BY r.listed_at, r.id, b.name, c.since, c.kind"
)
LIGHTS: LiteralString = _READ.replace("{where}", "r.org_id = %s AND r.unlisted_at IS NULL AND b.unlisted_at IS NULL")
LIGHT: LiteralString = _READ.replace("{where}", "b.id = ANY(%s::uuid[])")


def _cause(row: Sequence[Any]) -> Cause:
    pulls = None if row[20] is None else tuple(row[20])
    came = origin.Origin(row[17], row[18], int(row[19]), pulls, int(row[21]))
    named = (tuple(row[22]), row[23], tuple(row[24]), row[25])
    return Cause(row[11], row[12], row[13], row[14], tuple(row[15]), int(row[16]), came, *named)


def _lights(rows: Sequence[Sequence[Any]]) -> dict[UUID, Light]:
    """The verdicts by the branch."""
    found: dict[UUID, list[Sequence[Any]]] = {}
    for row in rows:
        found.setdefault(row[5], []).append(row)
    lights = {}
    for held in found.values():
        repo_id, name, state, since, repo, branch_id, org_id, red_id, red_since, head, checks = held[0][:11]
        red = None
        if red_id is not None:
            causes = tuple(_cause(row) for row in held)
            named = (branch_id, name, red_since, str(head), tuple(checks), causes, int(held[0][26]))
            red = Episode(red_id, org_id, repo_id, repo, *named)
        lights[branch_id] = Light(repo_id, name, state, since, red)
    return lights


def lights(connection: Any, org: UUID) -> list[Light]:
    """The last verdict on every listed branch of the organization; a branch without one is none of them."""
    return list(_lights(connection.execute(LIGHTS, (org,)).fetchall()).values())


def episodes(connection: Any, org: UUID) -> list[Episode]:
    """The open red phases of the organization's listed branches with their open causes."""
    return [light.red for light in lights(connection, org) if light.red is not None]


def shown(light: Light, repairs: Mapping[UUID, Any], *, whole: bool = False) -> dict[str, Any]:
    """`light` of a branch in `GET /v1/orgs/{org}/pulls/summary`: of each list its first `SHOWN_MAX` entries, with
    `whole` every stored one; `repairs` are those of the causes (`agent_hub.redrepair.read`), none until the hub decided
    on it."""
    red, most = light.red, None if whole else SHOWN_MAX
    return {
        "state": light.state,
        "since": format_time(light.since),
        "red": None
        if red is None
        else {
            "since": format_time(red.since),
            "checks": list(red.checks[:most]),
            "checks_total": red.checks_total,
            "causes": [
                {
                    "kind": cause.kind,
                    "reason": cause.reason,
                    "since": format_time(cause.since),
                    "entries": [{"list": one["list"], "entry": one["entry"]} for one in cause.entries[:most]],
                    "entries_total": cause.entries_total,
                    "first_red_sha": cause.came.first_red_sha,
                    "last_good_sha": cause.came.last_good_sha,
                    "unjudged": cause.came.unjudged,
                    "pulls": None if cause.came.pulls is None else list(cause.came.pulls[:most]),
                    "pulls_total": cause.pulls_total,
                    "pulls_unnamed": cause.came.unnamed,
                    "repair": repairs.get(cause.id),
                }
                for cause in red.causes
            ],
        },
    }


# --- whether a repository is blocked ---

_BLOCKS: LiteralString = (
    "b.unlisted_at IS NULL AND b.name = ANY(%(blocking)s::text[])"
    " AND (b.light_state = 'red' OR (b.light_state IS NULL AND b.ci = 'failure'))"
)
"""A listed branch of `BLOCKING` is red: by the hub's verdict, by its CI only while there is none."""
_BLOCKED: LiteralString = "EXISTS (SELECT 1 FROM hub.core_branch b WHERE b.repo_id = r.id AND " + _BLOCKS + ")"
BLOCKERS: LiteralString = (
    "SELECT b.repo_id, b.id, b.light_state IS NULL FROM hub.core_branch b"
    " WHERE (%(repos)s::uuid[] IS NULL OR b.repo_id = ANY(%(repos)s::uuid[])) AND " + _BLOCKS
)
UNSETTLED: LiteralString = (
    "SELECT r.id FROM hub.core_repo r WHERE (%(repos)s::uuid[] IS NULL OR r.id = ANY(%(repos)s::uuid[]))"
    " AND r.blocked <> " + _BLOCKED + " ORDER BY r.id"
)
HOLD: LiteralString = "SELECT id FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED"
BLOCK: LiteralString = (
    "UPDATE hub.core_repo r SET blocked = NOT r.blocked"
    " WHERE r.id = %(repo)s AND r.blocked <> " + _BLOCKED + " RETURNING r.org_id"
)


def unsettled(connection: Any, repos: Sequence[UUID] | None = None) -> list[UUID]:
    """The repositories, of `repos` or of all, whose stored `blocked` is not what their branches say: one taken off the
    list has no listed branch, so it is free, also when it is listed again without any. It takes no lock."""
    asked = {"repos": None if repos is None else list(repos), "blocking": list(BLOCKING)}
    return [row[0] for row in connection.execute(UNSETTLED, asked).fetchall()]


def blockers(connection: Any, repos: Sequence[UUID] | None = None) -> dict[UUID, dict[UUID, bool]]:
    """The branches that block the repositories, of `repos` or of all, by the repository; each with whether its CI alone
    says so, without a verdict. It takes no lock."""
    asked = {"repos": None if repos is None else list(repos), "blocking": list(BLOCKING)}
    found: dict[UUID, dict[UUID, bool]] = {}
    for repo, branch, by_ci in connection.execute(BLOCKERS, asked).fetchall():
        found.setdefault(repo, {})[branch] = by_ci
    return found


def hold(connection: Any, repo: UUID) -> bool:
    """Lock the row of `repo` for `block` in the same transaction; False, and no lock, while another one holds it."""
    return connection.execute(HOLD, (repo,)).fetchone() is not None


def block(connection: Any, repo: UUID) -> UUID | None:
    """Store whether `repo` is blocked; its organization, None where the stored value is right by now. It locks the row
    of the repository and no branch, so a caller that must not wait takes `hold` first. A verdict another hub commits
    beside this transaction is not in the value, and that hub may have read the value of before: the caller asks
    `unsettled` once more after its commit."""
    row = connection.execute(BLOCK, {"repo": repo, "blocking": list(BLOCKING)}).fetchone()
    return None if row is None else row[0]


# --- what the judge reads ---


@dataclass(frozen=True)
class Standing:
    """One followed branch as it is stored: its head with that head's last verdict (`seen` false while the head has no
    row) and the kinds of cause its green verdicts proved it free of (`proven`), its last state, its open red phase, and
    the facts `rules.decide` judges. `came` holds the origin of each open cause the hub did not know completely, looked
    up again for a verdict on the head, and `late` the same as it holds without one (`_without_verdict`)."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    head: str
    state: str | None
    seen: bool
    proven: frozenset[str]
    kinds: tuple[str, ...] | None
    unsure: frozenset[str]
    red: Episode | None
    facts: rules.Facts
    came: Mapping[UUID, origin.Origin] = field(default_factory=dict)
    late: Mapping[UUID, origin.Origin] = field(default_factory=dict)


def _expired_at(reason: str | None, at: datetime | None, ignored: datetime | None, now: datetime) -> datetime | None:
    """When a row of a list stopped passing: at its age, or when it was no longer ignored; None where no time says."""
    times = [at + owner.MAX_AGE] if reason == "too_old" and at is not None else []
    if ignored is not None and ignored <= now:
        times.append(ignored)
    return max(times, default=None)


def _rule(row: Sequence[Any]) -> rules.Rule | None:
    """What the check names mean, from the last columns of `FOLLOWED`."""
    given, tests, times, branches, carriers, stuck, ignored, after = row
    if not given:
        return None
    return rules.Rule(
        tests, times, frozenset(branches), frozenset(carriers), timedelta(minutes=stuck), frozenset(ignored), after
    )


def judging(branches: Sequence[Sequence[Any]], now: datetime) -> dict[str, Any]:
    """What `owner.JUDGED` reads for these branches at `now`: a response time is judged by the maximum its own row
    names, else by the default (`agent_hub.http.maximum`)."""
    params = {"repos": [row[2] for row in branches], "ids": [row[0] for row in branches], "now": now}
    return params | {"age": owner.MAX_AGE, "ahead": owner.IGNORE_AHEAD, "maximum": maximum.DEFAULT_MS}


def _failing(
    connection: Any, branches: Sequence[Sequence[Any]], now: datetime
) -> tuple[dict[UUID, set[str]], dict[tuple[UUID, str], list[rules.Entry]]]:
    """The known lists by the branch and their failing rows by the repository and the branch's name."""
    known: dict[UUID, set[str]] = {}
    entries: dict[tuple[UUID, str], list[rules.Entry]] = {}
    ids = [row[0] for row in branches]
    if not ids:
        return known, entries
    marks: dict[str, str] = {}
    for branch, name, seen, blob in connection.execute(KNOWN, (ids,)).fetchall():
        if seen is not None and mark(seen) != blob:
            continue
        known.setdefault(branch, set()).add(str(name))
        if seen is not None:
            marks[seen] = blob
    params = judging(branches, now) | {"files": list(marks), "marks": list(marks.values())}
    for repo, name, listed, entry, reason, at, ignored in connection.execute(ENTRIES, params).fetchall():
        found = rules.Entry(listed, entry, _expired_at(reason, at, ignored, now))
        entries.setdefault((repo, name), []).append(found)
    return known, entries


def standings(
    connection: Any, now: datetime, repos: Sequence[UUID] | None = None, *, branch: UUID | None = None
) -> list[Standing]:
    """The branches the hub judges, of `repos` alone or of every repository, or the one `branch`: six statements for any
    number of them, and at most three more for each open cause whose origin is not completely known, for one of the rows
    on a new head two beside them (`origin.named`). It takes no lock."""
    asked = {"repos": None if repos is None else list(repos), "branch": branch}
    rows = connection.execute(FOLLOWED, asked).fetchall()
    if not rows:
        return []
    ids = [row[0] for row in rows]
    checks: dict[UUID, list[rules.Check]] = {}
    for row in connection.execute(CHECKS, (ids, list(ROLLUP_KINDS))).fetchall():
        checks.setdefault(row[0], []).append(rules.Check(*row[1:]))
    rule = {row[0]: _rule(row[13:]) for row in rows}
    params = {"ids": ids, "githubs": [row[11] for row in rows], "owners": [row[12] for row in rows]}
    running: dict[UUID, list[datetime]] = {}
    ended: set[UUID] = set()
    for found, workflow, done, began in connection.execute(RUNS, params | {"heads": [r[4] for r in rows]}).fetchall():
        if (rule[found] or rules.Rule()).ignores(workflow or ""):
            continue
        if done:
            ended.add(found)
        else:
            running.setdefault(found, []).append(began)
    listed = [row for row in rows if row[3] in LIST_BRANCHES and _lists_count(rule[row[0]], row[3])]
    known, entries = _failing(connection, listed, now)
    stored = _lights(connection.execute(LIGHT, (ids,)).fetchall())
    result = []
    for row in rows:
        key, light = row[0], stored.get(row[0])
        red = None if light is None else light.red
        facts = rules.Facts(
            branch=row[3],
            seen_at=row[6] or now,
            checks=checks.get(key, []),
            running=running.get(key, []),
            ended=key in ended,
            was_green=row[7] is not None,
            entries=entries.get((row[2], row[3]), []),
            known=frozenset(known.get(key, ())),
            held=[] if red is None else [cause.held(red.head_sha == row[4]) for cause in red.causes],
            rule=rule[key],
        )
        came = {} if red is None else _again(connection, red, facts)
        late = came if red is None or red.head_sha == row[4] else _without_verdict(connection, red, came)
        kinds = None if row[8] is None else tuple(row[8])
        stand = (row[6] is not None, _proven(*row[7:11]), kinds, frozenset(row[9] or ()))
        result.append(Standing(key, row[1], row[2], row[4], row[5], *stand, red, facts, came, late))
    return result


def _proven(green_at: datetime | None, kinds: Any, unsure: Any, stored: Any) -> frozenset[str]:
    """The kinds of cause the green verdicts of a head proved it free of: as they are stored, and where the release
    before wrote the verdict without them, what it proved. A green verdict leaves only the rows open, so those count
    there only while it is still the last one (`origin.CHAIN` judges such a row in the same way)."""
    if stored is not None or green_at is None:
        return frozenset(stored or ())
    last = kinds == [] and rules.ROWS not in (unsure or ())
    return frozenset(rules.KINDS) - (frozenset() if last else {rules.ROWS})


def _lists_count(rule: rules.Rule | None, branch: str) -> bool:
    """Whether the rows of the lists say anything about `branch`: without a rule nobody knows, so they are read."""
    return rule is None or branch in rule.list_branches


def _origin(
    connection: Any,
    branch: UUID,
    head: str,
    facts: rules.Facts,
    cause: rules.Cause | rules.Held,
    *,
    without: str | None = None,
) -> origin.Origin:
    """Where `cause`, which the head `head` has, came in. Of the rows only those that came with it say when: all that
    fail now where the stored cause does not name them, and all of a list its check alone named. The checks of their
    lists say which earlier head was free of them: of both lists where the cause does not name all its rows."""
    rows = None
    if cause.kind == rules.ROWS:
        rule = facts.rule or rules.Rule()
        first = {entry.key for entry in cause.entries if not entry.late}
        every = isinstance(cause, rules.Held) and cause.more
        unread = rule.unread(cause)
        named = [row for row in facts.entries if every or row.key in first or row.list in unread]
        expired = [entry.expired_at for entry in named]
        lists = set(LISTS) if every else unread | {name for name, _entry in first}
        judges = frozenset(check for check, name in rule.checked.items() if name in lists)
        rows = origin.Rows(expired, facts.known >= set(LISTS), judges, not (first or named))
    checks = frozenset(cause.checks)
    sought = origin.Sought(cause.kind, facts.branch, checks, cause.before_lists, facts.rule, rows, without)
    return origin.find(connection, branch, head, sought)


def _again(connection: Any, red: Episode, facts: rules.Facts) -> dict[UUID, origin.Origin]:
    """Where each open cause came in that the hub does not know completely: the delivery of a push or of a merge may
    come after the checks, and a list may be read later. A last good commit once known stays one, and so do the pull
    requests where the lookup cannot say any: the hub did not read the lists of this head."""
    found = {}
    for cause in red.causes:
        first = cause.came.first_red_sha
        if first is None or cause.came.complete(cause.kind):
            continue
        held = cause.held(here=False)
        came = _origin(connection, red.branch_id, first, facts, held, without=cause.came.last_good_sha)
        if came.pulls is not None or cause.came.pulls is None:
            found[cause.id] = came
    return found


def _without_verdict(connection: Any, red: Episode, came: Mapping[UUID, origin.Origin]) -> dict[UUID, origin.Origin]:
    """`came` while the branch has a newer head than the one judged last. Nothing says yet which rows fail there, so the
    lookup by the rows of that head does not count for a cause of them: its two commits stay, and only the pull requests
    between these are looked up again."""
    found = {}
    for cause in red.causes:
        if cause.kind != rules.ROWS:
            again = came.get(cause.id)
        elif cause.came.first_red_sha is None or not cause.came.unnamed:
            continue
        else:
            again = origin.named(connection, red.branch_id, cause.came)
        if again is not None:
            found[cause.id] = again
    return found


# --- what a verdict changes ---

_CAUSES: ContextVar[set[UUID] | None] = ContextVar("red_branch_causes_written", default=None)


@contextmanager
def collecting() -> Iterator[set[UUID]]:
    """The causes begun, changed or ended in the block, for the pass to announce them once they are committed. Put it
    around the transaction: what an error rolls back leaves the block with that error."""
    written: set[UUID] = set()
    token = _CAUSES.set(written)
    try:
        yield written
    finally:
        _CAUSES.reset(token)


def _wrote(causes: Iterable[UUID]) -> None:
    written = _CAUSES.get()
    if written is not None:
        written.update(causes)


def _entries(cause: rules.Cause) -> list[dict[str, Any]]:
    found = []
    for entry in cause.entries[:ENTRIES_MAX]:
        row: dict[str, Any] = {"list": entry.list, "entry": entry.entry}
        found.append({**row, "late": True} if entry.late else row)
    return found


def _goes_on(one: Standing, old: Cause, new: rules.Cause | rules.Held) -> Cause:
    """The open cause `old` as the verdict leaves it: named again, or kept with the checks and rows it still has."""
    came = one.came.get(old.id, old.came)
    if isinstance(new, rules.Held):
        left = {entry.key for entry in new.entries}
        kept = tuple(row for row in old.entries if (row["list"], row["entry"]) in left)
        total = old.entries_total - len(old.entries) + len(kept)
        named = replace(old, checks=new.checks, late_checks=new.late_checks)
        return replace(named, came=came, entries=kept, entries_total=total)
    entries, total = tuple(_entries(new)), len(new.entries)
    named = replace(old, checks=new.checks, late_checks=new.late_checks, before_lists=new.before_lists)
    return replace(named, reason=new.reason, entries=entries, entries_total=total, came=came)


def _after(one: Standing, red: Episode, verdict: rules.Verdict) -> list[tuple[Cause, Cause]]:
    """Each cause of `red` that stays open, as it is stored and as it is to be stored."""
    left: dict[str, rules.Cause | rules.Held] = {held.kind: held for held in verdict.kept}
    left.update({cause.kind: cause for cause in verdict.causes if cause.kind in verdict.on})
    return [(cause, _goes_on(one, cause, left[cause.kind])) for cause in red.causes if cause.kind in left]


def _proves(verdict: rules.Verdict) -> frozenset[str]:
    """The kinds of cause `verdict` proves its head free of for good: those a green one does not leave open."""
    return frozenset(rules.KINDS) - verdict.unsure if verdict.state == rules.GREEN else frozenset()


def _late(one: Standing) -> list[tuple[Cause, Cause]]:
    """The open causes whose origin the hub knows better by now, as stored and as to be stored: a merge names its pull
    request although the newest head still waits for its verdict (`_without_verdict`)."""
    if one.red is None:
        return []
    found = [(cause, replace(cause, came=one.late[cause.id])) for cause in one.red.causes if cause.id in one.late]
    return [(old, new) for old, new in found if old != new]


def news(one: Standing, verdict: rules.Verdict | rules.Wait) -> bool:
    """Whether `step` would write something: only then does the job lock the branch."""
    if not one.seen:
        return True
    if isinstance(verdict, rules.Wait):
        return bool(_late(one))
    green = verdict.state == rules.GREEN
    if (one.state, one.kinds, one.unsure) != (verdict.state, tuple(verdict.kinds), verdict.unsure):
        return True
    if not _proves(verdict) <= one.proven or (one.red is None) != green:
        return True
    if one.red is None:
        return False
    stay = _after(one, one.red, verdict)
    return (
        (one.red.head_sha, one.red.checks) != (one.head, verdict.checks)
        or len(stay) != len(one.red.causes)
        or bool(set(verdict.kinds) - verdict.on)
        or any(old != new for old, new in stay)
    )


def by_time(
    one: Standing, verdict: rules.Verdict | rules.Wait, since: datetime, now: datetime, due: Sequence[datetime] = ()
) -> bool:
    """Whether time alone brought what is new in `verdict` at `now`, so that no event could have announced it. The job's
    sweep finds these. Only what a clock shows counts so, and only since the last sweep, at `since`:

    - the wait of the head ended: its last open run has been open too long since then (`rules.timeout`), or one of the
      times `due` came that it waited for (`rules.waited`). The wait held its causes back, but no origin of an open one
      (`_late`), so a pull request named late beside it is the work of an event;
    - a row of a list expired on a head that had its verdict, and without it there would be nothing new.

    Everything else - a check, a list, a commit, a pull request named late, a run first seen after its time - an event
    brought."""
    if isinstance(verdict, rules.Wait):
        return not _late(one)
    ends = rules.timeout(one.facts)
    if (ends is not None and since < ends <= now) or any(rules.waited(one.facts, at) for at in due):
        return not _late(one)
    if one.kinds is None:
        return False
    stored = {(row["list"], row["entry"]) for cause in (one.red.causes if one.red else ()) for row in cause.entries}
    left = [
        entry
        for entry in one.facts.entries
        if entry.expired_at is None or entry.expired_at < since or entry.key in stored
    ]
    if len(left) == len(one.facts.entries):
        return False
    return not news(one, rules.decide(replace(one.facts, entries=left), now))


def _words(causes: Sequence[Cause] | Sequence[rules.Cause | rules.Held]) -> str:
    """The causes as the audit names them, for example `code:failed_check,rows:row_expired`."""
    return ",".join(sorted(f"{cause.kind}:{cause.reason}" for cause in causes)) or "none"


def _audit(
    connection: Any, branch: tuple[UUID, UUID], red: UUID | str, step: str, reason: str, *words: str, now: datetime
) -> None:
    """One audit row of the branch (its ID and organization); `words` are the causes before and after."""
    detail = {"step": step, "reason": reason, "red_id": str(red), "before": words[0], "causes": words[1]}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT_ACTION,
            result="ok",
            org_id=branch[1],
            target_kind="core_branch",
            target_id=str(branch[0]),
            detail=detail,
        ),
    )


def _opened_by(causes: Sequence[rules.Cause]) -> str:
    """Why a red phase opened: without an event of GitHub a row of a list expired or a run did not end in time."""
    reasons = {cause.reason for cause in causes}
    if reasons <= {rules.ROW_EXPIRED}:
        return rules.ROW_EXPIRED
    return rules.UNFINISHED if reasons <= {rules.ROW_EXPIRED, rules.UNFINISHED} else "red_check"


def _free_before(one: Standing, red: Episode, cause: rules.Cause) -> str | None:
    """The head judged before this one, where its stored cause shows that the rows new in `cause` did not fail there:
    it names rows of their lists, all it had, and none of these. The way back takes it only where the hub read these
    lists there (`origin.CHAIN`). Of a list the cause names by its check alone that head may have failed as well."""
    old = next((held for held in red.causes if held.kind == rules.ROWS), None)
    if cause.kind != rules.ROWS or old is None or red.head_sha == one.head or old.entries_total > len(old.entries):
        return None
    if (one.facts.rule or rules.Rule()).unread(cause):
        return None
    failed = {(entry["list"], entry["entry"]) for entry in old.entries}
    read = {name for name, _entry in failed}
    new = [entry for entry in cause.entries if not entry.late]
    return red.head_sha if new and all(row.list in read and row.key not in failed for row in new) else None


def _begin(
    connection: Any, one: Standing, red: UUID | str, cause: rules.Cause, now: datetime, *, without: str | None = None
) -> None:
    came = _origin(connection, one.id, one.head, one.facts, cause, without=without)
    ident = new_id(now)
    _wrote([UUID(ident)])
    connection.execute(
        "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total,"
        " first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed, checks, before_lists, late_checks)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            ident,
            one.org_id,
            red,
            cause.kind,
            cause.reason,
            cause.since,
            Jsonb(_entries(cause)),
            len(cause.entries),
            came.first_red_sha,
            came.last_good_sha,
            came.unjudged,
            None if came.pulls is None else list(came.pulls),
            came.unnamed,
            list(cause.checks),
            cause.before_lists,
            list(cause.late_checks),
        ),
    )


def _write(connection: Any, new: Cause) -> None:
    """Write an open cause that goes on differently."""
    _wrote([new.id])
    came = new.came
    connection.execute(
        "UPDATE hub.core_branch_red_cause SET reason = %s, entries = %s, entries_total = %s, first_red_sha = %s,"
        " last_good_sha = %s, unjudged = %s, pulls = %s, pulls_unnamed = %s, checks = %s, before_lists = %s,"
        " late_checks = %s WHERE id = %s",
        (
            new.reason,
            Jsonb(list(new.entries)),
            new.entries_total,
            came.first_red_sha,
            came.last_good_sha,
            came.unjudged,
            None if came.pulls is None else list(came.pulls),
            came.unnamed,
            list(new.checks),
            new.before_lists,
            list(new.late_checks),
            new.id,
        ),
    )


def _end(connection: Any, causes: Sequence[Cause], now: datetime) -> None:
    _wrote(cause.id for cause in causes)
    connection.execute(
        "UPDATE hub.core_branch_red_cause SET ended_at = %s WHERE id = ANY(%s)", (now, [cause.id for cause in causes])
    )


def _close(connection: Any, red: Episode, reason: str, green: str | None, now: datetime) -> None:
    _end(connection, red.causes, now)
    connection.execute(
        "UPDATE hub.core_branch_red SET ended_at = %s, green_sha = %s WHERE id = %s", (now, green, red.id)
    )
    if green is not None:
        notices.closed(connection, red.id, now)
    _audit(connection, (red.branch_id, red.org_id), red.id, "closed", reason, _words(red.causes), "none", now=now)


def _open(connection: Any, one: Standing, verdict: rules.Verdict, now: datetime) -> None:
    red = new_id(now)
    connection.execute(
        "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (red, one.org_id, one.id, verdict.since, one.head, list(verdict.checks)),
    )
    for cause in verdict.causes:
        _begin(connection, one, red, cause, now)
    notices.opened(connection, UUID(red), now)
    reason = _opened_by(verdict.causes)
    _audit(connection, (one.id, one.org_id), red, "opened", reason, "none", _words(verdict.causes), now=now)


def _came(cause: Cause) -> set[tuple[str, str]]:
    """The rows that came with the cause."""
    return {(row["list"], row["entry"]) for row in cause.entries if not row.get("late")}


def _aged(one: Standing, cause: Cause) -> bool:
    """Whether all that is left of what came with this cause of the rows are rows that expired by their age."""
    came = _came(cause)
    if not came or cause.entries_total > len(cause.entries):
        return False
    if (one.facts.rule or rules.Rule()).unread(cause.held(here=True)):
        return False
    return came <= {row.key for row in one.facts.entries if row.expired_at is not None}


def _settled(
    connection: Any, one: Standing, red: Episode, stay: list[tuple[Cause, Cause]]
) -> list[tuple[Cause, Cause]]:
    """The causes that stay open with their origin looked up again from this head where the stored one no longer holds:
    the way back from a new head does not reach its first commit - a forced push took it from the branch, or the hub
    does not know the way -, the statuses of the lists came after the checks, or the hub reads the rows by which the
    cause goes on for the first time, which this head may have brought. Where a commit brought a cause and only rows
    that expired are left of it (`_aged`), the lookup takes the blame from that commit, or leaves the origin."""
    way = None if red.head_sha == one.head else origin.way(connection, one.id, one.head)
    found = []
    for old, new in stay:
        first, settled = new.came.first_red_sha, new
        gone = way is not None and first is not None and first not in way
        came = _came(new)
        read = bool(came) and not came & _came(old)
        if gone or read or old.before_lists != new.before_lists:
            settled = replace(new, came=_origin(connection, one.id, one.head, one.facts, new.held(here=True)))
        elif first is not None and _aged(one, new):
            without = new.came.last_good_sha
            aged = _origin(connection, one.id, one.head, one.facts, new.held(here=True), without=without)
            settled = replace(new, came=aged) if aged.first_red_sha is None else new
        found.append((old, settled))
    return found


def _change(connection: Any, one: Standing, red: Episode, verdict: rules.Verdict, now: datetime) -> bool:
    """Take over a verdict that finds the branch still red; False when nothing changed."""
    changed = False
    if (red.head_sha, red.checks) != (one.head, verdict.checks):
        connection.execute(
            "UPDATE hub.core_branch_red SET head_sha = %s, checks = %s WHERE id = %s",
            (one.head, list(verdict.checks), red.id),
        )
        changed = True
    stay = _settled(connection, one, red, _after(one, red, verdict))
    staying = {old.id for old, _new in stay}
    gone = [cause for cause in red.causes if cause.id not in staying]
    if gone:
        _end(connection, gone, now)
    for old, new in stay:
        if old != new:
            _write(connection, new)
            changed = True
    begun = [cause for cause in verdict.causes if cause.kind not in verdict.on]
    for cause in begun:
        _begin(connection, one, red.id, cause, now, without=_free_before(one, red, cause))
    causes: list[rules.Cause | rules.Held] = list(verdict.causes)
    causes.extend(verdict.kept)
    before, after = _words(red.causes), _words(causes)
    if before == after and not begun and not gone:  # a new cause may read as the old one of its kind did
        return changed
    notices.changed(connection, red.id, now)
    _audit(connection, (one.id, one.org_id), red.id, "changed", "causes_changed", before, after, now=now)
    return True


def take(connection: Any, branch_id: UUID) -> bool:
    """Lock one branch for `step`; False while another transaction holds it."""
    return connection.execute(LOCK, (branch_id,)).fetchone() is not None


def step(connection: Any, branch_id: UUID, now: datetime) -> UUID | None:
    """Judge one branch and write what changed (module docstring); the organization whose page shows it differently
    now, None where nothing changed. Without a verdict only the origin of an open cause can (`_late`)."""
    if not take(connection, branch_id):
        return None
    found = standings(connection, now, branch=branch_id)
    if not found:
        return None
    one = found[0]
    if not one.seen:  # no push brought this head: the hub read it from GitHub
        connection.execute(
            "INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, seen_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (branch_id, head_sha) DO NOTHING",
            (one.id, one.org_id, one.head, now),
        )
    verdict = rules.decide(one.facts, now)
    if isinstance(verdict, rules.Wait):
        late = _late(one)
        for _old, new in late:
            _write(connection, new)
        return one.org_id if late else None
    green = verdict.state == rules.GREEN
    connection.execute(
        "UPDATE hub.core_branch_head SET kinds = %(kinds)s, unsure = %(unsure)s, green_at = CASE WHEN %(green)s"
        " THEN COALESCE(green_at, %(now)s) ELSE green_at END, green_kinds = COALESCE(%(proven)s::text[], green_kinds)"
        " WHERE branch_id = %(branch)s AND head_sha = %(head)s"
        " AND (kinds IS DISTINCT FROM %(kinds)s::text[] OR unsure IS DISTINCT FROM %(unsure)s::text[]"
        " OR green_kinds IS DISTINCT FROM COALESCE(%(proven)s::text[], green_kinds))",
        {
            "kinds": verdict.kinds,
            "unsure": sorted(verdict.unsure),
            "green": green,
            # also of a red verdict, before it replaces the kinds by which the lookup of an origin reads an older row
            "proven": sorted(one.proven | _proves(verdict)) or None,
            "now": now,
            "branch": one.id,
            "head": one.head,
        },
    )
    changed = False
    if one.red is None and not green:
        _open(connection, one, verdict, now)
        changed = True
    elif one.red is not None and green:
        _close(connection, one.red, "checks_green", one.head, now)
        changed = True
    elif one.red is not None:
        changed = _change(connection, one, one.red, verdict, now)
    if one.state != verdict.state:
        connection.execute(
            "UPDATE hub.core_branch SET light_state = %s, light_since = %s WHERE id = %s",
            (verdict.state, verdict.since, one.id),
        )
        changed = True
    return one.org_id if changed else None


class Unlisted(NamedTuple):
    """A branch the hub no longer follows, whose state it forgot (`close_unlisted`) or could not take (`unclosed`);
    `red`: a red phase ended with it."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    head: str | None
    red: bool


UNCLOSED: LiteralString = (
    "SELECT b.id, b.org_id, b.repo_id, b.head_sha FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
    " WHERE b.light_state IS NOT NULL AND (%(repos)s::uuid[] IS NULL OR r.id = ANY(%(repos)s::uuid[]))"
    " AND NOT (" + _FOLLOWED + ")"
)
UNLISTED: LiteralString = UNCLOSED + " FOR NO KEY UPDATE OF b SKIP LOCKED"
"""`UNCLOSED` with a lock on each, without the ones another transaction holds."""


def unclosed(connection: Any, repos: Sequence[UUID] | None = None) -> list[Unlisted]:
    """The branches `close_unlisted` left out in the same transaction, because another one holds them. Nothing says that
    it announces them, so the job asks again. It takes no lock."""
    rows = connection.execute(UNCLOSED, {"repos": None if repos is None else list(repos)}).fetchall()
    return [Unlisted(branch, org, repo, head, red=False) for branch, org, repo, head in rows]


def close_unlisted(connection: Any, now: datetime, repos: Sequence[UUID] | None = None) -> list[Unlisted]:
    """End the red phases of the branches the hub no longer follows, of `repos` alone or of every repository, and forget
    their state: nothing says any more whether they are red. `unclosed` names those another transaction holds."""
    rows = connection.execute(UNLISTED, {"repos": None if repos is None else list(repos)}).fetchall()
    if not rows:
        return []
    stored = _lights(connection.execute(LIGHT, ([row[0] for row in rows],)).fetchall())
    for light in stored.values():
        if light.red is not None:
            _close(connection, light.red, "unlisted", None, now)
    connection.execute(
        "UPDATE hub.core_branch SET light_state = NULL, light_since = NULL WHERE id = ANY(%s)", (list(stored),)
    )
    return [
        Unlisted(branch, org, repo, head, stored[branch].red is not None)
        for branch, org, repo, head in rows
        if branch in stored
    ]
