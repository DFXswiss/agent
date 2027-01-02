"""U-HUB-coordinator: the job `coordinator.sweep` on the hub's pull request state and its jobs as notices of the kind
`coordinator` (ADR-1417 sections 2 and 5; `agent_hub.coordinator.store`, `agent_hub.coordinator.jobs`,
`agent_hub.notices.coordinator`), against a real PostgreSQL."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.audit.chain import append_audits
from agent_hub.autofix.delivery import prompt_id
from agent_hub.automerge import hubfacts, reads
from agent_hub.coordinator import carry, failing, jobs, light, machine, noted, store, texts
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices import coordinator as coordinator_notices
from agent_hub.notices import routes as notice_routes
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.openpulls import store as openpulls
from agent_hub.prflow import live
from agent_hub.records import store as record_store
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from agent_hub.tasks.service import PROMPT_LOCK
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator, _put
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

HEAD = "c" * 40
NUMBER = 41
REPO = "invented-org/invented-core"


def _now(ops: Ops) -> datetime:
    now: datetime = ops.hub.app.state.hub.clock()
    return now


def _sweep(ops: Ops, now: datetime) -> int:
    return jobs.sweep(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=ops.hub.app.state.hub.config))


def _on(ops: Ops, mode: str = "coordinator") -> tuple[str, str]:
    """A task with a main session on the test's device and the mode on."""
    task, session = ops.session()
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/{mode}", json={}).status_code == 200
    return task, session


def _helper(ops: Ops, session: str, at: datetime, state: str = "working", profile: str = "review") -> str:
    """A subagent session of the main session `session` (its task, organization, workgroup and owner), created at
    `at`, in `state`, by default the review subagent of a review job (`store.helpers_of`)."""
    helper = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
        " agent_profile) SELECT %s, task_id, org_id, wg_id, owner_id, id, 1, %s, %s,"
        " jsonb_build_object('name', %s::text, 'operations', '[]'::jsonb, 'reads', 'all')"
        " FROM hub.session WHERE id = %s",
        helper,
        state,
        at,
        profile,
        session,
    )
    return helper


def _off(ops: Ops, task: str) -> None:
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/coordinator").status_code == 200


def _session(ops: Ops, session: str, state: str) -> None:
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)


def _tied(ops: Ops, task: str, at: datetime | None = None, *, listed: datetime | None = None) -> str:
    """A listed repository of the hub's state and the task's link by the title to its pull request `NUMBER`, which the
    reader has not read yet (ADR-1137); the link is of `at` and the repository `listed` then, by default both of the
    database's time. No test can move the link later: `hub.core_pull_task` is append-only."""
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, coalesce(%s::timestamptz, now()), 'ok', 60, false)",
        repo,
        ops.desk.org,
        REPO,
        listed,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', coalesce(%s::timestamptz, now()))",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        task,
        at,
    )
    return repo


def _pull(ops: Ops, task: str, *, repo: str | None = None, **columns: Any) -> str:
    """The task's pull request in a listed repository of the hub's state, linked by its title (ADR-1137); in the
    repository `repo` of `_tied` when given. GitHub's merge state is `clean` for the head unless `columns` say
    otherwise: no review is ordered on an unknown one (ADR-1417 point 4a), see `_head`."""
    repo = repo or _tied(ops, task)
    pull = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_current, created_at, updated_at, class, counted, merge_ready,"
        " release, read_at, written_by, changed_files, changed_files_head) VALUES (%s, %s, %s, %s, 'Invented change',"
        " 'dev-one', true, 'open', 'develop', 'feature', %s, 'clean', %s, true, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile', 1, %s)",
        pull,
        ops.desk.org,
        repo,
        NUMBER,
        HEAD,
        HEAD,
        HEAD,
    )
    _set(ops, repo, **columns)
    return repo


def _set(ops: Ops, repo: str, **columns: Any) -> None:
    """Columns of the pull request's row; a new `head_sha` is read with a change, as the reader reads it (GitHub's
    count of changed files for that head, ADR-1417 addendum of 2026-12-22), unless the count is named, and with
    GitHub's merge state computed for it, unless `columns` name the merge state's head themselves."""
    if "head_sha" in columns and "changed_files_head" not in columns:
        columns = {**columns, "changed_files": 1, "changed_files_head": columns["head_sha"]}
    if "head_sha" in columns and "mergeable_head_sha" not in columns:
        columns = {**columns, "mergeable_head_sha": columns["head_sha"]}
    for name, value in columns.items():
        ops.desk.execute(f"UPDATE hub.core_pull SET {name} = %s WHERE repo_id = %s", value, repo)


def _checks(
    ops: Ops,
    repo: str,
    checks: str,
    *,
    built: datetime,
    light_missing: bool = False,
    red: bool = False,
    head: str = HEAD,
    failure: str | None = None,
    more: dict[str, Any] | None = None,
    triage: dict[str, Any] | None = None,
) -> None:
    """Auto-merge's facts of the head as the hub built them at `built` (`hub.core_pull_facts`, ADR-1316 P5), with a
    later build's `failure` beside them when one is given, `more` facts (the list of ADR-1469) and the fact `triage` of
    ADR-1467 when given; `source_read_at` is the row's newest read or change, as the build records it
    (`hubfacts._DUE`)."""
    named = {"checks": checks, "light_missing": light_missing, "red_checks": red, "heavy_rows_v2": "success"}
    kept: dict[str, Any] = {**named, **(more or {})}
    facts = Jsonb(kept if triage is None else {**kept, "triage": triage})
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) SELECT %s, %s, %s, %s, 'develop', %s, true, %s, %s,"
        " GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts,"
        " failure = EXCLUDED.failure, built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        repo,
        NUMBER,
        ops.desk.org,
        head,
        facts,
        failure,
        built,
        repo,
        NUMBER,
    )


def _review(
    ops: Ops,
    repo: str,
    run: int,
    result: str,
    *,
    comment: int | None,
    at: datetime,
    head: str = HEAD,
    number: int = NUMBER,
    record: tuple[str, str] | None = None,
    author: str = "dev-two",
) -> None:
    """The review row of a run at `head` as the reader keeps it: of the review comment `comment`, or, with `record`
    (the giver's task and session), of a review record of the run stored for it (`comment` None), as
    `store.decide_review` writes it; by `author` (the guard counts the pull request's author alone, `_pull`)."""
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    record_id = None
    if record is not None:
        record_id = str(uuid7())
        ops.desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s,"
            " 1, ARRAY['model-one'], %s, 0, 0)",
            record_id,
            ops.desk.org,
            ops.desk.wg,
            repo,
            number,
            head,
            record[1],
            record[0],
            at,
            run,
            defects or 0,
        )
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result,"
        " defects, author, at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        comment,
        record_id,
        run,
        head,
        result,
        defects,
        author,
        at,
        at,
    )


def _review2(ops: Ops, repo: str, result: str, *, comment: int, at: datetime, model: str | None, read: bool) -> None:
    """A Review 2 comment of the head as the reader keeps it with its model (`model_read`: the model was read)."""
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, model,"
        " model_read, author, at, read_at) VALUES (%s, %s, %s, %s, %s, 2, %s, %s, %s, %s, %s, 'dev-two', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        comment,
        HEAD,
        result,
        defects,
        model,
        read,
        at,
        at,
    )


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_only_a_newest_review_2_of_the_policy_s_model_counts_and_an_unread_one_holds(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1947 on ea74672f, through `store.step` on the stored rows: where the policy names the model of
    Review 2 for the base, a newest Review 2 row whose model was never read holds the machine (no job on unread data),
    a newest valid one of another model makes it order Review 2 again, and one of the model counts."""
    monkeypatch.setattr(texts, "review2_model", lambda repo, base: "model-a" if base == "develop" else None)
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _review2(ops, repo, "no_defect", comment=502, at=now, model=None, read=False)  # written before the column
    _sweep(ops, now)
    held = _state(ops, task)
    assert (held.step, held.order) == ("observe", None)  # the model is unknown: no Review 2 job yet
    ops.desk.execute("UPDATE hub.core_review SET model = 'model-b', model_read = true WHERE comment_id = 502")
    _sweep(ops, now + timedelta(minutes=1))
    ordered = _state(ops, task)
    assert ordered.order is not None
    assert (ordered.step, ordered.order.kind, ordered.order.base) == ("review_2", "review_2", "develop")
    assert _post(ops, str(ordered.order.id), session).status_code == 200
    # an older Review 2 of the model does not stand in for a newer one of another model
    _review2(ops, repo, "no_defect", comment=500, at=now - timedelta(minutes=5), model="model-a", read=True)
    _sweep(ops, now + timedelta(minutes=2))
    assert _state(ops, task).step == "review_2"
    _review2(ops, repo, "no_defect", comment=503, at=now + timedelta(minutes=3), model="model-a", read=True)
    _sweep(ops, now + timedelta(minutes=4))
    assert _state(ops, task).step == "checks"  # the newest Review 2 is of the model: both reviews are clean


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_the_review_2_job_names_the_base_model_of_a_pull_request_whose_task_cannot_start_the_preferred_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 second amendment of 2026-12-23, through `store.step` on the stored rows: `_facts_of` reads
    `unstartable_model` only once the head has a Review 1, and the `review_2` job names its model."""
    calls: list[tuple[str, str, int]] = []

    def unstartable(_connection: Any, repo: str, base: str, _repo_id: Any, number: int) -> str | None:
        calls.append((repo, base, number))
        return "model-b"

    monkeypatch.setattr(texts, "review2_model", lambda repo, base: "model-a" if base == "develop" else None)
    monkeypatch.setattr(store, "unstartable_model", unstartable)
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    first = _state(ops, task).order
    assert first is not None
    assert (first.kind, first.review2) == ("review_1", None)
    assert calls == []  # no Review 1 of the head: nothing read
    assert _post(ops, str(first.id), session).status_code == 200
    _turn(ops, session)  # the session works the job (a delivered job holds until its `working`)
    _review(ops, repo, 1, "no_defect", comment=501, at=now)
    _sweep(ops, now + timedelta(minutes=5))
    ordered = _state(ops, task)
    assert ordered.order is not None
    assert (ordered.step, ordered.order.kind, ordered.order.review2) == ("review_2", "review_2", "model-b")
    assert calls
    assert all(call == (REPO, "develop", NUMBER) for call in calls)


def _state(ops: Ops, task: str) -> machine.State:
    [(value,)] = ops.desk.rows(
        "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator'", task
    )
    return machine.State.of(value)


def _jobs(ops: Ops, device: Any = None) -> list[dict[str, Any]]:
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == "coordinator"]


def _post(ops: Ops, key: str, session: str, *, outcome: str = "delivered", covers: list[str] | None = None) -> Any:
    body = {"kind": "coordinator", "outcome": outcome, "session_id": session, "covers": covers or [key]}
    return ops.fleet.client(ops.device).post(f"/v1/device/notices/{key}", json=body)


def _hinted(published: MemoryPublisher) -> list[str]:
    return [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT]


def test_the_mode_is_offered_opt_in_and_does_nothing_without_a_pull_request(ops: Ops) -> None:
    listed = ops.scene.writer.browser.get("/v1/modes").json()
    [entry] = [mode for mode in listed["modes"] if mode["name"] == "coordinator"]
    assert (entry["version"], entry["drivers"], entry["test"], entry["needs_all"]) == (1, [], False, [])
    task, _session = _on(ops)
    assert _sweep(ops, _now(ops)) == 0
    # no pull request the hub keeps: start, with why (the second live test of the mode, 2026-12-21)
    assert _state(ops, task) == machine.State(start_reason="not_tied")
    assert _sweep(ops, _now(ops)) == 0
    reasons = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert reasons == [{"mode": "coordinator", "step": "start", "reason": "not_tied"}]  # once per reason


def test_a_task_in_start_names_why_the_hub_has_no_pull_request(ops: Ops) -> None:
    """The reasons of auto-merge's link without facts (`agent_hub.automerge.reads`), each audited once."""
    task, session = _on(ops)
    _session(ops, session, "working")
    repo = _tied(ops, task)
    _sweep(ops, _now(ops))
    assert (_state(ops, task).step, _state(ops, task).start_reason) == ("start", "not_read_yet")
    ops.desk.execute("UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL WHERE id = %s", repo)
    _sweep(ops, _now(ops))
    assert (_state(ops, task).start_reason, _state(ops, task).start_code) == ("read_failed", "not_configured")
    # throttled with a failed read (E-88): GitHub's code, status, time and the quota, never GitHub's message
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL,"
        " reader_reset_at = '2026-12-21T08:00:00Z', read_failure = 'rate_limited', read_failure_status = 403,"
        " read_failure_words = 'API rate limit exceeded for installation', read_failure_at = '2026-12-21T07:40:00Z',"
        " read_failure_remaining = 0, read_failure_reset_at = '2026-12-21T07:59:00Z' WHERE id = %s",
        repo,
    )
    _sweep(ops, _now(ops))
    throttled = {
        "read_at": "2026-12-21T07:40:00.000Z",
        "read_remaining": 0,
        "read_reset_at": "2026-12-21T08:00:00.000Z",  # the reader's own reset wins, as in auto-merge's reason
        "read_status": 403,
    }
    state = _state(ops, task)
    assert (state.start_reason, state.start_code) == ("read_throttled", "rate_limited")
    assert dict(state.start_read) == throttled
    # the same throttle with a later reset: kept on the state, no new audit row
    ops.desk.execute("UPDATE hub.core_repo SET reader_reset_at = '2026-12-21T08:10:00Z' WHERE id = %s", repo)
    _sweep(ops, _now(ops))
    assert dict(_state(ops, task).start_read)["read_reset_at"] == "2026-12-21T08:10:00.000Z"
    _sweep(ops, _now(ops))  # nothing changed: nothing written
    # a failed read of another code: a new row
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL,"
        " read_failure = 'unavailable', read_failure_status = 503, read_failure_at = '2026-12-21T08:20:00Z',"
        " read_failure_remaining = 4000, read_failure_reset_at = NULL WHERE id = %s",
        repo,
    )
    _sweep(ops, _now(ops))
    failed = {"read_at": "2026-12-21T08:20:00.000Z", "read_remaining": 4000, "read_status": 503}
    state = _state(ops, task)
    assert (state.start_reason, state.start_code, dict(state.start_read)) == ("read_failed", "unavailable", failed)
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_failure = NULL, read_failure_status = NULL, read_failure_words = NULL,"
        " read_failure_at = NULL, read_failure_remaining = NULL, coordinated = false WHERE id = %s",
        repo,
    )
    _sweep(ops, _now(ops))
    state = _state(ops, task)
    assert (state.start_reason, state.start_code, state.start_read) == ("not_core", None, ())
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo)
    _pull(ops, task, repo=repo)
    _sweep(ops, _now(ops))
    state = _state(ops, task)
    assert (state.step, state.start_reason, state.start_read) == ("observe", None, ())
    audited = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    start = {"mode": "coordinator", "step": "start"}
    assert audited == [
        {**start, "reason": "not_read_yet"},
        {**start, "reason": "read_failed", "read_code": "not_configured"},
        {**start, "reason": "read_throttled", "read_code": "rate_limited", **throttled},  # once, at the transition
        {**start, "reason": "read_failed", "read_code": "unavailable", **failed},
        {**start, "reason": "not_core"},
        {"mode": "coordinator", "step": "observe"},
    ]
    assert not any("message" in str(key) for row in audited for key in row)


def test_a_head_gets_its_reviews_closing_comment_and_done(ops: Ops, published: MemoryPublisher) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "working")
    assert _sweep(ops, now) == 0  # the turn runs: the head is observed, nothing ordered
    assert (_state(ops, task).step, _state(ops, task).head) == ("observe", HEAD)
    assert _jobs(ops) == []
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    assert _hinted(published) == [str(ops.device.id)]
    state = _state(ops, task)
    assert state.order is not None
    order = state.order
    assert (state.step, order.kind, order.head) == ("review_1", "review_1", HEAD)
    [job] = _jobs(ops)
    # the hub's notices route names the finding classes while its switch `finding_classes` is on (ADR-2294)
    classes = ops.hub.app.state.hub.config.features.enabled(features.FINDING_CLASSES)
    assert job == {
        "id": str(order.id),
        "kind": "coordinator",
        "session_id": session,
        "prompt_id": str(prompt_id(order.id, UUID(session))),
        "text": texts.text(order, REPO, NUMBER, classes=classes),
        "line": "the coordinator of the task's pull requests has work for this session.",
        "covers": [str(order.id)],
    }
    assert _jobs(ops, ops.scene.other_device) == []  # not the session's device
    assert _sweep(ops, now) == 0  # not delivered yet: nothing new
    for wrong in (_post(ops, str(uuid7()), session), _post(ops, job["id"], str(uuid7()))):
        assert wrong.status_code == 404
    assert _post(ops, job["id"], session, covers=[str(uuid7())]).status_code == 400
    held = _post(ops, job["id"], session, outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    assert len(_jobs(ops)) == 1
    taken = _post(ops, job["id"], session)
    assert (taken.status_code, taken.json()) == (200, {"state": "delivered"}), taken.text
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}  # a repeat changes nothing
    assert _jobs(ops) == []
    assert _state(ops, task).order.delivered_at is not None  # type: ignore[union-attr]
    _turn(ops, session)  # the session works the job (a delivered job holds until its `working`, #2055)
    _reviewed_and_closed(ops, task, session, repo, now)


def _reviewed_and_closed(ops: Ops, task: str, session: str, repo: str, now: datetime) -> None:
    """Review 1, Review 2, the checks as auto-merge judges them, the closing comment and `done`; the reviews are review
    comments while `records_decide` is off and review records while it is on (only that source counts,
    `agent_hub.pulls.review_source`)."""
    records = ops.hub.app.state.hub.config.features.enabled(features.RECORDS_DECIDE)
    given: dict[str, Any] = {"comment": None, "record": (task, session)} if records else {}
    _review(ops, repo, 1, "no_defect", at=now, **{"comment": 501, **given})
    if records:  # Review 2 waits for the light checks, which start on the record (ADR-3478)
        assert _sweep(ops, now + timedelta(minutes=4)) == 0
        assert _state(ops, task).step == "checks"
        _checks(ops, repo, "success", built=now + timedelta(minutes=5))
    assert _sweep(ops, now + timedelta(minutes=5)) == 1
    review2 = _state(ops, task).order
    assert review2 is not None
    _checks(ops, repo, "success", built=now + timedelta(minutes=5), light_missing=True)  # as if they started anew
    labels = None if records else ("ci",)  # while the record decides no job names the label `ci`, which starts nothing
    found = (review2.kind, review2.comments, review2.labels, review2.report, review2.records)
    assert found == ("review_2", (None,) if records else (501,), labels, False, records)
    _post(ops, str(review2.id), session)
    _turn(ops, session)
    _review(ops, repo, 2, "no_defect", at=now, **{"comment": 502, **given})
    # the raw rollup counts the cancellers' skipped runs as success: never a reason to close
    _set(ops, repo, ci="success", labels=["ci"])
    assert _sweep(ops, now + timedelta(minutes=10)) == 0
    assert _state(ops, task).step == "checks"
    later = now + timedelta(minutes=12)
    unusable: list[dict[str, Any]] = [
        {"light_missing": True},  # the light checks have no run on the head yet
        {"head": "d" * 40},  # facts of another head
        {"failure": "rate_limited"},  # a later build failed: the old facts stay beside it and count for nothing
        {"built": later - timedelta(minutes=11)},  # older than auto-merge decides on (`hubfacts.MAX_AGE_S`)
    ]
    for case in unusable:
        _checks(ops, repo, "success", **{"built": later, **case})
        assert _sweep(ops, later) == 0, case
        assert _state(ops, task).step == "checks"
    _checks(ops, repo, "failure", built=later)  # an unread or verdict-only failure is no red check of the head
    assert _sweep(ops, later) == 0
    assert _state(ops, task).step == "checks"
    _checks(ops, repo, "success", built=now + timedelta(minutes=15))
    assert _sweep(ops, now + timedelta(minutes=15)) == 1
    closing = _state(ops, task).order
    assert closing is not None
    assert (closing.kind, closing.comments) == ("closing", (None, None) if records else (501, 502))
    _post(ops, str(closing.id), session)
    assert _sweep(ops, now + timedelta(minutes=20)) == 0
    assert _state(ops, task).step == "done"
    rows = audit_rows(ops.desk, "task.mode_driver")
    steps = [(row[0], row[3]["step"]) for row in rows if "reason" not in row[3]]  # a reason is a row of its own
    hub = [step for actor, step in steps if actor == "hub"]
    waited = ["checks"] if records else []  # Review 2 waited for the light checks
    assert hub == ["observe", "review_1", *waited, "review_2", "checks", "closing", "done"]
    assert [step for actor, step in steps if actor == "device"] == ["review_1", "review_2", "closing"]  # delivered


@contextmanager
def _comments(ops: Ops) -> Iterator[None]:
    """The hub of the test with the switch `records_decide` off: the review comments decide, as before the one
    activation (docs/platform/pull-request-records.md); the test hub's own state is on."""
    state = ops.hub.app.state
    original = state.hub
    every = original.config.features
    switches = features.Switches(every.environment, every.on - {features.RECORDS_DECIDE})
    state.hub = dataclasses.replace(original, config=dataclasses.replace(original.config, features=switches))
    try:
        yield
    finally:
        state.hub = original


@pytest.fixture
def comments_decide(ops: Ops) -> Iterator[None]:
    """The whole test with the switch `records_decide` off (`_comments`)."""
    with _comments(ops):
        yield


def _first_job(ops: Ops) -> tuple[str, str, str, datetime, dict[str, Any]]:
    """A task in the mode whose head got its first job, `review_1`: task, session, repository, time and the job."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "working")
    assert _sweep(ops, now) == 0
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    [job] = _jobs(ops)
    return task, session, repo, now, job


@pytest.mark.usefixtures("comments_decide")
def test_with_records_off_the_jobs_ask_for_review_comments_as_before(ops: Ops) -> None:
    """`records_decide` off: the review job asks for the A38 review comment, Review 2 names the label `ci`, and the head
    closes as before."""
    task, session, repo, now, job = _first_job(ops)
    order = cast(machine.Order, _state(ops, task).order)
    assert (order.kind, order.records) == ("review_1", False)
    assert '"a38_review": true' in job["text"]
    assert texts.RECORD_LOOP[-1] not in job["text"]
    assert "review.verdict rejected" not in job["text"]
    _post(ops, job["id"], session)
    _turn(ops, session)
    _reviewed_and_closed(ops, task, session, repo, now)


def test_with_records_on_the_jobs_ask_for_the_review_record(ops: Ops) -> None:
    """`records_decide` on (the test hub's state, docs/platform/pull-request-records.md, "When the comments end"): the
    review job asks for the record of `review.verdict` and for no comment, Review 2 names no label, and the head closes
    on its reviews and checks as before."""
    task, session, repo, now, job = _first_job(ops)
    order = cast(machine.Order, _state(ops, task).order)
    assert (order.kind, order.records) == ("review_1", True)
    assert texts.RECORD_PART.format(run=1) in job["text"]
    assert texts.RECORD_LOOP[-1] in job["text"]
    assert '"a38_review": true' not in job["text"]
    assert "github.comment" not in job["text"]
    _post(ops, job["id"], session)
    _turn(ops, session)
    _reviewed_and_closed(ops, task, session, repo, now)


@pytest.mark.parametrize("given", [False, True], ids=["not delivered", "offered again"])
@pytest.mark.parametrize("run", [1, 2])
def test_a_review_job_from_before_the_records_decide_is_never_handed_again(ops: Ops, run: int, given: bool) -> None:
    """Review 2 of #3194: a job ordered while the review comments decided is not listed any more once the records
    decide, also before the next pass, and is not offered again after its session ended. The next pass orders from the
    records: Review 1, since the head has no record of it, although a comment had allowed Review 2."""
    with _comments(ops):
        task, session, repo, now, job = _first_job(ops)
        if run == 2:
            _post(ops, job["id"], session)
            _turn(ops, session)
            _review(ops, repo, 1, "no_defect", comment=501, at=now)
            assert _sweep(ops, now + timedelta(minutes=5)) == 1
            [job] = _jobs(ops)
        if given:
            _post(ops, job["id"], session)
    kept = cast(machine.Order, _state(ops, task).order)
    assert (str(kept.id), kept.kind, kept.records) == (job["id"], f"review_{run}", False)
    assert _jobs(ops) == []
    later = now + timedelta(minutes=6)
    if given:
        _ended(ops, session, "stopped", later)
        later += openpulls.GUARD_AFTER + timedelta(seconds=1)
    _sweep(ops, later)
    order = cast(machine.Order, _state(ops, task).order)
    assert order.id != kept.id
    assert (order.kind, order.records, order.reoffered, order.delivered_at) == ("review_1", True, 0, None)
    if given:
        assert str(order.woken) == _main_sessions(ops, task)[1][0]  # a new session is started for the new job
        return
    [listed] = _jobs(ops)
    assert listed["id"] == str(order.id)
    assert texts.RECORD_PART.format(run=1) in listed["text"]


def test_a_review_run_whose_subagent_ended_without_a_result_is_ordered_again(ops: Ops) -> None:
    """Test (a) of 2026-12-23, gaps 3 and 9, on the hub's own facts (`store.helpers_of`): while the review subagent of
    the delivered `review_1` job runs, nothing changes; once its turn ended without an answer and the task was quiet for
    `REVIEW_IDLE`, the hub orders the run once more."""
    task, session, _repo, now, job = _first_job(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    helper = _helper(ops, session, now)
    assert _sweep(ops, now + machine.REVIEW_IDLE * 2) == 0  # the subagent runs: the review is waited for
    _ended(ops, helper, "idle", now + machine.REVIEW_IDLE * 2)  # its turn ended without an answer (the quota)
    assert _sweep(ops, now + machine.REVIEW_IDLE * 3) == 0  # not quiet for `REVIEW_IDLE` yet
    assert _sweep(ops, now + machine.REVIEW_IDLE * 3 + timedelta(seconds=2)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.tries) == ("review_1", "review_1", 2)
    assert str(state.order.id) != job["id"]


def test_a_review_run_with_an_operation_that_has_not_ended_is_not_ordered_again(ops: Ops) -> None:
    """Review 2 of DFXswiss/agent#2414 (`store.operating`): a review subagent whose turn ended while an operation of the
    task is still pending - a `test.run` of the review, longer than `REVIEW_IDLE` - is not ended; once the
    operation ended, the quiet task's run is ordered again."""
    task, session, _repo, now, job = _first_job(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    helper = _helper(ops, session, now)
    _ended(ops, helper, "idle", now + timedelta(minutes=1))
    operation = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'test.run', 'executing', %s"
        " FROM hub.session WHERE id = %s",
        operation,
        now,
        session,  # an operation of the task (`store.operating` reads the task, not the session)
    )
    assert _sweep(ops, now + machine.REVIEW_IDLE * 3) == 0  # the run's test run has not ended
    ops.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", now, operation)
    assert _sweep(ops, now + machine.REVIEW_IDLE * 3) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.tries) == ("review_1", 2)


def test_a_running_check_run_of_the_head_is_no_missing_head(ops: Ops) -> None:
    """On the hub's own facts (`store.checking`): while a check run of the head works - a run whose result the session
    pushes - the fix job does not end in `no_push`; a pending commit status is no such run."""
    task, session, repo, now, job = _first_job(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    _review(ops, repo, 1, "defects", comment=None, at=now, record=(task, session))
    assert _sweep(ops, now) == 1
    fixing = cast(machine.Order, _state(ops, task).order)
    assert fixing.kind == "fix_review"
    _post(ops, str(fixing.id), session)
    _turn(ops, session)
    for number, (kind, status) in enumerate((("check_run", "in_progress"), ("status", "pending")), start=1):
        ops.desk.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, github_id,"
            " started_at, read_at) VALUES (%s, %s, %s, %s, %s, 'Baselines', 'update', %s, %s, now(), now())",
            str(uuid7()),
            ops.desk.org,
            repo,
            HEAD,
            kind,
            status,
            number,
        )
    late = now + machine.FIX_WAIT + timedelta(minutes=30)
    assert _sweep(ops, late) == 0
    state = _state(ops, task)
    assert (state.step, cast(machine.Order, state.order).id, state.wait_reason) == (
        "fixing",
        fixing.id,
        "checks_pending",
    )
    ops.desk.execute(
        "UPDATE hub.core_check SET status = 'completed', conclusion = 'success', completed_at = %s"
        " WHERE repo_id = %s AND kind = 'check_run'",
        late,
        repo,
    )
    assert _sweep(ops, late + DELIVERY_BOUND) == 0  # the session's time to push the result
    assert _sweep(ops, late + DELIVERY_BOUND + timedelta(minutes=1)) == 1
    stuck = cast(machine.Order, _state(ops, task).order)
    assert (stuck.kind, stuck.reason) == ("ask", "no_push")


@pytest.mark.parametrize(
    ("name", "status", "checking"),
    [
        ("agent/ci", "queued", False),  # it may wait for the very review the machine would hold back for it
        ("agent/ci", "in_progress", True),
        ("agent/ci", "completed", False),
        ("test", "queued", True),
    ],
)
def test_a_queued_check_of_the_ci_controller_is_no_work_that_goes_on(
    ops: Ops, name: str, status: str, checking: bool
) -> None:
    _task, _session, repo, now, _job = _first_job(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', %s, %s, 1, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        HEAD,
        name,
        status,
        now,
    )
    with transaction(ops.hub.pool) as connection:
        assert store.checking(connection, UUID(str(repo)), HEAD)["checking"] is checking


def test_with_records_deciding_the_closing_record_alone_closes_review_rows_of_records(ops: Ops) -> None:
    """`records_decide` and `pull_records_closing` on (the test hub's state): the review rows of the head come from
    review records and name no comment (`comment_id` NULL); the closing job names no closing comment and no comment
    `None`, the hub records no closing comment, and it stores its closing record of the head.

    The whole accepting path of the kind `closing`: the sweep's facts (`store.facts`, `records_decide` of
    `kinds.decides`), the machine's recorded closing (`machine._checks`), the insert in the transaction that keeps the
    job (`store._closing_records`, `hub_records.closing`, `INSERT_BY_NAME`), the job's text (`texts.RECORDED_CLOSING`),
    once per head (`pull_record_closing_once`: a later sweep adds none), and the page's reads: the records of the pull
    request (`GET .../records`, `records_of_pull`) and the records of its head (`pull_extension`, `head_records`)."""
    task, session, repo, now, job = _first_job(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _checks(ops, repo, "success", built=now + timedelta(minutes=5))
    assert _sweep(ops, now + timedelta(minutes=5)) == 1
    review2 = cast(machine.Order, _state(ops, task).order)
    assert (review2.kind, review2.comments, review2.records) == ("review_2", (None,), True)
    assert "None" not in texts.text(review2, REPO, NUMBER)
    _post(ops, str(review2.id), session)
    _turn(ops, session)
    _review(ops, repo, 2, "no_defect", comment=None, at=now, record=(task, session))
    _set(ops, repo, ci="success", labels=["ci"])
    _checks(ops, repo, "success", built=now + timedelta(minutes=15))
    assert _sweep(ops, now + timedelta(minutes=15)) == 1
    state = _state(ops, task)
    closing = cast(machine.Order, state.order)
    assert (closing.kind, closing.recorded, closing.hub, closing.comments) == ("closing", True, False, (None, None))
    assert state.write_of(machine.CLOSING_COMMENT) is None
    text = texts.text(closing, REPO, NUMBER)
    assert texts.RECORDED_CLOSING in text
    assert "Finished at head" not in text
    assert "None" not in text
    found = ops.desk.rows("SELECT head_sha, codes FROM hub.pull_record WHERE kind = 'closing'")
    assert found == [(HEAD, ["finished"])]
    _sweep(ops, now + timedelta(minutes=15))  # the same closing job of the head: no second record
    assert len(ops.desk.rows("SELECT id FROM hub.pull_record WHERE kind = 'closing'")) == 1
    # the page's reads through the Agent API (`PullRecords.tsx`): the history of the pull request and its head
    response = ops.scene.writer.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/records")
    assert response.status_code == 200, response.text
    shown = [item for item in response.json()["records"] if item["kind"] == "closing"]
    expected = {"head_sha": HEAD, "codes": ["finished"], "login": None, "session_id": None, "task_id": task}
    assert [{key: item[key] for key in expected} for item in shown] == [expected]
    with ops.hub.pool.connection() as connection:
        head = record_store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, NUMBER, head=HEAD)["head_records"]
    assert [item["id"] for item in head if item["kind"] == "closing"] == [shown[0]["id"]]


def _ended(ops: Ops, session: str, state: str, at: datetime) -> None:
    """The session moves to `state` at `at`: its row and a transition of that time, the newest one the wake reads (as
    the guard of ADR-1517 reads it)."""
    _session(ops, session, state)
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        state,
        at,
        at,
        session,
    )


def _main_sessions(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    """The task's main sessions, oldest first: ID, state and the reason of the first transition."""
    found = ops.desk.rows(
        "SELECT s.id::text, s.state, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
        " AND t.seq = 1) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at, s.id",
        task,
    )
    return cast(list[tuple[Any, ...]], found)


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_an_unconfirmed_job_is_audited_offered_again_and_wakes_an_ended_task(
    ops: Ops, published: MemoryPublisher
) -> None:
    """The second live test of the mode (2026-12-21): a device handed the job and went away without reporting it, and
    the driver waited silently. Every new job is audited with its kind and head; after `DELIVERY_BOUND` the job is
    audited `undelivered` once and told again; once the task's newest main session ended, the hub starts one main
    session for the job (ADR-1517's start), which takes it."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == "review_1"
    jobs_audited = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert jobs_audited[-1] == {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": HEAD}
    assert _sweep(ops, now + DELIVERY_BOUND) == 0  # within the wait: nothing
    later = now + DELIVERY_BOUND + timedelta(seconds=1)
    published.clear()
    assert _sweep(ops, later) == 1  # overdue: told again
    assert _hinted(published) == [str(ops.device.id)]
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.id, state.order.overdue, state.order.woken) == (order.id, True, None)
    assert _sweep(ops, later + timedelta(minutes=1)) == 0  # once
    undelivered = {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": HEAD, "reason": "undelivered"}
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-1] == undelivered
    _session(ops, session, "stopping")
    assert _sweep(ops, later + timedelta(minutes=2)) == 0  # not ended yet: no start
    assert len(_main_sessions(ops, task)) == 1
    ended = later + timedelta(minutes=3)
    _ended(ops, session, "stopped", ended)
    # within ADR-1517's window: the platform's own restarts and the person first
    assert _sweep(ops, ended + openpulls.GUARD_AFTER - timedelta(seconds=1)) == 0
    assert len(_main_sessions(ops, task)) == 1
    later = ended + openpulls.GUARD_AFTER + timedelta(seconds=1)
    _sweep(ops, later)
    sessions = _main_sessions(ops, task)
    assert sessions[0][0] == session
    assert len(sessions) == 2
    assert sessions[1][2] == "platform_open_pull"
    woken = _state(ops, task).order
    assert woken is not None
    assert (woken.id, str(woken.woken)) == (order.id, sessions[1][0])
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-1] == {**undelivered, "reason": "session_ended"}
    _woken_takes_the_job(ops, task, repo, order, woken=sessions[1][0], later=later)


def _woken_takes_the_job(ops: Ops, task: str, repo: str, order: machine.Order, *, woken: str, later: datetime) -> None:
    """No second start within `machine.start_wait`; the started session `woken` takes the same job, and its result
    counts as the delivery."""
    _ended(ops, woken, "stopped", later)
    _sweep(ops, later + openpulls.GUARD_AFTER * 2)
    assert len(_main_sessions(ops, task)) == 2  # the next start comes 30 minutes after its end (ADR-3370)
    _session(ops, woken, "idle")
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", str(ops.device.id), woken)
    [job] = _jobs(ops)  # the started session takes the same job
    assert (job["id"], job["session_id"]) == (str(order.id), woken)
    _review(ops, repo, 1, "no_defect", comment=601, at=later)
    assert _sweep(ops, later + openpulls.GUARD_AFTER * 3) == 1  # its result counts as the delivery
    assert _state(ops, task).order.kind == "review_2"  # type: ignore[union-attr]
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-1] == {"mode": "coordinator", "step": "review_2", "job": "review_2", "head": HEAD}


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_an_unconfirmed_job_whose_result_is_there_is_no_undelivered_job(ops: Ops) -> None:
    """A review comment of the job's run posted after the job counts as its delivery: no `undelivered` row, the next
    job follows with its own row."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    _review(ops, repo, 1, "no_defect", comment=701, at=now + timedelta(minutes=5))
    assert _sweep(ops, now + DELIVERY_BOUND + timedelta(seconds=1)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.order.overdue) == ("review_2", False)
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert [row.get("reason") for row in hub] == [None, None]
    assert hub[-1] == {"mode": "coordinator", "step": "review_2", "job": "review_2", "head": HEAD}


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_a_session_that_ended_after_its_delivered_job_gets_the_next_job_started(ops: Ops) -> None:
    """Review 1 of #1899: a session that ended after its job was delivered ends no turn any more; once it ended at least
    `GUARD_AFTER` ago, the machine orders the head's next job and the wake starts a session for it."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    first = _state(ops, task).order
    assert first is not None
    _post(ops, str(first.id), session)
    _review(ops, repo, 1, "no_defect", comment=801, at=now + timedelta(minutes=1))
    _ended(ops, session, "stopped", now + timedelta(minutes=2))
    inside = now + timedelta(minutes=2) + openpulls.GUARD_AFTER - timedelta(seconds=1)
    assert _sweep(ops, inside) == 0  # within the window: nothing decided, nothing started
    kept = _state(ops, task)
    assert kept.order is not None
    assert (kept.step, kept.order.id) == ("review_1", first.id)  # still the delivered job, no new one
    assert len(_main_sessions(ops, task)) == 1
    _sweep(ops, inside + timedelta(seconds=2))
    state = _state(ops, task)
    assert state.order is not None
    assert state.order.kind == "review_2"
    sessions = _main_sessions(ops, task)
    assert len(sessions) == 2
    assert str(state.order.woken) == sessions[1][0]
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    review2 = {"mode": "coordinator", "step": "review_2", "job": "review_2", "head": HEAD}
    assert hub[-2:] == [review2, {**review2, "reason": "session_ended"}]


def test_a_task_without_a_main_session_gets_its_job_and_one_start(ops: Ops) -> None:
    """A task with the mode on and no main session (`store.gone`): the head's job is ordered at once and one main
    session is started for it; a second pass starts no second one."""
    now = _now(ops)
    task, session = _on(ops)
    other, _other_session = ops.session()
    ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", other, session)  # the task has no session
    _pull(ops, task)
    _sweep(ops, now)
    state = _state(ops, task)
    assert state.order is not None
    assert state.order.kind == "review_1"
    [started] = _main_sessions(ops, task)
    assert started[2] == "platform_open_pull"
    assert str(state.order.woken) == started[0]
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    review1 = {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": HEAD}
    assert hub[-2:] == [review1, {**review1, "reason": "session_ended"}]
    _sweep(ops, now + timedelta(minutes=1))
    assert len(_main_sessions(ops, task)) == 1  # one start per job


def test_the_wake_leaves_a_held_or_closed_task(ops: Ops) -> None:
    """The wake only tries the task's prompt lock and row: while another transaction holds one, nothing starts and the
    next pass tries again; a task that closed meanwhile is never started."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    _ended(ops, session, "stopped", now)
    later = now + openpulls.GUARD_AFTER + timedelta(minutes=1)
    with transaction(ops.hub.pool) as other:  # a person's follow-up being written holds the prompt lock
        other.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, task))
        _sweep(ops, later)
    assert len(_main_sessions(ops, task)) == 1
    with transaction(ops.hub.pool) as other:  # another writer holds the task row
        other.execute("SELECT 1 FROM hub.task WHERE id = %s FOR NO KEY UPDATE", (task,))
        _sweep(ops, later)
    assert len(_main_sessions(ops, task)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert state.order.woken is None
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    with transaction(ops.hub.pool) as connection:
        row = lock_task(connection, task)
        assert row is not None
        online = ops.hub.app.state.hub.config.device_online_seconds
        started: dict[str, Any] = {"wait": timedelta(), "online_seconds": online, "effects": Effects(), "leads": False}
        kept = store.wake(connection, row, state, later, **started)
    assert kept == state  # a closed task: nothing starts
    assert len(_main_sessions(ops, task)) == 1
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert all(row.get("reason") != "session_ended" for row in hub)


def test_the_wake_reads_the_session_again_under_its_locks(ops: Ops) -> None:
    """A main session a person's prompt started after the sweep read the facts (the facts saw the old one gone): the
    wake reads the newest main session again under the task's locks and starts no second one beside it."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    _ended(ops, session, "stopped", now)
    later = now + openpulls.GUARD_AFTER + timedelta(minutes=1)
    state = _state(ops, task)
    assert state.order is not None
    newer = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, %s, 0, 'requested', %s FROM hub.task t WHERE t.id = %s",
        newer,
        str(ops.device.id),
        later,
        task,
    )
    with transaction(ops.hub.pool) as connection:
        row = lock_task(connection, task)
        assert row is not None
        online = ops.hub.app.state.hub.config.device_online_seconds
        started: dict[str, Any] = {"wait": timedelta(), "online_seconds": online, "effects": Effects(), "leads": False}
        kept = store.wake(connection, row, state, later, **started)
    assert kept == state  # the person's session is the newest: nothing starts
    assert [found[0] for found in _main_sessions(ops, task)] == [session, newer]


def test_a_new_head_that_restarts_review_1_audits_its_new_job(ops: Ops) -> None:
    """Gap 2 of the second live test: a new head that goes from `review_1` to `review_1` in one decision is audited
    with the new job's head, although the step stays the same."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    first = _state(ops, task).order
    assert first is not None
    _post(ops, str(first.id), session)
    _turn(ops, session)  # the session took the job; a delivered job without its `working` holds (#2055)
    other = "d" * 40
    _set(ops, repo, head_sha=other)
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-2:] == [
        {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": HEAD},
        {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": other},
    ]


def test_a_head_without_change_gets_no_job_until_the_first_change(ops: Ops) -> None:
    """ADR-1417 addendum of 2026-12-22: the reader's count of changed files of 0 for exactly the head (the signed empty
    start commit of a new draft) gives no job and audits `no_change_yet` once; a count of another head is unknown; the
    first head with a change gets `review_1`."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, changed_files=0)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 0
    state = _state(ops, task)
    assert (state.step, state.wait_reason, state.order) == ("observe", "no_change_yet", None)
    assert _sweep(ops, now + timedelta(minutes=1)) == 0
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-2:] == [
        {"mode": "coordinator", "step": "observe"},
        {"mode": "coordinator", "step": "observe", "reason": "no_change_yet"},
    ]
    other = "d" * 40
    _set(ops, repo, head_sha=other, changed_files=0, changed_files_head=HEAD)  # the hand-off moved the head first
    assert _sweep(ops, now + timedelta(minutes=2)) == 0
    assert (_state(ops, task).head, _state(ops, task).order) == (other, None)  # not counted yet: a while, no job
    _set(ops, repo, changed_files=3, changed_files_head=other)  # the reader's read of the pushed change
    assert _sweep(ops, now + timedelta(minutes=3)) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", other)


def _another(ops: Ops, task: str, repo: str, number: int, head: str) -> None:
    """A further pull request `number` of the task in the repository `repo` of `_tied`, linked by its title, read with
    a change and clean for its head as `_pull`."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_current, created_at, updated_at, class, counted, merge_ready,"
        " release, read_at, written_by, changed_files, changed_files_head) VALUES (%s, %s, %s, %s, 'Invented change',"
        " 'dev-one', true, 'open', 'develop', 'feature', %s, 'clean', %s, true, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile', 1, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        head,
        head,
        head,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        task,
    )


def _driver(ops: Ops, task: str) -> dict[str, Any]:
    [(value,)] = ops.desk.rows(
        "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator'", task
    )
    return cast(dict[str, Any], value)


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_every_open_pull_request_of_a_task_is_driven(ops: Ops) -> None:
    """The addendum "Every open pull request" (this task's own run: #1899 got no closing job once #1944 was opened):
    an older open pull request of the task keeps its own state under `others` and gets its own jobs, which the device
    lists and reports delivered; when a newer one becomes the task's, the older one's state moves there; one whose link
    is gone drops out, a closed one stays kept as `closed`."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)  # pull request NUMBER is the task's
    _session(ops, session, "idle")
    _sweep(ops, now)
    first = _state(ops, task)
    assert first.order is not None
    assert (first.number, first.order.kind) == (NUMBER, "review_1")
    _post(ops, str(first.order.id), session)
    _turn(ops, session)  # its turn ended: the task's next job may follow (Review 1 of #2055)
    # the older pull request has counted 8 rounds: they stay its own (Review 1 of #1958)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{rounds}', '8') WHERE task_id = %s", task
    )
    newer, newer_head = NUMBER + 1, "e" * 40
    second = str(uuid7())  # a second listed repository, which the test unlists later
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-second', now(), 'ok', 60, false)",
        second,
        ops.desk.org,
    )
    _another(ops, task, second, newer, newer_head)  # a newer pull request becomes the task's
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    driver = _driver(ops, task)
    kept = machine.State.of(driver[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (kept.number, kept.step, kept.rounds) == (NUMBER, "review_1", 8)
    assert kept.order is not None
    assert kept.order.id == first.order.id  # the older one goes on from where it stood
    assert kept.order.delivered_at is not None
    newest = _state(ops, task)
    assert newest.order is not None
    assert (newest.number, newest.order.kind, newest.order.head) == (newer, "review_1", newer_head)
    assert newest.rounds == 0  # its own rounds, not those of the pull request before
    [job] = _jobs(ops)  # the newest one's job; the older one's job was delivered before
    assert job["id"] == str(newest.order.id)
    _post(ops, job["id"], session)
    _turn(ops, session)
    # the older pull request NUMBER: Review 1 clean, a Review 2 record with defects
    _review(ops, repo, 1, "no_defect", comment=950, at=now + timedelta(minutes=2))
    _review(ops, repo, 2, "defects", comment=951, at=now + timedelta(minutes=2))
    assert _sweep(ops, now + timedelta(minutes=3)) == 1  # the older one gets its fix job while the newer one waits
    kept = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert kept.order is not None
    assert (kept.order.kind, kept.order.comment_id) == ("fix_review", 951)
    [job] = _jobs(ops)
    assert job["id"] == str(kept.order.id)
    assert f"#{NUMBER}" in job["text"]
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}
    assert machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)]).order.delivered_at  # type: ignore[union-attr]
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert {"mode": "coordinator", "step": "fixing", "job": "fix_review", "head": HEAD, "number": NUMBER} in hub
    device = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "device"]
    assert device[-1] == {"mode": "coordinator", "step": "fixing", "number": NUMBER}
    _restored_and_kept_closed(ops, task, session, repo, second=second, newer=newer, now=now)


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_the_pull_request_before_keeps_its_state_and_gets_its_job_beside_the_newer_one(ops: Ops) -> None:
    """Review 2 of #2144 at 4c2e688 (R2-2): a newer pull request becomes the task's while the one before gets a new job
    in the same pass (Review 1 found defects): the one before keeps its state under `others` - its step and its
    rounds - and gets its fix job beside the newer one's first job, both in one prompt (ADR-3486)."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    first = _state(ops, task)
    assert first.order is not None
    _post(ops, str(first.order.id), session)
    _turn(ops, session)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{rounds}', '3') WHERE task_id = %s", task
    )
    _review(ops, repo, 1, "defects", comment=960, at=now + timedelta(minutes=1))
    newer = NUMBER + 1
    _another(ops, task, repo, newer, "e" * 40)
    _sweep(ops, now + timedelta(minutes=2))
    newest = _state(ops, task)
    assert newest.order is not None
    assert (newest.number, newest.order.kind) == (newer, "review_1")
    fixing = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert fixing.order is not None
    assert (fixing.order.kind, fixing.order.comment_id, fixing.rounds) == ("fix_review", 960, 4)
    [job] = _jobs(ops)
    assert job["covers"] == [str(newest.order.id), str(fixing.order.id)]


def _restored_and_kept_closed(
    ops: Ops, task: str, session: str, repo: str, *, second: str, newer: int, now: datetime
) -> None:
    """`store.delivered` of a job delivered before and of no job of the task; the older pull request becoming the
    task's newest again from its own state, the newer one dropped once its repository is unlisted (no pull request of
    the task any more); a newer one after it, and the older one kept as `closed` once closed."""
    fixing = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert fixing.order is not None
    with transaction(ops.hub.pool) as connection:
        hand = (UUID(task), [fixing.order.id], UUID(session), now)
        assert not store.delivered(connection, *hand, device=UUID(str(ops.device.id)))  # delivered before
        nothing = (UUID(task), [UUID(int=5)], UUID(session), now)
        assert not store.delivered(connection, *nothing, device=UUID(str(ops.device.id)))  # no job of the task
    # the newer pull request is no longer the task's: the older one becomes its newest again, from its own state
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", second)
    _sweep(ops, now + timedelta(minutes=4))
    restored = _state(ops, task)
    assert restored.order is not None
    assert (restored.number, restored.order.id, restored.rounds) == (NUMBER, fixing.order.id, fixing.rounds)
    assert store.OTHERS not in _driver(ops, task)  # the newer one is not the task's any more: not kept
    _another(ops, task, repo, newer + 1, "f" * 40)
    _sweep(ops, now + timedelta(minutes=5))
    assert store.key_of(REPO, NUMBER) in _driver(ops, task)[store.OTHERS]
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s AND number = %s", repo, NUMBER)
    _sweep(ops, now + timedelta(minutes=6))
    closed = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (closed.step, closed.order) == ("closed", None)  # closed: decided `closed`, its state kept


def _second_repo(ops: Ops) -> str:
    """A second listed repository of the hub's state, read by its reader."""
    second = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-other', now(), 'ok', 60, false)",
        second,
        ops.desk.org,
    )
    return second


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_an_older_pull_request_seen_first_gets_no_second_closing_and_its_own_wait(ops: Ops) -> None:
    """Review 1 of #1958: an older open pull request the driver sees for the first time (the rollout, or a link that
    comes later) gets no closing job for its head (its closing step may have run, as on #1899); the wait of each pull
    request names its own read reason; a newer pull request after a closed one keeps no state of the closed one."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)  # the older pull request NUMBER: both reviews clean, checks green
    _review(ops, repo, 1, "no_defect", comment=960, at=now)
    _review(ops, repo, 2, "no_defect", comment=961, at=now)
    _checks(ops, repo, "success", built=now)
    second = _second_repo(ops)
    _another(ops, task, second, NUMBER + 5, "e" * 40)  # the newest pull request, in another repository
    _session(ops, session, "idle")
    _sweep(ops, now)
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (older.step, older.order, older.closed_head) == ("done", None, True)  # no second closing job
    newest = _state(ops, task)
    assert newest.order is not None
    assert (newest.number, newest.order.kind) == (NUMBER + 5, "review_1")
    # the older one gets a new head: it is reviewed and closed as always; its wait names its own reason
    _set(ops, repo, head_sha="d" * 40)
    _review(ops, repo, 1, "no_defect", comment=962, at=now, head="d" * 40)
    _review(ops, repo, 2, "no_defect", comment=963, at=now, head="d" * 40)
    ops.desk.execute("UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL WHERE id = %s", repo)
    _post(ops, str(newest.order.id), session)
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=1))
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (older.step, older.wait_reason, older.wait_code) == ("checks", "read_failed", "not_configured")
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    checks = {"mode": "coordinator", "step": "checks", "number": NUMBER}
    assert {**checks, "reason": "read_failed", "read_code": "not_configured"} in hub  # its own, not the newest's
    # the newest one closes; a newer one after it keeps no state of the closed one
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", second)
    _sweep(ops, now + timedelta(minutes=2))
    assert _state(ops, task).step == "closed"
    _another(ops, task, second, NUMBER + 6, "f" * 40)
    _sweep(ops, now + timedelta(minutes=3))
    driver = _driver(ops, task)
    # the closed one is kept as it closed, never decided as the newer one's state
    assert set(driver[store.OTHERS]) == {
        store.key_of(REPO, NUMBER),
        store.key_of("invented-org/invented-other", NUMBER + 5),
    }
    assert (
        machine.State.of(driver[store.OTHERS][store.key_of("invented-org/invented-other", NUMBER + 5)]).step == "closed"
    )
    assert (driver["number"], driver["step"]) == (NUMBER + 6, "review_1")


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_an_older_pull_request_seen_first_without_clean_reviews_gets_its_closing_job(ops: Ops) -> None:
    """Review 1 of #1958 (round 3): an older open pull request seen first while its session's turn runs is not kept and
    audits nothing, so the next pass sees it first again; seen first with a review missing it gets its review job and,
    once both reviews are clean and its checks green, its closing job - its closing step cannot have run before. It
    is never carried over nor scoped: only the task's newest pull request is (`store._facts_of`, `own`)."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)  # the older pull request NUMBER: no review yet
    second = _second_repo(ops)
    _another(ops, task, second, NUMBER + 5, "e" * 40)  # the newest pull request
    _session(ops, session, "working")
    _sweep(ops, now)
    assert store.OTHERS not in (_driver(ops, task) or {})  # seen first while the turn runs: not kept
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert not [row for row in hub if row.get("number") == NUMBER]
    _session(ops, session, "idle")
    _sweep(ops, now + timedelta(minutes=1))
    first = _state(ops, task).order  # each has its first job in the same pass (ADR-3486)
    assert first is not None
    assert first.kind == "review_1"
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert older.order is not None
    assert (older.step, older.order.kind, older.closed_head) == ("review_1", "review_1", False)
    _post(ops, str(first.id), session, covers=[str(first.id), str(older.order.id)])
    _turn(ops, session)  # the session works the jobs and its turn ends
    _review(ops, repo, 1, "no_defect", comment=970, at=now + timedelta(minutes=2))
    _review(ops, repo, 2, "no_defect", comment=971, at=now + timedelta(minutes=2))
    _checks(ops, repo, "success", built=now + timedelta(minutes=2))
    _sweep(ops, now + timedelta(minutes=3))
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert older.order is not None
    assert older.order.kind == "closing"  # its closing job, which the first decision suppressed for no head
    # never carried over nor scoped: the facts of another open pull request name no judgement to wait for
    switches = features.Switches(
        "local", frozenset({features.COORDINATOR_REVIEW_CARRY, features.COORDINATOR_REVIEW1_SCOPE})
    )
    with transaction(ops.hub.pool) as connection:
        newest = cast(tuple[machine.Facts, Any], store.facts(connection, UUID(task), switches, now))[0]
        newest_key = store.key_of(newest.repo, newest.number)
        [read] = store.others(connection, UUID(task), switches, now, newest_key).values()
        found = read()[0]
    # what a kept state holds still counts (`carry_on`, `scope_on`); no new judgement is waited for
    assert (found.number, found.carry_on, found.scope_on, found.carriable, found.scopable) == (
        NUMBER,
        True,
        True,
        frozenset(),
        False,
    )
    assert newest.carry_on  # the newest one is
    assert newest.scope_on


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
@pytest.mark.parametrize("days", [6, 8], ids=["whole state kept", "marker kept"])
def test_a_reopened_older_pull_request_starts_over_however_long_it_was_closed(ops: Ops, days: int) -> None:
    """One closed for longer than `store.CLOSED_KEPT` and reopened with both reviews clean and its checks green gets its
    closing job like one closed for less, never `done` as one seen for the first time (`store.first_seen`)."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)  # the older pull request NUMBER
    _review(ops, repo, 1, "no_defect", comment=980, at=now)
    _review(ops, repo, 2, "no_defect", comment=981, at=now)
    _checks(ops, repo, "success", built=now)
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest pull request
    _session(ops, session, "idle")
    key = store.key_of(REPO, NUMBER)
    since = store.in_ms(now - timedelta(days=days))
    ended = machine.State(step="closed", repo=REPO, number=NUMBER, head=HEAD, since=since, closed_head=True)
    driver = {**machine.State().json(now), store.OTHERS: {key: ended.json(now)}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(driver), task)
    _set(ops, repo, state="closed")
    _sweep(ops, now)
    assert machine.State.of(_driver(ops, task)[store.OTHERS][key]).step == "closed"
    _set(ops, repo, state="open")
    _sweep(ops, now + timedelta(minutes=1))
    older = machine.State.of(_driver(ops, task)[store.OTHERS][key])
    first, closing = _state(ops, task).order, older.order
    assert first is not None
    assert closing is not None
    assert (closing.kind, older.closed_head) == ("closing", True)  # the head is closed with the order of its job
    _post(ops, str(first.id), session, covers=[str(first.id), str(closing.id)])
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=3))
    older = machine.State.of(_driver(ops, task)[store.OTHERS][key])
    assert older.order is not None
    assert (older.step, older.order.id, older.closed_head) == ("done", closing.id, True)  # no second closing job


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
@pytest.mark.parametrize("read", [False, True], ids=["before its state is read", "after its state was read"])
def test_an_older_pull_request_reopened_during_a_step_keeps_its_state_for_the_next(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    """It is closed when the step reads the open pull requests and open again before or after the step reads the state
    of the kept ones (`store._states_of`). The next step gives it its closing job together with the closing record.
    Red before: after that read it got the job without the record, before it its state was dropped, so the next step saw
    it for the first time and ended it without a closing job."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest pull request
    _session(ops, session, "idle")
    _sweep(ops, now)
    key = store.key_of(REPO, NUMBER)
    first = cast(machine.Order, _state(ops, task).order)
    older = cast(machine.Order, machine.State.of(_driver(ops, task)[store.OTHERS][key]).order)
    _post(ops, str(first.id), session, covers=[str(first.id), str(older.id)])
    _turn(ops, session)
    _review(ops, repo, 1, "no_defect", comment=990, at=now + timedelta(minutes=2))
    _review(ops, repo, 2, "no_defect", comment=991, at=now + timedelta(minutes=2))
    _checks(ops, repo, "success", built=now + timedelta(minutes=2))
    kept = _driver(ops, task)[store.OTHERS][key]
    _set(ops, repo, state="closed")
    plain = store._states_of

    def reopened(*args: Any) -> dict[str, str]:
        found = plain(*args) if read else None
        _set(ops, repo, state="open")
        return plain(*args) if found is None else found

    def records() -> list[Any]:
        return cast(list[Any], ops.desk.rows("SELECT number, head_sha FROM hub.pull_record WHERE kind = 'closing'"))

    with monkeypatch.context() as patched:
        patched.setattr(store, "_states_of", reopened)
        _sweep(ops, now + timedelta(minutes=3))
    assert _driver(ops, task)[store.OTHERS][key] == kept
    assert records() == []
    _sweep(ops, now + timedelta(minutes=4))
    closing = machine.State.of(_driver(ops, task)[store.OTHERS][key]).order
    assert closing is not None
    assert closing.kind == "closing"
    assert records() == [(NUMBER, HEAD)]


def test_the_audit_comes_after_every_wake_and_a_closed_older_pull_request_is_decided(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1958 (rounds 4 and 5): the global audit lock stays behind every read (ADR-1191 section 3) - every
    pull request is read and decided first, then the pass's one wake (a start audits its session), then the rows: in a
    pass in which the newest pull request's job starts a session while an older one gets its own, no read of a pull
    request follows the start; in one in which the newest pull request audits its `closed` and an older one's job
    starts a session, the start comes before every row. A kept older pull request that is closed is decided `closed`,
    audited with its number, and stays kept, not read again."""
    now = _now(ops)
    task, session = _on(ops)
    other, _other_session = ops.session()
    ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", other, session)  # the task has no session
    repo = _pull(ops, task)  # the older pull request NUMBER
    second = _second_repo(ops)
    _another(ops, task, second, NUMBER + 5, "e" * 40)  # the newest one
    events: list[str] = []
    recorded_audit, recorded_start, recorded_facts = append_audits, openpulls.start_main, store._facts_of

    def audit(connection: Any, rows: Any) -> Any:
        events.extend(f"audit {row.detail['step']}" for row in rows)
        return recorded_audit(connection, rows)

    def start_main(*args: Any, **kwargs: Any) -> Any:
        events.append("start")
        return recorded_start(*args, **kwargs)

    def facts_of(*args: Any, **kwargs: Any) -> Any:
        events.append("read")
        return recorded_facts(*args, **kwargs)

    monkeypatch.setattr(store, "append_audits", audit)
    monkeypatch.setattr(openpulls, "start_main", start_main)
    monkeypatch.setattr(store, "_facts_of", facts_of)
    # the newest one's job starts the session after both reads, and the older one's job goes to the same session
    _sweep(ops, now)
    assert events == ["read", "read", "start", *["audit review_1"] * 3]
    [started] = _main_sessions(ops, task)
    _ended(ops, started[0], "stopped", now)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", second)  # the newest closes
    events.clear()
    at = now + timedelta(minutes=31)  # that start counted for the older one's job as well (`store._shared`)
    _sweep(ops, at)
    # the newest one's `closed` and the start for the older one's job, which no session took: both read first, the start
    # next, every row after it
    assert events == ["read", "read", "start", "audit closed", *["audit review_1"] * 2]
    assert _state(ops, task).step == "closed"
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    review1 = {"mode": "coordinator", "step": "review_1", "job": "review_1", "head": HEAD, "number": NUMBER}
    late = [{**review1, "reason": reason} for reason in ("undelivered", "session_ended")]
    assert hub[-3:] == [{"mode": "coordinator", "step": "closed"}, *late]
    # the older one closes: decided `closed` with its number, its state kept; a later pass reads it no more
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo)
    _sweep(ops, at + timedelta(minutes=1))
    kept = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (kept.step, kept.order) == ("closed", None)
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-1] == {"mode": "coordinator", "step": "closed", "number": NUMBER}
    events.clear()
    assert _sweep(ops, at + timedelta(minutes=2)) == 0
    assert "audit closed" not in events
    assert events.count("read") == 1  # the newest one's facts only: a kept `closed` one is not read again


def test_a_kept_pull_request_keeps_the_reviews_carried_to_its_head(ops: Ops) -> None:
    """Review 1 of #1958 (round 6): a pull request whose reviews the hub carried over (ADR-1468) and that is `done`
    keeps counting them once a newer pull request makes it a kept one - no review job for the same head - and its
    carried runs count for its merged head (`carry.covered`) also once it is closed, its state kept `closed`."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _checks(ops, repo, "success", built=now)
    _session(ops, session, "idle")
    carried = tuple(
        machine.Carry(run, "carried", "a" * 40, 300 + run, store.in_ms(now), "tree", "1" * 40) for run in (1, 2)
    )
    done = machine.State(
        step="done", repo=REPO, number=NUMBER, head=HEAD, since=store.in_ms(now), closed_head=True, carry=carried
    )
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(done.json(now)), task)
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # a newer pull request becomes the task's
    switches = features.Switches("local", frozenset({features.COORDINATOR_REVIEW_CARRY}))
    with transaction(ops.hub.pool) as connection:
        assert store.step(connection, UUID(task), now + timedelta(minutes=1), switches) is not None
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (older.step, older.order, older.carry) == ("done", None, carried)  # no review job for the same head
    with transaction(ops.hub.pool) as connection:
        assert carry.carried_runs(connection, UUID(repo), NUMBER) == frozenset({1, 2})
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s AND number = %s", repo, NUMBER)
    with transaction(ops.hub.pool) as connection:
        assert store.step(connection, UUID(task), now + timedelta(minutes=2), switches) is not None
        assert carry.covered(connection, (UUID(repo), NUMBER), "missing", "missing") == ("ok", "clean")
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert (older.step, older.head, older.carry) == ("closed", HEAD, carried)


def test_a_kept_state_of_the_newest_pull_request_beside_its_own_is_dropped(ops: Ops) -> None:
    """Review 1 of #1958 (round 5): a kept state under `others` of a pull request that is open but no other one of the
    pass - the task's newest, whose state is the driver state's own - drops without a decision and without a row."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    rows = len(audit_rows(ops.desk, "task.mode_driver"))
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || jsonb_build_object('others', jsonb_build_object("
        "%s::text, driver_state)) WHERE task_id = %s",
        store.key_of(REPO, NUMBER),
        task,
    )
    _sweep(ops, now + timedelta(minutes=1))
    assert store.OTHERS not in _driver(ops, task)
    assert len(audit_rows(ops.desk, "task.mode_driver")) == rows


def test_the_pull_requests_of_a_task_have_their_jobs_side_by_side(ops: Ops) -> None:
    """ADR-3486: two open pull requests of a task that both have a job to get hold it at once, and the device hands the
    session one prompt with both, so no second prompt ends the turn of the first; a later job of one of them waits for
    nothing of the other."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest one
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1  # one hint for the session's device
    newest = _state(ops, task)
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert newest.order is not None
    assert older.order is not None
    [job] = _jobs(ops)
    assert (job["id"], job["covers"]) == (str(newest.order.id), [str(newest.order.id), str(older.order.id)])
    assert job["text"].startswith(texts.SEVERAL_HEAD.format(count=2))
    assert job["text"].count("Platform job review_1 of the working mode coordinator for pull request ") == 2
    assert texts.PARALLEL not in job["text"]  # only while the hub leads (`test_parallel.py`)
    assert texts.MID_TURN not in job["text"]
    assert _post(ops, job["id"], session, covers=job["covers"]).json() == {"state": "delivered"}
    assert _jobs(ops) == []
    _turn(ops, session)
    _helper(ops, session, now)  # the review subagents run
    _set(ops, _repo_of(ops, NUMBER + 5), head_sha="d" * 40)  # the newest one gets a new head
    _sweep(ops, now + timedelta(minutes=1))
    renewed = _state(ops, task).order
    assert renewed is not None
    assert (renewed.kind, renewed.head) == ("review_1", "d" * 40)
    kept = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert kept.order is not None
    assert kept.order.id == older.order.id
    [job] = _jobs(ops)
    assert job["covers"] == [str(renewed.id)]


@pytest.mark.parametrize(
    ("case", "holds"),
    [("none", True), ("before", True), ("same_ms", True), ("after", False), ("bound", False), ("by_result", False)],
)
def test_a_delivered_job_holds_the_next_until_a_working_or_its_bound(ops: Ops, case: str, holds: bool) -> None:
    """Reviews 1 of #2055: a job delivered to a session holds the next job of its pull request until the hub received a
    `working` transition of that session after the delivery - the device reports the delivery before the session's
    `working` arrives - and at the latest until `DELIVERY_BOUND` after it: no `working` yet, only one before the
    delivery, one in the same millisecond (times compare at milliseconds) hold; one a millisecond later, the bound and a
    job counted delivered by its result (no session, `machine._unconfirmed`) do not. Through `store.step` and
    `store._ENTERED` against the database. It holds no job of another pull request (ADR-3486)."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest one
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200  # the newest one's alone
    order = _state(ops, task).order
    assert order is not None
    delivered = store.in_ms(cast(datetime, order.delivered_at))
    later = now + timedelta(minutes=1)
    if case in {"before", "same_ms", "after"}:
        offset = {"before": -timedelta(seconds=5), "same_ms": timedelta(microseconds=600)}
        _ended(ops, session, "working", delivered + offset.get(case, timedelta(milliseconds=1)))
        _session(ops, session, "idle")  # its turn ended: only the transition's time decides
    elif case == "bound":
        later = delivered + DELIVERY_BOUND
    elif case == "by_result":
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,session_id}', 'null')"
            " WHERE task_id = %s",
            task,
        )
    _set(ops, _repo_of(ops, NUMBER + 5), head_sha="d" * 40)
    _sweep(ops, later)
    after = _state(ops, task).order
    assert after is not None
    assert (after.id == order.id) == holds
    older = machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])
    assert older.order is not None
    assert str(older.order.id) in {covered for item in _jobs(ops) for covered in item["covers"]}


def test_a_closing_pull_request_s_delivered_job_is_not_cut_short(ops: Ops) -> None:
    """Review 1 of #2055 at 5bf1801: an older pull request whose job was delivered and which closes before the
    session's `working` arrived keeps its state - its closing job is not cut short - until the turn ran; the newest
    one's next job does not wait for it (ADR-3486)."""
    now = _now(ops)
    task, session = _on(ops)
    older_repo = _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest one
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["covers"][1], session).status_code == 200  # the older one's job alone
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", older_repo)
    _set(ops, _repo_of(ops, NUMBER + 5), head_sha="d" * 40)
    _sweep(ops, now + timedelta(minutes=1))

    def older() -> machine.State:
        return machine.State.of(_driver(ops, task)[store.OTHERS][store.key_of(REPO, NUMBER)])

    assert older().step == "review_1"
    renewed = _state(ops, task)
    assert renewed.order is not None
    assert (renewed.order.kind, renewed.order.head) == ("review_1", "d" * 40)
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=2))
    assert older().step == "closed"


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
@pytest.mark.parametrize("case", ["closed", "merged", "new_head", "unread", "result", "invalid", "draft"])
def test_a_decision_that_drops_or_replaces_a_delivered_job_waits(ops: Ops, case: str) -> None:
    """Reviews 1 of #2055 at 7dd5b13 and 4d57f92, one rule for every way `machine.decide` drops or replaces a job: the
    task's newest pull request holds a delivered job whose turn has not begun (no `working` after the delivery), and
    its next decision would drop that job - `closed` (closed, merged), a new head, no pull request the hub keeps (the
    start) - or replace it with a new job of its own - a Review 1 result, a fresh invalid record. That decision waits:
    the state stays as it was until the turn ran; then it is taken. A change that keeps the job (`draft`: the pull
    request leaves draft) is taken and the job still holds."""
    now = _now(ops)
    task, session = _on(ops)
    older_repo = _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest one
    newest = _repo_of(ops, NUMBER + 5)
    _session(ops, session, "idle")
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    before = _state(ops, task)
    assert before.order is not None
    later = now + timedelta(seconds=30)
    if case in {"closed", "merged"}:
        _set(ops, newest, state=case)
    elif case == "new_head":
        _set(ops, newest, head_sha="d" * 40)
    elif case == "unread":  # the hub keeps no pull request of the task any more: no facts, the start
        ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id IN (%s, %s)", newest, older_repo)
    elif case in {"result", "invalid"}:
        _review_of(ops, newest, NUMBER + 5, "no_defect" if case == "result" else "invalid", at=later)
    else:
        _set(ops, newest, draft=False)
    _sweep(ops, now + timedelta(minutes=1))
    held = _state(ops, task)
    assert held.order is not None
    assert held.order.id == before.order.id  # the job is kept: no decision dropped or replaced it
    if case != "draft":
        assert held == before  # the decision waits: the state stays as it was
    if case != "unread":  # the older one's job waits for nothing
        assert [item["covers"] for item in _jobs(ops)] == [job["covers"][1:]]
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=2))
    taken = _state(ops, task)
    if case == "draft":
        assert taken.order is not None
        assert taken.order.id == before.order.id
    else:  # the decision that waited is taken now
        assert taken != before
        assert taken.order is None or taken.order.id != before.order.id


def _review_of(ops: Ops, repo: str, number: int, result: str, *, at: datetime) -> None:
    """A Review 1 comment of pull request `number` at its head `e` * 40 (as `_review` for `NUMBER`)."""
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, 977, 1, %s, %s, %s, 'dev-two', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        "e" * 40,
        result,
        defects,
        at,
        at,
    )


def test_a_resumed_session_takes_every_job_in_one_prompt_and_gets_none_again(ops: Ops) -> None:
    """Review 1 of #2055 at 942f8fe: a `suspended` session the device resumes for a delivered job reports `resuming` and
    `idle` before its `working`. The jobs of both pull requests of the task reach it in one prompt (ADR-3486), and no
    pass orders or lists one again, neither before the hub received that `working` nor once the turn ended."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)  # the older pull request NUMBER
    _another(ops, task, _second_repo(ops), NUMBER + 5, "e" * 40)  # the newest one
    _session(ops, session, "suspended")
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2
    _post(ops, job["id"], session, covers=job["covers"])

    def orders() -> list[UUID]:
        driver = _driver(ops, task)
        states = (driver, driver[store.OTHERS][store.key_of(REPO, NUMBER)])
        return [cast(machine.Order, machine.State.of(state).order).id for state in states]

    given = orders()
    after = _now(ops) + timedelta(seconds=1)
    _ended(ops, session, "resuming", after)
    _ended(ops, session, "idle", after + timedelta(seconds=1))  # the resumed agent ready, its turn not begun
    _sweep(ops, now + timedelta(minutes=1))
    assert (orders(), _jobs(ops)) == (given, [])
    _ended(ops, session, "working", after + timedelta(seconds=2))
    _ended(ops, session, "idle", after + timedelta(seconds=3))  # the turn ended
    _sweep(ops, now + timedelta(minutes=2))
    assert (orders(), _jobs(ops)) == (given, [])


def _turn(ops: Ops, session: str) -> None:
    """The session takes its delivered job: `working`, then `idle` again once its turn ended - both transitions received
    by the hub after the delivery."""
    after = _now(ops) + timedelta(seconds=1)
    _ended(ops, session, "working", after)
    _ended(ops, session, "idle", after + timedelta(seconds=1))


def _repo_of(ops: Ops, number: int) -> str:
    """The repository of the task's pull request `number` in the hub's state."""
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", number)
    return cast(str, repo)


def test_the_listing_gives_the_oldest_job_first_of_every_pull_request(ops: Ops) -> None:
    """Review 1 of #1958: the device's listing orders the tasks by their oldest undelivered job, their own or one
    under `others`, and the jobs by their time before it cuts to its limit."""
    now = _now(ops)
    late, late_session = _on(ops)
    second = _second_repo(ops)
    _another(ops, late, second, NUMBER, HEAD)
    _session(ops, late_session, "idle")
    _sweep(ops, now + timedelta(minutes=2))  # its own job at `now` + 2 minutes
    early, early_session = _on(ops)
    _pull(ops, early)
    _session(ops, early_session, "idle")
    _sweep(ops, now)  # its job at `now`
    # the early task's only undelivered job is one of an older pull request under `others` (written after the last
    # sweep: a pull request without a link of the task is no pull request of it, dropped from `others` by the next
    # decision)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state || jsonb_build_object('others',"
        " jsonb_build_object('invented-org/invented-older#7', driver_state)), '{order,delivered_at}',"
        " '\"2026-12-21T12:00:00.000Z\"'::jsonb) WHERE task_id = %s",
        early,
    )
    with transaction(ops.hub.pool) as connection:
        [first] = coordinator_notices.listed(connection, UUID(str(ops.device.id)), 1, _now(ops))
        both = coordinator_notices.listed(connection, UUID(str(ops.device.id)), 10, _now(ops))
    kept = machine.State.of(_driver(ops, early)[store.OTHERS]["invented-org/invented-older#7"])
    assert kept.order is not None
    assert first["id"] == str(kept.order.id)  # the oldest job, though it is under `others`
    assert [item["session_id"] for item in both] == [early_session, late_session]


@pytest.mark.parametrize("ci", ["pending", "failure", "unread"])
def test_a_job_for_the_rows_is_listed_only_while_its_head_waits_for_them(ops: Ops, ci: str) -> None:
    """Review 2 of #4351: a light check may start again or go red after the pass that ordered the job. The device gets
    it no more from then on, although no pass ran yet; the next pass withdraws it, and it comes again with the rows."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    green = {"red": False, "checks": "success"}
    alone = {
        "pending": {"red": False, "checks": "pending"},
        "failure": {"red": True, "checks": "failure"},
        "unread": green,
    }

    def built(light: dict[str, Any], rows: str = "open") -> None:
        more = {"heavy_rows_v2": rows, "light_alone": light}
        _checks(ops, repo, "pending", built=_now(ops), red=light["red"], more=more)

    built(green)
    _sweep(ops, _now(ops))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("fix_checks", machine.ROWS_OPEN)
    [job] = _jobs(ops)
    assert (job["id"], texts.ROWS_READ in job["text"]) == (str(order.id), True)
    built(alone[ci], "pending" if ci == "unread" else "open")
    assert _jobs(ops) == []
    assert _state(ops, task).order == order  # no pass ran yet
    built(green)
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    built(alone[ci], "pending" if ci == "unread" else "open")
    _sweep(ops, _now(ops))
    after = _state(ops, task).order
    if ci == "failure":
        assert after is not None
        assert (after.kind, after.reason) == ("fix_checks", None)
        assert [item["id"] for item in _jobs(ops)] == [str(after.id)]
        return
    assert (after, _jobs(ops)) == (None, [])
    built(green)
    _sweep(ops, _now(ops))
    again = _state(ops, task).order
    assert again is not None
    assert (again.id != order.id, again.reason, _state(ops, task).rounds) == (True, machine.ROWS_OPEN, 1)
    assert [item["id"] for item in _jobs(ops)] == [str(again.id)]


@pytest.mark.parametrize("unknown", ["unread", "pending"])
def test_a_rerun_is_listed_only_while_a_run_of_it_is_proven_red(ops: Ops, unknown: str) -> None:
    """Red before: the device got the job with all its runs whatever the facts said, so a session that took it over
    could start a third attempt. A hidden job is listed again only from the pass on that tells the device."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    red: dict[str, Any] = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}
    nobody_knows: dict[str, dict[str, Any]] = {
        "unread": {**red, "rerun": [], "unread": True},
        "pending": {"stale": 0, "red": False, "checks": "pending", "rerun": []},
    }

    def built(triage: dict[str, Any]) -> None:
        _checks(ops, repo, "failure", built=_now(ops), red=True, triage=triage)

    built(red)
    _sweep(ops, _now(ops))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.runs) == ("rerun", ((77, 1),))
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    built(nobody_knows[unknown])
    assert _jobs(ops) == []  # no pass ran yet
    assert _sweep(ops, _now(ops)) == 0
    hidden = _state(ops, task)
    assert hidden.order is not None
    assert (hidden.order.id, hidden.hidden_since is not None, _jobs(ops)) == (order.id, True, [])
    built(red)
    assert _jobs(ops) == []  # the pass that shows it is still to come
    assert _sweep(ops, _now(ops)) == 1
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]  # the same job
    # once its wait for that proof is over it is listed without it (`machine._rerun_hidden`), until a pass has it
    offered = "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,unproven}', 'true')"
    ops.desk.execute(f"{offered} WHERE task_id = %s", task)
    built(nobody_knows[unknown])
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    _sweep(ops, _now(ops))
    assert (_state(ops, task).hidden_since, [item["id"] for item in _jobs(ops)]) == (None, [str(order.id)])
    built(red)
    _sweep(ops, _now(ops))
    assert "unproven" not in _driver(ops, task)["order"]
    built({**red, "rerun": [[77, 2]]})
    assert _jobs(ops) == []
    _sweep(ops, _now(ops))
    after = _state(ops, task).order
    assert after is not None
    assert (after.kind, [item["id"] for item in _jobs(ops)]) == ("fix_checks", [str(after.id)])


@pytest.mark.parametrize("unproven", [False, True], ids=["proven", "after its wait"])
def test_a_rerun_of_which_a_part_is_red_waits_for_the_pass_that_takes_the_others_out(
    ops: Ops, *, unproven: bool
) -> None:
    """Red before: the red run alone let the device have the job with both, so the one that had passed was retried."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")

    def built(*runs: int) -> None:
        triage = {"stale": 0, "red": True, "checks": "failure", "rerun": [[run, 1] for run in runs]}
        _checks(ops, repo, "failure", built=_now(ops), red=True, triage=triage)

    built(77, 78)
    _sweep(ops, _now(ops))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.runs) == ("rerun", ((77, 1), (78, 1)))
    if unproven:
        offered = "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,unproven}', 'true')"
        ops.desk.execute(f"{offered} WHERE task_id = %s", task)
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    built(77)
    assert _jobs(ops) == []  # no pass ran yet
    assert _sweep(ops, _now(ops)) == 1  # the device found nothing since, so it is told of the job again
    after = _state(ops, task).order
    assert after is not None
    assert (after.id, after.runs) == (order.id, ((77, 1),))
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    assert _sweep(ops, _now(ops)) == 0


def test_a_rerun_that_waits_for_no_proof_any_more_is_not_listed_for_an_older_head(ops: Ops) -> None:
    """Red before: a push between the pass and the device's fetch left no facts for the job's head, which counted as
    unknown checks, so the device got the retry of the old head."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    red: dict[str, Any] = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}
    _checks(ops, repo, "failure", built=now, red=True, triage=red)
    _sweep(ops, now)
    offered = "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,unproven}', 'true')"
    ops.desk.execute(f"{offered} WHERE task_id = %s", task)
    _checks(ops, repo, "failure", built=_now(ops), red=True, triage={**red, "rerun": [], "unread": True})
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, [item["id"] for item in _jobs(ops)]) == ("rerun", [str(order.id)])  # nobody knows the attempts
    _set(ops, repo, head_sha="d" * 40)
    assert _jobs(ops) == []
    assert _state(ops, task).order == order  # no pass ran yet


def _hidden_rerun(number: int, at: datetime) -> dict[str, Any]:
    """The kept state of a pull request whose job `rerun` was lost, offered again at `at` and hidden since."""
    order = machine.Order(id=UUID(uuid7()), kind=machine.RERUN, head=HEAD, at=at, runs=((77, 1),), reoffered=1)
    state = machine.State(step=machine.RERUN, repo=REPO, number=number, head=HEAD, since=at, order=order)
    return dataclasses.replace(state, reran=order.runs, hidden_since=at).json(at)


def test_hidden_jobs_take_no_place_in_the_list(ops: Ops) -> None:
    """Red before: the limit cut the list before the hidden jobs were left out, so the oldest of them, which may wait
    for hours, kept every other task's job from the device."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    job = _state(ops, task).order
    assert job is not None
    for index in range(3):  # each with an older job than that one, the last under `others` alone
        other, resting = _on(ops)
        _session(ops, resting, "idle")
        hidden = _hidden_rerun(100 + index, store.in_ms(now - timedelta(hours=1)))
        beside = {**machine.State().json(now), store.OTHERS: {store.key_of(REPO, 100 + index): hidden}}
        kept = hidden if index < 2 else beside
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(kept), other)
    with transaction(ops.hub.pool) as connection:
        found = coordinator_notices.listed(connection, UUID(str(ops.device.id)), 1, now)
    assert [item["id"] for item in found] == [str(job.id)]


def test_a_hidden_job_is_not_listed_beside_another_one_of_its_task(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The facts may prove the hidden job before a pass shows it: the device gets it with that pass, which tells it."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, now)
    own = _driver(ops, task)
    hidden = _hidden_rerun(NUMBER + 1, store.in_ms(now))
    value = {**own, store.OTHERS: {store.key_of(REPO, NUMBER + 1): hidden}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(value), task)
    monkeypatch.setattr(store, "rows_waited", lambda *_args, **_options: {UUID(hidden["order"]["id"])})
    with transaction(ops.hub.pool) as connection:
        [found] = coordinator_notices.listed(connection, UUID(str(ops.device.id)), 10, now)
    assert found["covers"] == [own["order"]["id"]]


@pytest.mark.parametrize("cause", ["push", "age", "failure"])
def test_stale_facts_only_hide_a_job_for_the_rows(ops: Ops, cause: str) -> None:
    """Review 1 of #4539: any change of the pull request makes the kept facts stale until the next build. The passes
    meanwhile keep the job no session got yet, and the device gets the same one again with fresh facts."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")

    def built(failure: str | None = None) -> None:
        more = {"heavy_rows_v2": "open", "light_alone": {"red": False, "checks": "success"}}
        _checks(ops, repo, "pending", built=_now(ops), failure=failure, more=more)

    built()
    _sweep(ops, _now(ops))
    order = _state(ops, task).order
    assert order is not None
    assert machine.rows_job(order)
    rows = len(audit_rows(ops.desk, "task.mode_driver"))
    if cause == "push":
        _set(ops, repo, mergeable_current=False)
        ops.desk.execute("UPDATE hub.core_pull SET changed_at = clock_timestamp() WHERE repo_id = %s", repo)
    elif cause == "age":
        ops.desk.execute(
            "UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 hour' WHERE repo_id = %s", repo
        )
    else:
        built("github_unreachable")
    for _ in range(2):
        _sweep(ops, _now(ops))
        assert (_state(ops, task).order, _jobs(ops)) == (order, [])
    built()
    _sweep(ops, _now(ops))
    assert _state(ops, task).order == order
    assert [item["id"] for item in _jobs(ops)] == [str(order.id)]
    # one row names why the job waited, however many passes saw it, and none says that the job ended or came anew
    [row] = audit_rows(ops.desk, "task.mode_driver")[rows:]
    assert (row[3]["step"], "job" in row[3]) == ("fixing", False)
    assert row[3]["reason"] in reads.READ_REASONS


@pytest.mark.parametrize("newest", [False, True], ids=["the older one", "the newest one"])
def test_stale_facts_hide_the_job_of_any_pull_request_of_the_task(ops: Ops, newest: bool) -> None:
    """Review 1 of #4577: the hidden job was tested only on the task's newest pull request. No session is started for
    one of another pull request either, and the job of the pull request beside it is still listed."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    other = "d" * 40
    _another(ops, task, repo, NUMBER + 1, other)
    for number, head in ((NUMBER, HEAD), (NUMBER + 1, other)):
        _review(ops, repo, 1, "no_defect", comment=None, at=now, head=head, number=number, record=(task, session))
    _session(ops, session, "idle")
    _rows_facts(ops, repo, now)
    _sweep(ops, now)
    listed = {str(key) for item in _jobs(ops) for key in item["covers"]}
    before = _driver(ops, task)
    [older] = before["others"].values()
    assert listed == {before["order"]["id"], older["order"]["id"]}
    assert (older["number"], older["order"]["reason"]) == (NUMBER, machine.ROWS_OPEN)
    ids = {NUMBER + 1: before["order"]["id"], NUMBER: older["order"]["id"]}
    hides = NUMBER + 1 if newest else NUMBER
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _rows_facts(ops, repo, at, stale=(NUMBER, NUMBER + 1))
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 1  # both are hidden: nothing to start a session for
    _rows_facts(ops, repo, at, stale=(hides,))
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 2  # the job beside it is
    after = _driver(ops, task)
    states = {NUMBER + 1: after, NUMBER: next(iter(after["others"].values()))}
    assert {number: state["order"]["id"] for number, state in states.items()} == ids
    assert [number for number, state in states.items() if state.get("hidden_since")] == [hides]
    assert states[hides]["wait_reason"] in reads.READ_REASONS
    with transaction(ops.hub.pool) as connection:
        jobs = [
            (UUID(task), machine.State.of({k: v for k, v in state.items() if k != "others"}))
            for state in states.values()
        ]
        standing = store.rows_waited(connection, jobs, at, triage=False)
    assert standing == {UUID(value) for number, value in ids.items() if number != hides}


def _rows_facts(ops: Ops, repo: str, at: datetime, *, stale: tuple[int, ...] = ()) -> None:
    """The facts of every pull request of `repo` built at `at`, one of `stale` an hour before: every light check of its
    head passed, and its rows are open."""
    kept = {"checks": "pending", "light_missing": False, "red_checks": False, "heavy_rows_v2": "open"}
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', %s, true,"
        " %s::timestamptz - CASE WHEN p.number = ANY(%s) THEN interval '1 hour' ELSE interval '0' END,"
        " GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p WHERE p.repo_id = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET built_at = EXCLUDED.built_at",
        Jsonb({**kept, "light_alone": {"red": False, "checks": "success"}}),
        at,
        list(stale),
        repo,
    )


def test_the_wait_of_checks_reads_the_triage_where_it_decides() -> None:
    """`store.wait_of` with fresh facts reads no row: with the triage of ADR-1467 its `checks` decide, a failure whose
    re-run still goes is pending, one without is held (Review 2 of #1944)."""
    nothing = cast(Any, None)  # fresh facts: no statement runs
    task = UUID(int=1)
    held = {"checks": "success", "light_missing": False, "triage": {"checks": "failure", "going": False}}
    assert store.wait_of(nothing, task, held, triage=True) == (machine.CHECKS_HELD, None, ())
    going = {**held, "triage": {"checks": "failure", "going": True}}
    assert store.wait_of(nothing, task, going, triage=True) == (machine.CHECKS_PENDING, None, ())
    assert store.wait_of(nothing, task, held) == (machine.CHECKS_PENDING, None, ())  # without the triage: `checks`
    assert store.wait_of(nothing, task, {**held, "checks": "failure"}) == (machine.CHECKS_HELD, None, ())
    absent = {**held, "light_missing": True}
    for fork, reason in ((True, machine.FORK_HEAD), (False, machine.LIGHT_MISSING), (None, machine.LIGHT_MISSING)):
        assert store.wait_of(nothing, task, {**absent, "fork": fork}) == (reason, None, ())


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_a_wait_in_checks_names_why_and_audits_each_new_reason(ops: Ops) -> None:
    """Item 6b of the second live test (the driver sat 4 hours in `checks`): the facts the hub may not decide on name
    auto-merge's read reason, fresh facts name `light_missing`, `checks_held` or `checks_pending`; each new reason is
    audited once."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=901, at=now)
    _review(ops, repo, 2, "no_defect", comment=902, at=now)
    _sweep(ops, now)  # no facts built for the head yet
    state = _state(ops, task)
    assert (state.step, state.wait_reason, state.order) == ("checks", "not_read_yet", None)
    _sweep(ops, now + timedelta(minutes=1))  # the same reason: nothing written
    ops.desk.execute("UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL WHERE id = %s", repo)
    _sweep(ops, now + timedelta(minutes=2))
    state = _state(ops, task)
    assert (state.wait_reason, state.wait_code) == ("read_failed", "not_configured")
    ops.desk.execute("UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60 WHERE id = %s", repo)
    later = now + timedelta(minutes=3)
    _checks(ops, repo, "pending", built=later, light_missing=True)
    _sweep(ops, later)
    assert _state(ops, task).wait_reason == "light_missing"
    # failure without a red check (a failed verdict status, a skipped run): held, nothing turns green (#1944, Review 2)
    # - no check runs any more
    _checks(ops, repo, "failure", built=later + timedelta(seconds=30))
    _sweep(ops, later + timedelta(seconds=30))
    assert _state(ops, task).wait_reason == "checks_held"
    _checks(ops, repo, "pending", built=later + timedelta(minutes=1))
    _sweep(ops, later + timedelta(minutes=1))
    assert _state(ops, task).wait_reason == "checks_pending"
    _session(ops, session, "working")  # a person prompts the session: its turn runs (Review 1 of #1944)
    _checks(ops, repo, "success", built=later + timedelta(minutes=2))
    assert _sweep(ops, later + timedelta(minutes=2)) == 0
    assert (_state(ops, task).step, _state(ops, task).wait_reason) == ("checks", "turn_open")
    _session(ops, session, "idle")
    assert _sweep(ops, later + timedelta(minutes=2)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.wait_reason) == ("closing", "closing", None)
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    checks = {"mode": "coordinator", "step": "checks"}
    assert hub[-8:] == [
        checks,  # the entry into `checks` is a step row of its own, the measurement counts it (Review 1 of #1944)
        {**checks, "reason": "not_read_yet"},
        {**checks, "reason": "read_failed", "read_code": "not_configured"},
        {**checks, "reason": "light_missing"},
        {**checks, "reason": "checks_held"},
        {**checks, "reason": "checks_pending"},
        {**checks, "reason": "turn_open"},
        {"mode": "coordinator", "step": "closing", "job": "closing", "head": HEAD},
    ]


def test_a_conflict_waits_for_auto_fix_or_is_given_to_the_session(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True)
    _session(ops, session, "suspended")
    assert _sweep(ops, now) == 0
    assert (_state(ops, task).step, _state(ops, task).order) == ("conflict", None)  # auto-fix orders it
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    ops.desk.execute(
        "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at) VALUES (%s, %s, 'off', %s, now())",
        pull,
        ops.desk.org,
        ops.scene.writer.id,
    )
    listed = {"conflict_paths": {"paths": ["src/a.py"], "total": 1}}
    _checks(ops, repo, "pending", built=now, more=listed)  # ADR-1469: the build of the head listed both sides' files
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.paths, order.overlap) == ("conflict", ("src/a.py",), 1)
    assert "Both sides changed 1 file(s) since the merge base (the hub's read): src/a.py." in texts.text(
        order, REPO, NUMBER
    )
    _set(ops, repo, mergeable_current=False)  # GitHub's answer is no longer current for the head
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), None, now)
    assert found is not None
    assert (found[0].mergeable, found[0].fixer, str(found[1])) == ("unknown", False, str(ops.device.id))


def _base(ops: Ops, repo: str, tip: str) -> None:
    """The listed base branch `develop` of the repository at `tip`, as the hand-off of a push writes it."""
    ops.desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha) VALUES (%s, %s, %s, 'develop',"
        " now(), %s) ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha",
        str(uuid7()),
        ops.desk.org,
        repo,
        tip,
    )


def _throttled(ops: Ops, repo: str, now: datetime) -> None:
    """GitHub's quota of the hub's reader is used up, as the reader writes it."""
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s WHERE id = %s",
        now + timedelta(minutes=40),
        repo,
    )


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_both_reviews_are_ordered_while_the_reads_are_throttled(ops: Ops) -> None:
    """DFXswiss/app#2458 at 0cc70315 (2026-12-26): the hub held the clean merge state of the finished head, a push to
    the base cleared `mergeable_current`, and the reader was throttled, so Review 1 waited for a read. Red on the old
    state: `merge_unknown`, no order. A change count of an earlier head is enough as well: only a push came since."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, mergeable_current=False, changed_files=3, changed_files_head="f" * 40)
    _throttled(ops, repo, now)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    first = _state(ops, task).order
    assert first is not None
    assert first.kind == "review_1"
    assert _post(ops, str(first.id), session).status_code == 200
    _turn(ops, session)
    _review(ops, repo, 1, "no_defect", comment=501, at=now + timedelta(minutes=5))
    assert _sweep(ops, now + timedelta(minutes=6)) == 1
    second = _state(ops, task).order
    assert second is not None
    assert second.kind == "review_2"
    # a head GitHub gave no answer for: the reader cannot get one now either
    assert _post(ops, str(second.id), session).status_code == 200
    _turn(ops, session)
    _set(ops, repo, head_sha="e" * 40, mergeable_head_sha="f" * 40)
    assert _sweep(ops, now + timedelta(minutes=30)) == 1
    pushed = _state(ops, task).order
    assert pushed is not None
    assert (pushed.kind, pushed.head) == ("review_1", "e" * 40)


def test_no_review_is_ordered_while_a_base_push_left_the_merge_state_unknown(ops: Ops) -> None:
    """Evidence run of #2149 (2026-12-22, head bc96745): the sweep ordered Review 1 on a head that conflicted with the
    moved base. A push to the base clears `mergeable_current` (`handoff._push`, `test_core_handoff`), and GitHub's
    fresh answer keeps its recorded base (`baseRefOid`), older than the base's tip (Round 1 of #2159). While the state
    is not current and the last answer for the head was a conflict the machine orders no review and records
    `merge_unknown` once; after `MERGE_WAIT` the session merges
    the base (the job `conflict` with that reason); a fresh clean answer on the old recorded base orders the review,
    and a fresh conflicting one the job `conflict` (ADR-1417 point 4a, ADR-1469)."""
    now = _now(ops)
    task, session = _on(ops)
    recorded, tip = "1" * 40, "2" * 40
    # the base moved to `tip` and the hand-off cleared the answer computed on the recorded base
    repo = _pull(ops, task, mergeable="conflict", mergeable_base_sha=recorded, mergeable_current=False)
    _base(ops, repo, tip)
    _session(ops, session, "idle")
    switches = ops.hub.app.state.hub.config.features
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), switches, now)
    assert found is not None
    assert found[0].mergeable == "unknown"
    assert _sweep(ops, now) == 0
    state = _state(ops, task)
    assert (state.step, state.order, state.wait_reason) == ("observe", None, machine.MERGE_UNKNOWN)
    assert _jobs(ops) == []
    assert _sweep(ops, now + machine.MERGE_WAIT) == 0  # the same reason: no second row, within the bound
    reasons = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert reasons.count({"mode": "coordinator", "step": "observe", "reason": "merge_unknown"}) == 1
    # the bound passed: the session merges the base
    assert _sweep(ops, now + machine.MERGE_WAIT + timedelta(seconds=1)) == 1
    merging = _state(ops, task)
    assert merging.order is not None
    assert (merging.step, merging.order.kind, merging.order.reason) == ("conflict", "conflict", "merge_unknown")
    [job] = _jobs(ops)
    assert "so the hub orders no review: call github.merge_base" in job["text"]
    _post(ops, str(merging.order.id), session)
    _turn(ops, session)
    _session(ops, session, "idle")
    # GitHub's fresh answer, still on the old recorded base while the tip is newer: clean, and Review 1 comes
    _set(ops, repo, mergeable="clean", mergeable_current=True)
    with ops.hub.pool.connection() as connection:
        fresh = store.facts(connection, UUID(task), switches, now)
    assert fresh is not None
    assert fresh[0].mergeable == "clean"
    assert _sweep(ops, now + timedelta(minutes=30)) == 1
    reviewed = _state(ops, task)
    assert reviewed.order is not None
    assert (reviewed.step, reviewed.order.kind, reviewed.merge_since) == ("review_1", "review_1", None)


def test_a_fresh_conflicting_answer_on_an_old_recorded_base_gives_the_conflict_job(ops: Ops) -> None:
    """Round 1 of #2159: GitHub's fresh answer of a conflict keeps its recorded base (`baseRefOid`), older than the base
    branch's tip; it is a known conflict, so the job `conflict` comes with the hub's list (ADR-1469), never a review
    and never the wait `merge_unknown`."""
    now = _now(ops)
    task, session = _on(ops)
    recorded, tip = "1" * 40, "2" * 40
    other = "d" * 40
    repo = _pull(ops, task, mergeable="conflict", mergeable_base_sha=recorded)
    _base(ops, repo, tip)
    _set(ops, repo, head_sha=other)
    _session(ops, session, "idle")
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    ops.desk.execute(
        "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at) VALUES (%s, %s, 'off', %s, now())",
        pull,
        ops.desk.org,
        ops.scene.writer.id,
    )
    later = now + timedelta(hours=1)
    _checks(ops, repo, "pending", built=later, head=other, more={"conflict_paths": {"paths": ["src/a.py"], "total": 1}})
    assert _sweep(ops, later) == 1
    conflict = _state(ops, task)
    assert conflict.order is not None
    assert (conflict.step, conflict.order.kind, conflict.order.reason, conflict.order.head) == (
        "conflict",
        "conflict",
        None,
        other,
    )
    assert conflict.order.paths == ("src/a.py",)


def test_the_first_review_1_job_of_a_new_pull_request_names_the_light_checks(ops: Ops) -> None:
    """Evidence run of #2149 (2026-12-22, head 123f23a): the first `review_1` job of a new pull request - decided
    before auto-merge built any facts of it - named no light checks, and it is the head's only job that names them.
    Now it names them without a build; a build that says the head is a fork's names none (ADR-1478, amendment of
    2026-12-23)."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    ops.desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/agent' WHERE id = %s", repo)
    _session(ops, session, "idle")
    assert ops.desk.rows("SELECT 1 FROM hub.core_pull_facts WHERE repo_id = %s", repo) == []  # no build yet
    assert _sweep(ops, now) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.kind, state.order.light, state.order.branch, state.lit) == (
        "review_1",
        light.workflows_of("dfxswiss/agent"),
        "feature",
        True,
    )
    [job] = _jobs(ops)
    for workflow in light.workflows_of("dfxswiss/agent"):
        call = (
            f'{{"repo": "dfxswiss/agent", "workflow": "{workflow}", "ref": "feature", "inputs": {{"pr": "{NUMBER}",'
            f' "head": "{HEAD}"}}}}'
        )
        assert call in job["text"]
    _checks(ops, repo, "pending", built=now, more={"fork": True})
    with ops.hub.pool.connection() as connection:
        forked = store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now)
    assert forked is not None
    assert forked[0].light == ()


def test_a_conflict_job_waits_a_while_for_the_list_and_a_hub_without_the_switch_lists_nothing(ops: Ops) -> None:
    """ADR-1469: without fresh facts of the conflicting head the job waits in `conflict` (`PREPARE_WAIT`), then goes
    without the list; facts of the head without a list (cut or unread) give the job without it at once; with the switch
    off the facts name no list and nothing waits."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True)
    [(pull,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now)
        switched_off = store.facts(connection, UUID(task), None, now)
    assert found is not None
    assert switched_off is not None
    assert (found[0].overlap, found[0].overlap_pending) == (None, True)
    assert (switched_off[0].overlap, switched_off[0].overlap_pending) == (None, False)
    ops.desk.execute(
        "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at) VALUES (%s, %s, 'off', %s, now())",
        pull,
        ops.desk.org,
        ops.scene.writer.id,
    )
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 0
    assert (_state(ops, task).step, _state(ops, task).order) == ("conflict", None)
    assert _sweep(ops, now + machine.PREPARE_WAIT) == 0
    assert _sweep(ops, now + machine.PREPARE_WAIT + timedelta(seconds=1)) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.paths) == ("conflict", None)
    _checks(ops, repo, "pending", built=now, more={"conflict_paths": None})  # the list did not read
    with ops.hub.pool.connection() as connection:
        unread = store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now)
    assert unread is not None
    assert (unread[0].overlap, unread[0].overlap_pending) == (None, False)


RUNNING = {"checks": "pending", "heavy_rows_v2": "pending"}
"""What a build says of a head whose light checks run."""


def test_the_reader_lists_the_files_of_both_sides_of_a_coordinator_s_conflicting_head(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1469: the due pull request of a task in the mode whose current head GitHub reports as conflicting is built
    with the list of the files both sides changed, kept with its facts; with the switch off, or for a head without a
    current conflict, the build is auto-merge's alone (GitHub mocked)."""
    now = _now(ops)
    task, _session = _on(ops)
    repo = _pull(ops, task, mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True)

    def due(prepared: bool = True) -> dict[tuple[str, int], bool]:
        with ops.hub.pool.connection() as connection:
            found = hubfacts.due(connection, now, 100, prepared=prepared)
        assert all(item.coordinated for item in found if str(item.repo_id) == repo)  # ADR-1467's column stays read
        return {(str(item.repo_id), item.number): item.conflicted for item in found}

    assert due()[(repo, NUMBER)] is True
    assert due(prepared=False)[(repo, NUMBER)] is False  # the switch off: the statement of before, nothing asked
    assert hubfacts._DUE_CONFLICTED.replace(f", coalesce({hubfacts._CONFLICTED}, false)", "") == hubfacts._DUE
    _set(ops, repo, mergeable_head_sha="d" * 40)  # GitHub's answer is for another head
    assert due()[(repo, NUMBER)] is False
    _set(ops, repo, mergeable_head_sha=HEAD)

    def changed(*names: str) -> dict[str, Any]:
        return {"files": [{"filename": name, "status": "modified"} for name in names]}

    answers = {
        f"/repos/{REPO}/compare/develop...{HEAD}": changed("src/a.py", "b.md"),
        f"/repos/{REPO}/compare/{HEAD}...develop": changed("src/a.py", "c.py"),
    }
    asked: list[str] = []

    class App:
        async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> Any:
            asked.append(path)
            return SimpleNamespace(data=answers[path], has_next=False)

    raised: list[Exception] = []
    switched: list[bool] = []

    async def build(
        _read: Any, name: str, number: int, *, protected: Any, now: Any, triage: bool, **named: Any
    ) -> hubfacts.Built:
        assert (name, number, triage) == (REPO, NUMBER, True)  # the coordinator's pull request: the triage of 1467 too
        switched.append(named.get("classes") is True)  # Review 1 of #2294 (D3): the switch from the features
        if raised:
            raise raised.pop()
        return hubfacts.Built(HEAD, "develop", dict(RUNNING), hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)

    def run(switches: Any) -> dict[str, Any]:
        older = "UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 hour' WHERE repo_id = %s"
        ops.desk.execute(older, repo)  # due again
        context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=switches))
        app: Any = App()
        assert asyncio.run(hubfacts.build_due(context, app, {UUID(repo): UUID(str(ops.desk.org))})) == 1
        [(facts, failure)] = ops.desk.rows("SELECT facts, failure FROM hub.core_pull_facts WHERE repo_id = %s", repo)
        return {"facts": facts, "failure": failure}

    assert (run(None), asked) == ({"facts": RUNNING, "failure": None}, [])
    every = ops.hub.app.state.hub.config.features
    # the inputs of the merge assessment of ADR-1688 have their own suite (`test_merge_inputs_lifecycle.py`)
    switches = features.Switches(every.environment, every.on - {features.MERGE_EXECUTOR})
    kept = run(switches)
    assert kept["facts"] == {**RUNNING, "conflict_paths": {"paths": ["src/a.py"], "total": 1}}
    assert asked == list(answers)
    # ADR-2294: `build_due` takes the switch `finding_classes` from the features, none without them
    assert features.FINDING_CLASSES in switches.on  # the tests' hub has every feature on
    assert switched == [False, True]
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), switches, now)
    assert found is not None
    assert (found[0].overlap, found[0].overlap_pending) == ((("src/a.py",), 1), False)
    # a build that cannot be built or whose head moved keeps its failure, and nothing of both sides is read
    for error, code in ((hubfacts.Unbuilt("pull_invalid"), "pull_invalid"), (hubfacts.Moved(), "moved")):
        raised.append(error)
        assert run(switches)["failure"] == code
    assert asked == list(answers)
    run(features.Switches(switches.environment, switches.on - {features.FINDING_CLASSES}))
    assert switched[-1] is False  # the switch off: the build is asked as before


def _step_pull(ops: Ops, repo: str, now: datetime, number: int = NUMBER) -> int:
    """The pass of `coordinator.step` after a build noted the pull request alone, no task decided just before."""
    config = ops.hub.app.state.hub.config
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=config)
    noted.NOTED.take()
    jobs._stepped.clear()
    jobs._waiting.clear()
    noted.note_pull((UUID(repo), number))
    return jobs.step_noted(context)


def test_the_tasks_of_a_changed_pull_request_are_stepped_without_the_sweep(ops: Ops) -> None:
    """ADR-3487: the step of exactly the pull request's tasks right after the facts of its change. Red on the old state:
    only the sweep decided, up to `SWEEP_INTERVAL_SECONDS` later."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    other, other_session = _on(ops)
    _session(ops, other_session, "idle")
    assert _step_pull(ops, repo, now, NUMBER + 1) == 0
    assert _step_pull(ops, repo, now) == 1
    assert _state(ops, task).step == "review_1"
    assert _state(ops, other) == machine.State()  # the other task waits for the sweep
    assert _step_pull(ops, repo, now) == 0  # decided: nothing new


@pytest.mark.parametrize("how", ["closed", "off"])
def test_a_closed_pull_request_and_a_task_without_the_mode_are_not_stepped(ops: Ops, how: str) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    if how == "closed":
        _set(ops, repo, state="closed")
    else:
        _off(ops, task)
    assert _step_pull(ops, repo, now) == 0


@pytest.mark.parametrize(
    ("mode", "head", "age", "steps"),
    [("hub", HEAD, 1, 0), ("hub", HEAD, 61, 1), ("hub", "d" * 40, 1, 1), ("shadow", HEAD, 1, 1)],
    ids=["the hub's own", "an older one", "another head", "never carried out"],
)
def test_the_hubs_own_ready_is_never_ordered_from_the_session_as_well(
    ops: Ops, mode: str, head: str, age: int, steps: int
) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ready', %s, %s, '{}', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        head,
        "e" * 64,
        mode,
        now - timedelta(seconds=age),
    )
    assert _step_pull(ops, repo, now) == steps


def test_a_step_that_fails_is_logged_and_left_to_the_sweep(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("an invented failure")

    with monkeypatch.context() as patched:
        patched.setattr(store, "step", broken)
        assert _step_pull(ops, repo, now) == 0
        assert f"coordinator.step task={task} failed" in caplog.text
        patched.setattr(jobs, "transaction", broken)
        assert _step_pull(ops, repo, now) == 0
        assert "coordinator.step reading the tasks failed" in caplog.text
    assert _sweep(ops, now) == 1


def test_a_due_pull_request_outside_the_reader_s_scope_is_neither_built_nor_kept(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1778: the reader hands `build_due` only the repositories of its organization's scope (`org_of`). A due pull
    request of any other repository - one the installation no longer reaches, one listed by another organization -
    takes no place of the pass, is not built, is asked of no client and gets no facts row and no failure; the pass
    ends normally (no `KeyError` that would end the reader's pass), and the in-scope one is built as before."""
    now = _now(ops)
    task, _session = _on(ops)
    repo = _pull(ops, task)
    other_task, _other_session = _on(ops)
    other = str(uuid7())  # organization B's listed repository with a due pull request, outside the scope handed over
    org_b = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'synthetic-other/gamma', now(), 'ok', 60, false)",
        other,
        org_b,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        str(uuid7()),
        org_b,
        other,
        NUMBER,
        HEAD,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', now())",
        str(uuid7()),
        org_b,
        other,
        NUMBER,
        other_task,
    )
    with ops.hub.pool.connection() as connection:
        assert {str(item.repo_id) for item in hubfacts.due(connection, now, 100)} == {repo, other}
        assert [str(item.repo_id) for item in hubfacts.due(connection, now, 1, repos=[UUID(repo)])] == [repo]
    built: list[str] = []

    async def build(
        _read: Any, name: str, number: int, *, protected: Any, now: Any, triage: bool, **_named: Any
    ) -> hubfacts.Built:
        built.append(name)
        return hubfacts.Built(HEAD, "develop", {"checks": "pending"}, hubfacts.Checked(True))

    monkeypatch.setattr(hubfacts, "build", build)

    class App:
        async def rest(self, path: str, params: Any = None) -> Any:
            raise AssertionError(path)  # nothing outside the scope is asked of GitHub

    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=None))
    org = UUID(str(ops.desk.org))
    # nothing in scope (a failed first read of the installation): nothing built, the pass ends normally
    assert asyncio.run(hubfacts.build_due(context, cast(Any, App()), {})) == 0
    # a scope that names no repository with a due pull request: neither A's nor B's due pull is touched
    assert asyncio.run(hubfacts.build_due(context, cast(Any, App()), {UUID(str(uuid7())): UUID(org_b)})) == 0
    assert built == []
    # the scope holds `repo` only: it is built; `other` gets neither facts nor a failure row
    assert asyncio.run(hubfacts.build_due(context, cast(Any, App()), {UUID(repo): org})) == 1
    assert built == [REPO]
    rows = ops.desk.rows(
        "SELECT repo_id::text, failure FROM hub.core_pull_facts WHERE repo_id = ANY(%s::uuid[])", [repo, other]
    )
    assert rows == [(repo, None)]


def test_a_mode_switched_off_rests_and_on_again_starts_over(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    _off(ops, task)
    assert _state(ops, task).step == "review_1"  # off keeps the state
    assert _sweep(ops, now + timedelta(hours=5)) == 0
    order = _state(ops, task).order
    assert order is not None
    assert _jobs(ops) == []
    with ops.hub.pool.connection() as connection:
        assert not store.delivered(
            connection, UUID(task), [order.id], UUID(session), now, device=UUID(str(ops.device.id))
        )
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={}).status_code == 200
    assert _state(ops, task) == machine.State()  # on again: the state is cleared
    assert _sweep(ops, now) == 1


def test_a_held_row_is_skipped_and_a_held_outcome_is_answered_busy(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator' FOR UPDATE", (task,))
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert store.step(connection, UUID(task), now, None) is None  # skipped, decided by the next pass
    assert _sweep(ops, now) == 1
    [job] = _jobs(ops)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator' FOR UPDATE", (task,))
        busy = _post(ops, job["id"], session)
        assert (busy.status_code, busy.headers.get("retry-after")) == (503, "1")
    assert _post(ops, job["id"], session).status_code == 200


def test_a_repeated_delivery_is_answered_from_the_read_without_a_write(ops: Ops) -> None:
    """ADR-1191 section 4: a repeated `delivered` of a job delivered before takes no lock of the mode's row, so it
    neither waits for a transaction that holds the row (the first report waits, `503` above) nor starts a write
    transaction of its own: no audit row, no change of the stored state."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}
    stored = _state(ops, task)
    [(audits,)] = ops.desk.rows("SELECT count(*) FROM hub.audit")
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator' FOR UPDATE", (task,))
        again = _post(ops, job["id"], session)  # before, the report waited 50 ms for the row and answered 503
        assert (again.status_code, again.json()) == (200, {"state": "delivered"}), again.text
    # the guard's row of an unchanged repeat (`agent_hub.http.writelog`, windowed) as before, no row of the coordinator
    added = ops.desk.rows("SELECT action, result FROM hub.audit ORDER BY seq OFFSET %s", audits)
    assert set(added) <= {("request.write", "ok")}, added
    assert _state(ops, task) == stored


def test_a_report_that_raced_the_first_past_the_read_is_decided_under_the_lock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first reports of a job both read its `delivered_at` unset: the one that comes second waits for the first's
    lock of the mode's row, finds the job delivered under it and changes nothing (`store.delivered` False), so the job
    is delivered and audited once."""
    monkeypatch.setattr(coordinator_notices, "LOCK_WAIT_MS", 10_000)  # the test ends the wait, not the bound
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    [job] = _jobs(ops)
    [(audits,)] = ops.desk.rows("SELECT count(*) FROM hub.audit")
    answers: list[Any] = []
    with ops.hub.pool.connection() as first, first.transaction():
        device = UUID(str(ops.device.id))
        assert store.delivered(first, UUID(task), [UUID(job["id"])], UUID(session), now, device=device)
        racing = threading.Thread(target=lambda: answers.append(_post(ops, job["id"], session)))
        racing.start()
        deadline = time.monotonic() + 10
        # a backend the first report's transaction blocks: this report alone (the server's other databases have lock
        # waits of their own, and a row lock's wait names no database)
        blocked = "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid))"
        with ops.hub.pool.connection() as probe:
            probe.autocommit = True
            while probe.execute(blocked, (first.info.backend_pid,)).fetchone() == (0,):
                assert racing.is_alive()  # the report waits for the first's lock, it does not end before
                assert time.monotonic() < deadline
                time.sleep(0.001)
    racing.join()
    [answer] = answers
    assert (answer.status_code, answer.json()) == (200, {"state": "delivered"}), answer.text
    added = ops.desk.rows("SELECT action, result FROM hub.audit ORDER BY seq OFFSET %s", audits)
    assert sorted(added) == [("request.write", "ok"), ("task.mode_driver", "ok")], added  # the first's audit alone
    assert _state(ops, task).order.delivered_at is not None  # type: ignore[union-attr]


def test_a_job_that_is_no_longer_current_is_not_delivered(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not store.delivered(
            connection, UUID(task), [UUID(str(uuid7()))], UUID(session), now, device=UUID(str(ops.device.id))
        )
    _sweep(ops, now)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not store.delivered(
            connection, UUID(task), [UUID(str(uuid7()))], UUID(session), now, device=UUID(str(ops.device.id))
        )


def test_the_checks_are_read_as_auto_merge_judges_them() -> None:
    """`fix_checks` only for a red check of the head (`red_checks`, the A38 verdicts left out), `closing` only when
    every check ran and passed and the light checks have a run; an unread or merely failed `checks` is pending."""
    assert store.checks_of(None) == "pending"
    assert store.checks_of({"checks": "failure", "red_checks": True, "light_missing": False}) == "failure"
    assert store.checks_of({"checks": "failure", "red_checks": False, "light_missing": False}) == "pending"
    green = {"checks": "success", "red_checks": False, "light_missing": False, "heavy_rows_v2": "success"}
    assert store.checks_of(green) == "success"
    assert store.checks_of({**green, "light_missing": True}) == "pending"
    del green["heavy_rows_v2"]  # an earlier build: it says nothing of the rows
    assert store.checks_of(green) == "pending"
    assert store.checks_of({"checks": "pending", "red_checks": False, "light_missing": False}) == "pending"


def test_the_triage_is_read_only_with_its_switch() -> None:
    """ADR-1467 section 4: with the switch, `red` and `checks` of the fact `triage` decide where the build wrote it;
    the runs to re-run and the left-out failures reach the machine only then."""
    stale = {"stale": 2, "red": False, "checks": "success", "rerun": []}
    found = {
        "checks": "failure",
        "red_checks": True,
        "light_missing": False,
        "triage": stale,
        "heavy_rows_v2": "success",
    }
    assert store.checks_of(found) == "failure"  # off: as ADR-1417
    assert store.checks_of(found, True) == "success"
    assert store.checks_of({**found, "triage": {**stale, "checks": "pending"}}, True) == "pending"
    assert store.checks_of({**found, "triage": {**stale, "red": True}}, True) == "failure"
    assert store.checks_of({**found, "triage": None}, True) == "failure"  # a build without the mode's triage
    going = {**stale, "red": True, "checks": "failure", "going": True}  # Review 2 of #1467: waits for the run's end
    assert store.checks_of({**found, "triage": going}, True) == "pending"
    assert store.checks_of(None, True) == "pending"
    assert store.triage_of(found, True) == ((), 2)
    assert store.triage_of({**found, "triage": {"red": True, "rerun": [[5, 1], [6, 2]]}}, True) == (((5, 1), (6, 2)), 0)
    assert store.triage_of(found, False) == ((), 0)
    assert store.triage_of(None, True) == ((), 0)
    assert store.triage_of({"checks": "success"}, True) == ((), 0)
    unread = {**found, "triage": {"red": True, "rerun": [], "unread": True}}
    assert (store.rerun_unread(unread, True), store.rerun_unread(unread, False)) == (True, False)
    assert not any(store.rerun_unread(one, True) for one in (found, None, {"checks": "success"}))


@pytest.mark.parametrize("triage", [False, True])
def test_the_rows_of_the_heavy_runs_are_asked_for_only_after_green_light_checks(triage: bool) -> None:
    """ADR-3478: the job for them comes once every other check passed, never while a light check runs."""

    def found(red: bool, state: str) -> dict[str, Any]:
        alone = {"red": red, "checks": state}
        return {
            "checks": "failure",
            "red_checks": True,
            "light_missing": False,
            "light_alone": alone,
            "heavy_rows_v2": "failure",
            "triage": {**alone, "stale": 0, "rerun": [], "going": False},
        }

    assert store.checks_of(found(False, "success"), triage) == machine.ROWS_OPEN
    assert store.checks_of(found(False, "pending"), triage) == "pending"
    assert store.checks_of(found(True, "failure"), triage) == "failure"
    assert store.checks_of({**found(False, "success"), "light_missing": True}, triage) == "pending"
    for red, state, ci in (
        (False, "success", machine.ROWS_OPEN),  # no red check is waited for: open runs show none
        (False, "pending", "pending"),
        (True, "failure", "failure"),
    ):
        unrun = {**found(red, state), "checks": "pending", "red_checks": False, "heavy_rows_v2": "open"}
        assert store.checks_of(unrun, triage) == ci
    unjudged = {**found(False, "success"), "heavy_rows_v2": "pending"}
    assert store.checks_of(unjudged, triage) == "pending"  # nobody judged the rows: no job for them
    nothing, pending = cast(Any, None), (machine.CHECKS_PENDING, None, ())
    assert store.wait_of(nothing, UUID(int=1), found(False, "pending"), triage) == pending
    # the gate holds a head already while a check of it runs; only without one nothing turns it green
    gated = found(False, "failure")
    assert store.wait_of(nothing, UUID(int=1), gated, triage) == (machine.CHECKS_HELD, None, ())
    assert store.wait_of(nothing, UUID(int=1), {**gated, "checks_running": True}, triage) == pending


def test_the_light_checks_are_those_of_the_repository_for_an_own_branch_with_the_switch() -> None:
    """ADR-1478 (`store.light_of`) as amended on 2026-12-23: the repository's light workflows while the switch is on,
    unless the last build of the facts, of any head, says a fork; also without a build or one that does not tell (the
    first head of a new pull request, evidence run of #2149: check H4c refuses a fork's branch); none for a fork, with
    the switch off or for another repository."""
    on = features.Switches("dev", frozenset({features.COORDINATOR_LIGHT_ON_PUSH}))
    own = {"fork": False}
    agent = ("platform-pr-check.yml", "platform-static.yml")
    assert store.light_of(own, "DFXswiss/agent", on) == agent
    assert store.light_of(own, "dfxswiss/APP", on) == ("pr.yml",)
    assert store.light_of(own, REPO, on) == ()
    assert store.light_of({"fork": True}, "DFXswiss/agent", on) == ()
    assert store.light_of({}, "DFXswiss/agent", on) == agent
    assert store.light_of(None, "DFXswiss/agent", on) == agent
    assert store.light_of(own, "DFXswiss/agent", features.Switches("prd")) == ()
    assert store.light_of(own, "DFXswiss/agent", None) == ()


def test_the_hub_s_light_checks_are_those_of_the_operation_s_contract() -> None:
    """`agent_hub.coordinator.light.LIGHT` is the hub's copy of `$defs/light` of `contracts/workflow-dispatch.json`:
    the same pairs, the repository by its pattern in any case."""
    document = json.loads((CONTRACTS / "workflow-dispatch.json").read_text(encoding="utf-8"))
    pairs: dict[str, list[str]] = {}
    for entry in document["$defs"]["light"]["anyOf"]:
        pattern = entry["properties"]["repo"]["pattern"]
        repo = re.sub(r"\[(.)(.)\]", lambda found: found.group(2), pattern.strip("^$"))
        pairs.setdefault(repo, []).append(entry["properties"]["workflow"]["const"])
    assert {repo: tuple(found) for repo, found in pairs.items()} == dict(light.LIGHT)
    assert light.workflows_of("DFXSWISS/Agent") == light.LIGHT["dfxswiss/agent"]
    # every workflow that takes `base` is a light workflow of its repository
    assert all(workflow in light.LIGHT[repo] for repo, workflow in light.WITH_BASE)
    assert light.takes_base("DFXswiss/App", "pr.yml")
    assert not light.takes_base("DFXswiss/agent", "platform-pr-check.yml")


def test_the_light_runs_are_named_as_github_names_the_light_workflows_runs() -> None:
    """`light.RUNS` names the runs of `light.LIGHT` as the reader keeps them (`hub.core_check.workflow`): the same
    repositories, one name per workflow, and for this repository the `name:` of each light workflow file, which GitHub
    gives its runs; the canceller's workflow is none of them."""
    assert set(light.RUNS) == set(light.LIGHT)
    assert all(len(light.RUNS[repo]) == len(light.LIGHT[repo]) for repo in light.LIGHT)
    workflows = CONTRACTS.parent / ".github" / "workflows"
    named: list[str] = []
    for file in (*light.LIGHT["dfxswiss/agent"], "ci-cancel.yml"):
        found = re.search(r"^name: (.+)$", (workflows / file).read_text(encoding="utf-8"), re.MULTILINE)
        assert found is not None, file
        named.append(found.group(1).strip())
    assert (tuple(named[:-1]), named[-1]) == (light.RUNS["dfxswiss/agent"], "ci cancel")
    assert light.runs_of("DFXswiss/Agent") == ("platform-pr-check", "platform-static")
    assert light.runs_of("DFXswiss/App") == ("PR CI",)
    assert light.runs_of("invented-org/other") == ()


def test_a_coordinated_pull_request_names_its_branch(ops: Ops) -> None:
    now = _now(ops)
    task, _session = _on(ops)
    repo = _pull(ops, task)
    _checks(ops, repo, "pending", built=now, triage=None)
    ops.desk.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || '{\"fork\": false}'::jsonb WHERE repo_id = %s", repo
    )
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now)
    assert found is not None
    # the invented repository has no light checks
    assert (found[0].branch, found[0].base, found[0].light) == ("feature", "develop", ())


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_a_stale_failure_wakes_nobody_and_a_red_run_is_re_run_once(ops: Ops) -> None:
    """ADR-1467 on the real path: the failure of an older head on the head is left out (the head waits for its checks,
    the count kept), a red run the hub may re-run gets the job `rerun` once, the same attempt still red waits, and
    after a re-run that failed again comes `fix_checks`; the switch off reads the checks as before."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=601, at=now)
    _review(ops, repo, 2, "no_defect", comment=602, at=now)
    stale = {"stale": 1, "red": False, "checks": "pending", "rerun": []}
    _checks(ops, repo, "failure", built=now, red=True, triage=stale)
    assert _sweep(ops, now) == 0
    state = _state(ops, task)
    assert (state.step, state.order, state.stale) == ("checks", None, 1)
    red = {"stale": 1, "red": True, "checks": "failure", "rerun": [[77, 1]]}
    _checks(ops, repo, "failure", built=now, red=True, triage=red)
    assert _sweep(ops, now) == 1
    rerun = _state(ops, task)
    assert rerun.order is not None
    assert (rerun.step, rerun.order.kind, rerun.order.runs, rerun.reran, rerun.rounds) == (
        "rerun",
        "rerun",
        ((77, 1),),
        ((77, 1),),
        0,
    )
    [job] = _jobs(ops)
    assert f'{{"repo": "{REPO}", "run_id": 77}} (attempt 1)' in job["text"]
    _post(ops, job["id"], session)
    _turn(ops, session)
    assert _sweep(ops, now + timedelta(minutes=5)) == 0  # the re-run has not shown yet
    with ops.hub.pool.connection() as connection:
        off = store.facts(connection, UUID(task), features.Switches("prd"), now)
    assert off is not None
    assert (off[0].ci, off[0].rerun, off[0].stale) == ("failure", (), 0)
    _checks(ops, repo, "failure", built=now + timedelta(minutes=6), red=True, triage={**red, "rerun": [[77, 2]]})
    assert _sweep(ops, now + timedelta(minutes=6)) == 1  # the re-run failed again
    fixing = _state(ops, task)
    assert fixing.order is not None
    assert (fixing.step, fixing.order.kind, fixing.rounds) == ("fixing", "fix_checks", 1)


def _red_head(ops: Ops, *, fork: bool) -> tuple[str, str, datetime]:
    """A task whose pull request has two clean reviews and one red run: task, repository and time."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=701, at=now)
    _review(ops, repo, 2, "no_defect", comment=702, at=now)
    red = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}
    _checks(ops, repo, "failure", built=now, red=True, triage=red, more={"fork": fork})
    return task, repo, now


def _writing(ops: Ops, monkeypatch: pytest.MonkeyPatch, *, on: bool = True) -> None:
    """The hub's full writer is registered for the organization, and its switches are on (or `hub_pr_live` is off)."""
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({UUID(ops.desk.org): live.Unconfigured()})])
    kept = ops.hub.app.state.hub
    switches = kept.config.features
    both = {features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}
    found = switches.on | both if on else (switches.on | both) - {features.HUB_PR_LIVE}
    config = dataclasses.replace(kept.config, features=features.Switches(switches.environment, frozenset(found)))
    ops.hub.app.state.hub = dataclasses.replace(kept, config=config)


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_a_red_run_the_hub_re_runs_itself_gives_no_session_a_job(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1661 step 5 on the real path: with the hub's writer on, exactly one path re-runs the head."""
    task, _repo, now = _red_head(ops, fork=False)
    _writing(ops, monkeypatch)
    assert _sweep(ops, now) == 0
    waiting = _state(ops, task)
    assert (waiting.order, waiting.reran, waiting.rerun_since) == (None, ((77, 1),), now)
    assert not machine.ordered_rerun(_driver(ops, task), HEAD)  # the hub's re-run goes on
    # switched off before the hub claimed it: nothing is lost, the session gets the job
    _writing(ops, monkeypatch, on=False)
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "rerun"
    assert machine.ordered_rerun(_driver(ops, task), HEAD)


@pytest.mark.parametrize("case", ["off", "fork", "no_writer"])
@pytest.mark.usefixtures("comments_decide")
def test_the_session_keeps_the_job_where_the_hub_re_runs_nothing(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The switch off, a fork's pull request (the planner re-runs none) or an organization without a writer."""
    task, _repo, now = _red_head(ops, fork=case == "fork")
    _writing(ops, monkeypatch, on=case != "off")
    if case == "no_writer":
        monkeypatch.setattr(live, "WRITER", [live.OrgWriters()])
    assert _sweep(ops, now) == 1
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "rerun"


@pytest.mark.usefixtures("comments_decide")
def test_a_head_the_hub_re_ran_gets_no_second_re_run_after_the_switch_went_off(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, repo, now = _red_head(ops, fork=False)
    key = "e" * 64
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ci_rerun', %s, 'live', '{}', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        HEAD,
        key,
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'claimed', %s)",
        str(uuid7()),
        ops.desk.org,
        key,
        now,
    )
    _writing(ops, monkeypatch, on=False)
    assert _sweep(ops, now) == 0
    assert _state(ops, task).order is None
    later = now + machine.RERUN_WAIT + timedelta(seconds=1)
    red = {"stale": 0, "red": True, "checks": "failure", "rerun": [[77, 1]]}
    _checks(ops, repo, "failure", built=later, red=True, triage=red, more={"fork": False})  # the facts are read again
    assert _sweep(ops, later) == 1  # it did not help: the fix
    fixing = _state(ops, task).order
    assert fixing is not None
    assert fixing.kind == "fix_checks"


def test_auto_merge_builds_the_facts_of_the_coordinator_s_pull_request(ops: Ops) -> None:
    """A pull request the coordinator serves gets its facts built like an auto-merge candidate, also when only its
    title links it to the task (no involvement row); without the mode it is not due."""
    task, _session = _on(ops)
    repo = _pull(ops, task)
    with ops.hub.pool.connection() as connection:
        found = {(str(pull.repo_id), pull.number): pull for pull in hubfacts.due(connection, _now(ops), limit=100)}
    assert found[(repo, NUMBER)].coordinated is True  # its build reads the triage of ADR-1467
    _off(ops, task)
    with ops.hub.pool.connection() as connection:
        due = [(str(pull.repo_id), pull.number) for pull in hubfacts.due(connection, _now(ops), limit=100)]
    assert (repo, NUMBER) not in due


def test_a_repository_read_only_for_the_overview_is_neither_built_nor_coordinated(ops: Ops) -> None:
    """A repository moved from `core_repos.json` into the overview setting of ADR-1516 (`coordinated` false) keeps its
    task links (E-66), but the hub builds no facts of its pull requests and the coordinator has none to act on."""
    now = _now(ops)
    task, _session = _on(ops)
    repo = _pull(ops, task)
    _checks(ops, repo, "pending", built=now, triage=None)
    with ops.hub.pool.connection() as connection:
        assert store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now) is not None
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    with ops.hub.pool.connection() as connection:
        due = [(str(pull.repo_id), pull.number) for pull in hubfacts.due(connection, now, limit=100)]
        assert store.facts(connection, UUID(task), ops.hub.app.state.hub.config.features, now) is None
    assert (repo, NUMBER) not in due


def test_the_hub_s_state_stays_at_the_hub(ops: Ops) -> None:
    """A mode the hub runs itself keeps its state at the hub (ADR-1417, rule E-76): the device state names the mode
    without its state (and stays valid against its contract), and a device's driver report for it is refused."""
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1
    before = _state(ops, task)
    device = ops.fleet.client(ops.device)
    answer = device.get("/v1/device/state")
    assert answer.status_code == 200, answer.text
    [mode] = answer.json()["task_modes"]["tasks"][task]
    assert (mode["mode"], mode["driver"]) == ("coordinator", None)
    # the hub's turn rules of the mode, which the device carries out (ADR-1417 addendum of 2026-12-21)
    assert mode["turns"] == {
        "answer_turn_end": False,
        "quiet_operations": ["browser.close", "mac.release", "subagent.stop", "workvm.release"],
        "wake_on_stopped_child": False,
    }
    report = {"step": "woken", "counters": {"runs": 1}, "next_at": None, "at": "2099-01-01T00:00:00.000Z"}
    refused = device.put(f"/v1/device/tasks/{task}/modes/coordinator/driver", json={"driver": report})
    assert refused.status_code == 404
    assert _state(ops, task) == before


def test_one_task_s_failure_never_stops_the_sweep(ops: Ops) -> None:
    """A task whose stored state cannot be read is logged, counted and left; the pass decides the other tasks."""
    now = _now(ops)
    broken, _one = _on(ops)
    good, session = _on(ops)
    _pull(ops, good)
    _session(ops, session, "idle")
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = '{\"step\": \"woken\"}' WHERE task_id = %s AND mode = 'coordinator'",
        broken,
    )
    jobs._after[0] = store.FIRST
    assert _sweep(ops, now) == 1  # the good task got its job
    assert _state(ops, good).step == "review_1"
    left = _driver(ops, broken)
    assert left["step"] == "woken"
    assert left[failing.FAILED][failing.NEWEST]["count"] == 1  # the hub keeps no pull request of it (`test_failing.py`)


def test_the_sweep_takes_every_task_in_turn(ops: Ops) -> None:
    """More tasks than one pass takes: each pass goes on after the last task of the pass before and round to the first
    ones, whether a task's state changed or not, so none starves."""
    tasks = sorted(UUID(_on(ops)[0]) for _ in range(3))
    with ops.hub.pool.connection() as connection:
        assert store.candidates(connection, 2) == tasks[:2]
        assert store.candidates(connection, 2, tasks[1]) == [tasks[2], tasks[0]]
        assert store.candidates(connection, 5, tasks[1]) == [tasks[2], tasks[0], tasks[1]]  # each task once
        assert store.candidates(connection, 2, tasks[2]) == tasks[:2]
    jobs._after[0] = tasks[1]
    _sweep(ops, _now(ops))
    assert jobs._after[0] == tasks[1]  # taken as tasks[2], tasks[0], tasks[1]: the next pass starts after the last one


def test_the_jobs_take_the_room_the_monitor_notices_leave_in_one_answer(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One answer of `GET /v1/device/notices` holds at most `LIST_MAX` notices (`routes._listed`): the monitor's prompt
    first, then as many jobs as still fit, the oldest first; the rest come with a later fetch, once these are
    delivered. Both jobs are of one device and wait for idle sessions, so only the room keeps one back."""
    now = _now(ops)
    first, one = _on(ops)
    second, two = _on(ops)
    repo = _pull(ops, first)
    _another(ops, second, repo, NUMBER + 1, "d" * 40)
    _session(ops, one, "idle")
    _session(ops, two, "working")  # its job is ordered a pass later: the newer one
    assert _sweep(ops, now) == 1
    _session(ops, two, "idle")
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    _orchestrator(ops)
    notice = _insert(ops, first, "degraded", now)

    def listed() -> list[tuple[str, str]]:
        answer = ops.fleet.client(ops.device).get("/v1/device/notices")
        assert answer.status_code == 200, answer.text
        return [(item["kind"], item["id"]) for item in answer.json()["notices"]]

    monitor, older, newer = listed()
    assert monitor == ("monitor", notice)
    assert [item["session_id"] for item in _jobs(ops)] == [one, two]
    monkeypatch.setattr(notice_routes, "LIST_MAX", 2)
    assert listed() == [monitor, older]
    assert _post(ops, older[1], one).json() == {"state": "delivered"}
    assert listed() == [monitor, newer]
    monkeypatch.setattr(notice_routes, "LIST_MAX", 1)
    assert listed() == [monitor]  # no room left for a job
    assert _put(ops, notice).status_code == 200
    assert listed() == [newer]


def _copied(kind: int) -> str:
    """The SQL of the ID of copy `n`: a task's (0), its session's (1) or its job's (2)."""
    return f"'0193003{kind}-0000-7000-8000-' || lpad(n::text, 12, '0')"


HUNDRED = (
    f"INSERT INTO hub.task SELECT (jsonb_populate_record(t, jsonb_build_object('id', {_copied(0)}, 'number', n, 'rank',"
    " hub.rank_head(n)))).* FROM hub.task t, generate_series(2, 100) n WHERE t.id = %s",
    f"INSERT INTO hub.session SELECT (jsonb_populate_record(s, jsonb_build_object('id', {_copied(1)}, 'task_id',"
    f" {_copied(0)}))).* FROM hub.session s, generate_series(2, 100) n WHERE s.task_id = %s",
    f"INSERT INTO hub.task_mode SELECT (jsonb_populate_record(m, jsonb_build_object('task_id', {_copied(0)},"
    f" 'driver_state', jsonb_set(m.driver_state, '{{order,id}}', to_jsonb({_copied(2)}))))).*"
    " FROM hub.task_mode m, generate_series(2, 100) n WHERE m.task_id = %s",
)
"""A task whose job is ordered, its idle session and its mode, copied 99 times: 100 tasks with a job each."""


def test_one_answer_holds_at_most_100_notices(ops: Ops) -> None:
    """With the limit as it is: beside the monitor's prompt 99 of 100 waiting jobs fit, and all 100 without it."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _sweep(ops, _now(ops)) == 1
    for statement in HUNDRED:
        ops.desk.execute(statement, task)
    _orchestrator(ops)
    notice = _insert(ops, task, "degraded", _now(ops))

    def listed() -> list[str]:
        answer = ops.fleet.client(ops.device).get("/v1/device/notices")
        assert answer.status_code == 200, answer.text
        assert len({item["id"] for item in answer.json()["notices"]}) == len(answer.json()["notices"])
        return [item["kind"] for item in answer.json()["notices"]]

    assert listed() == ["monitor"] + ["coordinator"] * 99
    assert _put(ops, notice).status_code == 200
    assert listed() == ["coordinator"] * 100
