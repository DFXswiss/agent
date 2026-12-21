"""U-HUB-openpulls-review2: a head whose Review 2 names another model than the hub decides for its base is brought to a
new Review 2 by the guard of open pull requests (ADR-1882 decision 8 as amended on 2026-12-21, ADR-1517 section 7;
`agent_hub.openpulls.store.review2_due`, `agent_hub.notices.pull.text`), against a real PostgreSQL.

Red on the old state: an idle task told once of its head was not told again within the hour, its notice did not name
Review 2 or its model, and a task whose start for the head had ended got `gave_up` instead of a new session."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.crypto.ids import uuid7
from agent_hub.notices import pull
from agent_hub.openpulls import jobs, store
from agent_hub.sessions.prompts import OPEN_PULL_REASON
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NEXT_HEAD,
    NUMBER,
    _main_sessions,
    _notices,
    _now,
    _post,
    _pull,
    _session,
    _steps,
    _sweep,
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
    """The release accepts the preferred model's program: the hub decides the preferred model for `develop`."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == DEVELOP.review2_program)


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
) -> None:
    """A Review 2 record of the head as the reader keeps it (`hub.core_review` with its model, #1947); by default of
    the pull request's author (`dev-one`, `_pull`)."""
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at, model, model_read) VALUES (%s, %s, %s, %s, %s, 2, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        int(at.timestamp() * 1000) % 2_000_000_000 + 1,
        head,
        result,
        defects,
        author,
        at,
        at,
        model,
        read,
    )


def _orders(ops: Ops, repo: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT kind, session_id::text, head_sha, review2_model FROM hub.core_pull_order WHERE repo_id = %s"
        " ORDER BY ordered_at, id",
        repo,
    )
    return found


def _due(ops: Ops, repo: str) -> str | None:
    with ops.hub.pool.connection() as connection:
        found = store.read_pull(connection, UUID(repo), NUMBER)
        assert found is not None
        return store.review2_due(connection, found)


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
    assert first["text"] == pull.text("notice", SERVED, NUMBER, HEAD)
    assert _post(ops, first["id"], session).json() == {"state": "delivered"}
    _review2(ops, repo, now, model=OTHER)
    assert _due(ops, repo) == PREFERRED
    assert _sweep(ops, now + LATER) == {"notice": 1}  # at once, not an hour after the first notice
    assert _orders(ops, repo) == [("notice", session, HEAD, None), ("notice", session, HEAD, PREFERRED)]
    [told] = _notices(ops)
    assert told["text"] == pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED)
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
    assert notice["text"] == pull.text("start", SERVED, NUMBER, HEAD, PREFERRED)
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


def test_a_new_review2_is_due_exactly_when_the_gate_refuses_its_model(ops: Ops) -> None:
    """Due exactly when the merge gate refuses the head with `review2_model`: the Review 2 record it counts - the
    newest valid one of the pull request's author at the head, an invalid one skipped for an older valid one - reports
    no defect and names another model, read by the reader. Never without a Review 2, for a counted record whose model
    is unread, for one with defects (the gate's `review2_defects`) or for one of the decided model (the gate accepts
    it); a record of another poster counts for nothing."""
    now = _now(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task, name=SERVED)
    assert _due(ops, repo) is None  # no Review 2 yet
    _review2(ops, repo, now, model=None, read=False)
    assert _due(ops, repo) is None  # a row from before the reader read models: its model is unknown
    _review2(ops, repo, now + timedelta(seconds=1), model=None, result="invalid")
    assert _due(ops, repo) is None  # skipped: the unread one still counts
    _review2(ops, repo, now + timedelta(seconds=2), model=OTHER, result="defects")
    assert _due(ops, repo) is None  # the gate refuses its defects first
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


def test_the_notice_text_of_a_new_review2() -> None:
    """The text names the pull request, its head, the model and the profile, and keeps the person-wait and the rule."""
    found = pull.text("notice", SERVED, NUMBER, HEAD, PREFERRED)
    assert found.startswith(f"Pull request {SERVED}#{NUMBER} (head {HEAD[:12]}) of this task is open and it needs")
    assert f"`{PREFERRED}`" in found
    assert "the profile `review`" in found
    assert "exactly this head" in found
    assert pull.LABEL in found
    assert found.endswith(pull.RULE)
    assert "no session works on it" in pull.text("notice", SERVED, NUMBER, HEAD)
    assert PREFERRED not in pull.text("start", SERVED, NUMBER, HEAD)
