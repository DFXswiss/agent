"""U-HUB-cistart (ADR-3419): an open start no controller can take any more ends with a reason (job `cistart.ended`).

Red on the old state: no job ended a start, so its row stayed `open` for ever once its head was pushed over, its pull
request closed or its hour passed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.cistart import jobs, store
from agent_hub.db.pool import transaction
from agent_hub.features import CI_START_ACTION
from tests.platform.hub.cistart.support import (
    CURRENT,
    EXPIRED,
    SUPERSEDED,
    ask,
    device_end,
    device_open,
    estate,
    listed,
    plan,
    reviewed,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.merging.support import HEAD, repo_id, set_pull
from tests.platform.hub.tasks.support import audit_rows

NUMBER, KEPT = 71, 72
PUSHED = "e" * 40


def _asked(checkpoints: Checkpoints, number: int, *, by_hub: bool = False) -> str:
    """An open start of pull request `number` at `HEAD`, asked by a member or, with `by_hub`, ordered by the hub."""
    reviewed(checkpoints, number)
    status, made = ask(checkpoints, checkpoints.scene.writer, number, checks=["checks", "format"])
    assert status == 200, made
    if by_hub:
        checkpoints.outbox.desk.execute("UPDATE hub.ci_start SET actor_id = NULL WHERE id = %s", made["id"])
    return str(made["id"])


def _row(checkpoints: Checkpoints, start: str) -> tuple[Any, ...]:
    query = "SELECT state, reason, ended_at, device_id FROM hub.ci_start WHERE id = %s"
    return tuple(checkpoints.outbox.desk.rows(query, start)[0])


def _expire(checkpoints: Checkpoints) -> None:
    older = timedelta(seconds=store.OPEN_FOR_S + 1)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.ci_start SET created_at = created_at - %s WHERE number = %s", older, NUMBER
    )


def _uncoordinate(checkpoints: Checkpoints) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(checkpoints))


OUTDATED: dict[str, tuple[Callable[[Checkpoints], None], str]] = {
    "pushed over": (lambda checkpoints: set_pull(checkpoints, NUMBER, head_sha=PUSHED), "not_the_head"),
    "closed": (lambda checkpoints: set_pull(checkpoints, NUMBER, state="closed"), "not_open"),
    "merged": (lambda checkpoints: set_pull(checkpoints, NUMBER, state="merged"), "not_open"),
    "not taken for an hour": (_expire, "expired"),
    "no longer coordinated": (_uncoordinate, "not_open"),
}


@pytest.mark.parametrize("by_hub", [False, True], ids=["a member's", "the hub's own"])
@pytest.mark.parametrize("name", list(OUTDATED))
def test_an_outdated_start_ends_with_its_reason(checkpoints: Checkpoints, name: str, by_hub: bool) -> None:
    """The state names why, no device ended it, the end is audited once as the hub's, and a device's later end answers
    that reason."""
    start = _asked(checkpoints, NUMBER, by_hub=by_hub)
    change, state = OUTDATED[name]
    change(checkpoints)
    now = checkpoints.outbox.hub.clock()
    assert (jobs.end_outdated(context_of(checkpoints)), jobs.end_outdated(context_of(checkpoints))) == (1, 0)
    assert _row(checkpoints, start) == (state, None, now, None)
    desk = checkpoints.outbox.desk
    [*_asked_rows, last] = audit_rows(desk, store.AUDIT)
    assert (last[0], last[3]) == ("hub", {"event": "ended", "state": state, "reason": None, "checks": 2})
    assert device_end(checkpoints, start, "taken") == (409, {"error": "conflict", "detail": {"reason": state}})
    shown = listed(checkpoints, checkpoints.scene.reader, NUMBER)[1]["starts"][0]
    assert (shown["state"], shown["reason"], shown["device_id"]) == (state, None, None)
    assert shown["ended_at"] is not None


def test_a_start_of_the_current_head_stays_open_and_is_taken(checkpoints: Checkpoints) -> None:
    kept, gone = _asked(checkpoints, KEPT), _asked(checkpoints, NUMBER)
    set_pull(checkpoints, NUMBER, head_sha=PUSHED)
    assert jobs.end_outdated(context_of(checkpoints)) == 1
    assert (_row(checkpoints, kept)[0], _row(checkpoints, gone)[0]) == ("open", "not_the_head")
    assert [item["id"] for item in device_open(checkpoints)[1]["starts"]] == [kept]
    assert device_end(checkpoints, kept, "taken") == (200, {"state": "taken", "automatic": False})
    assert jobs.end_outdated(context_of(checkpoints)) == 0


def test_a_start_that_is_no_longer_outdated_or_open_is_left_alone(checkpoints: Checkpoints) -> None:
    """The pass selected it; before its row is locked its head is the head again, or a controller took it."""
    start = UUID(_asked(checkpoints, NUMBER))
    hub = checkpoints.outbox.hub

    def end() -> str | None:
        with transaction(hub.pool) as connection:
            return store.end_outdated(connection, start, hub.clock())

    assert (end(), _row(checkpoints, str(start))[0]) == (None, "open")
    assert device_end(checkpoints, str(start), "taken")[0] == 200
    set_pull(checkpoints, NUMBER, head_sha=PUSHED)
    assert (end(), _row(checkpoints, str(start))[0]) == (None, "taken")


def test_the_failure_of_one_start_does_not_stop_the_next(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _asked(checkpoints, NUMBER), _asked(checkpoints, KEPT)
    for number in (NUMBER, KEPT):
        set_pull(checkpoints, number, state="closed")
    end = store.end_outdated

    def failing(connection: Any, start: UUID, now: Any) -> str | None:
        if str(start) == first:
            raise RuntimeError("invented")
        return end(connection, start, now)

    monkeypatch.setattr(store, "end_outdated", failing)
    assert jobs.end_outdated(context_of(checkpoints)) == 1
    assert (_row(checkpoints, first)[0], _row(checkpoints, second)[0]) == ("open", "not_open")


def test_without_the_start_action_nothing_ends(checkpoints: Checkpoints) -> None:
    start = _asked(checkpoints, NUMBER)
    set_pull(checkpoints, NUMBER, state="closed")
    context = context_of(checkpoints)
    switches = context.config.features
    context.config.features = replace(switches, on=switches.on - {CI_START_ACTION})
    assert (jobs.end_outdated(context), _row(checkpoints, start)[0]) == (0, "open")
    context.config.features = switches


def test_a_start_the_hub_ended_holds_back_no_new_one(checkpoints: Checkpoints) -> None:
    """The head was pushed over and is the head again: the ended start is no duplicate, so a member asks anew."""
    _asked(checkpoints, NUMBER)
    set_pull(checkpoints, NUMBER, head_sha=PUSHED)
    assert jobs.end_outdated(context_of(checkpoints)) == 1
    set_pull(checkpoints, NUMBER, head_sha=HEAD)
    assert ask(checkpoints, checkpoints.scene.writer, NUMBER)[0] == 200


def test_many_outdated_starts_end_pass_by_pass(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> None:
    """More outdated starts wait than a pass takes: it ends `PASS_LIMIT` of them, the next one the rest, and at rest it
    finds none beside the open starts of the current heads. The search reads neither the starts nor the pull requests
    whole."""
    estate(checkpoints, owner)
    since = checkpoints.outbox.hub.clock() - timedelta(seconds=store.OPEN_FOR_S)
    read = plan(owner, store.OUTDATED, (since, jobs.PASS_LIMIT))
    for table in ("ci_start", "core_pull"):
        assert f"seq scan on {table}" not in read, read
    outdated = EXPIRED + SUPERSEDED
    passes = [jobs.end_outdated(context_of(checkpoints)) for _index in range(3)]
    assert passes == [jobs.PASS_LIMIT, outdated - jobs.PASS_LIMIT, 0]
    states = owner.execute(
        "SELECT state, count(*) FROM hub.ci_start WHERE state <> 'taken' AND state <> 'refused' GROUP BY state"
    ).fetchall()
    assert dict(states) == {"not_open": EXPIRED, "not_the_head": SUPERSEDED, "open": CURRENT}
