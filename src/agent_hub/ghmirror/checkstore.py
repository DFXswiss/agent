"""The mirror's tables of checks, statuses, workflow runs and jobs, their order rules and the CI state of a head
(ADR-2032 S4; plan section 4.1, hub migration `20261223120050_github_mirror_checks`).

`apply(step, facts)` writes the one fact of a delivery of S4 (`agent_hub.ghmirror.checks.CheckFacts`) in the caller's
transaction, through the step of `agent_hub.ghmirror.store.apply` (its delivery, time, reasons and replay), with a
fixed number of statements, each by GitHub's identifier through a primary key (`STATEMENTS`):

1. the stored row's order key and digest (`FIND_*`, `FOR UPDATE`);
2. the decision (`decide`): no row, a later order key (`checks.Fact.order`) replaces it, an earlier one changes
   nothing; at the same order key the same digest is the same fact (two hooks, a redelivery) and a different one is a
   tie, kept as the larger digest with the reason `tie`, as S3a decides (`store.decide`); a fact whose time lies more
   than five minutes after its delivery's arrival writes nothing and gets the reason `future` (`store._guarded`);
3. the write (`WRITE_*`) and the reasons (`store._Step.settle`): a new or later fact closes the object's open reasons;
   a status replaced by one of a higher ID also closes the open reasons of the status it replaced (`CLOSE` with that
   ID), since a status's reasons are named by its own ID;
4. for a check run and a status, the CI state of its commit (`derive_head`): `HEAD_ROWS` reads the runs and statuses
   of that one commit by (`repository_id`, `head_sha`) with whether each has an open reason (the partial index
   `gh_sync_reason_open`), and `WRITE_CI` writes `hub.gh_ci_head` - after every decision but a skip, also a tie or a
   refused time, so `unsettled` follows the reasons.

**The CI state** (`ci_state`): the rule of `agent_hub.pulls.derive.rollup` over the conclusions, `pending` while a
run has none and for a status `pending`. `ci` counts the newest run of each App and name - the run with the highest ID
of one `app_id` and `name` on the commit, the rule "the latest check run of a name" of plan section 4.1 - and every
status; `ci_all` counts every run, as `filter=all` lists them. Which of the two GitHub and the reader follow is what the
comparison measures (`agent_hub.ghmirror.compare`, cause `rule_all`). A check suite counts in neither, as GitHub's
rollup counts only runs and statuses. A check is joined to its pull requests by its commit (`gh_pull.head_sha`), never
by the pull requests its payload names (cap 8: none for a fork's push).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import astuple, fields
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.ghmirror import checks
from agent_hub.ghmirror.checks import (
    RANK,
    CheckFacts,
    CheckRunFact,
    CheckSuiteFact,
    StatusFact,
    WorkflowJobFact,
    WorkflowRunFact,
)
from agent_hub.ghmirror.facts import digest as _digest
from agent_hub.ghmirror.store import (
    CLOSE,
    INSERT,
    REPLACE,
    SKIP,
    TIE_KEPT,
    TIE_WRITTEN,
    WRITES,
    Subject,
    _guarded,
    _Step,
)
from agent_hub.pulls import derive


def _upsert(table: str, columns: Sequence[str], key: Sequence[str]) -> str:
    names = [*columns, "fact_digest", "seq", "as_of", "written_at"]
    updated = ", ".join(f"{name} = EXCLUDED.{name}" for name in [*names, "source"] if name not in key)
    return (
        f"INSERT INTO hub.{table} ({', '.join(names)}, source) VALUES ({', '.join(['%s'] * len(names))}, 'delivery')"
        f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET {updated}"
    )


SUITE_COLUMNS = tuple(item.name for item in fields(CheckSuiteFact) if item.name != "as_of")
RUN_COLUMNS = tuple(item.name for item in fields(CheckRunFact) if item.name != "as_of")
STATUS_COLUMNS = tuple(item.name for item in fields(StatusFact) if item.name != "as_of")
WORKFLOW_RUN_COLUMNS = tuple(item.name for item in fields(WorkflowRunFact) if item.name != "as_of")
JOB_COLUMNS = tuple(item.name for item in fields(WorkflowJobFact) if item.name != "as_of")

FIND_SUITE = "SELECT as_of, status, fact_digest FROM hub.gh_check_suite WHERE id = %s FOR UPDATE"
WRITE_SUITE = _upsert("gh_check_suite", SUITE_COLUMNS, ("id",))
FIND_RUN = "SELECT status, as_of, fact_digest FROM hub.gh_check_run WHERE id = %s FOR UPDATE"
WRITE_RUN = _upsert("gh_check_run", RUN_COLUMNS, ("id",))
FIND_STATUS = (
    "SELECT id, as_of, fact_digest FROM hub.gh_status WHERE repository_id = %s AND sha = %s AND context = %s FOR UPDATE"
)
WRITE_STATUS = _upsert("gh_status", STATUS_COLUMNS, ("repository_id", "sha", "context"))
FIND_WORKFLOW_RUN = (
    "SELECT status, as_of, fact_digest FROM hub.gh_workflow_run WHERE id = %s AND attempt = %s FOR UPDATE"
)
WRITE_WORKFLOW_RUN = _upsert("gh_workflow_run", WORKFLOW_RUN_COLUMNS, ("id", "attempt"))
FIND_JOB = "SELECT attempt, status, as_of, fact_digest FROM hub.gh_workflow_job WHERE id = %s FOR UPDATE"
WRITE_JOB = _upsert("gh_workflow_job", JOB_COLUMNS, ("id",))
HEAD_ROWS = (
    "SELECT 'run', r.app_id, r.name, r.id, r.status, r.conclusion, r.as_of, EXISTS (SELECT 1 FROM hub.gh_sync_reason s"
    " WHERE s.kind = 'check_run' AND s.object_id = r.id AND s.closed_at IS NULL)"
    " FROM hub.gh_check_run r WHERE r.repository_id = %(repository)s AND r.head_sha = %(sha)s"
    " UNION ALL SELECT 'status', NULL, t.context, t.id, 'completed', NULLIF(t.state, 'pending'), t.as_of,"
    " EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'status' AND s.object_id = t.id"
    " AND s.closed_at IS NULL)"
    " FROM hub.gh_status t WHERE t.repository_id = %(repository)s AND t.sha = %(sha)s"
)
"""The runs and statuses of one commit with whether each has an open reason; a status's result is its state, none
while `pending`."""
WRITE_CI = (
    "INSERT INTO hub.gh_ci_head (repository_id, head_sha, ci, ci_counts, ci_all, runs, statuses, unsettled, as_of, seq,"
    " written_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repository_id, head_sha) DO UPDATE"
    " SET ci = EXCLUDED.ci, ci_counts = EXCLUDED.ci_counts, ci_all = EXCLUDED.ci_all, runs = EXCLUDED.runs,"
    " statuses = EXCLUDED.statuses, unsettled = EXCLUDED.unsettled, as_of = EXCLUDED.as_of, seq = EXCLUDED.seq,"
    " written_at = EXCLUDED.written_at"
)
STATEMENTS = (
    FIND_SUITE,
    WRITE_SUITE,
    FIND_RUN,
    WRITE_RUN,
    FIND_STATUS,
    WRITE_STATUS,
    FIND_WORKFLOW_RUN,
    WRITE_WORKFLOW_RUN,
    FIND_JOB,
    WRITE_JOB,
    HEAD_ROWS,
    WRITE_CI,
)
"""Every statement of S4's writes beside `store.STATEMENTS`; `tests/platform/hub/ghmirror/test_checks_timing.py`
times each."""


def fact_digest(fact: checks.Fact) -> bytes:
    """The digest of a fact's fields without its time (`as_of`), as S3a's `facts.fact_digest`."""
    names = [item.name for item in fields(fact)]
    return _digest(*(value for name, value in zip(names, astuple(fact), strict=True) if name != "as_of"))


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


def _found(row: Sequence[Any] | None, order: Any) -> tuple[tuple[Any, ...], bytes] | None:
    return None if row is None else (order(row), bytes(row[-1]))


def _values(fact: checks.Fact, columns: Sequence[str], digest: bytes, step: _Step) -> list[Any]:
    values = [getattr(fact, name) for name in columns]
    return [
        *(list(value) if isinstance(value, tuple) else value for value in values),
        digest,
        step.delivery.seq,
        fact.as_of,
        step.delivery.received_at,
    ]


def _write(
    step: _Step, subject: Subject, fact: checks.Fact, found: Any, *, statement: str, columns: Sequence[str]
) -> str:
    """Decide, write and settle one fact (module docstring, steps 2 and 3); the decision."""
    digest = fact_digest(fact)
    decision = decide(found, fact.order, digest)
    if not _guarded(step, subject, decision, fact.as_of):
        return decision  # a skip, or a time refused with its reason `future`
    if decision in WRITES:
        step.connection.execute(statement, _values(fact, columns, digest, step))
    step.settle(subject, decision)
    return decision


def _suite(step: _Step, fact: CheckSuiteFact) -> None:
    row = step.connection.execute(FIND_SUITE, (fact.id,)).fetchone()
    found = _found(row, lambda r: (r[0], RANK.get(str(r[1]), -1)))
    _write(
        step,
        Subject("check_suite", fact.id, fact.repository_id),
        fact,
        found,
        statement=WRITE_SUITE,
        columns=SUITE_COLUMNS,
    )


def _run(step: _Step, fact: CheckRunFact) -> str:
    row = step.connection.execute(FIND_RUN, (fact.id,)).fetchone()
    found = _found(row, lambda r: (RANK.get(str(r[0]), -1), r[1]))
    return _write(
        step, Subject("check_run", fact.id, fact.repository_id), fact, found, statement=WRITE_RUN, columns=RUN_COLUMNS
    )


def _status(step: _Step, fact: StatusFact) -> str:
    row = step.connection.execute(FIND_STATUS, (fact.repository_id, fact.sha, fact.context)).fetchone()
    found = _found(row, lambda r: (int(r[0]), r[1]))
    subject = Subject("status", fact.id, fact.repository_id)
    decision = _write(step, subject, fact, found, statement=WRITE_STATUS, columns=STATUS_COLUMNS)
    replaced = None if row is None else int(row[0])
    if decision == REPLACE and replaced is not None and replaced != fact.id and step.record:
        step.connection.execute(CLOSE, (step.now, step.delivery.seq, "status", replaced))
    return decision


def _workflow_run(step: _Step, fact: WorkflowRunFact) -> None:
    row = step.connection.execute(FIND_WORKFLOW_RUN, (fact.id, fact.attempt)).fetchone()
    found = _found(row, lambda r: (RANK.get(str(r[0]), -1), r[1]))
    subject = Subject("workflow_run", fact.id, fact.repository_id)
    _write(step, subject, fact, found, statement=WRITE_WORKFLOW_RUN, columns=WORKFLOW_RUN_COLUMNS)


def _job(step: _Step, fact: WorkflowJobFact) -> None:
    row = step.connection.execute(FIND_JOB, (fact.id,)).fetchone()
    found = _found(row, lambda r: (int(r[0]), RANK.get(str(r[1]), -1), r[2]))
    _write(
        step,
        Subject("workflow_job", fact.id, fact.repository_id),
        fact,
        found,
        statement=WRITE_JOB,
        columns=JOB_COLUMNS,
    )


def ci_state(rows: Sequence[Sequence[Any]]) -> dict[str, Any]:
    """The CI state of one commit from the rows of `HEAD_ROWS` (module docstring)."""
    newest: dict[tuple[Any, Any], Sequence[Any]] = {}
    for row in rows:
        if row[0] == "run":
            key = (row[1], row[2])
            if key not in newest or int(row[3]) > int(newest[key][3]):
                newest[key] = row
    counted = [row for row in rows if row[0] == "status"] + list(newest.values())

    def result(row: Sequence[Any]) -> str | None:
        return row[5] if row[4] == "completed" else None

    ci, counts = derive.rollup(result(row) for row in counted)
    ci_all, _ = derive.rollup(result(row) for row in rows)
    return {
        "ci": ci,
        "ci_counts": counts,
        "ci_all": ci_all,
        "runs": len(newest),
        "statuses": len(counted) - len(newest),
        "unsettled": sum(1 for row in counted if row[7]),
        "as_of": max(row[6] for row in counted),
    }


def derive_head(step: _Step, repository_id: int, sha: str) -> None:
    """Derive the CI state of one commit again (module docstring, step 4)."""
    rows = step.connection.execute(HEAD_ROWS, {"repository": repository_id, "sha": sha}).fetchall()
    if not rows:
        return  # a fact refused for its time on a commit without any row
    state = ci_state(rows)
    step.connection.execute(
        WRITE_CI,
        (
            repository_id,
            sha,
            state["ci"],
            Jsonb(state["ci_counts"]),
            state["ci_all"],
            state["runs"],
            state["statuses"],
            state["unsettled"],
            state["as_of"],
            step.delivery.seq,
            step.delivery.received_at,
        ),
    )


def apply(step: _Step, found: CheckFacts) -> None:
    """Write the fact of one delivery of S4 (module docstring)."""
    fact = found.fact
    if isinstance(fact, CheckSuiteFact):
        _suite(step, fact)
    elif isinstance(fact, CheckRunFact):
        if _run(step, fact) != SKIP:
            derive_head(step, fact.repository_id, fact.head_sha)
    elif isinstance(fact, StatusFact):
        if _status(step, fact) != SKIP:
            derive_head(step, fact.repository_id, fact.sha)
    elif isinstance(fact, WorkflowRunFact):
        _workflow_run(step, fact)
    else:
        _job(step, fact)
