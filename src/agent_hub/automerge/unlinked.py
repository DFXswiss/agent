"""The hub merges a finished pull request of an owner that no task links (the owner's decision of 2026-12-28, ADR-695,
addendum of the same day; `agent_hub.automerge.owners`).

Auto-merge decides a link (`agent_hub.automerge.store`): a pull request the owner opened on github.com from their own
account, or whose task ended, has no link auto-merge would still take and so was never decided by itself (#3810, #3790,
#3772, #3755). This path gives it the hub's own pass, with nothing easier than a link's decision:

- **Which** (`hubdecide.decide_finished`, the statements of `hubdecide` with `WHOSE`): an open pull request of a listed,
  coordinated repository, finished by the hub's own records as a link's is (`hubdecide._FINISHED_PULLS`, and while the
  switch `hub_self_merge` is on the drafts and the pull requests whose Review 2 follows the merge), with fresh facts of
  its head, that comes from a person whose pull requests the hub merges at once (`owners.CORE`), that no task links in a
  way auto-merge would still take (`merging.requests.OPEN_LINK`, of every workgroup) and for whose head no merge request
  of any origin exists yet (`merge_request_newest`).
- **The same decision** (`_decide_one`, one transaction per pull request): the kept facts of the head with the facts of
  every decision (`holds.FACTS`: `from_owner`, the wait for a person, an earlier pull request, the setting of the
  merge), the conditions of a link that names none of its own (`conditions.Conditions` with `self_merge` and
  `review2_after`), the switch and the merge account of the organization's default workgroup (`hub.org.default_wg`,
  `hub.auto_merge_release`), `conditions.first_missing` and `conditions.ready_wanted`. An `off` of any link of the pull
  request holds it (`merging.requests.off_at`), a release base too (`RELEASE`). A finished draft gets the hub's Ready
  (`agent_hub.operations.readying.ordered`, once per head key); a head that misses nothing is handed to the merge
  executor (`merging.requests.enqueue_automatic`, origin `requests.OWNER`, in the default workgroup, key `KEY` of the
  head), which revalidates and assesses it as every request (the switch, `off`, freeze, facts, head, assessment).
- **Once per head**: the unique index `merge_request_owner_head` keeps a second request of the head out in any state,
  and a link's decision orders nothing for a head this path asked for (`store._HELD`), also when a link appears later.
  A head the executor refused is merged by a person or after a new push.
- **Why it waits**: audited `pr.merge_held` on the pull request (`target_kind` `pull`) with the reason and who can merge
  it, once per head and reason in this process (`TOLD`, memory only: a restart audits a standing reason once more).
- **Bounds**: the hubdecide statements read at most `hubdecide.SCAN_LIMIT` pull requests each; at most `PER_PASS` are
  decided per pass, each with `ROW` by the keys of the pull request, its probes by their indexes. The audit lock is
  taken without waiting (`audit.chain.try_audit_lock`), so the pass ends while another transaction holds it, and the
  executor's queue is asked with a lock timeout of `store.HAND_OVER_LOCK_TIMEOUT` (ADR-1191: a job waits for no lock).
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit, try_audit_lock
from agent_hub.automerge import holds, hubfacts, owners, review_columns, selfmerge, store
from agent_hub.automerge.conditions import Conditions, first_missing, ready_wanted
from agent_hub.errors import HubError
from agent_hub.mergepolicy import constraints as wg_constraints
from agent_hub.merging import is_release
from agent_hub.merging import policy as merging_policy
from agent_hub.merging import requests as merge_requests

LOG = logging.getLogger("agent_hub.automerge")
Connection = psycopg.Connection[Any]

PER_PASS = 10
"""The most pull requests one pass decides (one transaction each)."""
AUDIT = "pr.merge_held"
"""The audit action of a head that waits (`agent_hub.records.outside_merge.AUDIT` of the same form)."""
RELEASE = ("main", "master", "staging")
"""The bases this path never asks for, besides `merging.is_release` (as `agent_hub.records.outside_merge.released`)."""
TOLD_MAX = 20_000
"""The memory bound of `TOLD`: at the bound it is emptied, which costs one audit row more."""
TOLD: dict[tuple[str, int, str], str] = {}
"""The reason last audited per pull request and head of this process (`_told`)."""
_TOLD_LOCK = threading.Lock()

WHOSE: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = p.org_id AND m.repo = lower(p.full_name)"
    " AND m.number = p.number AND m.head_sha = p.head_sha)"
    " AND "
    + owners.CORE
    + " AND NOT EXISTS (SELECT 1 FROM "
    + merge_requests.OPEN_LINK.format(repo="p.repo_id", number="p.number")
    + ")"
)
"""The pull request `p` (with `org_id`, `repo_id`, `number`, `head_sha` and `full_name`) is one of this path (module
docstring, "Which"): no request of its head yet (one range of `merge_request_newest`), an owner's (`owners.CORE`), and
no link auto-merge would still take (`merging.requests.OPEN_LINK`, by `core_pull_task_pull`)."""

ROW: LiteralString = (
    "SELECT p.org_id, o.default_wg, r.full_name, p.base, p.head_sha, p.id, f.head_sha, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.kind, c.name, c.status, c.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.kind IN ('check_run', 'status')"
    " AND (c.head_sha = p.head_sha OR c.head_sha = f.merge_sha)),"
    " COALESCE(s.enabled, true),"
    " EXISTS (SELECT 1 FROM hub.credential k JOIN hub.github_enablement e ON e.identity_id = k.id"
    " AND e.wg_id = o.default_wg WHERE k.id = s.identity_id AND k.kind = 'github' AND k.owner_kind = 'org'"
    " AND k.owner_id = p.org_id), "
    + merge_requests.off_at("q", "p.repo_id", "p.number")
    + ", EXISTS (SELECT 1 FROM "
    + merge_requests.OPEN_LINK.format(repo="p.repo_id", number="p.number")
    + "), EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = p.org_id AND m.repo = lower(r.full_name)"
    " AND m.number = p.number AND m.head_sha = p.head_sha), "
    + owners.CORE
    + ", "
    + review_columns.NAMED
    + " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.org o ON o.id = p.org_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.auto_merge_release s ON s.wg_id = o.default_wg"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.state = 'open'"
)
"""Everything one decision reads (module docstring, "The same decision"), by the keys of the pull request: its kept
facts with `holds.FACTS` and the check runs of its head (as `hubfacts._KEPT_MANY`), the default workgroup's switch and
merge account (as `merging.requests.COORDINATOR_HOLD`), an `off` of any of its links, an open link, a request of its
head, whether it is an owner's and its review columns (`review_columns.NAMED`)."""
_COLUMNS = 23
"""The columns of `ROW` before its review columns."""


def released(base: str) -> bool:
    """`base` is a release base this path never asks for (`RELEASE`, `merging.is_release`)."""
    return base.lower() in RELEASE or is_release(base)


def key_of(head_sha: str) -> str:
    """The idempotency key of the request of a head (`merging.requests.enqueue_automatic`)."""
    return "owner-" + head_sha


def _told(connection: Connection, row: tuple[Any, ...], number: int, reason: str, now: datetime) -> None:
    """Audit why the head of the pull request waits, once per head and reason (`TOLD`)."""
    org, wg, repo, head, pull_id = row[0], row[1], str(row[2]), str(row[4]), row[5]
    key = (repo.lower(), number, head)
    with _TOLD_LOCK:
        if TOLD.get(key) == reason:
            return
        if len(TOLD) >= TOLD_MAX:
            TOLD.clear()
        TOLD[key] = reason
    merged_by = "hub" if reason in WAITS_FOR_THE_HUB else "person"
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT,
            result="ok",
            org_id=cast(UUID, org),
            wg_id=cast(UUID, wg),
            target_kind="pull",
            target_id=str(pull_id),
            detail={"number": number, "reason": reason, "merged_by": merged_by},
        ),
    )


WAITS_FOR_THE_HUB = frozenset(
    {"checks", "checks_pending", "review2", "facts", "frozen", "duplicate", "executor_unavailable", "draft"}
)
"""The reasons after which the hub goes on by itself once they pass (`merged_by` `hub`); every other one waits for a
person's step (an `off`, a draft hold, the switch, a missing merge account, a release base, a conflict, a review with a
defect)."""


def _hand_over(connection: Connection, row: tuple[Any, ...], number: int, now: datetime) -> str | None:
    """Ask the merge executor for the head (module docstring); None when it was asked, else why not."""
    org, wg, repo, base, head = row[0], cast(UUID, row[1]), str(row[2]), str(row[3]), str(row[4])
    orgs = merging_policy.hand_over_orgs()
    if orgs is not None and str(org).lower() not in orgs:
        return store.EXECUTOR_UNAVAILABLE
    if wg not in wg_constraints.judged(connection, [wg]):
        return store.CONSTRAINTS_UNJUDGED
    previous = cast(tuple[Any, ...], connection.execute("SELECT current_setting('lock_timeout')").fetchone())[0]
    try:
        with connection.transaction():
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (store.HAND_OVER_LOCK_TIMEOUT,))
            merge_requests.enqueue_automatic(
                connection,
                wg,
                origin=merge_requests.OWNER,
                repo=repo,
                number=number,
                base=base,
                head_sha=head,
                key=key_of(head),
                now=now,
            )
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (previous,))
    except (psycopg.errors.LockNotAvailable, psycopg.errors.UniqueViolation):
        return "busy"
    except HubError as error:
        return str((error.detail or {}).get("reason") or error.code)
    return None


def _decide_one(connection: Connection, repo_id: UUID, number: int, now: datetime) -> bool:
    """Decide one pull request (module docstring), inside the caller's transaction; True when it was handed to the
    merge executor."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    try_audit_lock(connection)
    found = connection.execute(ROW, {"repo": repo_id, "number": number}).fetchone()
    if found is None:
        return False
    row = tuple(found)
    (_org, _wg, repo, base, head, _pull, built_head, facts, checks_read, failure, built_at, source_at, changed_at,
     reader, read_error, read_failure, checks, enabled, account, off, linked, asked,
     owned) = row[:_COLUMNS]  # fmt: skip
    records = review_columns.records()
    read = (head, built_head, facts, failure, built_at, source_at, changed_at, reader, read_error, read_failure)
    if owned is not True or linked or asked or not hubfacts.decidable(read, now, records=records):
        # a link decides it, the head was asked for already, it is no owner's (any more), or the reader builds fresh
        # facts of the head first
        return False
    held = "off" if off else "release_base" if released(str(base)) else None
    if held is not None:
        _told(connection, row, number, held, now)
        return False
    kept = hubfacts.Kept(
        repo_id,
        number,
        str(head),
        dict(facts),
        bool(checks_read),
        tuple((str(kind), str(name), str(state), conclusion) for kind, name, state, conclusion in checks),
        str(repo),
        str(base),
        True,
        cast(datetime | None, built_at),
        tuple(row[_COLUMNS : _COLUMNS + review_columns.COUNT]) if records else None,
    )
    conditions = Conditions(self_merge=selfmerge.on(), review2_after=selfmerge.review2_after(facts, str(base)))
    decided = hubfacts.facts_of(kept, conditions, records=records)
    missing = first_missing(decided, conditions, now, enabled=bool(enabled), account=bool(account))
    if missing is not None:
        if ready_wanted(decided, conditions, now, missing):
            outcome = readying.ordered(connection, repo_id, number, str(head), head_key=decided.head_key, now=now)
            if outcome == readying.HELD:
                missing = "draft_hold"
        _told(connection, row, number, missing, now)
        return False
    reason = _hand_over(connection, row, number, now)
    if reason is not None:
        _told(connection, row, number, reason, now)
        return False
    return True


def decide(pool: Any, now: datetime, pulls: list[tuple[UUID, int]]) -> int:
    """Decide the pull requests `pulls` the statements of `hubdecide` with `WHOSE` named, at most `PER_PASS`, each in a
    transaction of its own; the number handed to the merge executor. The pass ends while another transaction holds the
    audit lock (`AuditHeld`)."""
    from agent_hub.audit.chain import AuditHeld  # noqa: PLC0415 - kept beside its one use
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubdecide`

    handed = 0
    for repo_id, number in list(dict.fromkeys(pulls))[:PER_PASS]:
        try:
            with transaction(pool) as connection:
                handed += _decide_one(connection, repo_id, number, now)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            break  # the next sweep decides it and the rest of this pass
        except Exception:  # one pull request never stops the pass
            LOG.exception("automerge.unlinked repo=%s number=%s failed", repo_id, number)
    if handed:
        LOG.info("automerge.unlinked handed=%d", handed)
    return handed
