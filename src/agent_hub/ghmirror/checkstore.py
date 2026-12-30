"""The mirror's tables of a head's check runs, commit statuses and workflow runs and their order rules (ADR-2032 S4;
plan section 4.1, hub migration `20261223164829_github_mirror_checks`).

`apply(step, facts)` writes the one fact of a delivery of S4 (`agent_hub.ghmirror.checks.CheckFacts`) in the caller's
transaction, through the step of `agent_hub.ghmirror.store.apply` (its delivery, time, reasons and replay), each
statement by GitHub's identifier and the delivery's owner through a primary key (`STATEMENTS`; the binding of
`agent_hub.ghmirror.store`, ADR-2032 S3b: a fact one owner's hook sends about another owner's check lands in a row of
its own owner and never changes the other's):

- a check run (by its ID) and a workflow run (by its ID and attempt, one row per attempt): the stored row's order key
  and digest (`FIND_*`, `FOR UPDATE`), the decision
  (`decide`: no row, a later order key replaces it, an earlier one changes nothing; at the same order key the same
  digest is the same fact - a second hook's copy - and a different one is a tie, kept as the larger digest with the
  reason `tie`, as S3a decides), the write (`WRITE_*`) and the reasons (`store._Step.settle`). A check run whose
  delivery contradicts itself about its App (`checks.CheckRunFact.contested`) is written by the same order and opens the
  reason `tie` whatever the decision, so only a newer fact settles it, as it settles a tie;
- a status: written once, since GitHub never changes a status: a status already held (`FIND_STATUS`) ends the step
  before any check of its time, so a second copy is nothing whenever it arrived; else `ADD_STATUS`.

A fact whose time lies more than five minutes after its delivery's arrival writes nothing and gets the reason `future`
(`store._guarded`). Every reason of S4's kinds names the fact's commit (`store.Subject.head_sha`, column
`gh_sync_reason.head_sha`), which it makes `unknown` (`agent_hub.ghmirror.ci.UNHELD`); the projector names it too for a
delivery it could not apply, where the payload's commit can be read (`checks.head_of`). A rebuild's replay may be the
first projection of these deliveries (stored while the switch was off), so it opens and closes the `tie` and `future`
reasons of S4's kinds as a first projection does (`store.CHECK_KINDS`, `store.REPLAY_CLOSE`). A check is joined to
its pull requests by its commit (`gh_pull.head_sha`), never by the pull requests its payload names (cap 8: none for
a fork's push). A consumer that judges a head reads these rows only through `agent_hub.ghmirror.ci.head_checks`, and the
workflow runs a write of the hub names through `agent_hub.ghmirror.runs.pull_runs`, for one owner. The readers beside
them judge nothing: `agent_hub.prflow.cistatus` shows the state of the light checks on the page of every open pull
request and reads the workflow runs of a page of heads in one statement, for one owner each, and
`agent_hub.prflow.runchecks` shows the dispatched runs there (ADR-3794).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import astuple, fields
from typing import Any

from agent_hub.ghmirror.checks import RANK, CheckFacts, CheckRunFact, StatusFact, WorkflowRunFact, reason_object
from agent_hub.ghmirror.facts import digest as _digest
from agent_hub.ghmirror.store import (
    INSERT,
    REPLACE,
    REPLAY_CLOSE,
    SKIP,
    TIE_KEPT,
    TIE_WRITTEN,
    WRITES,
    Subject,
    _guarded,
    _Step,
)

RUN_COLUMNS = tuple(item.name for item in fields(CheckRunFact) if item.name not in ("as_of", "contested"))
WORKFLOW_RUN_COLUMNS = tuple(item.name for item in fields(WorkflowRunFact) if item.name != "as_of")


def _upsert(table: str, columns: Sequence[str], key: Sequence[str]) -> str:
    """The write of a fact's row of its delivery's owner: the fact's columns, then `owner`, `fact_digest`, `seq`,
    `as_of` and `written_at`, one placeholder each; `key` is the primary key, which holds the owner."""
    names = [*columns, "owner", "fact_digest", "seq", "as_of", "written_at"]
    updated = ", ".join(f"{name} = EXCLUDED.{name}" for name in [*names, "source"] if name not in key)
    return (
        f"INSERT INTO hub.{table} ({', '.join(names)}, source) VALUES ({', '.join(['%s'] * len(names))}, 'delivery')"
        f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updated}"
    )


FIND_RUN = "SELECT status, as_of, fact_digest FROM hub.gh_check_run WHERE id = %s AND owner = %s FOR UPDATE"
WRITE_RUN = _upsert("gh_check_run", RUN_COLUMNS, ("id", "owner"))
FIND_WORKFLOW_RUN = (
    "SELECT status, as_of, fact_digest FROM hub.gh_workflow_run WHERE id = %s AND attempt = %s AND owner = %s"
    " FOR UPDATE"
)
WRITE_WORKFLOW_RUN = _upsert("gh_workflow_run", WORKFLOW_RUN_COLUMNS, ("id", "attempt", "owner"))
"""One row per run, attempt and owner, so each attempt keeps its check suite and workflow file (`ci.RUNS` finds the
workflow of a check run of any attempt by its suite and owner)."""
FIND_STATUS = "SELECT 1 FROM hub.gh_status WHERE id = %s AND owner = %s"
ADD_STATUS = (
    "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, owner, seq, as_of, written_at,"
    " source) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO NOTHING"
)
STATEMENTS = (FIND_RUN, WRITE_RUN, FIND_WORKFLOW_RUN, WRITE_WORKFLOW_RUN, FIND_STATUS, ADD_STATUS, REPLAY_CLOSE)
"""Every statement of S4's writes beside `store.STATEMENTS`; `tests/platform/hub/ghmirror/test_checks_timing.py`
times each."""


UNDIGESTED = frozenset(
    {"as_of", "event", "head_branch", "head_repository_id", "linked_head_sha", "linked_base_sha", "workflow_name"}
)
"""The fields outside the digest: the time, and where a workflow run comes from with its workflow's name. The latter
came with later migrations (`20261226095416_github_mirror_run_origin`, `20261228095911_core_run_check`) and never change
within an attempt, so a second hook's copy of a run stored before them stays the same fact instead of a tie."""


def fact_digest(fact: CheckRunFact | WorkflowRunFact) -> bytes:
    """The digest of a fact's fields without `UNDIGESTED`, as S3a's `facts.fact_digest`; `contested` is in it only
    where it holds, so a contested fact is never the same as one that is not, and every other keeps its digest."""
    left_out = UNDIGESTED if getattr(fact, "contested", False) else UNDIGESTED | {"contested"}
    names = [item.name for item in fields(fact)]
    return _digest(*(value for name, value in zip(names, astuple(fact), strict=True) if name not in left_out))


def decide(found: tuple[tuple[Any, ...], bytes] | None, order: tuple[Any, ...], digest: bytes) -> str:
    """The order rule of the module docstring for an incoming fact against the stored row's order key and digest."""
    if found is None:
        return INSERT
    stored_order, stored_digest = found
    if order != stored_order:
        return REPLACE if order > stored_order else SKIP
    if digest == stored_digest:
        return SKIP
    return TIE_WRITTEN if digest > stored_digest else TIE_KEPT


def _write(step: _Step, kind: str, fact: CheckRunFact | WorkflowRunFact, found: Any, statement: str) -> None:
    """Decide, write and settle one fact of a check run or a workflow run (module docstring)."""
    digest = fact_digest(fact)
    decision = decide(found, fact.order, digest)
    # a workflow run's reasons name its run and attempt, as its row is keyed (`checks.reason_object`)
    found_object = fact.id if isinstance(fact, CheckRunFact) else reason_object(fact.id, fact.attempt)
    subject = Subject(kind, found_object, fact.repository_id, step.delivery.owner, fact.head_sha)
    if not _guarded(step, subject, decision, fact.as_of):
        return  # a skip, or a time refused with its reason `future`
    if decision in WRITES:
        columns = RUN_COLUMNS if isinstance(fact, CheckRunFact) else WORKFLOW_RUN_COLUMNS
        values = [getattr(fact, name) for name in columns]
        step.connection.execute(
            statement,
            [
                *(list(value) if isinstance(value, tuple) else value for value in values),
                step.delivery.owner,
                digest,
                step.delivery.seq,
                fact.as_of,
                step.delivery.received_at,
            ],
        )
    step.settle(subject, decision, contested=getattr(fact, "contested", False))


def _run(step: _Step, fact: CheckRunFact) -> None:
    row = step.connection.execute(FIND_RUN, (fact.id, step.delivery.owner)).fetchone()
    found = None if row is None else ((RANK.get(str(row[0]), -1), row[1]), bytes(row[2]))
    _write(step, "check_run", fact, found, WRITE_RUN)


def _workflow_run(step: _Step, fact: WorkflowRunFact) -> None:
    row = step.connection.execute(FIND_WORKFLOW_RUN, (fact.id, fact.attempt, step.delivery.owner)).fetchone()
    found = None if row is None else ((RANK.get(str(row[0]), -1), row[1]), bytes(row[2]))
    _write(step, "workflow_run", fact, found, WRITE_WORKFLOW_RUN)


def _status(step: _Step, fact: StatusFact) -> None:
    """A status is written once: a copy of a status already held writes nothing and is not judged by its time, so two
    copies with different `received_at` end in the same state in either order. In a replay a held copy still repairs
    the reasons its own delivery's failed first projection left (`store._Step.repair` with `own`), as a skipped fact
    does, and no other delivery's."""
    subject = Subject("status", fact.id, fact.repository_id, step.delivery.owner, fact.sha)
    if step.connection.execute(FIND_STATUS, (fact.id, step.delivery.owner)).fetchone() is not None:
        if not step.record:
            step.repair(subject, own=True)
        return
    if not _guarded(step, subject, INSERT, fact.as_of):
        return
    step.connection.execute(
        ADD_STATUS,
        (
            fact.id,
            fact.repository_id,
            fact.sha,
            fact.context,
            fact.state,
            fact.creator_login,
            step.delivery.owner,
            step.delivery.seq,
            fact.as_of,
            step.delivery.received_at,
        ),
    )
    step.settle(subject, INSERT)


def apply(step: _Step, found: CheckFacts) -> None:
    """Write the fact of one delivery of S4 (module docstring)."""
    fact = found.fact
    if isinstance(fact, CheckRunFact):
        _run(step, fact)
    elif isinstance(fact, StatusFact):
        _status(step, fact)
    else:
        _workflow_run(step, fact)
