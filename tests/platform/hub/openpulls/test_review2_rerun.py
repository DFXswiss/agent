"""U-HUB-openpulls-review2: a head whose Review 2 names another model than the hub decides for its base is brought to a
new Review 2 by the guard of open pull requests (ADR-1882 decision 8 as amended on 2026-12-21, ADR-1517 section 7;
`agent_hub.openpulls.store.review2_due`, `agent_hub.notices.pull.text`), against a real PostgreSQL.

Red on the old state: an idle task told once of its head was not told again within the hour, its notice did not name
Review 2 or its model, and a task whose start for the head had ended got `gave_up` instead of a new session."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.agents import acceptance, review2_fallback
from agent_hub.automerge.rules import policy
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices import pull
from agent_hub.openpulls import jobs, store, wakes
from agent_hub.pulls import a38_reviews
from agent_hub.pulls import reader as pulls_reader
from agent_hub.pulls import store as pulls_store
from agent_hub.pulls.graphql import Comment, Pull
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import OPEN_PULL_REASON
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NEXT_HEAD,
    NUMBER,
    _delivered,
    _main_sessions,
    _notices,
    _now,
    _post,
    _pull,
    _session,
    _steps,
)
from tests.platform.hub.openpulls.test_openpulls import _sweep as _sweep_with
from tests.platform.hub.openpulls.test_wakes import (
    AGAIN,
    APP,
    Scene,
    _adopted,
    _closed,
    _kinds,
    _left_by_the_hub,
    _opened_by,
    _shown,
)
from tests.platform.hub.operations.support import Ops

SERVED = "dfxswiss/invented-core"
"""A repository the shipped approval policy serves (`DFXswiss/*`), whose base `develop` names a preferred model."""
DEVELOP = policy.load().rule.bases["develop"]
PREFERRED = str(DEVELOP.review2_preferred)
OTHER = str(DEVELOP.review2_model)


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """Every test starts the sweep at the first pull request (the position is the process's own)."""
    jobs._after[0] = store.FIRST


@pytest.fixture(autouse=True)
def _accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The release accepts the preferred model's program and every device the hub gives gate work takes the decision
    (`policy.gates_take_decision`, ADR-1932 section 2 as amended on 2026-12-22): the hub decides the preferred model
    for `develop`."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == DEVELOP.review2_program)
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)


LIVE_READ = review2_fallback.unstartable_pulls
"""The live read of ADR-1882's second amendment of 2026-12-23 (`review2_fallback.unstartable_pulls`)."""


@pytest.fixture(autouse=True)
def _startable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every task here can start the preferred model, as if its owner held a record of the family; the case of a task
    that cannot is `test_a_review2_of_the_base_model_is_not_due_for_a_task_that_cannot_start_the_preferred_one`."""
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _connection, _pulls: {})


def _review2(
    ops: Ops,
    repo: str,
    at: datetime,
    *,
    model: str | None,
    read: bool = True,
    result: str = "no_defect",
    head: str = HEAD,
    author: str = "dev-one",
    blocks: bool | str | None = "default",
    record: bool = False,
) -> int:
    """A Review 2 record of the head as the reader keeps it (`hub.core_review` with its model, #1947, and whether it
    blocks the merge, `pulls.store.blocks_merge_of`); by default of the pull request's author (`dev-one`, `_pull`), a
    record with defects blocking, one without clearing, an invalid one without a flag. Its comment ID; with `record`
    the row of a review record instead (`record_id`, no comment: 0)."""
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    flag = {"no_defect": False, "defects": True, "invalid": None}[result] if blocks == "default" else blocks
    comment = None if record else int(at.timestamp() * 1000) % 2_000_000_000 + 1
    record_id = str(uuid7()) if record else None
    if record_id is not None:
        ops.desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, gen_random_uuid(), %s, %s, 'review', %s,"
            " gen_random_uuid(), gen_random_uuid(), %s, 2, 1, ARRAY['model-one'], %s, 0, 0)",
            record_id,
            ops.desk.org,
            repo,
            NUMBER,
            head,
            at,
            defects or 0,
        )
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result,"
        " defects, author, at, read_at, model, model_read, blocks_merge)"
        " VALUES (%s, %s, %s, %s, %s, %s, 2, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        comment,
        record_id,
        head,
        result,
        defects,
        author,
        at,
        at,
        model,
        read,
        flag,
    )
    return comment or 0


def _sweep(ops: Ops, now: datetime) -> dict[str, int]:
    """One pass of the guard with the test hub's switches without `records_decide`: the Review 2 rows of these cases are
    review comments, which count only while it is off (`agent_hub.pulls.review_source`)."""
    every = ops.hub.app.state.hub.config.features
    return _sweep_with(ops, now, features.Switches(every.environment, every.on - {features.RECORDS_DECIDE}))


def _orders(ops: Ops, repo: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT kind, session_id::text, head_sha, review2_model FROM hub.core_pull_order WHERE repo_id = %s"
        " ORDER BY ordered_at, id",
        repo,
    )
    return found


def _due(ops: Ops, repo: str, *, decides: bool = False) -> str | None:
    """The model a new Review 2 of the head must run with (`store.review2_due`), with `decides` the switch
    `records_decide` (`store.Pull.decides`)."""
    with ops.hub.pool.connection() as connection:
        found = store.read_pull(connection, UUID(repo), NUMBER)
        assert found is not None
        return store.review2_due(connection, replace(found, decides=decides))


def test_the_review2_the_guard_counts_is_of_the_source_the_switch_counts(ops: Ops) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding": while `records_decide` is on only a review
    record's Review 2 row counts (`review_source.row`) - a comment parsed before the activation is history and orders
    nothing - and after the way back only a comment's row counts, the records' rows are history."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _review2(ops, repo, now, model=OTHER)  # a comment of another model, parsed before the activation
    assert (_due(ops, repo), _due(ops, repo, decides=True)) == (PREFERRED, None)
    _review2(ops, repo, now + timedelta(seconds=1), model=OTHER, record=True)
    assert _due(ops, repo, decides=True) == PREFERRED  # the record of another model: the gate refuses it
    _review2(ops, repo, now + timedelta(seconds=2), model=PREFERRED)  # a newer comment of the decided model
    assert (_due(ops, repo), _due(ops, repo, decides=True)) == (None, PREFERRED)  # the comment counts only off
    # a head keeps one record per run (`pull_record_review`): the same record, of the decided model
    ops.desk.execute(
        "UPDATE hub.core_review SET model = %s WHERE repo_id = %s AND record_id IS NOT NULL", PREFERRED, repo
    )
    _review2(ops, repo, now + timedelta(seconds=4), model=OTHER)  # after the way back the comments decide again
    assert (_due(ops, repo), _due(ops, repo, decides=True)) == (PREFERRED, None)


def test_an_idle_task_told_before_is_told_at_once_of_the_new_review2(ops: Ops) -> None:
    """A finished task whose idle session was handed the guard's notice of the head minutes ago: once the head's
    Review 2 names another model than the decided one, the next pass tells it at once with a notice that names the
    model, once per pull request and head; the hourly repeat names it as well, and a new head starts anew."""
    now = _now(ops)
    task, session = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _session(ops, session, "idle", now)
    assert _sweep(ops, now + LATER) == {"notice": 1}
    [first] = _notices(ops)
    assert first["text"] == pull.text("notice", SERVED, NUMBER, HEAD, recorded=True)  # the test hub: records decide
    assert _post(ops, first["id"], session).json() == {"state": "delivered"}
    _review2(ops, repo, now, model=OTHER)
    assert _due(ops, repo) == PREFERRED
    assert _sweep(ops, now + LATER) == {"notice": 1}  # at once, not an hour after the first notice
    assert _orders(ops, repo) == [("notice", session, HEAD, None), ("notice", session, HEAD, PREFERRED)]
    [told] = _notices(ops)
    # the test hub runs with `records_decide` on: the new Review 2 is a record, no comment, and with the notice record
    # on the session gives its notice record
    assert told["text"] == pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED, records=True, recorded=True)
    assert pull.RECORD_GIVEN in told["text"]
    assert pull.COMMENT_POSTED not in told["text"]
    codes = ops.desk.rows("SELECT codes FROM hub.pull_record WHERE kind = 'notice'")
    assert sorted(row[0] for row in codes) == [["told"], ["told", "review2_model"]]  # both at the fixed clock
    assert f"model_id `{PREFERRED}`" in told["text"]
    assert "new Review 2" in told["text"]
    assert told["text"].endswith(pull.RULE)
    assert _sweep(ops, now + LATER) == {"told": 1}  # once per pull request and head
    assert _post(ops, told["id"], session).json() == {"state": "delivered"}
    assert _sweep(ops, now + LATER) == {"told": 1}
    assert _sweep(ops, now + LATER + store.REPEAT_AFTER) == {"notice": 1}
    assert _orders(ops, repo)[-1] == ("notice", session, HEAD, PREFERRED)  # the repeat names the model too
    assert _steps(ops, task) == ["notice", "delivered", "notice", "delivered", "notice"]
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEXT_HEAD, repo)
    assert _due(ops, repo) is None  # the new head has no Review 2 of another model


def test_each_task_of_one_head_is_told_at_once_of_the_new_review2(ops: Ops) -> None:
    """Two tasks at one unchanged head: another task adopted it and was told of the model, then it was closed, so the
    first one is responsible again. Red without the task in `store._TOLD_REVIEW2`: the first one waited for the hour of
    its own last notice, which named no model."""
    now = _now(ops)
    task, session = ops.session()
    repo = _pull(ops, task, role=None, name=SERVED)
    _session(ops, session, "idle", now)
    at = now + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _delivered(ops, session, now)
    other, adopting = _adopted(ops, Scene(task, session, repo, now))
    _session(ops, adopting, "idle", now)
    _review2(ops, repo, now, model=OTHER)
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    _delivered(ops, adopting, now)
    _closed(ops, other)
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    told = [(session, None), (adopting, PREFERRED), (session, PREFERRED)]
    assert _orders(ops, repo) == [("notice", of, HEAD, model) for of, model in told]
    _delivered(ops, session, now)
    assert _sweep(ops, at + timedelta(minutes=1)) == {"told": 1}  # once per task


def _own_with_another_model(ops: Ops) -> Scene:
    """An idle task with an own pull request whose Review 2 names another model than the decided one. It is a review
    record, and the guard runs with the test hub's own switches (`_sweep_with`): the list of the notices judges an own
    order again with them, so both must count the same Review 2."""
    now = _now(ops)
    task, session = ops.session()
    repo = _opened_by(ops, _pull(ops, task, role=None, name=SERVED, changed=now), APP)
    _session(ops, session, "idle", now)
    _review2(ops, repo, now, model=OTHER, author=APP, record=True)
    return Scene(task, session, repo, now)


def test_the_first_order_of_a_new_review2_counts_as_a_wake(ops: Ops) -> None:
    """ADR-1517 section 10: of an own pull request the order keeps the open step, so it is one of the wakes of that
    state. Red before: it named no step, and the session got one wake more than the limit allows."""
    scene = _own_with_another_model(ops)
    repo, session = scene.repo, scene.session
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    for _ in range(wakes.MAX_WAKES):
        assert _sweep_with(ops, at) == {"notice": 1}
        _delivered(ops, session, at)
        at += AGAIN
    assert _sweep_with(ops, at) == {"limit": 1}
    assert _kinds(ops, scene) == [("notice", "review2_missing")] * wakes.MAX_WAKES + [("limit", "review2_missing")]
    assert [row[3] for row in _orders(ops, repo)] == [PREFERRED] * wakes.MAX_WAKES + [None]


def _told_of_the_model(ops: Ops) -> tuple[Scene, datetime]:
    """The hub stopped leading the pull request, and the word of it waits for the session with the preferred model."""
    scene = _own_with_another_model(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at, SERVED)
    assert _sweep_with(ops, at) == {"notice": 1}
    [word] = _notices(ops)
    assert pull.LEFT_BY_HUB in word["text"]
    assert PREFERRED in word["text"]
    return scene, at + timedelta(minutes=1)


def _reviewed_with(ops: Ops, scene: Scene, model: str) -> None:
    """The counted Review 2 of the head names `model` now."""
    ops.desk.execute("UPDATE hub.core_review SET model = %s WHERE repo_id = %s", model, scene.repo)


@pytest.mark.parametrize("due", [None, OTHER])
def test_the_word_with_a_model_no_longer_due_is_replaced(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, due: str | None
) -> None:
    """ADR-1517 section 13. Red before: the word was on offer no more, but it was never retired and held back every
    other order of the head, so the session got neither the word nor the right model."""
    scene, at = _told_of_the_model(ops)
    [word] = _notices(ops)
    assert _sweep_with(ops, at) == {"told": 1}  # it still holds: never ordered twice
    assert [notice["id"] for notice in _notices(ops)] == [word["id"]]
    if due is None:
        _reviewed_with(ops, scene, PREFERRED)
    else:
        _reviewed_with(ops, scene, "invented-model")
        monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _connection, keys: dict.fromkeys(keys, due))
    assert _notices(ops) == []
    assert _sweep_with(ops, at) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.LEFT_BY_HUB in notice["text"]
    assert PREFERRED not in notice["text"]
    assert (due is None) is ("model_id" not in notice["text"])
    assert _orders(ops, scene.repo) == [("notice", None, HEAD, PREFERRED), ("notice", scene.session, HEAD, due)]
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]
    assert _sweep_with(ops, at) == {"told": 1}
    _delivered(ops, scene.session, at)
    assert "notice" not in _sweep_with(ops, at + timedelta(minutes=1))  # once per switch-off


def test_the_stale_word_is_replaced_right_after_a_turn(ops: Ops) -> None:
    """The end of the session's turn brings the decision: it does not wait for the ten minutes of a rest."""
    scene, at = _told_of_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    _session(ops, scene.session, "working", at)
    assert _sweep_with(ops, at) == {"left": 1}
    _session(ops, scene.session, "idle", at)
    assert _sweep_with(ops, at + timedelta(seconds=1)) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.LEFT_BY_HUB in notice["text"]


def test_a_stale_word_its_device_reports_right_now_is_left_to_the_report(ops: Ops) -> None:
    """The report holds the order's row: the guard neither waits for it nor orders a second one."""
    scene, at = _told_of_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.core_pull_order WHERE repo_id = %s FOR UPDATE", (scene.repo,))
        _sweep_with(ops, at)
        assert _steps(ops, scene.task) == ["notice"]
    assert _sweep_with(ops, at) == {"notice": 1}
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]


def test_two_passes_at_once_replace_the_stale_word_once(ops: Ops) -> None:
    scene, at = _told_of_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    with transaction(ops.hub.pool) as connection:
        place = (connection, UUID(scene.repo), NUMBER, at)
        first = store.step(*place, online_seconds=90, effects=Effects(), decides=True)
        assert first.kind == "notice"
        assert _sweep_with(ops, at) == {"busy": 1}
    assert _sweep_with(ops, at) == {"told": 1}
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]


@pytest.mark.parametrize("lost", ["moved", "failed"])
def test_a_word_with_a_model_that_can_no_longer_be_handed_is_still_owed(ops: Ops, lost: str) -> None:
    """A person has the next step meanwhile. Red before: the word was never taken back, so it counted as told."""
    scene, at = _told_of_the_model(ops)
    if lost == "moved":  # the new head has no Review 2, so the word comes without a model
        ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEXT_HEAD, scene.repo)
    else:
        _session(ops, scene.session, "failed", at)
        at += LATER
    _shown(ops, scene, "release", actor="person", kind="owner")
    assert _sweep_with(ops, at) == ({"notice": 1} if lost == "moved" else {"left": 1})
    assert _steps(ops, scene.task)[:2] == ["notice", "retired"]
    if lost == "failed":  # no start while a person has the step; the session itself is told once it is back
        _session(ops, scene.session, "idle", at)
        assert _sweep_with(ops, at) == {"notice": 1}
    [notice] = _notices(ops)
    assert notice["session_id"] == scene.session
    assert pull.LEFT_BY_HUB in notice["text"]
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]


def _started_with_the_model(ops: Ops) -> tuple[Scene, str, datetime]:
    """The hub stopped leading the pull request of a task without a session, and the start of its new session names the
    preferred model; that session rests, and no device took its notice yet."""
    scene = _own_with_another_model(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at, SERVED)
    assert _sweep_with(ops, at) == {"start": 1}
    started = str(_main_sessions(ops, scene.task)[1][0])
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, started)
    _session(ops, started, "idle", at)
    return scene, started, at


def test_a_start_with_the_right_model_taken_back_for_its_step_is_no_debt(ops: Ops) -> None:
    """Also once that Review 2 is there. Red before: the session got the word while the checks ran."""
    scene, _started, at = _started_with_the_model(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    at += LATER
    assert _sweep_with(ops, at) == {"left": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    _reviewed_with(ops, scene, PREFERRED)
    _shown(ops, scene, "release", actor="person", kind="owner")
    assert _sweep_with(ops, at + timedelta(minutes=1)) == {"left": 1}
    assert _notices(ops) == []


def test_a_start_with_another_model_is_not_replaced_beyond_the_next_step(ops: Ops) -> None:
    """Red before: the new session got a notice although only a person had the next step."""
    scene, _started, at = _started_with_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    _shown(ops, scene, "release", actor="person", kind="owner")
    assert _sweep_with(ops, at + timedelta(minutes=1)) == {"left": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    assert _notices(ops) == []


def test_the_stale_word_of_a_session_the_hub_started_is_replaced(ops: Ops) -> None:
    """The word came with the start of a new session, whose notice no device took yet: that session gets the new one."""
    scene, started, at = _started_with_the_model(ops)
    [word] = _notices(ops)
    assert pull.LEFT_BY_HUB in word["text"]
    assert PREFERRED in word["text"]
    _reviewed_with(ops, scene, PREFERRED)
    at += timedelta(minutes=1)
    assert _sweep_with(ops, at) == {"notice": 1}
    [notice] = _notices(ops)
    assert notice["session_id"] == started
    assert pull.LEFT_BY_HUB in notice["text"]
    assert PREFERRED not in notice["text"]
    assert _steps(ops, scene.task) == ["start", "retired", "notice"]
    assert _sweep_with(ops, at + LATER) == {"told": 1}


def test_the_stale_word_holds_no_start_of_a_closed_task_back(ops: Ops) -> None:
    scene, at = _told_of_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    _closed(ops, scene.task)
    _session(ops, scene.session, "stopped", at)
    assert _sweep_with(ops, at + LATER) == {"start": 1}
    assert _orders(ops, scene.repo)[-1][3] is None


def test_the_stale_word_is_owed_again_once_no_other_task_drives(ops: Ops) -> None:
    """Another open task in the mode drives the pull request meanwhile, so nobody is told until that one is out."""
    scene, at = _told_of_the_model(ops)
    _reviewed_with(ops, scene, PREFERRED)
    other, _session_id = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', '2026-01-01T00:00:00Z')",
        str(uuid7()),
        ops.desk.org,
        scene.repo,
        NUMBER,
        other,
    )
    mode = f"/v1/tasks/{other}/modes/coordinator"
    assert ops.scene.writer.browser.put(mode, json={}).status_code == 200
    assert _sweep_with(ops, at) == {"left": 1}
    assert _notices(ops) == []
    assert ops.scene.writer.browser.delete(mode).status_code == 200
    assert _sweep_with(ops, at) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.LEFT_BY_HUB in notice["text"]


def test_what_comes_before_the_new_review2_is_named_first(ops: Ops) -> None:
    """Red before: the notice left the open step out and ordered Review 2 for a head with a red check."""
    scene = _own_with_another_model(ops)
    _shown(ops, scene, "draft", "checks_red")
    assert _sweep_with(ops, scene.ended + LATER) == {"notice": 1}
    [notice] = _notices(ops)
    assert notice["text"] == pull.text(
        "notice", SERVED, NUMBER, HEAD, PREFERRED, records=True, recorded=True, next_step="checks_red"
    )
    assert _kinds(ops, scene) == [("notice", "checks_red")]
    assert [row[3] for row in _orders(ops, scene.repo)] == [PREFERRED]


def test_a_check_that_runs_holds_the_order_of_the_new_review2(ops: Ops) -> None:
    """Red before: the session was sent to Review 2 while the light checks of the head ran."""
    scene = _own_with_another_model(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep_with(ops, scene.ended + LATER) == {"left": 1}
    _shown(ops, scene, "draft")  # they passed
    assert _sweep_with(ops, scene.ended + LATER) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "review2_missing")]


def test_a_queued_merge_holds_the_first_order_of_the_new_review2(ops: Ops) -> None:
    """Red before: this order asked only for a step that runs before Review 2, so it woke the session while the merge
    waited in the queue, which refuses the head and then leaves the step to the session."""
    scene = _own_with_another_model(ops)
    _shown(ops, scene, actor="merge", kind="waiting")
    assert _sweep_with(ops, scene.ended + LATER) == {"left": 1}
    assert _kinds(ops, scene) == []
    _shown(ops, scene)  # the queue let it go
    assert _sweep_with(ops, scene.ended + LATER) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "review2_missing")]


def test_an_ended_task_gets_a_new_session_for_the_new_review2(ops: Ops) -> None:
    """A task whose session the hub started for the head ended again (`gave_up` would follow): a head whose Review 2
    names another model gets a new main session at once, once, whose notice names the model."""
    now = _now(ops)
    task, session = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _session(ops, session, "stopped", now)
    assert _sweep(ops, now + LATER) == {"start": 1}
    started = _main_sessions(ops, task)[1][0]
    _session(ops, started, "failed", now + LATER)
    _review2(ops, repo, now, model=OTHER)
    later = now + LATER + LATER
    assert _sweep(ops, later) == {"start": 1}
    third = _main_sessions(ops, task)[2]
    assert third[2] == OPEN_PULL_REASON
    assert [row[0::3] for row in _orders(ops, repo)] == [("start", None), ("start", PREFERRED)]
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, third[0])
    _session(ops, third[0], "idle", later)
    [notice] = _notices(ops)
    assert notice["text"] == pull.text("start", SERVED, NUMBER, HEAD, PREFERRED, records=True, recorded=True)
    assert "started this session" in notice["text"]
    _session(ops, third[0], "failed", later)
    assert _sweep(ops, later + LATER) == {"gave_up": 1}  # told once: the guard's own rule goes on
    assert _steps(ops, task) == ["start", "start", "gave_up"]


def test_a_notice_that_waits_undelivered_is_handed_first(ops: Ops) -> None:
    """While a notice of the head waits undelivered for the session, no second one is ordered; once it was handed,
    the next pass tells the session of the new Review 2."""
    now = _now(ops)
    task, session = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _session(ops, session, "idle", now)
    assert _sweep(ops, now + LATER) == {"notice": 1}
    _review2(ops, repo, now, model=OTHER)
    assert _sweep(ops, now + LATER) == {"told": 1}
    [waiting] = _notices(ops)
    assert _post(ops, waiting["id"], session).json() == {"state": "delivered"}
    assert _sweep(ops, now + LATER) == {"notice": 1}
    assert [row[3] for row in _orders(ops, repo)] == [None, PREFERRED]


def test_a_new_review2_is_due_when_the_gate_refuses_the_heads_own_review2_for_its_model(ops: Ops) -> None:
    """Due when the merge gate refuses the head's own Review 2 with `review2_model`: the record it counts - the newest
    valid one of the pull request's author at the head, an invalid one skipped for an older valid one - does not block
    the merge (no defect, or defects with `blocks_merge` false: the gate checks the model of a clearing record before
    its defects) and names another model, read by the reader. Never without a Review 2, for a counted record whose
    model is unread, for one that blocks (the gate's `review2_defects`), for one with defects whose flag is not stored
    yet, or for one of the decided model (the gate accepts it); a record of another poster counts for nothing."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    assert _due(ops, repo) is None  # no Review 2 yet
    _review2(ops, repo, now, model=None, read=False)
    assert _due(ops, repo) is None  # a row from before the reader read models: its model is unknown
    _review2(ops, repo, now + timedelta(seconds=1), model=None, result="invalid")
    assert _due(ops, repo) is None  # skipped: the unread one still counts
    _review2(ops, repo, now + timedelta(seconds=2), model=OTHER, result="defects")
    assert _due(ops, repo) is None  # it blocks: the gate refuses its defects first
    _review2(ops, repo, now + timedelta(milliseconds=2500), model=OTHER, result="defects", blocks=None)
    assert _due(ops, repo) is None  # whether it blocks is not stored yet
    _review2(ops, repo, now + timedelta(milliseconds=2700), model=OTHER, result="defects", blocks=False)
    assert _due(ops, repo) == PREFERRED  # defects that do not block: the gate refuses it for its model
    _review2(ops, repo, now + timedelta(seconds=3), model=PREFERRED)
    assert _due(ops, repo) is None  # the gate accepts it: no second Review 2
    _review2(ops, repo, now + timedelta(seconds=4), model=OTHER)
    assert _due(ops, repo) == PREFERRED  # the newest counts, as the gate refuses it although an older one passed
    _review2(ops, repo, now + timedelta(seconds=5), model=None, result="invalid")
    assert _due(ops, repo) == PREFERRED  # an invalid newer record is skipped
    _review2(ops, repo, now + timedelta(seconds=6), model=PREFERRED, author="someone-else")
    assert _due(ops, repo) == PREFERRED  # another poster's Review 2 is not the gate's
    _review2(ops, repo, now + timedelta(seconds=7), model=PREFERRED)
    assert _due(ops, repo) is None


def test_a_review2_of_the_base_model_is_not_due_for_a_task_that_fell_back(ops: Ops) -> None:
    """ADR-1882 amendment of 2026-12-23: once a task of the pull request fell back to the base's model
    (`hub.review2_fallback`), a Review 2 of that model counts, so the head is not due for a new one
    (`store._fallback_counts`); a Review 2 of a third model still is."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _review2(ops, repo, now, model=OTHER)
    assert _due(ops, repo) == PREFERRED  # no fallback yet: the gate refuses it for its model
    ops.desk.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " VALUES (%s, %s, %s, %s, %s, 'quota', %s)",
        str(uuid7()), task, DEVELOP.review2_program, PREFERRED, OTHER, now,
    )  # fmt: skip
    assert _due(ops, repo) is None
    _review2(ops, repo, now + timedelta(seconds=1), model="claude-opus-5-5")
    assert _due(ops, repo) == PREFERRED  # a third model counts for nothing


def test_a_review2_of_the_base_model_is_not_due_for_a_task_that_cannot_start_the_preferred_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 second amendment of 2026-12-23: neither the organization nor the owner of the pull request's task holds
    a record of the preferred model's family, so the hub decided the base's model for it before any reviewer was asked
    for: a Review 2 of that model is not due for a new one, without a recorded fallback."""
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", LIVE_READ)
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _review2(ops, repo, now, model=OTHER)
    assert _due(ops, repo) is None
    assert ops.desk.rows("SELECT 1 FROM hub.review2_fallback WHERE task_id = %s", task) == []
    # a third model counts for nothing, and the new Review 2 runs with the model decided for the pull request
    _review2(ops, repo, now + timedelta(seconds=1), model="claude-opus-5-5")
    assert _due(ops, repo) == OTHER


def test_the_base_model_decided_or_no_preferred_model_orders_nothing_new(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the release does not accept the preferred program, the decided model is the base's own: a Review 2 of it
    is no ground. A repository the policy does not serve, a base without a preferred model and a policy that does not
    load decide none."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    _review2(ops, repo, now, model=OTHER)
    assert _due(ops, repo) == PREFERRED
    monkeypatch.setattr(acceptance, "accepted", lambda program: False)
    assert _due(ops, repo) is None
    assert store.decided_preferred(SERVED, "develop") is None
    monkeypatch.setattr(acceptance, "accepted", lambda program: True)
    assert store.decided_preferred(SERVED, "develop") == PREFERRED
    assert store.decided_preferred("invented-org/invented-core", "develop") is None
    assert store.decided_preferred(SERVED, "staging") is None
    assert store.decided_preferred(SERVED, "feature-base") is None

    def broken(data: Any = None) -> policy.Policy:
        raise policy.PolicyInvalid("out of form")

    monkeypatch.setattr(policy, "load", broken)
    assert store.decided_preferred(SERVED, "develop") is None


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "a38_review_comments"
"""The shared review comments of the parsers' parity tests."""


@pytest.mark.parametrize(
    ("name", "flag"),
    [
        ("second-blocking", True),
        ("second-non-blocking", False),
        ("second-no-defect", False),
        ("second-v1", False),
        ("first-no-defect", None),
        ("second-v1-defects", None),
    ],
)
def test_the_reader_reads_whether_a_review2_blocks_the_merge_as_the_guard_does(name: str, flag: bool | None) -> None:
    """`pulls.store.blocks_merge_of` gives the guard's own signal of a valid Review 2 record
    (`guard_copy._second_run_merge_signal`); none for Review 1 and an invalid record."""
    body = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
    review = a38_reviews.read_comment(body)
    assert review is not None
    assert pulls_store.blocks_merge_of(body, review) is flag


def _written(ops: Ops, repo: str, comment: int, fixture: str, at: datetime) -> bool | None:
    """Write the comment `comment` with the body of `fixture` as the reader does (`pulls.store._write_reviews`) and
    answer its stored `blocks_merge`."""
    body = (FIXTURES / f"{fixture}.txt").read_text(encoding="utf-8")
    review = a38_reviews.read_comment(body)
    assert review is not None
    read = SimpleNamespace(body=body, comment_id=comment, author="dev-one", at=at)
    found = SimpleNamespace(id=UUID(repo), org_id=UUID(str(ops.desk.org)))
    with ops.hub.pool.connection() as connection, connection.transaction():
        pulls_store._write_reviews(
            connection, cast(Any, found), cast(Any, SimpleNamespace(number=NUMBER)), [(read, review)], at
        )
    [(flag,)] = ops.desk.rows("SELECT blocks_merge FROM hub.core_review WHERE comment_id = %s", comment)
    return cast(bool | None, flag)


def test_the_reader_writes_the_flag_in_the_rows_own_upsert(ops: Ops) -> None:
    """`pulls.store._write_reviews` writes `hub.core_review.blocks_merge` in the same upsert as the run and result: a
    valid Review 2 keeps the guard's signal, and the same comment read again as invalid or as Review 1 is written
    (the CHECK `core_review_blocks_merge` holds) with its flag cleared."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    comment = 4242
    assert _written(ops, repo, comment, "second-non-blocking", now) is False
    assert _written(ops, repo, comment, "second-blocking", now) is True
    assert _written(ops, repo, comment, "second-v1-defects", now) is None  # now invalid: cleared in the same write
    assert _written(ops, repo, comment, "second-non-blocking", now) is False
    assert _written(ops, repo, comment, "first-no-defect", now) is None  # now Review 1: cleared in the same write
    assert ops.desk.rows("SELECT run, result FROM hub.core_review WHERE comment_id = %s", comment) == [(1, "no_defect")]


def _read_pull(ops: Ops, repo: str, comment: int, fixture: str, at: datetime, *, classes: bool) -> None:
    """The reader writes the pull request in full with the one comment `comment` of the body of `fixture`
    (`pulls.store.write_pull`), under the switch `finding_classes` as its job takes it (`store.Context.classes`)."""
    body = (FIXTURES / f"{fixture}.txt").read_text(encoding="utf-8")
    head = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"  # the head the fixtures' comments name
    found = Pull(
        number=NUMBER,
        title="Invented change",
        author="dev-one",
        draft=True,
        labels=(),
        state="open",
        base="develop",
        head="feature",
        head_sha=head,
        base_sha=head,
        merged_by=None,
        created_at=at,
        updated_at=at,
        merged_at=None,
        closed_at=None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=1,
        comments=(Comment(comment_id=comment, author="dev-one", at=at, body=body),),
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
    )
    listed = pulls_store.Repo(
        id=UUID(repo),
        org_id=UUID(str(ops.desk.org)),
        full_name=SERVED,
        alias=None,
        default_branch="develop",
        read_error=None,
        reader="ok",
        reconcile_seconds=60,
        reader_reset_at=None,
        branches=("develop",),
    )
    context = pulls_store.Context(classes=classes)
    with ops.hub.pool.connection() as connection, connection.transaction():
        pulls_store.write_pull(connection, listed, found, context, cause="read", now=at)


@pytest.mark.parametrize("classes", [False, True])
def test_the_reader_keeps_a_review2_with_merge_blockers_only_with_the_switch(ops: Ops, classes: bool) -> None:
    """Review 1 of #2294 (D3): with the switch `finding_classes` on, a reader pass keeps a Review 2 that names
    `merge_blockers` as a valid record with its flag (a count above 0 blocks) and one that names `blocks_merge` as
    an invalid one; off, the count is invalid and the flag keeps its valid record."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    # the stored read is of the test's clock too: a read older than the row's writes nothing (ADR-4716)
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE repo_id = %s", now, repo)
    _read_pull(ops, repo, 5151, "blockers-second-two", now, classes=classes)
    query = "SELECT run, result, defects, blocks_merge FROM hub.core_review WHERE comment_id = %s"
    assert ops.desk.rows(query, 5151) == ([(2, "defects", 2, True)] if classes else [(2, "invalid", None, None)])
    _read_pull(ops, repo, 5252, "second-blocking", now + timedelta(seconds=1), classes=classes)
    assert ops.desk.rows(query, 5252) == ([(2, "invalid", None, None)] if classes else [(2, "defects", 2, True)])


def test_the_reader_takes_the_switch_finding_classes_from_its_job_s_features() -> None:
    """Review 1 of #2294 (D3): the reader's pass writes with the switch of its job's features (`reader.classes_on`);
    a context without features (a test's) is off."""

    def context(*on: str) -> Any:
        return SimpleNamespace(config=SimpleNamespace(features=features.Switches("local", frozenset(on))))

    assert pulls_reader.classes_on(context(features.FINDING_CLASSES)) is True
    assert pulls_reader.classes_on(context()) is False
    assert pulls_reader.classes_on(SimpleNamespace(config=SimpleNamespace(features=None))) is False
    assert pulls_reader.classes_on(SimpleNamespace()) is False


def _unflagged(ops: Ops, repo: str) -> bool:
    with ops.hub.pool.connection() as connection:
        stored = pulls_store.stored_pulls(connection, cast(Any, SimpleNamespace(id=UUID(repo))))[NUMBER]
    if stored.unflagged:
        # the reconciliation reads it once more, whatever GitHub lists (checked before any listed field)
        assert pulls_reader._differs(stored, cast(Any, None), None, lambda _base: None)
    return stored.unflagged


def test_a_review2_with_defects_and_no_flag_is_read_once_more_and_then_decided(ops: Ops) -> None:
    """A valid Review 2 row with defects written before the flag existed (`blocks_merge` null, its model read by an
    earlier release of #1947) is no ground; the reconciliation reads the pull request once more
    (`Stored.unflagged`, `reader._differs`), whose write gives it the guard's flag, and the head is then decided. A
    row whose comment GitHub no longer lists is marked blocking by that write (`mark_unlisted`), so the read for the
    flag ends."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    body = (FIXTURES / "second-non-blocking.txt").read_text(encoding="utf-8")
    head = cast(a38_reviews.Review, a38_reviews.read_comment(body)).head  # the head the fixture's comment names
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", head, repo)
    gone = _review2(ops, repo, now, model=OTHER, result="defects", blocks=None, head=str(head))
    comment = _review2(
        ops, repo, now + timedelta(seconds=1), model=OTHER, result="defects", blocks=None, head=str(head)
    )
    assert _unflagged(ops, repo) is True
    assert _due(ops, repo) is None  # whether it blocks is not known yet
    assert _written(ops, repo, comment, "second-non-blocking", now) is False  # the re-read writes the flag
    assert _unflagged(ops, repo) is True  # the comment GitHub no longer lists still has none
    with ops.hub.pool.connection() as connection, connection.transaction():
        pulls_store.mark_unlisted(connection, cast(Any, SimpleNamespace(id=UUID(repo))), NUMBER, [comment])
    assert ops.desk.rows("SELECT blocks_merge FROM hub.core_review WHERE comment_id = %s", gone) == [(True,)]
    assert _unflagged(ops, repo) is False  # read at most once for it
    assert _due(ops, repo) == PREFERRED  # decided: defects that do not block, of another model


def test_the_notice_text_of_a_new_review2() -> None:
    """The text names the pull request, its head, the model and the profile, that nobody is waited for and the rule."""
    found = pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED)
    assert found.startswith(f"Pull request {SERVED}#{NUMBER} (head {HEAD[:12]}) of this task is open and it needs")
    assert f"`{PREFERRED}`" in found
    assert "the profile `review`" in found
    assert "exactly this head" in found
    assert pull.ALONE in found
    assert found.endswith(pull.RULE)
    assert "no session works on it" in pull.text("notice", SERVED, NUMBER, HEAD)
    assert PREFERRED not in pull.text("start", SERVED, NUMBER, HEAD)
    # `records_decide` off: the comment as before; on: the record of `review.verdict` and no comment
    assert pull.COMMENT_POSTED in found
    assert pull.RECORD_GIVEN not in found
    recorded = pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED, records=True)
    assert pull.RECORD_GIVEN in recorded
    assert pull.COMMENT_POSTED not in recorded
    assert recorded.replace(pull.RECORD_GIVEN, pull.COMMENT_POSTED) == found  # nothing else changes
    assert pull.text("notice", SERVED, NUMBER, HEAD, records=True) == pull.text("notice", SERVED, NUMBER, HEAD)


@pytest.mark.parametrize("word", wakes.STEPS)
def test_the_notice_of_a_new_review2_names_only_what_comes_before_it(word: str) -> None:
    """A step before Review 2 stands first and Review 2 follows at the head of then; with any later step the text is
    the one that asks for Review 2 of this head."""
    found = pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED, next_step=word)
    if word not in wakes.BEFORE_REVIEW2:
        assert found == pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED)
        return
    assert found.index(pull.NEXT[word]) < found.index("Only then run Review 2 again")
    assert f"`{PREFERRED}`" in found
    assert "exactly this head now" not in found
    assert "it needs a new Review 2" not in found


def test_the_steps_before_review_2_are_the_light_checks_and_the_heavy_runs_too() -> None:
    before = {"conflict", "review1_missing", "checks_red", "checks_running", "heavy_runs", "heavy_rows"}
    assert before <= wakes.BEFORE_REVIEW2
    assert not {"review2_missing", "draft", "release", "merge"} & wakes.BEFORE_REVIEW2
