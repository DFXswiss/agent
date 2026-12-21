"""U-HUB-coordinator writes: the GitHub writes of the working mode `coordinator` that the hub makes itself (owner
decision of 2026-12-21, ADR-1417 section 6; `agent_hub.coordinator.writes`), against a real PostgreSQL, with a writer
double in place of the merge executor's `AppWriter`."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.coordinator import machine, texts, writes
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.merging import policy
from agent_hub.merging.policy import Pinned, Written
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _checks,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _set,
    _state,
    _sweep,
)
from tests.platform.hub.operations.support import Ops

MODEL = ("Anthropic", "Claude Opus 5.5", "claude-opus-5-5")


class Writer:
    """The merge executor's writer as the coordinator uses it: every write is recorded, its answer is `answer`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Pinned, str]] = []
        self.answer: Written | None = None

    def available(self) -> bool:
        return True

    def comment(self, request: Pinned, body: str) -> Written:
        self.calls.append(("comment", request, body))
        return self.answer or Written("posted")

    def label(self, request: Pinned, name: str) -> Written:
        self.calls.append(("label", request, name))
        return self.answer or Written("labelled")


@pytest.fixture
def writer(ops: Ops) -> Iterator[Writer]:
    """The hub writes for the test's organization with the writer double (`writes.writes_for`)."""
    double = Writer()
    assessor = policy.current()
    policy.configure(assessor=assessor, writer_=cast(Any, double))
    policy.set_hand_over(True, writable=lambda: frozenset({str(ops.desk.org)}))
    try:
        yield double
    finally:
        policy.set_hand_over(False)
        policy.configure(assessor=assessor)


def _pass(ops: Ops, now: datetime, writer: Any) -> dict[str, int]:
    return writes.run_pass(ops.hub.pool, now, writer)


def test_the_hub_sets_the_label_and_posts_the_closing_comment_once_each(ops: Ops, writer: Writer) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.order.labels, state.order.hub) == ("review_2", None, True)
    [label] = state.writes
    assert (label.kind, label.open) == (machine.LABEL_CI, True)
    assert _pass(ops, now, writer) == {"done": 1}
    [(kind, target, name)] = writer.calls
    assert (kind, target.repo, target.number, target.head_sha, target.org, name) == (
        "label",
        REPO,
        NUMBER,
        HEAD,
        str(ops.desk.org),
        "ci",
    )
    [label] = _state(ops, task).writes
    assert (label.outcome, label.claimed_at is not None) == ("done", True)
    assert _pass(ops, now, writer) == {}  # never twice
    # Review 2 clean and the checks green: the hub posts the closing comment, the session's job names only Ready
    assert _post(ops, str(state.order.id), session).status_code == 200
    _set(ops, repo, labels=["ci"])
    _review(ops, repo, 2, "no_defect", comment=502, at=now)
    _checks(ops, repo, "success", built=now + timedelta(minutes=15))
    assert _sweep(ops, now + timedelta(minutes=15)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.order.hub) == ("closing", True)
    closing = state.write_of(machine.CLOSING_COMMENT)
    assert closing is not None
    assert closing.comments == (501, 502)
    assert _pass(ops, now + timedelta(minutes=16), writer) == {"done": 1}
    kind, target, body = writer.calls[-1]
    assert (kind, target.head_sha, body) == ("comment", HEAD, texts.hub_closing_comment(closing, REPO, NUMBER))


def test_a_write_that_no_longer_applies_is_stale_and_a_refusal_is_kept(ops: Ops, writer: Writer) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    _set(ops, repo, labels=["ci"])  # a person set it meanwhile
    assert _pass(ops, now, writer) == {"stale": 1}
    assert writer.calls == []
    [label] = _state(ops, task).writes
    assert label.outcome == "stale"
    # another task: GitHub refuses the label
    task, session = _on(ops)
    other = _pull(ops, task)
    _review(ops, other, 1, "no_defect", comment=601, at=now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    writer.answer = Written("refused", code="http_403")
    assert _pass(ops, now, writer) == {"refused:http_403": 1}
    assert _state(ops, task).writes[0].outcome == "refused:http_403"


def test_without_the_hub_s_writer_nothing_is_recorded_or_written(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.labels, state.order.hub, state.writes) == (("ci",), False, ())
    assert writes.run_pass(ops.hub.pool, now, policy.writer()) == {}  # the fail-closed writer writes nothing


def _child(ops: Ops, task: str, model: str) -> UUID:
    child = UUID(str(uuid7()))
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, model_id)"
        " VALUES (%s, %s, %s, %s, %s, 1, 'idle', %s, %s)",
        str(child),
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.desk.hub.clock(),
        model,
    )
    return child


def test_the_review_record_seam_records_only_the_current_run_of_its_reviewer(ops: Ops, writer: Writer) -> None:
    """T2's seam (`writes.record_review`): the hub posts the record of a clean review run only for the task's current
    review job of exactly that head, for a subagent of the task with that model, on a pull request of DFX Agent's
    App."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    assert _state(ops, task).step == "review_1"
    reviewer = _child(ops, task, MODEL[2])

    def record(**changes: Any) -> str | None:
        found: dict[str, Any] = {
            "run": 1,
            "head": HEAD,
            "session_id": reviewer,
            "passes": 1,
            "model": MODEL,
            "confirmed": None,
            "now": now,
            **changes,
        }
        with transaction(ops.hub.pool) as connection:
            return writes.record_review(connection, UUID(task), **found)

    assert record(run=2) == "not_current"
    assert record(head="d" * 40) == "not_current"
    assert record(confirmed="anything") == "not_clean"
    assert record(session_id=UUID(str(uuid7()))) == "not_reviewer"
    assert record(model=("Anthropic", "Claude Fable 5.2", "claude-fable-5-2")) == "not_reviewer"
    assert record() == "not_app_author"  # the guard counts only the author's review comments
    _set(ops, repo, author=writes.app_author())
    assert record() is None
    assert record() == "recorded"
    [review] = _state(ops, task).writes
    assert (review.kind, review.run, review.passes, review.model) == (machine.REVIEW_COMMENT, 1, 1, MODEL)
    assert _pass(ops, now, writer) == {"done": 1}
    [(kind, target, body)] = writer.calls
    assert (kind, target.head_sha) == ("comment", HEAD)
    assert body == texts.review_record(review, REPO, NUMBER, "develop")
