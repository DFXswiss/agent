"""U-HUB-autofix (ADR-1088 as reworked onto the hub's central pull request state): the hub decides, orders, hands,
wakes and reports the fix of a conflict as priority 1 (`agent_hub.autofix`), against a real PostgreSQL and the double of
the central state's read functions (I-5, `pulls_double`).

Red on the old state: the hub only told a conflict the device watch had confirmed; there was no decision on the central
state, no order a device fetches, no wake, no report of what cannot be done and no setting per pull request.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.autofix import blocked, delivery, detect, jobs, notification_kinds, store
from agent_hub.autofix import pulls as port
from agent_hub.contexts import watch as hub_watch
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.ids import is_uuid7, uuid7
from agent_hub.errors import HubError
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from tests.platform.hub.autofix.pulls_double import AT, BASE, BASE2, HEAD, HEAD2, PullsDouble
from tests.platform.hub.automerge.test_decision import hosted_agent, session_agent
from tests.platform.hub.conftest import SWITCHED_OFF, contracts_registry, switched_off
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import KEY, failed, item, report, scene, state, watched
from tests.platform.hub.contexts.test_pr_watch_bound import involve
from tests.platform.hub.tasks.support import audit_rows

Pull = port.Pull


# ---------------------------------------------------------------------------------------------------------- helpers


def linked(checkpoints: Checkpoints, pulls: PullsDouble, **changes: Any) -> tuple[Pull, str, str]:
    """A task with a working session on the scene's device and its link, and a pull request of the central
    state the task created (its task link, I-3)."""
    task, session = scene(checkpoints)
    pull = pulls.new(checkpoints.scene.org, checkpoints.outbox.desk.wg, **changes)
    pulls.task(pull, task, "created")
    return pull, task, session


def decide(checkpoints: Checkpoints, *found: Pull) -> list[str]:
    """The decider on a signal of the central state for these pull requests (I-4), in one transaction."""
    hub, effects = checkpoints.outbox.hub, Effects()
    with hub.pool.connection() as connection, connection.transaction():
        events = detect.decide_pulls(
            connection, [pull.id for pull in found], switches=hub.config.features, now=hub.clock(), effects=effects
        )
    effects.flush()
    return events


def job(checkpoints: Checkpoints, switches: Any = None) -> Any:
    hub = checkpoints.outbox.hub
    config = hub.config if switches is None else dataclasses.replace(hub.config, features=switches)
    return type("Job", (), {"config": config, "pool": hub.pool, "clock": hub.clock})()


def rows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT state, reason, head_sha, base_sha, task_id::text FROM hub.pr_fix ORDER BY ordered_at, id"
    )


def events(checkpoints: Checkpoints) -> list[tuple[Any, Any]]:
    return [(row[3]["event"], row[3]["reason"]) for row in audit_rows(checkpoints.outbox.desk, store.AUDIT)]


def notified(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = %s ORDER BY created_at", store.NOTIFICATION
    )


def owner(checkpoints: Checkpoints, task: str) -> str:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    return cast(str, found)


def fetch(checkpoints: Checkpoints, device: Any = None) -> list[dict[str, Any]]:
    status, body = error(checkpoints.client(device).get("/v1/device/fix-orders"))
    assert status == 200, body
    return cast(list[dict[str, Any]], body["orders"])


def answer(checkpoints: Checkpoints, order: str, outcome: str, device: Any = None, **extra: Any) -> tuple[int, Any]:
    """The device's outcome as part B sends it (section 13): `session_id` always, `code` null but with `refused`."""
    checkpoints.outbox.hub.clock.advance(1)
    path = f"/v1/device/fix-orders/{order}"
    contract = extra.pop("contract", True)  # False: a body outside the contract, to see the hub refuse it
    body = {"outcome": outcome, "session_id": str(uuid7()), "code": None, **extra}
    sent = checkpoints.client(device).post(path, json=body, extensions={"contract": contract})
    return cast(tuple[int, Any], error(sent))


def transition(checkpoints: Checkpoints, session: str, state: str, reason: str | None = None, ago: int = 0) -> None:
    """A transition of the session to `state` at the hub's time (`ago` seconds before it), the next in its order."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
        " SELECT %s, COALESCE(max(seq), 0) + 1, %s, %s, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        state,
        reason,
        now - timedelta(seconds=ago),
        now,
        checkpoints.outbox.device.id,
        session,
    )


def turn_began(checkpoints: Checkpoints, session: str, ago: int = 0) -> None:
    """The session began a turn with a platform prompt (the order's, once handed): `working/platform_prompt`."""
    transition(checkpoints, session, "working", prompts.PLATFORM_TURN, ago)


def turn_ended(checkpoints: Checkpoints, session: str, *, began: bool = True) -> None:
    """The order's turn of the session ran and ended now: it began with the platform prompt (unless `began` is False,
    then only a turn ends) and the session is `idle`."""
    if began:
        turn_began(checkpoints, session)
    transition(checkpoints, session, "idle")


def operation(checkpoints: Checkpoints, session: str, kind: str, code: str) -> str:
    """An operation of the session at the hub's time, failed with `code`; its ID."""
    now, ident = checkpoints.outbox.hub.clock(), uuid7()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " error_code, created_at, finished_at) SELECT %s, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, t.owner_id,"
        " %s, 'failed', %s, %s, %s FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        ident,
        kind,
        code,
        now,
        now,
        session,
    )
    return ident


def later(checkpoints: Checkpoints, seconds: int) -> None:
    checkpoints.outbox.hub.clock.advance(seconds)


KEPT: dict[str, tuple[Any, ...]] = {}


def waits_for_person(checkpoints: Checkpoints, task: str, waiting: bool) -> None:
    desk = checkpoints.outbox.desk
    if waiting:
        [KEPT[task]] = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
        category, reason = "needs_decision", "question"
    else:
        category, reason = KEPT.pop(task)
    desk.execute("UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s", category, reason, task)


def close(checkpoints: Checkpoints, task: str) -> None:
    response = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text


def setting(checkpoints: Checkpoints, pull: Pull, value: str, client: Any = None, org: Any = None) -> tuple[int, Any]:
    """`PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` of the pull request (its repository as GitHub
    spells it in another case, which the hub reads in lower case)."""
    path = f"/v1/orgs/{org or checkpoints.scene.org}/pulls/{pull.repo.upper()}/{pull.number}/auto-fix"
    found = (client or checkpoints.scene.writer.browser).put(path, json={"setting": value})
    return cast(tuple[int, Any], error(found))


def read(
    checkpoints: Checkpoints, *refs: str, client: Any = None, org: Any = None, contract: bool = True
) -> tuple[int, Any]:
    """`GET /v1/orgs/{org}/pulls/auto-fix?pull=...` (`contract` False: a query outside the contract, to see the hub
    refuse it)."""
    path = f"/v1/orgs/{org or checkpoints.scene.org}/pulls/auto-fix"
    found = (client or checkpoints.scene.reader.browser).get(
        path, params=[("pull", ref) for ref in refs], extensions={"contract": contract}
    )
    return cast(tuple[int, Any], error(found))


# -------------------------------------------------------------------------------------------- part A: detection


def test_a_consistent_conflict_orders_the_responsible_tasks_session(
    checkpoints: Checkpoints, pulls: PullsDouble, published: publish.MemoryPublisher
) -> None:
    """Section 2 and 4: a consistent conflict of a pull request a task's link maps to makes one order of priority 1
    with the hub's text; the device of the task's newest main session gets the hint and fetches it; the order's ID is a
    UUIDv7, and its prompt ID is derived from the order and the session (part B's device keys the prompt by it)."""
    pull, task, session = linked(checkpoints, pulls)
    published.clear()
    assert decide(checkpoints, pull) == ["ordered"]
    assert rows(checkpoints) == [("ordered", None, HEAD, BASE, task)]
    hints = [item for item in published.items() if item.frame == store.HINT]
    assert [str(item.audience.id) for item in hints] == [checkpoints.outbox.device.id]
    [order] = fetch(checkpoints)
    contracts_registry().validate("api/device-fix-orders.response.json", {"orders": [order]})
    assert is_uuid7(order["id"])
    # the prompt of this order for this session: the same on every hand-over to it, another one for another session
    assert order["prompt_id"] == str(delivery.prompt_id(UUID(order["id"]), UUID(session)))
    assert is_uuid7(order["prompt_id"])
    assert order["prompt_id"][:13] == order["id"][:13]  # the order's time
    assert order["prompt_id"] != str(delivery.prompt_id(UUID(order["id"]), UUID(uuid7())))
    assert fetch(checkpoints)[0]["prompt_id"] == order["prompt_id"]
    assert (order["task_id"], order["session_id"], order["priority"]) == (task, session, 1)
    assert order["chat"] == {
        "repo": "dfxswiss/agent",
        "number": pull.number,
        "head_sha": HEAD,
        "base_ref": "develop",
        "base_sha": BASE,
    }
    assert order["text"].startswith('Platform instruction "fix merge conflicts" (v3, priority 1) for pull request')
    assert order["text"].endswith(
        f"no longer merges into develop at {BASE[:12]} on head {HEAD[:12]} (order {order['id']})."
    )
    assert (order["rehand_after_s"], order["hold_s"]) == (store.REHAND_AFTER_S, store.HOLD_S)
    assert fetch(checkpoints, checkpoints.scene.other_device) == []
    assert events(checkpoints) == [("ordered", None)]


def test_a_pull_request_the_coordinator_leads_gets_no_order_here(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the hub leads (the workgroup's setting `hub.wg_hub_leads`) the coordinator orders the base merge itself:
    auto-fix makes no second order and ends one no device got; a pull request the coordinator does not drive is ordered
    as before."""
    led: list[UUID] = []
    monkeypatch.setattr(coordinator, "leading", lambda _connection, pull_id: pull_id in led)
    pull, _task, _session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    led.append(pull.id)
    decide(checkpoints, pull)
    assert [row[0] for row in rows(checkpoints)] == ["outdated"]


def test_a_pull_request_of_a_closed_task_the_coordinator_leads_for_another_is_not_reported(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task that opened it is closed, and the hub drives the pull request for another task in the mode: that task
    gets the conflict job, so nobody is told `no_task`, and the order the closed task had ends, so the coordinator does
    not wait for it."""
    pull, task, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    close(checkpoints, task)
    later(checkpoints, 1)
    monkeypatch.setattr(coordinator, "leading", lambda _connection, pull_id: pull_id == pull.id)
    assert decide(checkpoints, pulls.put(pull)) == ["outdated"]
    assert rows(checkpoints) == [("outdated", None, HEAD, BASE, task)]


def test_unknown_never_orders_and_never_clears(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """I-2: `unknown` is no conflict and no clean state; a row whose base is not the branch tip, or whose repository is
    not live, changes nothing either - no order and no clearing."""
    pull, _task, _session = linked(checkpoints, pulls, mergeable="unknown", mergeable_at=None)
    assert decide(checkpoints, pull) == []
    pull = pulls.put(pull, mergeable="conflict", base_tip=BASE2)  # the base moved: the answer is not for its tip
    assert decide(checkpoints, pull) == []
    pull = pulls.put(pull, base_tip=BASE, live=False)
    assert decide(checkpoints, pull) == []
    assert rows(checkpoints) == []
    pull = pulls.put(pull, live=True)
    assert decide(checkpoints, pull) == ["ordered"]
    for changes in (
        {"mergeable": "unknown"},
        {"mergeable": "clean", "base_tip": BASE2},
        {"mergeable": "clean", "live": False},
    ):
        assert decide(checkpoints, pulls.put(pull, **changes)) == []
    assert rows(checkpoints)[0][0] == "ordered"
    assert checkpoints.outbox.desk.rows("SELECT cleared_at FROM hub.pr_fix") == [(None,)]


def test_a_pull_request_no_task_linked_is_never_ordered_or_reported(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    pull = pulls.new(checkpoints.scene.org, checkpoints.outbox.desk.wg)
    assert decide(checkpoints, pull) == []
    assert jobs.sweep(job(checkpoints)) == 0
    assert (rows(checkpoints), notified(checkpoints)) == ([], [])


def test_an_ended_pull_request_outdates_its_open_order(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    pull, _task, _session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    assert decide(checkpoints, pulls.put(pull, state="merged")) == ["outdated"]
    assert fetch(checkpoints) == []


# --------------------------------------------------------------------------------------------- part A: no repeats


def base_moves(checkpoints: Checkpoints, pulls: PullsDouble, pull: Pull, *tips: str) -> list[str]:
    """The base moved to each of `tips`, and the unchanged head still conflicts: the events of all these decisions."""
    found: list[str] = []
    for tip in tips:
        found += decide(checkpoints, pulls.put(pull, base_sha=tip * 40, base_tip=tip * 40))
    return found


def test_one_order_per_conflict_however_often_the_base_moves(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Point 4 and decision 4: a conflict is the pull request on one head until a clean read. A push to the base makes
    no order and ends none, whether the order is open, was taken, or its turn ended hours ago. A conflict that came back
    after a clean read is ordered again, once the taken order is an hour old and the task waits for no person; a new
    head supersedes an order not handed yet."""
    pull, task, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    assert decide(checkpoints, pulls.put(pull)) == []
    assert base_moves(checkpoints, pulls, pull, *"bcde") == []
    assert rows(checkpoints) == [("ordered", None, HEAD, BASE, task)]
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert base_moves(checkpoints, pulls, pull, *"bc") == []
    assert answer(checkpoints, order["id"], "taken", session_id=session) == (200, {"state": "taken"})
    assert base_moves(checkpoints, pulls, pull, *"de") == []  # its turn has not ended
    turn_ended(checkpoints, session)
    for _hour in range(3):  # a standstill is told again by the guard of open pull requests, never by a second order
        later(checkpoints, store.SAME_HEAD_S)
        assert base_moves(checkpoints, pulls, pull, *"bcde") == []
    assert rows(checkpoints) == [("taken", None, HEAD, BASE, task)]
    # a clean read ends the conflict, and the next one is ordered again, also on the same head
    assert decide(checkpoints, pulls.put(pull, mergeable="clean")) == []
    waits_for_person(checkpoints, task, True)
    assert decide(checkpoints, pulls.put(pull, mergeable="conflict")) == []
    waits_for_person(checkpoints, task, False)
    newer = pulls.put(pull, base_sha=BASE2, base_tip=BASE2)
    assert decide(checkpoints, newer) == ["ordered"]
    # a clean read outdates the open one; the same head may be ordered again
    assert decide(checkpoints, pulls.put(newer, mergeable="clean")) == ["outdated"]
    assert decide(checkpoints, pulls.put(newer, mergeable="conflict", base_sha=BASE, base_tip=BASE)) == ["ordered"]
    # a new head while that order was not handed: superseded by the new head's order
    assert decide(checkpoints, pulls.put(newer, head_sha=HEAD2)) == ["superseded", "ordered"]
    assert sorted(row[0] for row in rows(checkpoints)) == ["ordered", "outdated", "superseded", "taken"]
    # a new head while the order is handed: the handed one is superseded too, one open order per pull request
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert decide(checkpoints, pulls.put(newer, head_sha="3" * 40)) == ["superseded", "ordered"]
    open_orders = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.pr_fix WHERE pull_id = %s AND state IN ('ordered', 'handed')", pull.id
    )
    assert open_orders == [(1,)]


def test_an_order_a_device_got_is_the_conflicts_one_order_and_an_unsent_one_is_none(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Decision 4: an order that reached a device - refused by it (`lost/undelivered`) or handed and ended without a
    turn - is the one order of its conflict, so no push to the base makes another, at any age; an order ended before it
    was handed was never sent and holds nothing, so `off` and `on` again orders at once; a clean read or a new head
    makes a new conflict."""
    pull, _task, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    # ended before it was handed: never sent, the same conflict is ordered at once
    assert setting(checkpoints, pull, "off")[1]["state"] == "idle"
    assert decide(checkpoints, pulls.put(pull)) == []
    assert setting(checkpoints, pull, "on")[1]["effective"] is True
    assert decide(checkpoints, pulls.put(pull)) == ["ordered"]
    [order] = fetch(checkpoints)
    refused = answer(checkpoints, order["id"], "refused", session_id=session, code="client_outdated")
    assert refused == (200, {"state": "lost"})
    assert base_moves(checkpoints, pulls, pull, *"bc") == []
    later(checkpoints, store.SAME_HEAD_S)
    assert base_moves(checkpoints, pulls, pull, *"de") == []
    # no session took it, so the conflict that comes back is ordered at once
    assert decide(checkpoints, pulls.put(pull, mergeable="clean")) == []
    assert decide(checkpoints, pulls.put(pull, mergeable="conflict")) == ["ordered"]
    # handed and ended by the pull request's close: it was sent
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert decide(checkpoints, pulls.put(pull, state="closed")) == ["outdated"]
    reopened = pulls.put(pull, state="open")
    later(checkpoints, store.SAME_HEAD_S)
    assert base_moves(checkpoints, pulls, reopened, *"bc") == []
    assert decide(checkpoints, pulls.put(reopened, head_sha=HEAD2)) == ["ordered"]


def test_two_concurrent_decisions_make_one_order(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 4: the pull request's decision row is taken `SKIP LOCKED` (a second decider ends at once), and
    `pr_fix_once` holds one order of a pull request, head and base even against a writer that skipped the row."""
    pull, _task, _session = linked(checkpoints, pulls)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as first, first.transaction():
        effects = Effects()
        assert detect.decide_pulls(
            first, [pull.id], switches=hub.config.features, now=hub.clock(), effects=effects
        ) == ["ordered"]
        with hub.pool.connection() as second, second.transaction():
            assert (
                detect.decide_pulls(second, [pull.id], switches=hub.config.features, now=hub.clock(), effects=Effects())
                == []
            )
    task = rows(checkpoints)[0][4]
    with hub.pool.connection() as connection, connection.transaction():
        assert store._insert(connection, pull, {"task_id": task, "state": "ordered"}, hub.clock()) is None
    assert len(rows(checkpoints)) == 1


# -------------------------------------------------------------------------------------- part A: responsible task


def test_the_responsible_task_follows_the_task_links(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 3, the owner's rule, on the central state's task links (I-3, ADR-1137's `core_pull_task`): the task of
    the `created` link if open, else the task that pushed last (`pushed`, `rebased`, `resolved_conflicts`) if open -
    reading or adopting makes no task responsible; else none - `no_task`, told once to the owner of the task of the
    `created` link (the pull request's owner), also when that task is closed, never to a newer reader (defect 5 of
    Review 1)."""
    pull, first, _session = linked(checkpoints, pulls)
    close(checkpoints, first)
    worker, _worker_session = checkpoints.outbox.session()
    pulls.task(pull, worker, "rebased", at=AT + timedelta(minutes=1))
    adopter, _adopter_session = checkpoints.outbox.session()
    pulls.task(pull, adopter, "adopted", at=AT + timedelta(minutes=2))
    reader, _reader_session = checkpoints.outbox.session()
    pulls.task(pull, reader, "read", at=AT + timedelta(minutes=3))
    assert decide(checkpoints, pull) == ["ordered"]
    assert rows(checkpoints)[0][4] == worker
    close(checkpoints, worker)
    later(checkpoints, 1)
    newer = pulls.put(pull, head_sha=HEAD2)
    assert decide(checkpoints, newer) == ["outdated", "blocked", "notified"]
    assert rows(checkpoints)[-1] == ("blocked", "no_task", HEAD2, BASE, first)
    [(recipient, ref)] = notified(checkpoints)
    assert recipient == owner(checkpoints, first)
    assert notification_kinds._detail(ref) == {
        "order_id": ref.split(":")[1],
        "pull_id": str(pull.id),
        "reason": "no_task",
    }
    assert decide(checkpoints, pulls.put(newer, base_sha=BASE2, base_tip=BASE2)) == []  # once per head and reason
    assert len(notified(checkpoints)) == 1
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.responsible(connection, []) == (None, None)


def test_the_creator_wins_and_only_the_last_pusher_counts(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """The open `created` task wins over a newer pusher; without it only the task that pushed last counts - a closed
    last pusher is `no_task`, an older open pusher is not taken instead; a link by the title names no role and makes no
    task responsible; a task the hub does not know is no open task."""
    pull, first, _session = linked(checkpoints, pulls)
    pusher, _pusher_session = checkpoints.outbox.session()
    pulls.task(pull, pusher, "pushed", at=AT + timedelta(minutes=1))
    assert decide(checkpoints, pull) == ["ordered"]
    assert rows(checkpoints)[0][4] == first
    close(checkpoints, first)
    last, _last_session = checkpoints.outbox.session()
    pulls.task(pull, last, "resolved_conflicts", at=AT + timedelta(minutes=2))
    titled, _titled_session = checkpoints.outbox.session()
    pulls.task(pull, titled, None, at=AT + timedelta(minutes=3))
    close(checkpoints, last)
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull, head_sha=HEAD2)) == ["outdated", "blocked", "notified"]
    assert rows(checkpoints)[-1][:2] == ("blocked", "no_task")
    assert rows(checkpoints)[-1][4] == first  # the closed owner's task, not the newer closed pusher's
    unknown = UUID(uuid7())
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.responsible(connection, [port.PullTask(unknown, "created", "operation", AT)]) == (None, None)


def test_no_task_goes_to_the_last_pusher_without_an_owner_and_else_to_nobody(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect 5 of Review 1, decision 3: without a `created` link the `no_task` report goes to the assignee, else the
    owner, of the task of the newest `pushed`/`rebased`/`resolved_conflicts` link, never to a newer reader, commenter
    or asker; with neither link nobody is told and the hub audits `no_task` once per pull request and head."""
    desk = checkpoints.outbox.desk
    pusher, _pusher_session = checkpoints.outbox.session()
    pull = pulls.new(checkpoints.scene.org, desk.wg)
    pulls.task(pull, pusher, "pushed")
    asker, _asker_session = checkpoints.outbox.session()
    for minutes, role in ((1, "commented"), (2, "asked")):
        pulls.task(pull, asker, role, at=AT + timedelta(minutes=minutes))
    close(checkpoints, pusher)
    assignee = str(checkpoints.scene.reader.id)
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", assignee, pusher)
    assert decide(checkpoints, pull) == ["blocked", "notified"]
    assert rows(checkpoints)[-1] == ("blocked", "no_task", HEAD, BASE, pusher)
    assert [recipient for recipient, _ref in notified(checkpoints)] == [assignee]
    # only links that make no task the recipient: bound to no task, audited once per head, told to nobody
    lone = pulls.new(checkpoints.scene.org, desk.wg)
    lone_links: tuple[tuple[int, str | None], ...] = ((0, "read"), (1, "commented"), (2, None))
    for minutes, lone_role in lone_links:
        pulls.task(lone, asker, lone_role, at=AT + timedelta(minutes=minutes))
    assert decide(checkpoints, lone) == ["blocked"]
    assert desk.rows("SELECT state, reason, task_id, notified_at FROM hub.pr_fix WHERE pull_id = %s", lone.id) == [
        ("blocked", "no_task", None, None)
    ]
    assert decide(checkpoints, pulls.put(lone, base_sha=BASE2, base_tip=BASE2)) == []  # once per head
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(lone, head_sha=HEAD2)) == ["blocked"]  # a new head: audited again
    assert len(notified(checkpoints)) == 1
    lone_rows = [row for row in audit_rows(desk, store.AUDIT) if row[3]["pull_id"] == str(lone.id)]
    assert [row[3]["event"] for row in lone_rows] == ["blocked", "blocked"]
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = %s AND task_id IS NULL", store.AUDIT) == [(2,)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.states(connection, [lone.id])[lone.id]["step"] == {"reason": "no_task", "url": None}


# ------------------------------------------------------------------------------------------------ part A: switch


@switched_off
def test_while_the_feature_is_off_nothing_of_it_exists(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    pull, _task, _session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == []
    assert jobs.sweep(job(checkpoints)) == 0
    assert rows(checkpoints) == []
    assert error(checkpoints.client().get("/v1/device/fix-orders"))[0] == 404
    assert setting(checkpoints, pull, "off")[0] == 404
    assert read(checkpoints, f"{pull.repo}#{pull.number}")[0] == 404
    assert "auto_fix" not in watched(checkpoints)["items"][0]
    [link] = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links"))[1][
        "items"
    ]
    assert "auto_fix" not in link
    assert "pull_id" not in link


def test_unbound_the_feature_acts_on_nothing_and_says_so_once(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture
) -> None:
    """I-7: without a bound central state nothing is decided, read or fetched; the hub logs it once."""
    _task, _session = scene(checkpoints)
    port.bind(None)
    with caplog.at_level(logging.INFO, logger="agent_hub.autofix"):
        assert jobs.sweep(job(checkpoints)) == 0
        assert fetch(checkpoints) == []
        assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": False, "fixing": []}
        assert read(checkpoints, "dfxswiss/agent#1") == (
            200,
            {"items": [{"pull": "dfxswiss/agent#1", "auto_fix": None}]},
        )
        hub = checkpoints.outbox.hub
        with hub.pool.connection() as connection:
            assert (
                detect.decide_pulls(
                    connection, [UUID(uuid7())], switches=hub.config.features, now=hub.clock(), effects=Effects()
                )
                == []
            )
            assert store.states(connection, []) == {}
    told = [record for record in caplog.records if "not bound" in record.getMessage()]
    assert len(told) == 1


# ------------------------------------------------------------------------------------------ part C: delivery


def test_the_outcomes_move_the_order(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 6: handed, taken (told for ADR-608), lost (ordered again), refused (`lost/undelivered`, told once); an
    order of another device's session is not found; an outcome of an order that is not open changes nothing."""
    pull, task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", device=checkpoints.scene.other_device)[0] == 404
    assert answer(checkpoints, str(uuid7()), "handed")[0] == 404
    # the body of section 13: the session every time, a code only and always with `refused`
    for outcome, wrong in (
        ("handed", {"session_id": None}),
        ("handed", {"session_id": session, "code": "guest_unsupported"}),
        ("refused", {"session_id": session}),
    ):
        status, _body = answer(checkpoints, order["id"], outcome, contract=False, **wrong)
        assert status == 400, wrong
    # a session that is neither the task's newest main session nor the order's is no outcome of the order
    assert answer(checkpoints, order["id"], "handed")[0] == 400
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert answer(checkpoints, order["id"], "taken")[0] == 400
    assert answer(checkpoints, order["id"], "lost", session_id=session) == (200, {"state": "ordered"})  # no wake
    assert answer(checkpoints, order["id"], "refused", code="client_outdated")[0] == 400
    assert answer(checkpoints, order["id"], "refused", code="client_outdated", session_id=session) == (
        200,
        {"state": "lost"},
    )
    assert answer(checkpoints, order["id"], "taken") == (200, {"state": "lost"})
    assert [event for event, _ in events(checkpoints)] == ["ordered", "handed", "lost", "lost", "notified"]
    [(recipient, ref)] = notified(checkpoints)
    assert (recipient, ref.split(":")[0]) == (owner(checkpoints, task), "undelivered")
    assert fetch(checkpoints) == []


def locks(checkpoints: Checkpoints, order: str) -> list[tuple[Any, ...]]:
    """The versions of the order's row and of its pull request's decision row (`xmin`, `xmax`): a row lock of a
    transaction sets `xmax` to its ID, so an outcome that locked either row changes them."""
    return checkpoints.outbox.desk.rows(
        "SELECT f.xmin::text, f.xmax::text, s.xmin::text, s.xmax::text FROM hub.pr_fix f"
        " JOIN hub.pr_fix_state s ON s.pull_id = f.pull_id WHERE f.id = %s",
        order,
    )


def test_an_outcome_that_changes_nothing_locks_nothing(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """ADR-1191 section 4: a repeated `handed`, and any outcome of an order that is not open, is answered from the
    order's first read and locks neither the order nor the pull request's decision row - its transaction writes
    nothing, so its commit waits for no flush of the write-ahead log; an outcome that changes the order still locks
    both rows."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    handed = locks(checkpoints, order["id"])
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert answer(checkpoints, order["id"], "handed") == (200, {"state": "handed"})  # unchanged before the session
    assert locks(checkpoints, order["id"]) == handed
    assert answer(checkpoints, order["id"], "handed", device=checkpoints.scene.other_device)[0] == 404
    assert answer(checkpoints, order["id"], "refused", code="client_outdated", session_id=session) == (
        200,
        {"state": "lost"},
    )
    ended = locks(checkpoints, order["id"])
    assert ended != handed  # the outcome that ended the order locked and changed it
    for outcome in ("handed", "taken", "lost"):
        assert answer(checkpoints, order["id"], outcome, session_id=session) == (200, {"state": "lost"})
    assert locks(checkpoints, order["id"]) == ended
    assert [event for event, _ in events(checkpoints)] == ["ordered", "handed", "lost", "notified"]


def test_the_assignment_names_the_pull_requests_being_fixed(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 6 and ADR-608: an item of the assignment names the pull requests (`owner/name#n`) of the watching
    task's orders that are open or taken while their turn runs - the device suppresses its own notice only for a link
    whose pull request is one of them; the hub marks no link told and deletes no notice, the device reports the one
    link told by the session that took the order."""
    pull, _task, session = linked(checkpoints, pulls)
    assert report(checkpoints, item())[0] == 200
    decide(checkpoints, pull)
    ref = f"{pull.repo}#{pull.number}"
    [entry] = watched(checkpoints)["items"]
    assert entry["auto_fix"] == {"open": True, "fixing": [ref]}
    own = (UUID(entry["wg_id"]), entry["epoch"], entry["tag"])
    other = (own[0], own[1], "o" * 43)  # a link of a task without an order
    same = (own[0], own[1], "s" * 43)  # another link the same task watches: the task's orders, read once
    task = UUID(entry["task_id"])
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.fixing(connection, {own: task, other: UUID(int=1), same: task}) == {
            own: [ref],
            other: [],
            same: [ref],
        }
        assert store.fixing(connection, {}) == {}
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    [entry] = watched(checkpoints)["items"]
    assert (entry["told_key"], entry["auto_fix"]) == (
        None,
        {"open": True, "fixing": [ref]},
    )  # taken, the turn runs; not told
    turn_ended(checkpoints, session)
    assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": False, "fixing": []}
    assert report(checkpoints, item(told_session_id=session))[0] == 200  # the device tells the one link
    assert watched(checkpoints)["items"][0]["told_key"] == KEY


def test_an_adopted_link_names_the_pull_requests_of_the_adopting_task(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Section 6 for a link of a closed task that an open task works on (`watch.WATCHER`, the only case where the
    watching task is not the link's own `task_id`): the item names the pull requests of the adopting task's orders,
    which the assignment hands to auto-fix as the watching task it read (#2497) - the closed task has no order."""
    pull, first, _session = linked(checkpoints, pulls)
    assert report(checkpoints, item())[0] == 200
    close(checkpoints, first)
    adopter, adopter_session = checkpoints.outbox.session()
    involve(checkpoints, adopter, adopter_session, "resolved_conflicts")  # it works on the closed task's link
    pulls.task(pull, adopter, "resolved_conflicts", at=AT + timedelta(minutes=1))  # and is the responsible task
    assert decide(checkpoints, pull) == ["ordered"]
    assert [row[4] for row in rows(checkpoints)] == [adopter]
    [entry] = watched(checkpoints)["items"]
    assert entry["task_id"] == adopter  # watched for the adopting task, while the link stays the closed task's
    assert checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.pr_link") == [(first,)]
    assert entry["auto_fix"] == {"open": True, "fixing": [f"{pull.repo}#{pull.number}"]}


def test_the_sweep_orders_after_a_lost_signal(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    pull, _task, _session = linked(checkpoints, pulls)
    assert jobs.sweep(job(checkpoints)) == 1
    assert rows(checkpoints)[0][0] == "ordered"
    assert jobs.sweep(job(checkpoints)) == 0
    pulls.rows.pop(pull.id)  # the central state no longer knows it
    assert jobs.sweep(job(checkpoints)) == 1
    assert rows(checkpoints)[0][0] == "outdated"


# ---------------------------------------------------------------------------------------------- part C: wake


def test_a_failed_task_is_woken_once_per_head(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 6a: after a failure HOT-51 would not retry the task is started like a person's prompt would start it,
    once per pull request and head; a started session that ended without taking the order makes it
    `blocked/wake_failed`, told once."""
    desk = checkpoints.outbox.desk
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "budget_exceeded")
    decide(checkpoints, pull)
    assert jobs.sweep(job(checkpoints)) == 1
    started = desk.rows(
        "SELECT s.id::text, t.reason FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id"
        " AND t.seq = 1 WHERE s.task_id = %s AND s.id <> %s",
        task,
        session,
    )
    assert [reason for _id, reason in started] == [prompts.CONFLICT_FIX_REASON]
    failed(checkpoints, started[0][0], "guest_unreachable")
    assert jobs.sweep(job(checkpoints)) == 2  # blocked, notified
    assert rows(checkpoints)[0][:2] == ("blocked", "wake_failed")
    assert jobs.sweep(job(checkpoints)) == 0
    assert len(notified(checkpoints)) == 1
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_a_session_a_person_stopped_is_woken_and_a_closed_task_never(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    pull, task, session = linked(checkpoints, pulls)
    assert scene_.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    state(checkpoints, session, "stopping")
    decide(checkpoints, pull)
    jobs.sweep(job(checkpoints))
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    state(checkpoints, session, "stopped")
    jobs.sweep(job(checkpoints))
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]
    # a closed task: never woken
    other, other_task, other_session = linked_second(checkpoints, pulls)
    decide(checkpoints, other)
    failed(checkpoints, other_session, "guest_unreachable")
    close(checkpoints, other_task)
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        decision = store.Decision(
            connection, checkpoints.outbox.hub.clock(), checkpoints.outbox.hub.config.features, Effects()
        )
        from agent_hub.autofix import wake  # noqa: PLC0415

        [order] = store.orders(connection, other.id)
        wake.wake(decision, order, online_seconds=60)
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", other_task) == [(1,)]


def linked_second(checkpoints: Checkpoints, pulls: PullsDouble) -> tuple[Pull, str, str]:
    """A second task and pull request with a link of another tag."""
    from agent_hub.crypto import context  # noqa: PLC0415
    from tests.platform.hub.contexts.support import WK  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_links import post, sealed  # noqa: PLC0415

    task, session = checkpoints.outbox.session()
    tag = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 77)
    assert post(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
    pull = pulls.new(checkpoints.scene.org, checkpoints.outbox.desk.wg)
    pulls.task(pull, task, "created")
    return pull, task, session


def test_the_wake_waits_for_a_held_task(checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: Any) -> None:
    desk = checkpoints.outbox.desk
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "guest_unreachable")
    decide(checkpoints, pull)
    monkeypatch.setattr(hub_watch, "_task_free", lambda *_args, **_kwargs: False)
    assert jobs.sweep(job(checkpoints)) == 0
    monkeypatch.undo()
    hub = checkpoints.outbox.hub
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415

    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, task))
        assert jobs.sweep(job(checkpoints)) == 0  # a person's prompt holds the task: tried, not waited for
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert jobs.sweep(job(checkpoints)) == 1


def test_a_prompt_during_the_wake_leaves_one_main_session(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person's prompt that starts the task's session after the wake read the ended one, and before the placement
    has the audit lock: the wake starts no second main session beside it, and the order stays for the person's one."""
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "guest_unreachable")
    assert decide(checkpoints, pull) == ["ordered"]
    placement, prompted = hub_watch.placement, []

    def prompt_first(*args: Any, **kwargs: Any) -> Any:
        prompted.append(desk.prompt(writer, task).status_code)
        return placement(*args, **kwargs)

    monkeypatch.setattr(hub_watch, "placement", prompt_first)
    assert jobs.sweep(job(checkpoints)) == 0
    assert prompted == [200]
    started = desk.rows(
        "SELECT s.id::text, t.reason FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id"
        " AND t.seq = 1 WHERE s.task_id = %s AND s.depth = 0 AND s.id <> %s",
        task,
        session,
    )
    assert len(started) == 1  # the person's session alone
    assert started[0][1] != prompts.CONFLICT_FIX_REASON
    assert desk.rows("SELECT state, started_session_id FROM hub.pr_fix WHERE task_id = %s", task) == [("ordered", None)]
    assert jobs.sweep(job(checkpoints)) == 0  # the next pass finds the person's session live and starts none
    assert prompted == [200]
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_a_task_handed_over_after_the_placement_was_decided_starts_no_session(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep's wake decides the placement before it takes the task's row: a task handed over to another member in
    between (owner changed) starts no session with the placement decided for the former owner, also though the task is
    open and its newest main session is still the same ended one; the order stays `ordered`, and the next pass decides
    the placement again and wakes it."""
    desk, reader = checkpoints.outbox.desk, checkpoints.scene.reader
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "guest_unreachable")
    assert decide(checkpoints, pull) == ["ordered"]
    [(owner,)] = desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    placement, handed = hub_watch.placement, []

    def hand_over_first(*args: Any, **kwargs: Any) -> Any:
        # committed by another transaction after the wake read the task and before it takes the task's row
        desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", reader.id, task)
        handed.append(task)
        return placement(*args, **kwargs)

    monkeypatch.setattr(hub_watch, "placement", hand_over_first)
    assert jobs.sweep(job(checkpoints)) == 0
    assert handed == [task]
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert desk.rows("SELECT state, started_session_id FROM hub.pr_fix WHERE task_id = %s", task) == [("ordered", None)]
    assert desk.rows("SELECT state FROM hub.session WHERE id = %s", session) == [("failed",)]  # still the ended one
    monkeypatch.undo()
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", owner, task)
    assert jobs.sweep(job(checkpoints)) == 1  # decided again: the wake starts the session
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_an_order_no_longer_in_effect_ends_at_its_wake(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 7: an order still `ordered` whose auto-fix was switched off before the wake looked at it ends `outdated`
    with its audit row, and no session is started."""
    from agent_hub.autofix import wake  # noqa: PLC0415

    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "guest_unreachable")
    assert decide(checkpoints, pull) == ["ordered"]
    with hub.pool.connection() as connection, connection.transaction():
        [order] = store.orders(connection, pull.id)
        wake.wake(store.Decision(connection, hub.clock(), SWITCHED_OFF, Effects()), order, online_seconds=60)
    assert desk.rows("SELECT state, started_session_id FROM hub.pr_fix WHERE task_id = %s", task) == [
        ("outdated", None)
    ]
    assert [event for event, _reason in events(checkpoints)] == ["ordered", "outdated"]
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]


def test_the_sweeps_wake_places_no_session_for_a_closed_task(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep's wake (its locks are only tried) reads the task before the placement: for a task closed since the
    order was read it decides no placement and starts no session."""
    from agent_hub.autofix import wake  # noqa: PLC0415

    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    pull, task, session = linked(checkpoints, pulls)
    failed(checkpoints, session, "guest_unreachable")
    assert decide(checkpoints, pull) == ["ordered"]
    close(checkpoints, task)
    placed: list[Any] = []
    monkeypatch.setattr(hub_watch, "placement", lambda *args, **_kwargs: placed.append(args))
    with hub.pool.connection() as connection, connection.transaction():
        [order] = store.orders(connection, pull.id)
        assert order.state == store.ORDERED
        decision = store.Decision(connection, hub.clock(), hub.config.features, Effects(), held=[], try_lock=True)
        wake.wake(decision, order, online_seconds=60)
        assert decision.events == []
    assert placed == []
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]


# -------------------------------------------------------------------------------- part C: what cannot be done


def test_a_fork_without_the_app_is_reported_before_any_order(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 8: a fork whose owner has not installed the platform's App is `fork_unwritable` before any order, with
    the install link, once per head and again for a new head; while the hub does not know the installation it orders."""
    pull, task, _session = linked(checkpoints, pulls, head_is_fork=True, head_repo="someone/agent", head_owner_id=99)
    pulls.install(99, False)
    assert decide(checkpoints, pull) == ["blocked", "notified"]
    assert decide(checkpoints, pulls.put(pull, base_sha=BASE2, base_tip=BASE2)) == []
    assert decide(checkpoints, pulls.put(pull, head_sha=HEAD2)) == ["blocked", "notified"]
    assert len(notified(checkpoints)) == 2
    with checkpoints.outbox.hub.pool.connection() as connection:
        shown = store.states(connection, [pull.id])[pull.id]
    contracts_registry().validate("api/org-pull-auto-fix-put.response.json", shown)
    assert shown["step"] == {
        "reason": "fork_unwritable",
        "url": "https://github.com/apps/dfx-agent/installations/new/permissions?target_id=99",
    }
    pulls.install(99, None)
    assert decide(checkpoints, pulls.put(pull, head_sha="3" * 40)) == ["ordered"]
    assert rows(checkpoints)[-1][4] == task


def test_the_turns_own_refusal_blocks_its_head(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 8: the first refused `github.merge_base`/`github.push` of the order's turn blocks the head with its code;
    an operation before the order was taken or after its turn ended is no refusal of it."""
    pull, _task, session = linked(checkpoints, pulls)
    operation(checkpoints, session, "github.merge_base", "branch_protected")  # before: not this order's
    later(checkpoints, 1)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    later(checkpoints, 1)
    operation(checkpoints, session, "github.commit", "branch_protected")  # another type
    assert jobs.sweep(job(checkpoints)) == 0
    later(checkpoints, 1)
    operation(checkpoints, session, "github.push", "merge_unsupported")
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[0][:2] == ("blocked", "merge_unsupported")
    with checkpoints.outbox.hub.pool.connection() as connection:
        shown = store.states(connection, [pull.id])[pull.id]
    assert shown["step"] == {"reason": "merge_unsupported", "url": None}
    assert decide(checkpoints, pulls.put(pull, base_sha=BASE2, base_tip=BASE2)) == []  # that head stays blocked
    # after the turn: no refusal of that order
    other, other_task, other_session = linked_second(checkpoints, pulls)
    decide(checkpoints, other)
    [found] = [o for o in fetch(checkpoints) if o["task_id"] == other_task]
    answer(checkpoints, found["id"], "taken", session_id=other_session)
    turn_ended(checkpoints, other_session)
    later(checkpoints, 1)
    operation(checkpoints, other_session, "github.merge_base", "identity")
    assert jobs.sweep(job(checkpoints)) == 0


def handed_and_refused(
    checkpoints: Checkpoints, pulls: PullsDouble, *, ended: bool
) -> tuple[Pull, dict[str, Any], str]:
    """An order handed to an idle session that accepts it at once and has its `github.merge_base` refused within
    seconds - before the device's `taken` report, which comes with its next fetch; the turn ended or still runs."""
    pull, _task, session = linked(checkpoints, pulls)
    transition(checkpoints, session, "idle")
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    turn_began(checkpoints, session)
    later(checkpoints, 3)
    operation(checkpoints, session, "github.merge_base", "branch_protected")
    if ended:
        later(checkpoints, 5)
        transition(checkpoints, session, "idle")
    assert jobs.sweep(job(checkpoints)) == 0  # handed, not reported taken yet: nothing is read
    later(checkpoints, 100)
    return pull, order, session


@pytest.mark.parametrize("ended", [False, True])
def test_a_refusal_before_the_taken_report_blocks_the_head(
    checkpoints: Checkpoints, pulls: PullsDouble, ended: bool
) -> None:
    """Defect 1 of Review 1: the refusal window starts at the hand-over (`handed_at`), not at the device's `taken`
    report, which comes up to a fetch later; the refusal that came before that report blocks the head and is told,
    whether the order's turn still runs or ended before the report."""
    pull, order, session = handed_and_refused(checkpoints, pulls, ended=ended)
    assert answer(checkpoints, order["id"], "taken", session_id=session) == (200, {"state": "taken"})
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[0][:2] == ("blocked", "branch_protected")
    assert len(notified(checkpoints)) == 1
    assert decide(checkpoints, pulls.put(pull, base_sha=BASE2, base_tip=BASE2)) == []  # that head stays blocked


def test_the_order_turn_is_the_one_its_prompt_began(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 1 of Review 1: a session working when the order was handed ends that turn first (the guest makes it end
    its turn); that end is not the end of the order's turn, which begins with the platform prompt. A turn begun with a
    platform prompt shortly before `handed_at` (the guest accepted before the device's `handed` report) is the order's;
    one begun longer before is not."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "handed", session_id=session)
    later(checkpoints, 2)
    turn_ended(checkpoints, session, began=False)  # the interrupted turn of the session's own work
    answer(checkpoints, order["id"], "taken", session_id=session)
    assert jobs.sweep(job(checkpoints)) == 0
    assert checkpoints.outbox.desk.rows("SELECT settled_at FROM hub.pr_fix") == [(None,)]  # not settled: not begun
    ref = f"{pull.repo}#{pull.number}"
    assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": True, "fixing": [ref]}
    later(checkpoints, 1)
    turn_began(checkpoints, session)
    later(checkpoints, 1)
    operation(checkpoints, session, "github.push", "identity")
    turn_ended(checkpoints, session, began=False)
    later(checkpoints, 1)
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[0][:2] == ("blocked", "identity")
    # an idle session's guest accepted before the `handed` report arrived (within `TURN_SKEW_S`): that turn is the
    # order's, and its end ends the order's turn
    other, other_task, other_session = linked_second(checkpoints, pulls)
    decide(checkpoints, other)
    [found] = [o for o in fetch(checkpoints) if o["task_id"] == other_task]
    turn_began(checkpoints, other_session, ago=store.TURN_SKEW_S + 30)  # an earlier platform turn: not the order's
    transition(checkpoints, other_session, "idle", ago=store.TURN_SKEW_S + 20)
    answer(checkpoints, found["id"], "handed", session_id=other_session)
    turn_began(checkpoints, other_session, ago=1)
    answer(checkpoints, found["id"], "taken", session_id=other_session)
    with checkpoints.outbox.hub.pool.connection() as connection:
        [taken] = store.orders(connection, other.id)
        assert store.turn_end(connection, taken) is None
        transition(checkpoints, other_session, "idle")
        assert store.turn_end(connection, taken) == checkpoints.outbox.hub.clock()
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert checkpoints.outbox.desk.rows(
        "SELECT state, settled_at IS NOT NULL FROM hub.pr_fix WHERE pull_id = %s", other.id
    ) == [("taken", True)]


def test_a_refusal_on_another_pull_request_is_not_the_orders(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 1 of Review 1: an operation of the order's turn that the central state links to another pull request
    (another repository, or another number of the same one) is no refusal of the order; one linked to the order's own
    pull request, or to none (a refused operation's parameters are sealed), is."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "handed", session_id=session)
    turn_began(checkpoints, session)
    answer(checkpoints, order["id"], "taken", session_id=session)
    later(checkpoints, 1)
    pulls.operation(operation(checkpoints, session, "github.merge_base", "branch_protected"), "dfxswiss/other", 5)
    later(checkpoints, 1)
    pulls.operation(operation(checkpoints, session, "github.push", "identity"), pull.repo, pull.number + 100)
    assert jobs.sweep(job(checkpoints)) == 0
    later(checkpoints, 1)
    pulls.operation(operation(checkpoints, session, "github.push", "not_connected"), pull.repo, pull.number)
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[0][:2] == ("blocked", "not_connected")
    other, other_task, other_session = linked_second(checkpoints, pulls)
    decide(checkpoints, other)
    [found] = [o for o in fetch(checkpoints) if o["task_id"] == other_task]
    answer(checkpoints, found["id"], "handed", session_id=other_session)
    turn_began(checkpoints, other_session)
    answer(checkpoints, found["id"], "taken", session_id=other_session)
    later(checkpoints, 1)
    operation(checkpoints, other_session, "github.merge_base", "merge_unsupported")  # linked to no pull request
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[-1][:2] == ("blocked", "merge_unsupported")


def test_a_branch_the_platform_cannot_write_is_a_fork_reported_once_per_head(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Section 8: the turn's own refusal `repo_read_only` or `repo_not_accessible` (a fork without the App) blocks the
    head as `fork_unwritable` with the install link where the owner is known, else the step without one; told once per
    pull request and head, never ordered again for that head, ordered again for a new head."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    later(checkpoints, 1)
    operation(checkpoints, session, "github.push", "repo_read_only")
    assert jobs.sweep(job(checkpoints)) == 2
    assert rows(checkpoints)[0][:2] == ("blocked", "fork_unwritable")
    with checkpoints.outbox.hub.pool.connection() as connection:
        shown = store.states(connection, [pull.id])[pull.id]
    assert shown["step"] == {
        "reason": "fork_unwritable",
        "url": f"https://github.com/apps/dfx-agent/installations/new/permissions?target_id={pull.head_owner_id}",
    }
    assert decide(checkpoints, pulls.put(pull, base_sha=BASE2, base_tip=BASE2)) == []  # that head stays blocked
    assert jobs.sweep(job(checkpoints)) == 0
    assert len(notified(checkpoints)) == 1
    later(checkpoints, 1)
    newer = pulls.put(pull, head_sha=HEAD2, head_owner_id=None)
    assert decide(checkpoints, newer) == ["ordered"]
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    later(checkpoints, 1)
    operation(checkpoints, session, "github.merge_base", "repo_not_accessible")
    assert jobs.sweep(job(checkpoints)) == 2
    assert len(notified(checkpoints)) == 2
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.states(connection, [pull.id])[pull.id]["step"] == {"reason": "fork_unwritable", "url": None}


def test_the_sweep_takes_every_waiting_order_in_turn(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 4 of Review 1: more `ordered` orders than one pass looks at for a wake, and more `taken` ones whose turn
    runs than one pass reads the refusal of, are each taken the one looked at longest ago first; a taken order whose
    turn ended without a refusal is settled and not read again."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    task, session = scene(checkpoints)
    count = detect.SWEEP_LIMIT + 50
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        for kind in ("ordered", "taken"):
            for _ in range(count):
                pull = pulls.new(checkpoints.scene.org, desk.wg)
                pulls.task(pull, task, "created")
                connection.execute(
                    "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state,"
                    " session_id, ordered_at, handed_at, taken_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, 'develop', %s, %s, %s, %s, %s)",
                    (
                        uuid7(),
                        pull.id,
                        pull.org_id,
                        task,
                        HEAD,
                        BASE,
                        kind,
                        session if kind == "taken" else None,
                        now,
                        now if kind == "taken" else None,
                        now if kind == "taken" else None,
                    ),
                )
    checked = "SELECT state, count(*) FROM hub.pr_fix WHERE checked_at IS NOT NULL GROUP BY state ORDER BY state"
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows(checked) == [("ordered", detect.SWEEP_LIMIT), ("taken", detect.SWEEP_LIMIT)]
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows(checked) == [("ordered", count), ("taken", count)]
    assert desk.rows("SELECT count(*) FROM hub.pr_fix WHERE settled_at IS NOT NULL") == [(0,)]
    turn_ended(checkpoints, session)
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows("SELECT count(*) FROM hub.pr_fix WHERE settled_at IS NOT NULL") == [(count,)]
    settled = desk.rows("SELECT max(settled_at), max(checked_at) FROM hub.pr_fix WHERE state = 'taken'")
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows("SELECT max(settled_at), max(checked_at) FROM hub.pr_fix WHERE state = 'taken'") == settled
    # the pull requests with an open order, more than one pass decides: each pass takes those decided longest ago
    # (or never) first, so after four passes every one of them was decided (the double's conflicts are always the same
    # first ones by ID)
    assert desk.rows("SELECT count(*) FROM hub.pr_fix_state WHERE version > 0") == [(2 * count,)]  # decided, not held


# ------------------------------------------------------------------------------------------ part D: opt-out


def test_the_hosted_orchestrator_switches_auto_fix_for_its_user(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """ADR-1528: the user's hosted orchestrator switches auto-fix of a pull request off and on as its user does, and
    every change is audited once; an ordinary session's agent stays refused (the test below)."""
    desk = checkpoints.outbox.desk
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    agent = hosted_agent(checkpoints, session, session_agent(checkpoints, session))
    status, body = setting(checkpoints, pull, "off", agent)
    assert (status, body["setting"], body["effective"]) == (200, "off", False)
    status, body = setting(checkpoints, pull, "on", agent)
    assert (status, body["setting"], body["effective"]) == (200, "on", True)
    assert [row[3]["setting"] for row in audit_rows(desk, store.AUDIT_SETTING)] == ["off", "on"]


def test_the_same_setting_locks_nothing(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """ADR-1191 section 4: the setting a pull request has already is answered from a read without a lock - no
    decision row is created or locked, the setting's row stays as it is, nothing is audited - so the request's
    transaction writes nothing and its commit waits for no flush of the write-ahead log."""
    desk = checkpoints.outbox.desk
    pull, _task, _session = linked(checkpoints, pulls)
    stored = "SELECT xmin::text, xmax::text, setting FROM hub.pr_fix_setting WHERE pull_id = %s"
    held = "SELECT xmin::text, xmax::text FROM hub.pr_fix_state WHERE pull_id = %s"
    status, body = setting(checkpoints, pull, "on")  # no row: `on` already
    assert (status, body["setting"], body["effective"]) == (200, "on", True)
    assert desk.rows(stored, pull.id) == []
    assert desk.rows(held, pull.id) == []
    assert setting(checkpoints, pull, "off")[1]["setting"] == "off"
    before = (desk.rows(stored, pull.id), desk.rows(held, pull.id))
    assert before[0][0][2] == "off"
    assert len(before[1]) == 1
    status, body = setting(checkpoints, pull, "off")
    assert (status, body["setting"], body["effective"]) == (200, "off", False)
    assert (desk.rows(stored, pull.id), desk.rows(held, pull.id)) == before
    assert [row[3]["setting"] for row in audit_rows(desk, store.AUDIT_SETTING)] == ["off"]


@pytest.mark.parametrize(("stored", "asked"), [("off", "off"), ("off", "on")])
def test_a_setting_changed_between_the_read_and_the_answer_is_decided_under_the_locks(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch, stored: str, asked: str
) -> None:
    """Another person's request commits `on` right after the request's read without a lock: a request that asked
    the setting the read saw is not answered with the other one, it is decided under the locks as before (stored
    again and audited); a request whose setting the other one stored meanwhile changes nothing under the locks."""
    desk = checkpoints.outbox.desk
    pull, _task, _session = linked(checkpoints, pulls)
    assert setting(checkpoints, pull, stored)[0] == 200
    read = store.setting
    pending = ["on"]

    def raced(connection: Any, pull_id: Any) -> str:
        found = read(connection, pull_id)
        if pending:  # the other request commits now, through a connection of its own
            desk.execute("UPDATE hub.pr_fix_setting SET setting = %s WHERE pull_id = %s", pending.pop(), pull.id)
        return found

    monkeypatch.setattr(store, "setting", raced)
    status, body = setting(checkpoints, pull, asked)
    assert (status, body["setting"]) == (200, asked)
    assert desk.rows("SELECT setting FROM hub.pr_fix_setting WHERE pull_id = %s", pull.id) == [(asked,)]
    audited = [row[3]["setting"] for row in audit_rows(desk, store.AUDIT_SETTING)]
    assert audited == ([stored, asked] if asked == stored else [stored])


def test_a_person_switches_auto_fix_of_a_pull_request_off_and_on(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 7: `off` outdates an order not handed yet and a handed one runs; nothing new is ordered; a session's
    request and a reader's are refused; every change is audited once; `on` again orders."""
    desk = checkpoints.outbox.desk
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    status, body = setting(checkpoints, pull, "off")
    assert status == 200, body
    contracts_registry().validate("api/org-pull-auto-fix-put.response.json", body)
    assert (body["setting"], body["effective"], body["state"]) == ("off", False, "idle")
    assert rows(checkpoints)[0][0] == "outdated"
    assert setting(checkpoints, pull, "off") == (200, body)
    assert decide(checkpoints, pulls.put(pull, head_sha=HEAD2)) == []
    assert setting(checkpoints, pull, "on", session_agent(checkpoints, session))[0] == 403
    assert setting(checkpoints, pull, "on", checkpoints.scene.reader.browser)[0] == 403
    assert setting(checkpoints, pull, "on")[1]["effective"] is True
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["ordered"]
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "handed", session_id=session)
    assert setting(checkpoints, pull, "off")[1]["state"] == "handed"
    assert [row[3] for row in audit_rows(desk, store.AUDIT_SETTING)] == [
        {"pull_id": str(pull.id), "setting": "off"},
        {"pull_id": str(pull.id), "setting": "on"},
        {"pull_id": str(pull.id), "setting": "off"},
    ]
    # a pull request of another organization, one the central state does not hold, a malformed address: not found
    assert setting(checkpoints, pulls.new(checkpoints.scene.org, desk.wg), "on", org=uuid7())[0] == 404
    assert setting(checkpoints, dataclasses.replace(pull, number=999), "on")[0] == 404
    writer = checkpoints.scene.writer.browser
    for path in ("-x/agent/1", "dfxswiss/agent/0", "dfxswiss/agent/9999999999", "dfxswiss/a%20b/1"):
        found = writer.put(f"/v1/orgs/{checkpoints.scene.org}/pulls/{path}/auto-fix", json={"setting": "on"})
        assert found.status_code == 404, path


def test_an_admin_opts_a_pull_request_out_before_any_task_is_linked(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect of Review 2 at 4b84b70 (section 7): the opt-out is stored before the first order exists - a pull request
    the central state holds and no task is linked to is set by an admin of the organization, refused to a member who
    is not one (also with `wg:write` on the workgroup), and audited without a workgroup; once a task is linked a
    writer of the workgroup sets it as well (an admin: the test below), and no order is made while it stays `off`."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    pull = pulls.new(scene_.org, desk.wg, wg_id=None)
    assert setting(checkpoints, pull, "off", scene_.writer.browser)[0] == 403
    assert setting(checkpoints, pull, "off", scene_.reader.browser)[0] == 403
    assert desk.rows("SELECT count(*) FROM hub.pr_fix_setting") == [(0,)]
    status, body = setting(checkpoints, pull, "off", scene_.admin.browser)
    assert status == 200, body
    contracts_registry().validate("api/org-pull-auto-fix-put.response.json", body)
    assert (body["setting"], body["effective"], body["state"]) == ("off", False, "idle")
    stored = desk.rows("SELECT setting, set_by::text FROM hub.pr_fix_setting WHERE pull_id = %s", pull.id)
    assert stored == [("off", scene_.admin.id)]
    [audited] = audit_rows(desk, store.AUDIT_SETTING)
    assert audited[3] == {"pull_id": str(pull.id), "setting": "off"}
    assert desk.rows("SELECT wg_id FROM hub.audit WHERE action = %s", store.AUDIT_SETTING) == [(None,)]
    assert setting(checkpoints, pull, "off", scene_.admin.browser) == (200, body)
    # a task is linked: the setting holds (no order), and the workgroup's write right applies as before
    task, _session = scene(checkpoints)
    linked_pull = pulls.put(pull, wg_id=UUID(str(desk.wg)))
    pulls.task(linked_pull, task, "created")
    assert decide(checkpoints, linked_pull) == []
    assert rows(checkpoints) == []
    assert setting(checkpoints, linked_pull, "on", scene_.reader.browser)[0] == 403
    assert setting(checkpoints, linked_pull, "on", scene_.writer.browser)[1]["effective"] is True


def test_the_setting_never_tells_an_outsider_whether_a_pull_request_exists(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect of Review 2 of #4430: a person of another organization, and one removed from this one, got `403` for a
    pull request the hub holds and `404` for one it does not. Both answers are the same `404` now, with a linked task
    and without one."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    held, _task, _session = linked(checkpoints, pulls)
    unlinked = pulls.new(scene_.org, desk.wg, wg_id=None)
    absent = dataclasses.replace(held, number=999)
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        scene_.org,
        scene_.reader.id,
    )
    for outsider in (scene_.stranger.browser, scene_.reader.browser):
        for pull in (held, unlinked, absent):
            assert setting(checkpoints, pull, "off", outsider) == (404, {"error": "not_found"}), pull
    assert desk.rows("SELECT count(*) FROM hub.pr_fix_setting") == [(0,)]
    assert setting(checkpoints, held, "off", scene_.writer.browser)[0] == 200


@pytest.mark.parametrize("level", ["read", None])
def test_an_admin_sets_a_linked_pull_request_without_write_access_until_the_workgroup_is_archived(
    checkpoints: Checkpoints, pulls: PullsDouble, level: str | None
) -> None:
    """ADR-1660, amendment of 2026-12-29: two admins do not differ by the workgroups each was added to; a member who
    only reads is refused as before."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    pull, _task, _session = linked(checkpoints, pulls)
    key = (desk.wg, scene_.admin.id)
    if level is None:
        desk.execute(
            "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %s AND user_id = %s",
            *key,
        )
    else:
        desk.execute("UPDATE hub.wg_access SET access = %s WHERE wg_id = %s AND user_id = %s", level, *key)
    status, body = setting(checkpoints, pull, "off", scene_.admin.browser)
    assert (status, body["setting"], body["effective"]) == (200, "off", False)
    stored = "SELECT setting, set_by::text FROM hub.pr_fix_setting WHERE pull_id = %s"
    assert desk.rows(stored, pull.id) == [("off", scene_.admin.id)]
    assert setting(checkpoints, pull, "on", scene_.reader.browser)[0] == 403
    desk.execute("UPDATE hub.wg SET is_default = false, archived_seq = created_seq + 1 WHERE id = %s", desk.wg)
    assert setting(checkpoints, pull, "on", scene_.admin.browser) == (403, {"error": "forbidden"})
    assert desk.rows(stored, pull.id) == [("off", scene_.admin.id)]


def test_off_and_on_again_orders_the_open_conflict_of_the_same_head_and_base(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect of Review 1 at 9ba72c8 (owner point 7, "and on again"): an order outdated before it was handed was never
    sent and does not use up the one order per pull request, head and base - after `off` and `on` again, or after the
    task link was gone and came back, the conflict still open on the same head and base is ordered again. A handed
    order was sent: once outdated it keeps its key, and the same head and base is not ordered again."""
    pull, task, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    assert setting(checkpoints, pull, "off")[1]["state"] == "idle"
    assert decide(checkpoints, pulls.put(pull)) == []
    assert setting(checkpoints, pull, "on")[1]["effective"] is True
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["ordered"]
    assert [row[:4] for row in rows(checkpoints)] == [("outdated", None, HEAD, BASE), ("ordered", None, HEAD, BASE)]
    # the task link gone (the central state lists none) and back: ordered again too
    links = pulls.tasks.pop(pull.id)
    assert decide(checkpoints, pulls.put(pull)) == ["outdated"]
    pulls.tasks[pull.id] = links
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["ordered"]
    # a handed order was sent: ended by the pull request's close, it keeps its key after the reopen
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert decide(checkpoints, pulls.put(pull, state="closed")) == ["outdated"]
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull, state="open")) == []
    assert [row[0] for row in rows(checkpoints)] == ["outdated", "outdated", "outdated"]
    assert rows(checkpoints)[-1][4] == task


def test_switched_off_a_lost_order_ends_instead_of_waking(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 3 of Review 2 (section 7): `off` takes effect at once and a handed order only runs to its end - a device
    that reports it `lost` after `off` (its session failed) ends it `outdated`; no session is started, nothing is handed
    again. The same holds while the feature is off."""
    desk = checkpoints.outbox.desk
    pull, task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert setting(checkpoints, pull, "off")[1]["state"] == "handed"
    failed(checkpoints, session, "guest_unreachable")
    assert answer(checkpoints, order["id"], "lost", session_id=session) == (200, {"state": "outdated"})
    assert [event for event, _ in events(checkpoints)][-2:] == ["lost", "outdated"]
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert fetch(checkpoints) == []
    assert jobs.sweep(job(checkpoints)) == 0
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.in_effect(connection, None, pull.id) is False
        assert store.in_effect(connection, checkpoints.outbox.hub.config.features, pull.id) is False
    assert setting(checkpoints, pull, "on")[1]["effective"] is True
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert store.in_effect(connection, checkpoints.outbox.hub.config.features, pull.id) is True


def test_a_clean_read_clears_a_handed_order(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 1 of Review 2 (section 4 point 3, owner requirement 4): a consistent clean read clears every order, a
    handed one too, so a conflict again on the same head and base is ordered again."""
    desk = checkpoints.outbox.desk
    pull, _task, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert decide(checkpoints, pulls.put(pull, mergeable="clean")) == ["outdated"]
    assert desk.rows("SELECT state, cleared_at IS NOT NULL FROM hub.pr_fix") == [("outdated", True)]
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull, mergeable="conflict")) == ["ordered"]
    assert [row[:4] for row in rows(checkpoints)] == [("outdated", None, HEAD, BASE), ("ordered", None, HEAD, BASE)]


def test_an_open_order_of_a_task_no_longer_responsible_ends(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 2 of Review 2 (owner requirement 2): the creator's order not handed yet, the creator closes - on the same
    head the open pusher's order supersedes it at once, and the creator's is cleared (`pr_fix_once`)."""
    desk = checkpoints.outbox.desk
    pull, first, _session = linked(checkpoints, pulls)
    pusher, _pusher_session = checkpoints.outbox.session()
    pulls.task(pull, pusher, "pushed", at=AT + timedelta(minutes=1))
    assert decide(checkpoints, pull) == ["ordered"]
    close(checkpoints, first)
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["superseded", "ordered"]
    assert rows(checkpoints) == [("superseded", None, HEAD, BASE, first), ("ordered", None, HEAD, BASE, pusher)]
    assert desk.rows("SELECT cleared_at IS NOT NULL FROM hub.pr_fix ORDER BY ordered_at, id") == [(True,), (False,)]
    assert [order["task_id"] for order in fetch(checkpoints)] == [pusher]


def test_a_handed_order_of_a_closed_task_ends_with_its_no_task_report(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect 2 of Review 2: the handed order of a sole creator that closed ends `outdated` (cleared) when `no_task` is
    reported for the same head; an open pusher that comes later gets its order on that head at once."""
    desk = checkpoints.outbox.desk
    pull, first, session = linked(checkpoints, pulls)
    assert decide(checkpoints, pull) == ["ordered"]
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    close(checkpoints, first)
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["outdated", "blocked", "notified"]
    assert rows(checkpoints) == [("outdated", None, HEAD, BASE, first), ("blocked", "no_task", HEAD, BASE, first)]
    assert desk.rows("SELECT state FROM hub.pr_fix WHERE state IN ('ordered', 'handed')") == []
    pusher, _pusher_session = checkpoints.outbox.session()
    pulls.task(pull, pusher, "pushed", at=AT + timedelta(minutes=1))
    later(checkpoints, 1)
    assert decide(checkpoints, pulls.put(pull)) == ["ordered"]
    assert rows(checkpoints)[-1] == ("ordered", None, HEAD, BASE, pusher)


# --------------------------------------------------------------------------------------------- reads and sweep


def test_the_read_by_repository_and_number(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 13: `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<n>` answers each named pull request's
    `auto_fix` in the order asked (the repository in lower case), null for one the central state does not hold; the
    link reads carry nothing of auto-fix (no link is mapped to a pull request)."""
    desk = checkpoints.outbox.desk
    pull, _task, _session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    other = pulls.new(checkpoints.scene.org, desk.wg)
    status, body = read(checkpoints, "DFXswiss/Agent#1", "dfxswiss/agent#2", "dfxswiss/agent#99")
    assert status == 200, body
    contracts_registry().validate("api/org-pulls-auto-fix.response.json", body)
    [first, second, unknown] = body["items"]
    assert (first["pull"], first["auto_fix"]["state"], first["auto_fix"]["effective"]) == (
        "dfxswiss/agent#1",
        "ordered",
        True,
    )
    assert (second["pull"], second["auto_fix"]["state"], second["auto_fix"]["effective"]) == (
        f"dfxswiss/agent#{other.number}",
        "idle",
        False,
    )
    assert unknown == {"pull": "dfxswiss/agent#99", "auto_fix": None}
    for wrong in (
        [],
        ["dfxswiss/agent"],
        ["dfxswiss/agent#0"],
        ["dfxswiss/agent#9999999999"],
        ["dfxswiss/agent#1"] * 51,
    ):
        assert read(checkpoints, *wrong, contract=False)[0] == 400, wrong
    assert read(checkpoints, "dfxswiss/agent#1", org=uuid7())[0] in (403, 404)
    [link] = error(checkpoints.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/pr-links"))[1]["items"]
    assert "auto_fix" not in link
    assert "pull_id" not in link


def test_the_sweep_never_starves_and_never_waits(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 8 of Review 1: more open orders than one pass takes, all no longer in effect, end `outdated` in turns,
    the one decided longest ago first; a pass that cannot take the audit lock ends at once instead of waiting."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    task, _session = scene(checkpoints)
    many = [pulls.new(checkpoints.scene.org, desk.wg) for _ in range(detect.SWEEP_LIMIT + 50)]
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        for pull in many:
            connection.execute(
                "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'develop', 'ordered', %s)",
                (uuid7(), pull.id, pull.org_id, task, HEAD, BASE, now),
            )
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert jobs.sweep(job(checkpoints)) == 0
    assert jobs.sweep(job(checkpoints)) == detect.SWEEP_LIMIT
    later(checkpoints, 1)
    assert jobs.sweep(job(checkpoints)) == 50
    assert desk.rows("SELECT state, count(*) FROM hub.pr_fix GROUP BY state") == [("outdated", detect.SWEEP_LIMIT + 50)]


def test_a_pull_requests_row_held_by_another_transaction_is_skipped(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    pull, _task, _session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.pr_fix_state WHERE pull_id = %s FOR UPDATE", (pull.id,))
        assert decide(checkpoints, pulls.put(pull, mergeable="clean")) == []
        assert jobs.sweep(job(checkpoints)) == 0
        known = pulls.rows.pop(pull.id)  # forgotten by the central state while held: the next pass ends it
        assert jobs.sweep(job(checkpoints)) == 0
    pulls.rows[pull.id] = known
    assert decide(checkpoints, pulls.put(pull, mergeable="clean")) == ["outdated"]


def test_a_taken_order_a_device_answer_holds_is_skipped(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 4 of Review 1: the sweep never takes a blocking lock - a taken order whose rows a device's answer holds
    (the pull request's lock, its decision row and the order) is left to the next pass."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    checked = "SELECT checked_at IS NOT NULL FROM hub.pr_fix"
    with hub.pool.connection() as holder, holder.transaction():
        store.hold(holder, pull.id, pull.org_id, wait=True)
        holder.execute("SELECT 1 FROM hub.pr_fix WHERE pull_id = %s FOR UPDATE", (pull.id,))
        assert jobs.sweep(job(checkpoints)) == 0
        assert desk.rows(checked) == [(False,)]
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows(checked) == [(True,)]


def test_an_order_without_its_pull_request_or_links(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """A pull request the central state no longer knows is neither decided nor handed, and an open order of it names
    no pull request in the assignment."""
    pull, _task, _session = linked(checkpoints, pulls)
    assert decide(checkpoints, dataclasses.replace(pull, id=UUID(uuid7()))) == []
    decide(checkpoints, pull)
    [_order] = fetch(checkpoints)
    pulls.rows.pop(pull.id)
    assert fetch(checkpoints) == []
    assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": False, "fixing": []}


def test_a_person_is_told_once_per_head_and_reason(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Section 8: a second refused order of the same head and reason is not told again (`notified_at` of the first);
    a person who switched the kind off is told nothing, and the occasion counts as told all the same."""
    scene_ = checkpoints.scene
    pull, task, session = linked(checkpoints, pulls)
    assert owner(checkpoints, task) == str(scene_.writer.id)
    for base in (BASE, BASE2):  # the conflict came back on the same head after a clean read
        decide(checkpoints, pulls.put(pull, mergeable="clean"))
        assert decide(checkpoints, pulls.put(pull, mergeable="conflict", base_sha=base, base_tip=base)) == ["ordered"]
        [order] = fetch(checkpoints)
        assert answer(checkpoints, order["id"], "refused", code="client_outdated", session_id=session) == (
            200,
            {"state": "lost"},
        )
        later(checkpoints, 1)
    assert len(notified(checkpoints)) == 1
    # the second occasion is not told again: it counts as told, and nothing is audited as told (Review 2 note)
    assert [event for event, _reason in events(checkpoints)].count("notified") == 1
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_fix WHERE notified_at IS NOT NULL") == [(2,)]
    desk = checkpoints.outbox.desk
    desk.execute(  # the person's preference `conflict_fixes` off (`notifications.preferences`)
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at, work_notifications)"
        " VALUES (%s, 'auto', 'de', now(), '{\"conflict_fixes\": false}')",
        scene_.writer.id,
    )
    assert decide(checkpoints, pulls.put(pull, head_sha=HEAD2)) == ["ordered"]
    [order] = fetch(checkpoints)
    assert answer(checkpoints, order["id"], "refused", code="client_outdated", session_id=session) == (
        200,
        {"state": "lost"},
    )
    assert len(notified(checkpoints)) == 1
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_fix WHERE notified_at IS NOT NULL") == [(3,)]
    assert [event for event, _reason in events(checkpoints)].count("notified") == 1  # switched off: nobody was told


def test_a_session_without_a_device_gets_no_hint(
    checkpoints: Checkpoints, pulls: PullsDouble, published: publish.MemoryPublisher
) -> None:
    pull, _task, session = linked(checkpoints, pulls)
    checkpoints.outbox.desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", session)
    published.clear()
    assert decide(checkpoints, pull) == ["ordered"]
    assert [item for item in published.items() if item.frame == store.HINT] == []


def test_the_notification_kind_reads_only_its_own_reference() -> None:
    order, pull = uuid7(), uuid7()
    assert notification_kinds._detail(f"undelivered:{order}:{pull}") == {
        "order_id": order,
        "pull_id": pull,
        "reason": "undelivered",
    }
    for ref in (None, "", f"other:{order}:{pull}", f"no_task:x:{pull}", f"no_task:{order}:x", f"no_task:{order}"):
        assert notification_kinds._detail(ref) is None


def test_constants_of_the_decision() -> None:
    assert (store.SAME_HEAD_S, store.REHAND_AFTER_S, store.HOLD_S, detect.SWEEP_LIMIT) == (3600, 300, 900, 200)
    assert store.LOCK_WAIT_MS == 50
    assert store.enabled(None) is False


# ------------------------------------------------------------------------------------ ADR-1191: within the maximum


def test_the_assignment_reads_only_the_unsettled_orders(checkpoints: Checkpoints, pulls: PullsDouble) -> None:
    """Defect 3a of Review 2 (ADR-1191): the device's pr-watch read (`store.fixing`, its one statement `_FIXING`) never
    reads a taken order the sweep settled - its turn has ended - and finds the task's open and unsettled orders by the
    partial index `pr_fix_task_unsettled`, however many settled orders the task has."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    pull, task, session = linked(checkpoints, pulls)
    assert report(checkpoints, item())[0] == 200
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    turn_ended(checkpoints, session)
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows("SELECT state, settled_at IS NOT NULL FROM hub.pr_fix") == [("taken", True)]
    assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": False, "fixing": []}
    parameters = {**store._TURN_PARAMETERS, "tasks": [UUID(task)]}
    with hub.pool.connection() as connection:
        assert connection.execute(store._FIXING, parameters).fetchall() == []  # the settled order is no row
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(  # many settled orders of the task: the read must not walk them
            "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, session_id,"
            " ordered_at, handed_at, taken_at, settled_at)"
            " SELECT gen_random_uuid(), gen_random_uuid(), %s, %s, %s, %s, 'develop', 'taken', %s, %s, %s, %s, %s"
            " FROM generate_series(1, 5000)",
            (pull.org_id, task, HEAD, BASE, session, *([hub.clock()] * 4)),
        )
        connection.execute("ANALYZE hub.pr_fix")
        plan = connection.execute(f"EXPLAIN {store._FIXING}", parameters).fetchall()
    assert "pr_fix_task_unsettled" in " ".join(row[0] for row in plan)
    assert watched(checkpoints)["items"][0]["auto_fix"] == {"open": False, "fixing": []}


def test_a_request_waits_for_a_held_pull_request_only_within_the_bound(
    checkpoints: Checkpoints, pulls: PullsDouble
) -> None:
    """Defect 3b of Review 2 (ADR-1191 section 7): the PUT of the setting and the device's POST of an outcome wait for
    the pull request's advisory lock and its decision row at most `store.LOCK_WAIT_MS`, then answer `503 unavailable`
    with `Retry-After: 1` and change nothing; once the holder is done, both go through. A request that got its lock
    keeps the transaction's `lock_timeout` as it was."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    path = f"/v1/orgs/{checkpoints.scene.org}/pulls/{pull.repo}/{pull.number}/auto-fix"
    holds = (
        ("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (store.PULL_LOCK, str(pull.id))),
        ("SELECT 1 FROM hub.pr_fix_state WHERE pull_id = %s FOR UPDATE", (pull.id,)),
    )
    for statement, values in holds:
        with hub.pool.connection() as holder, holder.transaction():
            holder.execute(statement, values)
            put = checkpoints.scene.writer.browser.put(path, json={"setting": "off"})
            assert (put.status_code, put.headers.get("Retry-After"), put.json()) == (503, "1", {"error": "unavailable"})
            assert answer(checkpoints, order["id"], "handed", session_id=session)[0] == 503
            started = time.monotonic()
            with pytest.raises(HubError) as refused, hub.pool.connection() as connection, connection.transaction():
                store.hold(connection, pull.id, pull.org_id, wait=True)
            waited = time.monotonic() - started
        assert (refused.value.code, refused.value.headers) == ("unavailable", {"Retry-After": "1"})
        # it waited for the lock and then gave up with the refusal above; how fast is the measurement's (ADR-3753)
        assert waited >= store.LOCK_WAIT_MS / 1000, waited
    assert desk.rows("SELECT count(*) FROM hub.pr_fix_setting") == [(0,)]
    assert rows(checkpoints)[0][0] == "ordered"
    with hub.pool.connection() as connection, connection.transaction():
        before = connection.execute("SELECT current_setting('lock_timeout')").fetchone()
        assert store.hold(connection, pull.id, pull.org_id, wait=True) is True
        assert connection.execute("SELECT current_setting('lock_timeout')").fetchone() == before
    assert answer(checkpoints, order["id"], "handed", session_id=session) == (200, {"state": "handed"})
    assert setting(checkpoints, pull, "off")[1]["state"] == "handed"


def test_the_sweep_holds_no_lock_beyond_one_pull_request(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 3c of Review 2 (ADR-1191 section 3): the sweep decides each pull request in a transaction of its own -
    when it decides the next one, the previous one's decision is committed and its lock and the audit lock are free, so
    a request waits for the sweep at most one decision."""
    hub = checkpoints.outbox.hub
    task, _session = scene(checkpoints)
    first, second = (pulls.new(checkpoints.scene.org, checkpoints.outbox.desk.wg) for _ in range(2))
    for pull in (first, second):
        pulls.task(pull, task, "created")
    decided: list[UUID] = []
    seen: list[tuple[list[bool], int]] = []
    original = detect._pull

    def spy(decision: store.Decision, state: port.PullState, pull_id: UUID) -> None:
        with hub.pool.connection() as other, other.transaction():
            free = [
                other.execute(
                    "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (store.PULL_LOCK, str(done))
                ).fetchone()[0]
                for done in decided
            ]
            committed = other.execute("SELECT count(*) FROM hub.pr_fix WHERE pull_id = ANY(%s)", (decided,)).fetchone()
        seen.append((free, committed[0]))
        original(decision, state, pull_id)
        decided.append(pull_id)

    monkeypatch.setattr(detect, "_pull", spy)
    assert jobs.sweep(job(checkpoints)) == 2
    assert seen == [([], 0), ([True], 1)]
    with hub.pool.connection() as other, other.transaction():  # nothing of the pass is held after it
        assert other.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone() == (True,)


def test_the_sweep_takes_the_audit_lock_only_for_its_append(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 at ff5a76c (ADR-1191 section 3): a step of the sweep holds its audit rows and takes the global audit
    lock only to append them, after its reads - and a wake only right before it creates the session, after the
    placement's reads: during the decision and during the placement another transaction takes the audit lock at once.
    When another transaction holds it at the append, the step is rolled back and the pass ends."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    _pull, task, session = linked(checkpoints, pulls)
    free: list[str] = []

    def other_takes_it(where: str) -> None:
        with hub.pool.connection() as other, other.transaction():
            if other.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone() == (True,):
                free.append(where)

    decide_ = store.decide

    def deciding(decision: store.Decision, *args: Any, **kwargs: Any) -> None:
        other_takes_it("before the decision")
        decide_(decision, *args, **kwargs)
        other_takes_it("after the decision")

    monkeypatch.setattr(store, "decide", deciding)
    with hub.pool.connection() as holder, holder.transaction():  # held at the append: rolled back, nothing kept
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert jobs.sweep(job(checkpoints)) == 0
    assert rows(checkpoints) == []
    free.clear()
    assert jobs.sweep(job(checkpoints)) == 1
    assert free == ["before the decision", "after the decision"]
    assert [event for event, _ in events(checkpoints)] == ["ordered"]
    # the wake: the placement's reads run without the audit lock, the session's creation with it
    failed(checkpoints, session, "guest_unreachable")
    from agent_hub.scheduler import load  # noqa: PLC0415 - the placement `contexts.watch._start` decides with

    placing = load.decide

    def placed(*args: Any, **kwargs: Any) -> Any:
        other_takes_it("during the placement")
        return placing(*args, **kwargs)

    monkeypatch.setattr(load, "decide", placed)
    free.clear()
    later(checkpoints, 1)
    assert jobs.sweep(job(checkpoints)) == 1  # started
    assert "during the placement" in free
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_the_sweep_skips_what_changed_since_its_read(
    checkpoints: Checkpoints, pulls: PullsDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each item of a pass is read again in its own transaction: a candidate the central state no longer knows and
    that has no order changes nothing, and a taken order that is no longer taken when its turn comes is not read for
    a refusal."""
    pull, _task, session = linked(checkpoints, pulls)
    decide(checkpoints, pull)
    [order] = fetch(checkpoints)
    answer(checkpoints, order["id"], "taken", session_id=session)
    with checkpoints.outbox.hub.pool.connection() as connection:
        [stale] = blocked.taken_orders(connection, 1)
    outdated = "UPDATE hub.pr_fix SET state = 'outdated', ended_at = now() WHERE id = %s"
    checkpoints.outbox.desk.execute(outdated, stale.id)
    monkeypatch.setattr(detect, "_candidates", lambda _connection, _state, _now: [UUID(uuid7())])
    monkeypatch.setattr(blocked, "taken_orders", lambda _connection, _limit: [stale])
    before = rows(checkpoints)
    assert jobs.sweep(job(checkpoints)) == 0
    assert rows(checkpoints) == before
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_fix WHERE state = 'blocked'") == [(0,)]
