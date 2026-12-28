"""The mirror's tables of a pull request's reviews and review threads and their order rules (ADR-2032 S3b; plan
section 4.1, hub migration `20261223234000_github_mirror_reviews`).

`apply(step, facts)` writes the one fact of a delivery of the reviews (`agent_hub.ghmirror.reviews`) in the caller's
transaction, through the step of `agent_hub.ghmirror.store.apply` (its delivery, time, reasons and replay), each
statement by GitHub's identifier and the delivery's owner through the primary key (`STATEMENTS`; the binding of
`agent_hub.ghmirror.store`: a fact one owner's hook sends about another owner's review or thread lands in a row of its
own owner and never changes or reads the other's):

- a review (`hub.gh_review`): the stored row's order key (`FIND_REVIEW`, `FOR UPDATE`), the decision of S3a
  (`store.decide`: the later submission time wins, the same digest is the same fact, a different one a tie kept as the
  larger digest with the reason `tie`; a dismissal is final, as a deletion is), the write (`WRITE_REVIEW`) and the
  reasons; a fact whose time lies more than five minutes after its delivery's arrival writes nothing and gets the
  reason `future` (`store._guarded`). A delivery of a review that fails (`field_missing`, `failed`) may have lost the
  review's dismissal, which no later fact of another state supersedes, so its reason stays open until a dismissal of
  the review is written (`store._Step.settle`, which closes every open reason of the review): a fact written as new or
  newer that is no dismissal closes only the reasons `tie` and `future` (`SETTLED`), and a skipped fact changes no
  reason, also in a rebuild's replay. Every order of the same deliveries, and every rebuild, ends in the same state of
  the row, and wherever that state is no dismissal such a reason stays open; a consumer reads a review as approving only
  where its row names `APPROVED` and the review has no open reason;
- a review thread (`hub.gh_review_thread`): one statement (`WRITE_THREAD`) that merges the fact into the row, so every
  order of the deliveries ends in the same row - a thread payload carries no time of its resolution (webhook-facts.md
  cap 14), and a redelivery (ADR-2032 S1c) may bring an older one after a newer one. The row's `resolution` is NULL
  while no thread event named it, the one state every thread event named so far, and `conflict` once two named
  different states: their order cannot be told, so the thread stays unknown until a read decides (S3c). A thread's
  reason (`field_missing`, `failed`) is never closed by a later fact, also not in a replay, since a lost fact is not
  replaced by any other.

A consumer reads a thread as resolved only where its row names `resolved`: no row, a NULL, `unresolved` and `conflict`
block. No consumer reads these tables yet; the hub's readers of today still read GitHub
(`agent_hub.automerge.hubfacts._approvals`, `agent_runner.github.merge._reviews`, `agent_cli.a38_review._load_threads`).
"""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from agent_hub.ghmirror.checkstore import _upsert
from agent_hub.ghmirror.facts import Facts, fact_digest
from agent_hub.ghmirror.reviews import REVIEW, PullReviewFact, ThreadFact
from agent_hub.ghmirror.store import REPAIR, SKIP, TIES, WRITES, Found, Subject, _guarded, _Step, decide

SETTLED = ("tie", "future")
"""The causes a review's fact written as new or newer that is no dismissal closes (`store.REPAIR`, of its own and
earlier deliveries); its `field_missing` and `failed` reasons stay open (module docstring)."""
REVIEW_COLUMNS = tuple(item.name for item in fields(PullReviewFact) if item.name != "as_of")
FIND_REVIEW = (
    "SELECT as_of, fact_digest, state = 'DISMISSED' FROM hub.gh_review WHERE id = %s AND owner = %s FOR UPDATE"
)
WRITE_REVIEW = _upsert("gh_review", REVIEW_COLUMNS, ("id", "owner"))
EDITED = "UPDATE hub.gh_review SET edited = true WHERE id = %s AND owner = %s"
"""The mark of a review an `edited` names, whatever `decide` says of its fact, so every order of the deliveries ends in
the same mark: GitHub keeps the submission time of an edited review, so nothing orders its texts."""
WRITE_THREAD = (
    "INSERT INTO hub.gh_review_thread AS t (id, owner, repository_id, number, resolution, seq, written_at, source)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, 'delivery') ON CONFLICT (id, owner) DO UPDATE SET resolution = CASE"
    " WHEN EXCLUDED.resolution IS NULL OR t.resolution = EXCLUDED.resolution THEN t.resolution"
    " WHEN t.resolution IS NULL THEN EXCLUDED.resolution ELSE 'conflict' END,"
    " seq = GREATEST(t.seq, EXCLUDED.seq), written_at = GREATEST(t.written_at, EXCLUDED.written_at)"
)
"""The merge of a thread's fact (module docstring): its repository and pull request are those of its first fact, the
resolution the one state every fact named (NULL for none, `conflict` for two), and `seq` and `written_at` those of the
latest delivery, so the row is the same in every order of the same deliveries."""
STATEMENTS = (FIND_REVIEW, WRITE_REVIEW, EDITED, WRITE_THREAD)
"""Every statement of the reviews' writes beside `store.STATEMENTS`;
`tests/platform/hub/ghmirror/test_reviews_timing.py` times each."""


def _review(step: _Step, fact: PullReviewFact) -> None:
    owner = step.delivery.owner
    digest = fact_digest(fact)
    row = step.connection.execute(FIND_REVIEW, (fact.id, owner)).fetchone()
    found = None if row is None else Found(row[0], bytes(row[1]), bool(row[2]))
    decision = decide(found, fact.as_of, digest, fact.dismissed)
    subject = Subject(REVIEW, fact.id, fact.repository_id, owner)
    if decision == SKIP or not _guarded(step, subject, decision, fact.as_of):
        return  # a skip changes no reason, also in a replay (module docstring); a time refused gets its reason `future`
    if decision in WRITES:
        values: list[Any] = [getattr(fact, name) for name in REVIEW_COLUMNS]
        written = (owner, digest, step.delivery.seq, fact.as_of, step.delivery.received_at)
        step.connection.execute(WRITE_REVIEW, [*values, *written])
    if fact.dismissed or decision in TIES:
        step.settle(subject, decision)
    else:  # a newer fact that is no dismissal: the fact a failed delivery lost may have been the dismissal
        seq = step.delivery.seq
        step.connection.execute(REPAIR, (step.now, seq, REVIEW, fact.id, owner, list(SETTLED), seq))


def _thread(step: _Step, fact: ThreadFact) -> None:
    delivery = step.delivery
    found = (fact.id, delivery.owner, fact.repository_id, fact.number, fact.resolution)
    step.connection.execute(WRITE_THREAD, (*found, delivery.seq, delivery.received_at))


def apply(step: _Step, found: Facts) -> None:
    """Write the fact of one delivery of the reviews (module docstring)."""
    if found.pull_review is not None:
        _review(step, found.pull_review)
        if found.edited:
            step.connection.execute(EDITED, (found.pull_review.id, step.delivery.owner))
    if found.thread is not None:
        _thread(step, found.thread)
