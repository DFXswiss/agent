"""U-HUB-coordinator writes: the GitHub writes of the working mode `coordinator` that the hub makes itself (owner
decision of 2026-12-21, ADR-1417 section 6; `agent_hub.coordinator.writes`), against a real PostgreSQL with a writer
double, and the coordination executor's writer `Coordination` against the inert GitHub double of the App's provider."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.types.json import Jsonb

from agent_hub import features, github_access
from agent_hub.coordinator import machine, texts, writes
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import RECORDS_DECIDE, Switches
from agent_hub.merging import jobs as merging_jobs
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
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
    _turn,
    comments_decide,
)
from tests.platform.hub.dfx_app.support import OTHER_TENANT, TENANT, GitHub, provider
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

MODEL = ("Anthropic", "Claude Opus 5.5", "claude-opus-5-5")
CATALOG = {"claude-opus-5-5": {"label": "Claude Opus 5.5"}, "claude-fable-5-2": {"label": "Claude Fable 5.2"}}
"""The models of the hub's catalog as `config.model_catalog.models()` names them, with their labels."""
__all__ = ["comments_decide"]


@pytest.fixture(autouse=True)
def _comments(request: pytest.FixtureRequest) -> None:
    """The hub writes of these suites are those of the switch `records_decide` off (the label `ci` and the review
    comment, `comments_decide`); `test_while_the_record_decides_the_hub_writes_no_label_and_no_review_comment` turns
    it on for the pass. Tests without a hub stay without one."""
    if "ops" in request.fixturenames:
        request.getfixturevalue("comments_decide")


class Writer:
    """The coordination executor's writer as the job uses it: every write is recorded, its outcome is `answer`."""

    def __init__(self, org: str) -> None:
        self.calls: list[tuple[str, writes.Target, str]] = []
        self.answer = "done"
        self.up = True
        self.org = org
        self.scoped: bool | None = True
        """In the organization's scope (True), outside a known scope (False), scope not known yet (None)."""
        self.decided = True
        """Whether the known scope decides on the repository (`Coordination.decides`)."""

    def permission(self, org: str, repo: str) -> bool | None:
        if not (self.known() and self.decided):
            return None
        return self.scoped is True and org.lower() == self.org.lower() and repo == REPO

    def known(self) -> bool:
        return self.scoped is not None

    def available(self) -> bool:
        return self.up

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org.lower()}) if self.up else frozenset()

    def comment(self, target: writes.Target, body: str) -> str:
        self.calls.append(("comment", target, body))
        return self.answer

    def label(self, target: writes.Target, name: str) -> str:
        self.calls.append(("label", target, name))
        return self.answer


@pytest.fixture
def writer(ops: Ops) -> Iterator[Writer]:
    """The executor writes for the test's organization with the writer double (`writes.writes_for`)."""
    double = Writer(str(ops.desk.org))
    kept, after = writes.WRITER[0], writes._after[0]
    writes.WRITER[0] = double
    try:
        yield double
    finally:
        writes.WRITER[0], writes._after[0] = kept, after


def _pass(ops: Ops, now: datetime, writer: Any) -> dict[str, int]:
    return writes.run_pass(ops.hub.pool, now, writer)


def _labelled(ops: Ops, now: datetime) -> tuple[str, str, str]:
    """A task whose Review 1 of the head is clean and whose draft lacks `ci`: the sweep records the hub's label. The
    first one's pull request is `NUMBER` in the listed repository `REPO` (`_pull`); a further one in the same test gets
    the next number in that repository, which the organization lists once (`core_repo_listed_name`)."""
    task, session = _on(ops)
    listed = ops.desk.rows(
        "SELECT r.id::text, max(p.number) FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
        " WHERE r.org_id = %s AND r.full_name = %s AND r.unlisted_at IS NULL GROUP BY r.id",
        ops.desk.org,
        REPO,
    )
    if listed:
        [(repo, newest)] = listed
        number = int(newest) + 1
        _another(ops, task, repo, number, HEAD)
    else:
        repo, number = _pull(ops, task), NUMBER
    _review(ops, repo, 1, "no_defect", comment=501 + 10 * (number - NUMBER), at=now, number=number)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    return task, session, repo


RECORDS_OFF = Switches("local", frozenset(features.FEATURES) - {features.PULL_RECORDS, features.RECORDS_DECIDE})
"""Every feature on but the records: the closing as before the closing record."""
RECORDS_STORED = Switches("local", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`pull_records` on, `records_decide` off: the closing record beside the closing comment."""
CLOSING_OFF = Switches("local", frozenset(features.FEATURES) - {features.PULL_RECORDS_CLOSING})
"""Every feature on but the kind's own `pull_records_closing`: the closing as before the closing record."""


def _closings(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows("SELECT kind, head_sha, session_id, codes, login FROM hub.pull_record WHERE kind = 'closing'"),
    )


@pytest.mark.parametrize(
    ("switches", "recorded"),
    [(RECORDS_OFF, False), (CLOSING_OFF, False), (RECORDS_STORED, True)],
    ids=["records-off", "closing-off", "records-stored"],
)
@pytest.mark.usefixtures("leads")  # as before the workgroup setting replaced the hub-wide switch
def test_the_hub_sets_the_label_and_posts_the_closing_comment_once_each(
    ops: Ops, writer: Writer, recorded: bool
) -> None:
    """The states of the owner's decision of 2026-12-23 (docs/platform/pull-request-records.md, "Closing and notice
    records") in which the hub writes the label and the closing comment: off the closing is a comment alone; with
    `pull_records` the hub's closing record is stored beside the comment. With `records_decide` on as well the hub
    writes no label and the record alone counts; that state is tested by
    `test_coordinator.py::test_with_records_deciding_the_closing_record_alone_closes_review_rows_of_records` and
    `test_machine.py`, since this suite's hub writes are those of `records_decide` off (`_comments`)."""
    now = _now(ops)
    task, session, repo = _labelled(ops, now)
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.order.labels, state.order.hub) == ("review_2", None, True)
    [label] = state.writes
    assert (label.kind, label.open) == (machine.LABEL_CI, True)
    assert _pass(ops, now, writer) == {"done": 1}
    [(kind, target, name)] = writer.calls
    assert (kind, target, name) == ("label", writes.Target(REPO, NUMBER, str(ops.desk.org)), "ci")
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
    assert (state.order.kind, state.order.hub, state.order.recorded) == ("closing", True, False)
    assert _closings(ops) == ([("closing", HEAD, None, ["finished"], None)] if recorded else [])
    closing = state.write_of(machine.CLOSING_COMMENT)
    assert closing is not None
    assert closing.comments == (501, 502)
    assert _pass(ops, now + timedelta(minutes=16), writer) == {"done": 1}
    kind, target, body = writer.calls[-1]
    assert (kind, body) == ("comment", texts.hub_closing_comment(closing, REPO, NUMBER))
    # the job function takes the executor's writer of the process
    off = SimpleNamespace(features=Switches("dev"))
    assert writes.sweep(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=off)) == {}


def test_a_write_that_no_longer_applies_is_stale_and_a_refusal_is_kept(ops: Ops, writer: Writer) -> None:
    now = _now(ops)
    task, _session_id, repo = _labelled(ops, now)
    _set(ops, repo, labels=["ci"])  # a person set it meanwhile
    assert _pass(ops, now, writer) == {"stale": 1}
    assert writer.calls == []
    assert _state(ops, task).writes[0].outcome == "stale"
    task, _session_id, repo = _labelled(ops, now)
    _set(ops, repo, state="closed")  # closed: stale as well
    assert _pass(ops, now, writer) == {"stale": 1}
    task, _session_id, _repo = _labelled(ops, now)
    writer.answer = "refused:http_403"
    assert _pass(ops, now, writer) == {"refused:http_403": 1}
    assert _state(ops, task).writes[0].outcome == "refused:http_403"


def test_a_write_outside_the_organization_s_scope_waits_or_is_refused(ops: Ops, writer: Writer) -> None:
    """ADR-1778 (Review 1 of #1950): the repository must lie in the organization's scope - outside the known scope a
    write is refused `not_found`; while the merge executor's scope is not known the hub writes nothing and records
    no write, and an open one ends visibly."""
    now = _now(ops)
    task, _session_id, _repo = _labelled(ops, now)
    writer.scoped = False
    assert _pass(ops, now, writer) == {writes.OUT_OF_SCOPE: 1}
    assert writer.calls == []
    assert _state(ops, task).writes[0].outcome == writes.OUT_OF_SCOPE
    task, _session_id, _repo = _labelled(ops, now)
    writer.scoped = None
    assert writes.writes_for(UUID(str(ops.desk.org))) is False
    assert _pass(ops, now, writer) == {writes.UNAVAILABLE: 1}
    unscoped, _session_id, _repo = _labelled(ops, now)
    assert _state(ops, unscoped).writes == ()  # the machine recorded no write: the session sets the label


def test_a_write_to_an_account_github_did_not_answer_for_goes_back_to_the_session(ops: Ops, writer: Writer) -> None:
    """ADR-2842: the scope is known but does not decide on the repository yet, so the write is not refused for good."""
    now = _now(ops)
    task, _session_id, _repo = _labelled(ops, now)
    writer.scoped, writer.decided = False, False
    assert writes.writes_for(UUID(str(ops.desk.org))) is True
    assert _pass(ops, now, writer) == {writes.UNAVAILABLE: 1}
    assert writer.calls == []
    assert _state(ops, task).writes[0].outcome == writes.UNAVAILABLE


def test_the_executor_asks_the_scope_whether_it_decides() -> None:
    answers = [(frozenset({"dfxswiss/agent"}), True)]
    scope = github_access.Scope(TENANT, reach=lambda: answers[0])
    executor = writes.Coordination(lambda: None, lambda: scope)
    assert executor.decides("gift-org/shop") is False  # no answer yet
    assert executor.permission(TENANT, "DFXswiss/app") is None
    scope.refresh_installed()
    assert executor.known()
    repos = ("DFXswiss/app", "gift-org/shop")
    assert [executor.decides(repo) for repo in repos] == [True, False]
    assert [executor.permission(TENANT, repo) for repo in repos] == [False, None]
    unscoped = writes.Coordination(lambda: None, lambda: None)
    assert (unscoped.decides("DFXswiss/app"), unscoped.permission(TENANT, "DFXswiss/app")) == (False, None)
    assert unscoped.reachable(TENANT, "DFXswiss/agent") is None


def test_the_executor_asks_what_the_installation_reaches_beside_the_list() -> None:
    """ADR-3800: a repository the organization does not list is reachable and still not permitted."""
    scope = github_access.Scope(TENANT, reach=lambda: (frozenset({"dfxswiss/agent"}), True))
    executor = writes.Coordination(lambda: None, lambda: scope)
    assert executor.reachable(TENANT, "DFXswiss/agent") is None  # no answer yet
    scope.refresh_installed()
    repos = ("DFXswiss/agent", "DFXswiss/app", "gift-org/shop")
    assert [executor.reachable(TENANT, repo) for repo in repos] == [True, False, None]
    assert executor.permission(TENANT, "DFXswiss/agent") is False
    assert executor.reachable("another-organization", "DFXswiss/agent") is False


def test_a_write_the_hub_cannot_make_ends_visibly_and_goes_back_to_the_session(ops: Ops, writer: Writer) -> None:
    """Review 1 of #1950: a write the session was told to skip never stays open - while the executor cannot write for
    the organization it ends `refused:hub_writer_unavailable`, and the machine gives the label back to the session once
    as the job `write_back`."""
    now = _now(ops)
    task, session, _repo = _labelled(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert _post(ops, str(order.id), session).status_code == 200
    _turn(ops, session)  # the session took the job: a delivered job without its `working` holds (#2055)
    writer.up = False
    assert _pass(ops, now, writer) == {writes.UNAVAILABLE: 1}
    assert writer.calls == []
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.order.reason, state.order.outcome) == (
        "review_2",
        machine.WRITE_BACK,
        machine.LABEL_CI,
        writes.UNAVAILABLE,
    )
    prompt = texts.text(state.order, REPO, NUMBER)
    assert texts.WRITE_BACK_LABEL.split("(", 1)[0] in prompt
    assert '["ci"] with github.update_pull_request' in prompt
    assert state.writes[0].back is True
    # the new job is audited with its kind (Review 1 of #1950: the audit's enum takes `write_back`) and its cause
    rows = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    given_back = {"job": machine.WRITE_BACK, "head": HEAD, "cause": machine.LABEL_CI}
    assert {"mode": "coordinator", "step": "review_2", **given_back} in rows
    assert _post(ops, str(state.order.id), session).status_code == 200
    assert _sweep(ops, now + timedelta(minutes=2)) == 0  # given back once


def test_the_pass_goes_round_from_the_last_task_and_survives_a_failing_task(
    ops: Ops, writer: Writer, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _now(ops)
    first, _s, _r = _labelled(ops, now)
    writes._after[0] = UUID(int=2**128 - 1)  # after every task: the pass goes round to the first ones
    assert _pass(ops, now, writer) == {"done": 1}
    assert writes._after[0] == UUID(first)
    _labelled(ops, now)

    def broken(*_args: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(writes, "_claim", broken)
    assert _pass(ops, now, writer) == {"error": 1}


def test_a_task_whose_row_another_transaction_holds_is_left_for_the_next_pass(ops: Ops, writer: Writer) -> None:
    """Review 1 of #1950: a listed task whose mode row another transaction holds (`store.ROW` skips it) counts
    nothing in the pass, and its write stays open for the next one."""
    now = _now(ops)
    task, _session_id, _repo = _labelled(ops, now)
    with transaction(ops.hub.pool) as holder:
        holder.execute(
            "SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator' FOR UPDATE", (task,)
        ).fetchone()
        assert _pass(ops, now, writer) == {}
    assert writer.calls == []
    assert _state(ops, task).writes[0].open is True
    assert _pass(ops, now, writer) == {"done": 1}


def test_a_record_the_guard_would_not_count_is_refused_and_nothing_is_done_without_a_mode_row(
    ops: Ops, writer: Writer, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _now(ops)
    task, _session_id, repo = _labelled(ops, now)
    _set(ops, repo, labels=["ci"])
    assert _pass(ops, now, writer) == {"stale": 1}
    with transaction(ops.hub.pool) as connection:
        assert writes._claim(connection, UUID(str(uuid7())), now) is None  # no mode row
        assert writes._claim(connection, UUID(task), now) is None  # no open write
        writes._record(connection, UUID(task), UUID(str(uuid7())), "done", now)  # a write the state no longer holds
        writes._record(connection, UUID(str(uuid7())), UUID(str(uuid7())), "done", now)
    assert _state(ops, task).writes[0].outcome == "stale"
    # the state names another pull request than the task's row (`_pull` finds none): stale too
    moved, _session_id, _repo = _labelled(ops, now)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{number}', '999') WHERE task_id = %s"
        " AND mode = 'coordinator'",
        moved,
    )
    assert _pass(ops, now, writer) == {"stale": 1}
    review = machine.Write(UUID(str(uuid7())), machine.REVIEW_COMMENT, HEAD, now, run=1, passes=1, model=MODEL)
    monkeypatch.setattr(texts, "review_record", lambda *_args: "not a record")
    assert writes._text(review, REPO, NUMBER, "develop") is None


def test_without_the_executor_nothing_is_recorded_or_written(ops: Ops) -> None:
    now = _now(ops)
    task, _session_id, _repo = _labelled(ops, now)
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.labels, state.order.hub, state.writes) == (("ci",), False, ())
    assert writes.writes_for(UUID(str(ops.desk.org))) is False  # the process has no provider


def test_while_the_record_decides_the_hub_writes_no_label_and_no_review_comment(ops: Ops, writer: Writer) -> None:
    """The switch `records_decide` (docs/platform/pull-request-records.md, "When the comments end"): an open label write
    recorded before the switch ends `stale` and is never written - also through the job's own pass, which reads the
    switch from the hub's configuration -, and the hub records no review comment; off, the same write is made."""
    now = _now(ops)
    task, _session_id, _repo = _labelled(ops, now)
    assert writes.run_pass(ops.hub.pool, now, writer, records=True) == {"stale": 1}
    assert writer.calls == []
    assert _state(ops, task).writes[0].outcome == machine.STALE_WRITE
    assert _state(ops, task).writes[0].failed is False  # stale: never given back to the session
    task, _session_id, _repo = _labelled(ops, now)
    switches = SimpleNamespace(enabled=lambda name: name == RECORDS_DECIDE)
    on = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=switches))
    assert writes.sweep(on) == {"stale": 1}
    assert writer.calls == []
    _labelled(ops, now)
    assert writes.run_pass(ops.hub.pool, now, writer, records=False) == {"done": 1}  # off: as before
    with transaction(ops.hub.pool) as connection:
        found = writes.record_review(
            connection,
            UUID(task),
            run=1,
            head=HEAD,
            session_id=UUID(str(uuid7())),
            passes=1,
            confirmed=None,
            catalog=CATALOG,
            now=now,
            records=True,
        )
    assert found == "records_decide"
    assert writes.REFUSALS[0] == "records_decide"


def _child(ops: Ops, task: str, model: str) -> UUID:
    """A subagent of the task's main session with `model` (`hub.session`: a session of depth 1 names its parent)."""
    child = UUID(str(uuid7()))
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, parent_session_id, state, created_at,"
        " model_id) SELECT %s, %s, %s, %s, %s, 1, s.id, 'idle', %s, %s FROM hub.session s WHERE s.task_id = %s"
        " AND s.depth = 0 ORDER BY s.created_at, s.id LIMIT 1",
        str(child),
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.desk.hub.clock(),
        model,
        task,
    )
    return child


def test_the_review_record_seam_records_only_the_current_run_of_its_reviewer(ops: Ops, writer: Writer) -> None:
    """T2's seam (`writes.record_review`): the hub posts the record of a clean review run only for the task's current
    review job of exactly that head, for a subagent of the task with that model, on a pull request of DFX Agent's
    App, while the executor writes for the organization."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    assert _state(ops, task).step == "review_1"
    reviewer = _child(ops, task, MODEL[2])

    def record(task_id: str = task, **changes: Any) -> str | None:
        found: dict[str, Any] = {
            "run": 1,
            "head": HEAD,
            "session_id": reviewer,
            "passes": 1,
            "confirmed": None,
            "catalog": CATALOG,
            "now": now,
            **changes,
        }
        with transaction(ops.hub.pool) as connection:
            return writes.record_review(connection, UUID(task_id), **found)

    assert record(str(uuid7())) == "not_coordinated"
    assert record(run=2) == "not_current"
    assert record(head="d" * 40) == "not_current"
    assert record(confirmed="anything") == "not_clean"
    assert record(passes=0) == "not_clean"
    assert record(session_id=UUID(str(uuid7()))) == "not_reviewer"
    assert record(catalog={}) == "not_reviewer"  # the hub's catalog names no label of the session's model
    assert record() == "not_app_author"  # the guard counts only the author's review comments
    _set(ops, repo, author=writes.app_author())
    writer.up = False
    assert record() == "hub_writer_unavailable"
    writer.up = True
    assert record() is None
    assert record() == "recorded"
    [review] = _state(ops, task).writes
    assert (review.kind, review.run, review.passes, review.model) == (machine.REVIEW_COMMENT, 1, 1, MODEL)
    assert _pass(ops, now, writer) == {"done": 1}
    [(kind, _target, body)] = writer.calls
    assert kind == "comment"
    assert body == texts.review_record(review, REPO, NUMBER, "develop")
    # a scoped Review 1 (ADR-1476) names its scope in its record: the session posts it
    scope = machine.Scope(machine.SCOPED, "e" * 40, 401, now, files=("a.py",))
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,scope}', %s) WHERE task_id = %s"
        " AND mode = 'coordinator'",
        Jsonb(scope.json()),
        task,
    )
    assert record() == "scoped"


def test_the_record_names_the_hub_s_own_model_fields() -> None:
    """KONZEPT E-80 (Review 1 of #1950): the provider and the label of a record are the hub's - its catalog's label of
    the recorded model and the provider of the model's family -, never a caller's; a model without either is none."""
    assert writes.model_fields("claude-opus-5-5", CATALOG) == MODEL
    assert writes.model_fields("claude-unknown-1", CATALOG) is None  # no label in the catalog
    assert writes.model_fields("mystery-1", {"mystery-1": {"label": "Mystery 1"}}) is None  # no known family
    assert writes.model_fields("claude-x", {"claude-x": {"label": "bad\nlabel"}}) is None
    assert writes.model_fields("claude-x\n", {"claude-x\n": {"label": "Claude X"}}) is None


def test_a_review_2_of_another_model_than_the_policy_s_is_not_recorded(
    ops: Ops, writer: Writer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 (Review 1 of #1950): where the central policy names Review 2's model for the base, the hub records a
    Review 2 only of that model; the guard counts no other."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, author=writes.app_author())
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    assert _state(ops, task).step == "review_2"
    reviewer = _child(ops, task, MODEL[2])

    def record() -> str | None:
        with transaction(ops.hub.pool) as connection:
            return writes.record_review(
                connection,
                UUID(task),
                run=2,
                head=HEAD,
                session_id=reviewer,
                passes=1,
                confirmed=None,
                catalog=CATALOG,
                now=now,
            )

    monkeypatch.setattr(texts, "review2_model", lambda _repo, _base: "claude-fable-5-2")
    assert record() == "not_policy_model"
    monkeypatch.setattr(texts, "review2_model", lambda _repo, _base: "claude-opus-5-5")
    assert record() is None
    [_label, review] = _state(ops, task).writes
    assert (review.kind, review.run, review.model) == (machine.REVIEW_COMMENT, 2, MODEL)


def test_a_record_the_guard_would_not_count_is_never_posted(
    ops: Ops, writer: Writer, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task, author=writes.app_author())
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    reviewer = _child(ops, task, MODEL[2])
    with transaction(ops.hub.pool) as connection:
        found = writes.record_review(
            connection,
            UUID(task),
            run=1,
            head=HEAD,
            session_id=reviewer,
            passes=1,
            confirmed=None,
            catalog=CATALOG,
            now=now,
        )
    assert found is None
    monkeypatch.setattr(texts, "review_record", lambda *_args: "not a record")
    assert _pass(ops, now, writer) == {"refused:record_invalid": 1}
    assert writer.calls == []
    assert _state(ops, task).writes[0].outcome == "refused:record_invalid"


# --- the coordination executor's writer ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _executor(github: GitHub, key: rsa.RSAPrivateKey) -> writes.Coordination:
    made = provider(github, key)
    made.verify()
    return writes.Coordination(lambda: made)


def test_the_executor_comments_and_labels_through_the_coordinator_role_s_pull_comment(key: rsa.RSAPrivateKey) -> None:
    """E-93 point 7 (Review 1 of #1950): the writes go through the provider's role `coordinator` and its operation
    `pull.comment` - a token of exactly pull requests write for exactly the repository - never the merge writer."""
    github = GitHub()
    executor = _executor(github, key)
    assert executor.available() is True
    assert executor.organizations() == frozenset({TENANT.lower()})
    target = writes.Target("DFXswiss/agent", 7, TENANT)
    github.answers[("POST", "/repos/DFXswiss/agent/issues/7/comments")] = (201, {}, {})
    assert executor.comment(target, "Finished.") == "done"
    assert executor.label(target, "ci") == "done"
    (mint,) = github.mints()
    assert mint.body == {"repositories": ["agent"], "permissions": {"metadata": "read", "pull_requests": "write"}}
    posts = [(call.method, call.path, call.body) for call in github.requests()]
    assert posts == [
        ("POST", "/repos/DFXswiss/agent/issues/7/comments", {"body": "Finished."}),
        ("POST", "/repos/DFXswiss/agent/issues/7/labels", {"labels": ["ci"]}),
    ]


def test_the_executor_takes_the_merge_executor_s_scope_and_reads_nothing_at_github(key: rsa.RSAPrivateKey) -> None:
    """ADR-1778 and KONZEPT E-93 (Review 1 of #1950): the executor asks the scope the merge executor wired and
    refreshes, never GitHub; without it nothing is known and nothing permitted."""
    github = GitHub()
    made = provider(github, key)
    made.verify()
    sent = len(github.requests())
    assert writes._merge_scope() is merging_jobs._Wired.scope  # by default the merge executor's own scope
    wired = writes.Coordination(lambda: made)
    assert wired.known() is (merging_jobs._Wired.scope is not None and merging_jobs._Wired.scope.known)
    unwired = writes.Coordination(lambda: made, lambda: None)  # the merge executor wired no scope
    assert (unwired.known(), unwired.permits(TENANT, REPO)) == (False, False)
    scope = github_access.Scope(TENANT)
    executor = writes.Coordination(lambda: made, lambda: scope)
    assert executor.known() is False  # GitHub has not answered for this scope yet
    scope.set_installed(frozenset({"dfxswiss/agent"}))
    assert executor.known() is True
    assert executor.permits(TENANT, "DFXswiss/agent") is False  # the organization lists it nowhere
    listed = writes.Coordination(lambda: made, lambda: cast(Any, SimpleNamespace(permits=lambda *_a: True)))
    assert listed.permits(TENANT, "DFXswiss/agent") is True
    assert len(github.requests()) == sent  # no read of the installation's repositories


def test_a_request_that_may_have_reached_github_is_unclear(key: rsa.RSAPrivateKey) -> None:
    """The provider's codes after which the comment may be on GitHub (`SENT`) end the write `unclear`, which is never
    written again and never given back as a closing comment."""
    github = GitHub()
    original = github.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/issues/7/comments"):
            raise httpx.ReadTimeout("no answer", request=request)
        return original(request)

    github.handler = handler  # type: ignore[method-assign]
    executor = _executor(github, key)
    assert executor.comment(writes.Target("DFXswiss/agent", 7, TENANT), "x") == "unclear:timeout"


def test_a_rate_limit_or_a_failure_before_the_request_is_a_refusal(key: rsa.RSAPrivateKey) -> None:
    """Review 2 of #1950: GitHub's rate limit answers that nothing was written - a `429`, or a `403` of an exhausted
    limit, each refused with its status (#2086) -, a refusal the provider raises for the request (`unauthorized`) and a
    failure while the token is minted send nothing - all are `refused`, so a closing comment goes back to the session
    instead of being lost."""
    github = GitHub()
    target = writes.Target("DFXswiss/agent", 7, TENANT)
    github.answers[("POST", "/repos/DFXswiss/agent/issues/7/comments")] = (429, {"message": "slow down"}, {})
    assert _executor(github, key).comment(target, "x") == "refused:http_429"
    # GitHub's exhausted primary limit comes as a 403 with `x-ratelimit-remaining: 0`: refused with its status too
    exhausted = GitHub()
    reset = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "4102444800"}
    exhausted.answers[("POST", "/repos/DFXswiss/agent/issues/7/comments")] = (403, {"message": "limit"}, reset)
    assert _executor(exhausted, key).comment(target, "x") == "refused:http_403"
    # a refusal the provider raises for the request itself (a 401 on the POST) is refused with its code: nothing written
    unauthorized = GitHub()
    unauthorized.answers[("POST", "/repos/DFXswiss/agent/issues/7/comments")] = (
        401,
        {"message": "Bad credentials"},
        {},
    )
    assert _executor(unauthorized, key).comment(target, "x") == "refused:unauthorized"
    minting = GitHub()
    original = minting.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/access_tokens"):
            raise httpx.ReadTimeout("no answer", request=request)
        return original(request)

    minting.handler = handler  # type: ignore[method-assign]
    assert _executor(minting, key).comment(target, "x") == "refused:timeout"
    assert not [call for call in minting.requests() if call.path.endswith("/comments")]


def test_the_executor_names_every_refusal_and_never_writes_for_another_organization(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    executor = _executor(github, key)
    target = writes.Target("DFXswiss/agent", 7, TENANT)
    path = ("POST", "/repos/DFXswiss/agent/issues/7/comments")
    github.answers[path] = (404, {"message": "Not Found"}, {})
    assert executor.comment(target, "x") == "refused:http_404"
    github.answers[path] = (502, {}, {})
    assert executor.comment(target, "x") == "unclear:http_502"
    sent = len(github.requests())
    assert executor.label(replace(target, org=OTHER_TENANT), "ci") == "refused:cross_tenant"
    assert len(github.requests()) == sent
    nothing = writes.Coordination(lambda: None)
    assert (nothing.available(), nothing.organizations()) == (False, frozenset())
    assert nothing.comment(target, "x") == "refused:not_configured"
    assert writes._code("refused", "") == "refused:unknown"

    def broken(*_args: Any) -> str:
        raise RuntimeError("an error the writer did not name")

    assert writes._written(SimpleNamespace(label=broken), _label(), target, "") == "failed"


def _label() -> machine.Write:
    return machine.Write(UUID(str(uuid7())), machine.LABEL_CI, HEAD, datetime(2026, 12, 21, 12, 0))
