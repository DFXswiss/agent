"""When the hub merges a finished pull request: an organization's setting per repository and base (ADR-1153, amendment
of 2026-12-26), never a constant of the code.

- `hub.core_merge_rule` holds at most one row per organization, repository (`owner/name` in lower case) and base:
  `merge_after` `review1` - the hub merges after a clean Review 1 and Review 2 follows the merge - or `both` - after
  both reviews. Without a row both reviews hold; `both` is the stored form of that default, so the hub deletes no row.
  `pulls` says for whose pull requests `review1` holds: `all`, or `admins`, those whose creating task belongs to an
  admin of the organization (`agent_hub.automerge.admins`; in doubt it is no admin's). With `both` it is `all`.
  `repair_ignores` (ADR-3374) says whether a test run a pull request ignores must name its repair or its overrun; the
  build of the facts reads it once (`repairing`, `agent_hub.automerge.ignores`). Without a row it is false, and a save
  that does not name it leaves it as it is. A rule of `main` never has it: a release carries what its source took.
  `verified_rows` (ADR-3478, amendment of 2026-12-28) says that the repository names the verdict on the rows of its
  heavy runs in an annotation of its light workflow (`agent_hub.automerge.heavyrows`), and that a head without a green
  one becomes neither Ready nor merged. The verdict belongs to the head, whatever its base, so one rule with it holds
  for every pull request of the repository (`verified_rows`). It is stored and refused like `repair_ignores`; the build
  of the facts reads it, so a change counts with the next build.
  `database_notice` (ADR-3826, amendment of 2026-12-28) says whether the hub judges the database change notice of a
  pull request into that base itself (`agent_hub.automerge.rules.database_notice`): the build reads the bases of the
  repository once (`noticing`), and a pull request into another base of a repository with such a rule passes that
  check. Without a row it is false, a save that does not name it leaves it as it is, and `main` never has it. The
  migration that added it seeded the one repository whose workflow the judgement implements, so the judgement holds
  from the first start. Every deciding statement reads the flag as it is now (`NOTICE_OWED`): kept facts of such a
  repository without the current mark of the judged evidence decide nothing (`hubfacts.evidence_owed`, ADR-3826,
  second amendment of 2026-12-29).
  `merge_result` (ADR-1660 section 4, "The merge result is checked") says whether the light checks run on the merge
  result before the hub merges into that base; `agent_hub.merging.mergecheck` alone reads it, with every decision, so
  a change counts at once. Without a row it is false, a save that does not name it leaves it as it is, `main` never
  has it, and a repository without a light workflow the hub knows (`agent_hub.coordinator.light`) takes none.
- For the base `main` a rule is `release_gate` (ADR-1153, amendment of 2026-12-27): the hub merges a release only once
  the status `release gate` passed on its head. The reader takes the rule into the facts (`gated`,
  `agent_hub.mergepolicy.inputs`), so a change counts with the next build of the facts. `both` takes it back.
- **Read at the decision.** Every statement that decides Ready or a merge reads the setting live as the fact `KEY`
  (`FACT`, part of `agent_hub.automerge.holds.FACTS`), so a change counts with the next decision, the merge executor's
  own included, without a deploy or a new build of the facts. The fact is the base Review 2 follows into, else null: a
  pull request retargeted since is never decided by the rule of its old base (`selfmerge.review2_after`).
- **A release of one pull request or one task** (ADR-1153, amendment of 2026-12-30, `agent_hub.automerge.mergereleases`)
  says for that pull request alone, or for every pull request that task created or adopted, what `review1` says here
  for all. `FACT` answers for the release and the setting together, so whatever reads the fact follows both. Both hold
  only for the pull request they were given to, proven by GitHub's ID of it, never for another one that got its number
  (`released_to`, `TASK_RELEASE`).
- **Nothing else is loosened.** The setting lifts the condition `review2` alone (`conditions.Conditions.review2_after`),
  and only for a Review 2 that is not there yet: a merge blocker recorded at the head holds
  (`conditions.review2_holds`). Conflicts, checks, protected paths, holds, the freeze and a link's `off` stay, and
  `staging` and `main` take no such rule - the table and `put` refuse it.
- `answer(connection, org)`: `GET /v1/orgs/{org}/merge-rules` (a member of the organization): the stored rules, or the
  first `limit` of them for a page that shows no more, how many there are, and the names of the listed, coordinated core
  repositories a rule may name.
- `put(connection, org, user, rule, now=...)`: `PUT /v1/orgs/{org}/merge-rules` (an admin, never a session): one rule.
  An unchanged rule writes nothing; a change writes the row (the trigger keeps the old one in `hub.row_history`, E-66)
  and the audit row `org.merge_rule` with the repository, the base and the values before and after, in the chain at
  once while the global audit lock is free, else committed to wait for its place (`agent_hub.audit.readwait.record`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.automerge import owners
from agent_hub.coordinator import light
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
AUDIT = "org.merge_rule"
REVIEW1, BOTH, RELEASE_GATE = "review1", "both", "release_gate"
MERGE_AFTER = (REVIEW1, BOTH, RELEASE_GATE)
ALL, ADMINS = "all", "admins"
PULLS = (ALL, ADMINS)
REFUSED_BASES = ("staging", "main")
"""The bases that take no `review1`, as the checks of the table name them
(`agent_hub.operations.releases.RELEASE_BASES`; `tests/platform/hub/automerge/test_mergerules.py` keeps both equal)."""
GATED_BASE = "main"
"""The one base `RELEASE_GATE` holds for, which takes only it and `BOTH`."""
RULES_MAX = 100
"""The most rules an admin's save leaves an organization with (`put`): a new rule beyond is refused."""
SEEDED_MAX = 10
"""The most rules the migrations that seed a rule add to one organization, whatever it stored before: each seeds a
fixed set of repositories and bases (`tests/platform/hub/automerge/test_mergerules_bounds.py` counts them), so an
organization at `RULES_MAX` can hold a few more, and a reader never leaves one of them out."""
STORED_MAX = RULES_MAX + SEEDED_MAX
"""The most rules an organization can hold, and so the bound of every read of all of them (`answer`, `for_all`): above
any count `put` and the seeds allow, so no stored rule is cut (finding 5 of Review 2 of #3884). The readers of one
repository's rules that a build or a decision enforces (`gated`, `repairing`, `noticing`) take no bound at all: they
select by the primary key's organization and repository and the flag."""
REPOS_MAX = 100
"""The most repositories an answer offers: far above the coordinated core repositories."""
KEY = "review2_after"
"""The fact (`FACT`): the base of the pull request while Review 2 follows its merge, else null."""

_WHOSE: LiteralString = "(mr.pulls = 'all' OR " + owners.ADMIN_OR_OWNER + ")"
"""Whether the rule `mr` holds for the pull request `p`: a rule for all, or for admins and the pull request is an
admin's or an owner's (`agent_hub.automerge.owners`)."""


def released_to(row: LiteralString, pull: LiteralString) -> LiteralString:
    """Whether the release `row` (an SQL alias of `hub.core_pull_merge_release`) was given to the pull request `pull`
    (one of `hub.core_pull`), null or false when that is not proven. The hub keeps one pull request per repository name
    and number, so after the repository was replaced under the same name another pull request has the number (ADR-695,
    addendum of 2026-12-31). Only GitHub's node ID proves it, which GitHub never gives twice: a row without one, or a
    pull request whose ID the hub does not hold, releases nothing. No time and no author stands in for it."""
    return f"({row}.pull_node_id = {pull}.node_id)"


PULL_RELEASE: LiteralString = (
    "FROM hub.core_pull_merge_release pm JOIN hub.core_pull pc ON pc.repo_id = pm.repo_id AND pc.number = pm.number"
    " WHERE pm.repo_id = p.repo_id AND pm.number = p.number AND pm.released AND " + released_to("pm", "pc")
)
"""The standing release of the pull request `p` itself (`agent_hub.automerge.mergereleases`), given to the present one
of the number (`released_to`): both rows by their unique keys."""
TASK_RELEASE: LiteralString = (
    "FROM hub.core_pull tc JOIN hub.core_pull_task lt ON lt.repo_id = tc.repo_id AND lt.number = tc.number"
    " AND lt.pull_id = tc.github_id AND lt.source = 'operation' AND lt.role IN "
    + owners.WRITES
    + " JOIN hub.task_merge_release tm ON tm.task_id = lt.task_id AND tm.org_id = p.org_id AND tm.released"
    " WHERE tc.repo_id = p.repo_id AND tc.number = p.number"
)
"""The standing releases of the tasks of the pull request `p`: one range of `core_pull_task_pull`, each task by the
primary key. A task counts only by a verified link whose operation named the present pull request of the number by
GitHub's ID (`core_pull_task.pull_id`, `core_pull.github_id`): so by its creation or its adoption, the two operations
that report the ID (`agent_hub.pulls.tasks.CREATION_ROLES`). A link without an ID proves nothing and releases nothing,
whenever its operation ended: one that pushed, a row of a title, a task that read, commented or reviewed, and a link of
an older device. So does every link while the hub does not hold the ID of the pull request. The right of an admin's
task to have its pull request merged (`admins.creation_counts`, ADR-695) also takes a proof by time; a release never
does."""
RELEASABLE: LiteralString = "(NOT p.release AND lower(p.base) NOT IN ('staging', 'main'))"
"""The pull request `p` may be released, as it is now: never a release pull request, never one into a base of
`REFUSED_BASES`. Judged with every decision, so one retargeted there since waits for both reviews again."""
RELEASED: LiteralString = (
    "("
    + RELEASABLE
    + " AND (EXISTS (SELECT 1 "
    + PULL_RELEASE
    + " OFFSET 0) OR EXISTS (SELECT 1 "
    + TASK_RELEASE
    + " OFFSET 0)))"
)
"""An admin released the pull request `p` or a task of it: it merges after a clean Review 1 whatever the rule of its
repository says. `OFFSET 0` keeps PostgreSQL from answering either part by hashing, which reads every pull request or
every task link. `p` needs its `org_id`, `repo_id`, `number`, `base` and `release`."""
FACT: LiteralString = (
    "(SELECT p.base FROM hub.core_repo rr WHERE rr.id = p.repo_id AND rr.unlisted_at IS NULL AND rr.coordinated"
    " AND (EXISTS (SELECT 1 FROM hub.core_merge_rule mr WHERE mr.org_id = rr.org_id"
    " AND mr.repo = lower(rr.full_name) AND mr.base = p.base AND mr.merge_after = 'review1' AND "
    + _WHOSE
    + ") OR "
    + RELEASED
    + "))"
)
"""The base of the pull request `p` (its row of `hub.core_pull`) while Review 2 follows its merge, else null: by the
release of the pull request, by that of its task, or by the setting of the repository and base. A release says one thing
only, so their order (`mergereleases.LEVELS`) names the reason and never changes the answer. The repository and the rule
are read by their primary keys, and only for a rule for admins the pull request's creation; a pull request of a person
whose pull requests the hub merges at once (`agent_hub.automerge.owners`) is an admin's here, also one the person opened
from their own account without a task. The releases are asked only where no rule holds."""
NAMED: LiteralString = (
    "(COALESCE((r.org_id, lower(r.full_name), p.base) IN (SELECT mr.org_id, mr.repo, mr.base"
    " FROM hub.core_merge_rule mr WHERE mr.merge_after = 'review1'), false) OR " + RELEASED + ")"
)
"""Whether a rule names Review 1 for the repository `r` and the base of `p`, whoever's pull request it is, or a release
does (`RELEASED`): the few rules are read once per statement, for the order of the facts builds alone
(`hubfacts._RENEWABLE`), never for a decision."""
_FOR_ALL: LiteralString = (
    "SELECT mr.repo, mr.base FROM hub.core_merge_rule mr JOIN hub.core_repo r ON r.org_id = mr.org_id"
    " AND r.full_name = mr.repo AND r.unlisted_at IS NULL AND r.coordinated WHERE mr.org_id = %s"
    " AND mr.merge_after = 'review1' AND mr.pulls = 'all' ORDER BY mr.repo, mr.base LIMIT %s"
)
_GATED: LiteralString = (
    "SELECT base FROM hub.core_merge_rule WHERE org_id = %s AND repo = lower(%s) AND merge_after = 'release_gate'"
    " ORDER BY base"
)
REPAIRING: LiteralString = (
    "SELECT base FROM hub.core_merge_rule WHERE org_id = %s AND repo = lower(%s) AND repair_ignores ORDER BY base"
)
NOTICING: LiteralString = (
    "SELECT base FROM hub.core_merge_rule WHERE org_id = %s AND repo = lower(%s) AND database_notice ORDER BY base"
)
"""The three readers of one repository's rules that a build enforces, each by the primary key's organization and
repository and the flag, without a bound (`STORED_MAX`): a bound cut by the order of the bases could leave out a rule
that holds."""
NOTICE_OWED = "notice_owed"
"""The fact a deciding statement adds to kept facts as it reads them (`owes_notice`, `holds.FACTS`): whether a rule of
the repository, of any base, has the hub judge the database change notice now. Every build of such a repository judges
it (`noticing` names the bases, `hubfacts.build` marks its facts), so kept facts without the current mark of the
judged evidence are of a build before the rule or of a hub before the mark (`hubfacts.evidence_owed`). No part of the
facts key (`hubfacts.UNKEYED`)."""


def owes_notice(repo_id: LiteralString) -> LiteralString:
    """Whether a rule of the repository with the ID `repo_id` (a column of the statement, null without kept facts) has
    the hub judge the database change notice (`NOTICE_OWED`). The subquery does not depend on the row: PostgreSQL reads
    the few rules of the notice and their repositories once per statement and probes the set for each row (a hashed
    subplan), as `NOTICED` and `NAMED` do. A subquery per row made the reader of the links of the largest report
    (`hubfacts.kept_many`, whose lateral join computes the facts of every link of a pull request before it keeps the
    newest) exceed the 100 ms of a statement (ADR-1191)."""
    return (
        f"COALESCE({repo_id} IN (SELECT nr.id FROM hub.core_merge_rule nm JOIN hub.core_repo nr"
        " ON nr.org_id = nm.org_id AND lower(nr.full_name) = nm.repo WHERE nm.database_notice), false)"
    )


NOTICED: LiteralString = (
    "COALESCE((r.org_id, lower(r.full_name)) IN (SELECT nm.org_id, nm.repo FROM hub.core_merge_rule nm"
    " WHERE nm.database_notice), false)"
)
"""`owes_notice` for the repository `r` (its row of `hub.core_repo`) in a statement over many pull requests: the few
rules are read once per statement, as `NAMED` reads them (`hubfacts._OWED`)."""


def with_notice(facts: LiteralString, repo_id: LiteralString) -> LiteralString:
    """The kept `facts` (a column of the statement, null without kept facts) with `NOTICE_OWED` as it is now."""
    return f"({facts} || jsonb_build_object('{NOTICE_OWED}', " + owes_notice(repo_id) + "))"


_RULES: LiteralString = (
    "SELECT repo, base, merge_after, pulls, repair_ignores, verified_rows, database_notice, merge_result, set_by,"
    " set_at, count(*) OVER () FROM hub.core_merge_rule WHERE org_id = %s ORDER BY repo, base LIMIT %s"
)
_REPOS: LiteralString = (
    "SELECT lower(full_name) FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND coordinated"
    " AND full_name IS NOT NULL ORDER BY 1 LIMIT %s"
)
_LISTED: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
    " AND coordinated)"
)
_LOCKED: LiteralString = (
    "SELECT merge_after, pulls, repair_ignores, verified_rows, database_notice, merge_result"
    " FROM hub.core_merge_rule WHERE org_id = %s AND repo = %s AND base = %s FOR UPDATE"
)
"""The rule, locked for this save: a save of the same rule waits for this one's commit."""
_NEW: LiteralString = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1153))"
"""The lock of the organization's new rules, held to the commit. While no row exists `_LOCKED` locks nothing, so two
first saves of the organization meet here: the second one sees the first one's row, and the count holds `RULES_MAX`
(as the open merge orders of a workgroup, `agent_hub.automerge.orders`)."""
_COUNT: LiteralString = "SELECT count(*) FROM hub.core_merge_rule WHERE org_id = %s"
_FIRST: LiteralString = (
    "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, repair_ignores, verified_rows,"
    " database_notice, merge_result, set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
"""The first row of a rule, only under `_NEW`."""
_CHANGE: LiteralString = (
    "UPDATE hub.core_merge_rule SET merge_after = %s, pulls = %s, repair_ignores = %s, verified_rows = %s,"
    " database_notice = %s, merge_result = %s, set_by = %s, set_at = %s WHERE org_id = %s AND repo = %s"
    " AND base = %s"
)
VERIFIED: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_merge_rule WHERE org_id = %s AND repo = %s AND verified_rows)"
)
"""Whether a rule of the repository, of any base, asks for the verified verdict on its rows: a range of the primary
key."""


@dataclass(frozen=True)
class Rule:
    """One rule as a save names it; `repo` in lower case."""

    repo: str
    base: str
    merge_after: str
    pulls: str
    repair_ignores: bool | None = None
    verified_rows: bool | None = None
    """None, as `repair_ignores`: as it is stored."""
    database_notice: bool | None = None
    merge_result: bool | None = None
    """None, as `database_notice`: as it is stored."""


Stored = tuple[str, str, bool, bool, bool, bool]
"""`merge_after`, `pulls`, `repair_ignores`, `verified_rows`, `database_notice` and `merge_result` of a rule."""
DEFAULT: Stored = (BOTH, ALL, False, False, False, False)
"""The values without a row."""


def follows(facts: Mapping[str, Any] | None, base: str) -> bool:
    """Whether the facts read with `FACT` say that Review 2 follows the merge into `base`; none and unknown say no."""
    return facts is not None and facts.get(KEY) == base


def verified_rows(connection: Connection, org_id: UUID, repo: str) -> bool:
    """Whether every head of the repository owes the verified verdict on the rows of its heavy runs (module
    docstring)."""
    row = connection.execute(VERIFIED, (org_id, repo.lower())).fetchone()
    return row is not None and row[0] is True


def for_all_read(org_id: UUID | str) -> kept.Read:
    """The read of `for_all`, which the device state sends ahead."""
    return kept.Read(_FOR_ALL, (org_id, STORED_MAX))


def for_all(connection: Connection, org_id: UUID | str) -> list[tuple[str, str]]:
    """The repositories and bases of the organization whose Review 2 follows the merge of every pull request, for the
    device's gate (`agent_hub.operations.device_state`). A rule for admins is no part of it: a device cannot tell whose
    pull request it is, so it asks per pull request (`agent_hub.pulls.device_reviews`)."""
    return [(str(repo), str(base)) for repo, base in kept.rows(connection, for_all_read(org_id))]


def gated(connection: Connection, org_id: UUID | str, repo: str) -> tuple[str, ...]:
    """The bases of the repository whose releases wait for the status `release gate` by the setting: `main` or none."""
    return tuple(str(base) for (base,) in connection.execute(_GATED, (org_id, repo)).fetchall())


def repairing(connection: Connection, org_id: UUID | str, repo: str) -> tuple[str, ...]:
    """The bases of the repository whose rule asks for the repair of an ignored test run (`repair_ignores`), for a build
    that does not know its base yet."""
    return tuple(str(base) for (base,) in connection.execute(REPAIRING, (org_id, repo)).fetchall())


def noticing(connection: Connection, org_id: UUID | str, repo: str) -> tuple[str, ...]:
    """The bases of the repository whose rule has the hub judge the database change notice (`database_notice`), for a
    build that does not know its base yet; none: the hub judges no notice of the repository."""
    return tuple(str(base) for (base,) in connection.execute(NOTICING, (org_id, repo)).fetchall())


def answer(connection: Connection, org_id: UUID, limit: int = STORED_MAX) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/merge-rules` (module docstring): without `limit` every stored rule
    (`STORED_MAX`)."""
    rules = connection.execute(_RULES, (org_id, limit)).fetchall()
    repos = connection.execute(_REPOS, (org_id, REPOS_MAX)).fetchall()
    return {
        "rules": [
            {
                "repo": repo,
                "base": base,
                "merge_after": merge_after,
                "pulls": pulls,
                "repair_ignores": repairs,
                "verified_rows": verified,
                "database_notice": notice,
                "merge_result": result,
                "set_by": None if set_by is None else str(set_by),
                "set_at": format_time(set_at),
            }
            for repo, base, merge_after, pulls, repairs, verified, notice, result, set_by, set_at, _total in rules
        ],
        "total": rules[0][10] if rules else 0,
        "repos": [str(row[0]) for row in repos],
    }


def _refused(pointer: str) -> HubError:
    return HubError("params_invalid", detail={"pointers": [pointer]})


def _check(connection: Connection, org_id: UUID, rule: Rule) -> None:
    """`400 params_invalid` at the field a rule cannot take: a release branch as its base, but for the release gate of
    `main` and taking that back, the release gate for another base, admins alone with a value that holds for everybody,
    the repair of ignored test runs, the verified rows, the judged database change notice or the checked merge result
    for `main`, a repository that is no listed, coordinated one of the organization, or the checked merge result for
    one without a light workflow the hub knows."""
    if rule.base == GATED_BASE:
        fits = rule.merge_after != REVIEW1
    else:
        fits = rule.base.lower() not in REFUSED_BASES and rule.merge_after != RELEASE_GATE
    if not fits:
        raise _refused("/base")
    if rule.merge_after != REVIEW1 and rule.pulls != ALL:
        raise _refused("/pulls")
    if rule.base == GATED_BASE and rule.repair_ignores is True:
        raise _refused("/repair_ignores")
    if rule.base == GATED_BASE and rule.verified_rows is True:
        raise _refused("/verified_rows")
    if rule.base == GATED_BASE and rule.database_notice is True:
        raise _refused("/database_notice")
    if rule.base == GATED_BASE and rule.merge_result is True:
        raise _refused("/merge_result")
    listed = connection.execute(_LISTED, (org_id, rule.repo)).fetchone()
    if listed is None or listed[0] is not True:
        raise _refused("/repo")
    if rule.merge_result is True and not light.workflows_of(rule.repo):
        raise _refused("/merge_result")


def _write(connection: Connection, org_id: UUID, user: UUID, rule: Rule, now: datetime) -> tuple[Stored, Stored] | None:
    """Write the rule; its values before and after, None when they are the same."""
    key = (org_id, rule.repo, rule.base)
    row = connection.execute(_LOCKED, key).fetchone()
    if row is None:
        wanted: Stored = (
            rule.merge_after,
            rule.pulls,
            rule.repair_ignores is True,
            rule.verified_rows is True,
            rule.database_notice is True,
            rule.merge_result is True,
        )
        if wanted == DEFAULT:
            return None  # the default needs no row
        connection.execute(_NEW, (str(org_id),))
        row = connection.execute(_LOCKED, key).fetchone()  # another first save of it may have committed meanwhile
    if row is None:
        count = connection.execute(_COUNT, (org_id,)).fetchone()
        if count is not None and count[0] >= RULES_MAX:
            raise _refused("")
        connection.execute(_FIRST, (*key, *wanted, user, now))
        return DEFAULT, wanted
    before: Stored = (str(row[0]), str(row[1]), row[2] is True, row[3] is True, row[4] is True, row[5] is True)
    repairs = before[2] if rule.repair_ignores is None else rule.repair_ignores
    verified = before[3] if rule.verified_rows is None else rule.verified_rows
    notice = before[4] if rule.database_notice is None else rule.database_notice
    result = before[5] if rule.merge_result is None else rule.merge_result
    wanted = (rule.merge_after, rule.pulls, repairs, verified, notice, result)
    if before == wanted:
        return None
    connection.execute(_CHANGE, (*wanted, user, now, *key))
    return before, wanted


def put(connection: Connection, org_id: UUID, user: UUID, rule: Rule, *, now: datetime) -> bool:
    """`PUT /v1/orgs/{org}/merge-rules` in the caller's transaction, after the caller checked the admin right and that
    no session asks (module docstring); True when the rule changed. It waits only for another save of the same rule
    or, for a new rule, of another new one of the organization, whose transactions take no other lock that waits."""
    _check(connection, org_id, rule)
    written = _write(connection, org_id, user, rule, now)
    if written is None:
        unchanged()
        return False
    before, after = written
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org_id,
            target_kind="org",
            target_id=str(org_id),
            detail={
                "repository": rule.repo,
                "base": rule.base,
                "before_merge_after": before[0],
                "before_pulls": before[1],
                "before_repair_ignores": before[2],
                "before_verified_rows": before[3],
                "before_database_notice": before[4],
                "before_merge_result": before[5],
                "merge_after": after[0],
                "pulls": after[1],
                "repair_ignores": after[2],
                "verified_rows": after[3],
                "database_notice": after[4],
                "merge_result": after[5],
            },
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
    return True
