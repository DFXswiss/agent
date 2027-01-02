"""U-HUB-scheduler (delivery): the hub measures how long prompts wait for their delivery on each device; a device whose
runner is delayed takes no new work while another device can, and the hub's textfile names the wait for the alarm
(`agent_hub.scheduler.delivery`, `agent_hub.scheduler.core.judge` reason `delayed(<n>)`)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.billing import binding, credit
from agent_hub.capacity import room, starts
from agent_hub.failover import watchdog
from agent_hub.models import moves
from agent_hub.operations import placement
from agent_hub.scheduler import delivery, health, jobs, load
from agent_hub.scheduler.core import Candidate, Placement, choose
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import prompts
from agent_hub.storage import textfile
from agent_hub.storage.jobs import TEXTFILE_INTERVAL_SECONDS
from agent_hub.workplace import store as workplace
from tests.platform.hub.billing.support import price_list
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.failover.test_watchdog import (
    child_of,
    heartbeat_names,
    order_waits,
    placed_on,
    waiting_with_a_prompt,
)
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.scheduler import test_symmetric as symmetric
from tests.platform.hub.scheduler.test_core import NOW, A, B, C, dev
from tests.platform.hub.tasks.support import Desk

LATE = delivery.DELAYED_THRESHOLD
READY = ("vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")


def late(device_id: str, waiting: int = LATE, *, load: int = 10, start_failures: int = 0) -> Candidate:
    """An idle-looking device (a low score) on which `waiting` prompts wait too long."""
    return replace(dev(device_id, load=load, start_failures=start_failures), prompts_waiting=waiting)


@pytest.fixture(autouse=True)
def forget() -> Iterator[None]:
    """The measurement lives in the hub process: no test sees another one's."""
    delivery.STATE.keep(None)
    yield
    delivery.STATE.keep(None)


# --- the decision (pure) ---


def test_a_delayed_device_takes_no_new_session_while_another_can() -> None:
    """2026-12-26: the device with the saturated runner looks free (its machine is), so the score would choose it."""
    found = choose([late(A), dev(B, load=60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert f"{A}:delayed({LATE})" in found.detail


def test_a_device_whose_reports_run_behind_takes_no_new_session_while_another_can() -> None:
    """2027-01-01: no prompt waits on it, since the hub has not heard of its starts yet, and its machine is free."""
    slow = replace(dev(A, load=10), reports_behind=7253.4)
    found = choose([slow, dev(B, load=60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert f"{A}:behind(7253s)" in found.detail
    for other in (dev(B, host_free=0), late(B, load=60), replace(dev(B, load=60), reports_behind=301.0)):
        only = choose([slow, other], now=NOW)
        assert isinstance(only, Placement)
        assert only.device_id == A
    edge = choose([replace(slow, reports_behind=float(delivery.BEHIND_SECONDS)), dev(B, load=60)], now=NOW)
    assert isinstance(edge, Placement)
    assert edge.device_id == A
    assert [item.device_id for item in workplace.ranked([slow, dev(B, load=60)], NOW)] == [B, A]


def test_a_device_with_fewer_late_prompts_still_takes_work() -> None:
    """One or two sessions whose agent hangs are no delay of the runner."""
    found = choose([late(A, LATE - 1), dev(B, load=60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == A
    assert "delayed" not in found.detail


def test_a_delayed_device_is_still_used_when_every_other_one_is_delayed_or_full() -> None:
    every = choose([late(A), late(B, LATE + 5, load=60)], now=NOW)
    assert isinstance(every, Placement)
    assert every.device_id == A
    only = choose([late(A), dev(B, host_free=0)], now=NOW)
    assert isinstance(only, Placement)
    assert only.device_id == A


def test_a_failing_device_never_makes_a_delayed_one_the_better_choice_and_the_other_way_round() -> None:
    """Point 8 comes before point 9: of a failing and a delayed device the delayed one takes the work, and a third one
    that is neither takes it from both, each named with its reason."""
    failing = dev(B, load=5, start_failures=health.FAILING_THRESHOLD)
    two = choose([late(A), failing], now=NOW)
    assert isinstance(two, Placement)
    assert two.device_id == A
    three = choose([late(A), failing, dev(C, load=90)], now=NOW)
    assert isinstance(three, Placement)
    assert three.device_id == C
    assert f"{A}:delayed({LATE})" in three.detail
    assert f"{B}:failing({health.FAILING_THRESHOLD})" in three.detail


def test_moves_children_test_runs_and_work_vms_take_a_delayed_device_last() -> None:
    """Their room is tested after the order (Review 2 of #3051): a delayed device comes after every other one, whatever
    its score, and is never left out, so it takes the work when no other one has the room."""
    found = [late(A), dev(B, load=60), dev(C, load=90)]
    assert [item.device_id for item, _fit in room.eligible(found, NOW)] == [B, C, A]
    assert [item.device_id for item in starts._run_ranked(found, NOW)] == [B, C, A]
    assert [item.device_id for item in workplace.ranked(found, NOW)] == [B, C, A]
    both = [late(A, load=60), late(B, LATE + 5)]
    assert [item.device_id for item, _fit in room.eligible(both, NOW)] == [B, A]


def test_test_runs_and_work_vms_take_a_failing_device_last_and_never_leave_it_out() -> None:
    """ADR-4588: with the failing devices left out before the room was tested, a run waited for the full devices while
    a failing one had room. A failing device comes after a delayed one too (point 8 before point 9), and a device that
    is out of the question for another reason stays out."""
    many = health.FAILING_THRESHOLD
    found = [dev(A, load=10, start_failures=many), dev(B, load=60, start_failures=many - 1), late(C, load=5)]
    assert [item.device_id for item in starts._run_ranked(found, NOW)] == [B, C, A]
    assert [item.device_id for item in workplace.ranked(found, NOW)] == [B, C, A]
    every = [dev(A, load=60, start_failures=many), dev(B, load=10, start_failures=many + 5)]
    assert [item.device_id for item in starts._run_ranked(every, NOW)] == [B, A]
    assert [item.device_id for item in workplace.ranked(every, NOW)] == [B, A]
    away = [replace(found[0], online=False), found[1]]
    assert [item.device_id for item in starts._run_ranked(away, NOW)] == [B]
    assert [item.device_id for item in workplace.ranked(away, NOW)] == [B]


def test_a_child_takes_a_delayed_device_after_a_strained_one() -> None:
    """Review 2 of #3095: the order of a child sorts by the strain again, which put a delayed device without strain
    before every strained one."""
    slow = replace(symmetric.dev(symmetric.A), prompts_waiting=LATE)
    strained = symmetric.dev(symmetric.B, queued=1024)
    ordered = placement.order([slow, strained], symmetric.NOW)
    assert [item.device_id for item in ordered] == [symmetric.B, symmetric.A]
    weights = {symmetric.A: 1, symmetric.B: 1}
    parent = placement.balance_key((slow, slow.fit()), weights)
    assert parent > placement.balance_key((strained, strained.fit()), weights)


def test_a_delayed_device_changes_neither_the_turns_nor_the_weights_of_the_others() -> None:
    """Review 2 of #3095: the devices left are weighed and ordered as if the delayed one were not there."""

    def chosen(items: list[Candidate], turn: int) -> str:
        found = choose([replace(item, turn=turn) for item in items], now=symmetric.NOW)
        assert isinstance(found, Placement)
        return found.device_id

    first, second = symmetric.A, symmetric.B
    slow = replace(symmetric.dev(symmetric.C), prompts_waiting=LATE)  # it reports no cores
    equal = [symmetric.dev(first), symmetric.dev(second)]
    assert [chosen([*equal, slow], turn) for turn in range(4)] == [first, second, first, second]
    sized = [symmetric.dev(first, units=6, cores=36), symmetric.dev(second, units=4, cores=12)]
    assert chosen(sized, 0) == first
    assert chosen([*sized, slow], 0) == first


def test_a_chosen_device_is_left_while_it_is_delayed() -> None:
    found = choose([late(A), dev(B, load=60)], now=NOW, preferred=A)
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert f"preferred={A}:delayed({LATE})" in found.detail
    alone = choose([late(A)], now=NOW, preferred=A)
    assert isinstance(alone, Placement)
    assert alone.device_id == A


# --- the measurement in the process ---


def test_the_running_vm_of_a_delayed_device_is_no_reason_to_wait_for_its_runner() -> None:
    """ADR-3028: a new session joins a running session VM first, but not behind a delayed runner while another device
    can make a VM; where every device is delayed, the running VM counts again."""
    joinable = replace(late(A), vms=dev(A, vm="running").vms)
    decision = choose([joinable, dev(B, load=90)], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == B
    decision = choose([late(B, load=1), joinable], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == A
    # the device an earlier attempt failed on offers its VM no more while another one is there, delayed or not
    decision = choose([late(B, load=1), joinable], now=NOW, avoid=A)
    assert isinstance(decision, Placement)
    assert decision.device_id == B


def test_a_measurement_counts_for_three_intervals_and_then_says_nothing() -> None:
    delivery.STATE.keep(delivery.Measured(NOW, {A: delivery.Waits(4, 278.0)}))
    assert delivery.STATE.counts(NOW + timedelta(seconds=delivery.FRESH_SECONDS)) == {A: 4}
    assert delivery.STATE.counts(NOW + timedelta(seconds=delivery.FRESH_SECONDS + 1)) == {}
    delivery.STATE.keep(None)
    assert delivery.STATE.counts(NOW) == {}
    assert delivery.STATE.behind(NOW) == {}
    delivery.STATE.keep(delivery.Measured(NOW, {}, behind={A: 900.0}))
    assert delivery.STATE.behind(NOW + timedelta(seconds=delivery.FRESH_SECONDS)) == {A: 900.0}
    assert delivery.STATE.behind(NOW + timedelta(seconds=delivery.FRESH_SECONDS + 1)) == {}
    assert delivery.STATE.worst(NOW) == {}  # no late prompt, so no alarm of one


def test_every_late_prompt_stays_in_the_textfile_longer_than_the_rule_needs() -> None:
    """The textfile is written once a minute and the rule fires after two minutes above 10 seconds: a delay one single
    measurement saw stays in the written series that long, wherever the writes fall; the placement forgets it at
    once."""
    step = timedelta(seconds=delivery.INTERVAL_SECONDS)
    for phase in range(int(TEXTFILE_INTERVAL_SECONDS)):
        delivery.STATE.keep(None)
        written: list[dict[str, delivery.Waits]] = []
        for index in range(30):
            at = NOW + index * step
            delivery.STATE.keep(delivery.Measured(at, {A: delivery.Waits(2, 45.0)} if index == 0 else {}))
            assert delivery.STATE.counts(at) == ({A: 2} if index == 0 else {})
            for second in range(int(delivery.INTERVAL_SECONDS)):
                now = at + timedelta(seconds=second)
                if (now - NOW).total_seconds() % TEXTFILE_INTERVAL_SECONDS == phase:
                    written.append(delivery.STATE.worst(now))
        seen = [found for found in written if found]
        assert all(found == {A: delivery.Waits(2, 45.0)} for found in seen)
        assert len(seen) * TEXTFILE_INTERVAL_SECONDS > 120
        assert written[-1] == {}


def test_the_alarm_takes_the_largest_figures_of_its_window() -> None:
    delivery.STATE.keep(delivery.Measured(NOW, {A: delivery.Waits(4, 20.0)}))
    later = NOW + timedelta(seconds=60)
    delivery.STATE.keep(delivery.Measured(later, {A: delivery.Waits(1, 80.0), B: delivery.Waits(1, 11.0)}))
    assert delivery.STATE.worst(later) == {A: delivery.Waits(4, 80.0), B: delivery.Waits(1, 11.0)}
    assert delivery.STATE.waits(later) == {A: delivery.Waits(1, 80.0), B: delivery.Waits(1, 11.0)}


def test_the_textfile_names_the_late_prompts_per_device() -> None:
    found = delivery.lines({B: delivery.Waits(4, 278.5), A: delivery.Waits(1, 12.0)})
    assert [line for line in found if not line.startswith("#")] == [
        f'agent_hub_device_prompts_waiting{{device="{A}"}} 1',
        f'agent_hub_device_prompts_waiting{{device="{B}"}} 4',
        f'agent_hub_device_prompt_wait_seconds{{device="{A}"}} 12.0',
        f'agent_hub_device_prompt_wait_seconds{{device="{B}"}} 278.5',
    ]
    assert not [line for line in delivery.lines({}) if not line.startswith("#")]


# --- the measurement from the rows (hub database) ---


@pytest.fixture
def two(world: World) -> Desk:
    desk = Desk(org_device_scene(world))
    # as in production: the hub matches steps to prompts by time since long before this session
    desk.execute("UPDATE hub.prompt_steps_by_time SET since = %s", desk.hub.clock() - timedelta(days=1))
    online(desk)
    return desk


def online(desk: Desk) -> None:
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def measured(desk: Desk) -> dict[str, delivery.Waits]:
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        return delivery.measure(connection, now, load.online_after(now, 30))


def pass_time(desk: Desk, seconds: float) -> None:
    desk.hub.clock.advance(seconds)
    online(desk)


def ready(desk: Desk) -> tuple[str, str, Actor]:
    """A new task whose main session is ready and waits for its first prompt; its task, session and device."""
    task, session = desk.started()
    device: Actor = placed_on(desk, session)
    desk.walk(session, *READY, device=device)
    return task, session, device


def test_a_ready_session_without_its_first_prompt_waits(two: Desk) -> None:
    """The case of 2026-12-26: ready, and the first prompt came after 4 minutes 38 seconds."""
    _task, session, device = ready(two)
    pass_time(two, delivery.SLOW_SECONDS)
    assert measured(two) == {}
    pass_time(two, 268)
    assert measured(two) == {device.id: delivery.Waits(1, 278.0)}
    two.transition(session, "working", device=device)
    assert measured(two) == {}


def test_a_follow_up_to_an_idle_session_waits_from_its_arrival(two: Desk) -> None:
    _task, session, _prompt = waiting_with_a_prompt(two, "idle")
    device = placed_on(two, session)
    pass_time(two, 60)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    two.transition(session, "working", device=device)
    two.transition(session, "idle", device=device)
    pass_time(two, 60)
    assert measured(two) == {}  # delivered: the idle session has nothing to wait for


def test_a_prompt_that_waits_on_purpose_does_not_count(two: Desk) -> None:
    """A prompt during a turn waits for its end, one of a resuming session for its VM, one of a session without credit
    for the credit, and one of a session held back for a move for the move. A suspended session whose resume the runner
    does not begin waits for the runner."""
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", device=device)
    pass_time(two, 1)
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 60)
    assert measured(two) == {}
    two.transition(session, "idle", "credit_exhausted", device=device)
    pass_time(two, 60)
    assert measured(two) == {}
    two.execute("UPDATE hub.session SET state_reason = NULL WHERE id = %s", session)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}  # from the end of the turn, not from the arrival
    two.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = 4096 WHERE id = %s",
        two.hub.clock(),
        device.id,
        session,
    )
    assert measured(two) == {}
    two.execute(
        "UPDATE hub.session SET release_requested_at = NULL, release_target = NULL, release_cut = NULL,"
        " release_need_mib = NULL WHERE id = %s",
        session,
    )
    two.transition(session, "suspended", device=device)
    pass_time(two, 60)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    two.transition(session, "resuming", device=device)
    pass_time(two, 60)
    assert measured(two) == {}


def priced(two: Desk) -> None:
    """Billing is active from now on: the first price list comes into force."""
    now = two.hub.clock()
    two.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        now,
        Jsonb(price_list()),
        now,
    )


def balance(two: Desk, usd: int) -> None:
    """The operator sets the balance of the organization now."""
    with two.hub.pool.connection() as connection, connection.transaction():
        credit.set_balance(connection, two.org, Decimal(usd), "test", two.hub.clock())


def charged(two: Desk, session: str, by: str = "access") -> None:
    """The session costs the credit of its organization: by its platform access, or by its device, a platform one."""
    if by == "access":
        two.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", session)
    else:
        two.execute(
            "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", placed_on(two, session).id
        )


@pytest.mark.parametrize(
    ("before", "change", "waited"),
    [
        (0, "set", 14.0),  # it was used up
        (-1, "set", 14.0),
        (10, "set", 74.0),  # some was left: nothing waited for it (Review 2)
        (None, "start credit", 74.0),  # without an account the organization counted with it already
        (0, "before the prices", 74.0),  # billing was not active, so nothing waited for credit (Review 2)
        (0, "by hand before the prices", 74.0),  # the settle finds it only once billing is active (Review 2)
    ],
)
def test_a_waiting_prompt_counts_from_the_end_of_the_used_up_credit(
    two: Desk, monkeypatch: pytest.MonkeyPatch, before: int | None, change: str, waited: float
) -> None:
    """Reviews of #3290: a session paused for model quota could take its prompt only from the time on when the used up
    credit of its organization was filled up again. Any other change of the balance hid a prompt that waited for its
    runner, from the placement as well."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(5))
    _task, session, _prompt = waiting_with_a_prompt(two, "suspended")
    device = placed_on(two, session)
    two.execute("UPDATE hub.session SET state_reason = 'model_quota_exhausted' WHERE id = %s", session)
    charged(two, session)
    if change == "set":
        priced(two)
    if before is not None:
        balance(two, before)
    pass_time(two, 60)
    assert measured(two) == ({} if waited < 60 else {device.id: delivery.Waits(1, 60.0)})
    if change in ("set", "before the prices"):
        balance(two, 12)
    elif change == "by hand before the prices":
        two.execute("UPDATE hub.credit_account SET balance_micro_usd = 12000000 WHERE org_id = %s", two.org)
    pass_time(two, 1)
    if change != "set":
        priced(two)
    pass_time(two, 1)
    with two.hub.pool.connection() as connection, connection.transaction():
        credit.settle(connection, two.org, two.hub.clock())
    pass_time(two, 7)
    assert measured(two) == ({} if waited < 60 else {device.id: delivery.Waits(1, 69.0)})
    pass_time(two, 5)
    assert measured(two) == {device.id: delivery.Waits(1, waited)}


@pytest.mark.parametrize("by", ["access", "device"])
def test_a_session_suspended_for_model_quota_counts_once_nothing_holds_it(
    two: Desk, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """Review 2 of #3095: the reason `model_quota_exhausted` outlives the wait. Such a session holds its prompt while
    its access waits and, since it costs credit, while that of its organization is used up; then its prompt waits for
    the runner like every other one."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(0))
    _task, session, _prompt = waiting_with_a_prompt(two, "suspended")
    priced(two)
    device = placed_on(two, session)
    two.execute(
        "UPDATE hub.session SET state_reason = 'model_quota_exhausted', wait_until = %s WHERE id = %s",
        two.hub.clock() + timedelta(hours=1),
        session,
    )
    charged(two, session, by)
    pass_time(two, 60)
    assert measured(two) == {}
    two.execute("UPDATE hub.session SET wait_until = NULL WHERE id = %s", session)
    assert measured(two) == {}  # lifted, but the credit is used up
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(5))
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    order_waits(two, session)
    assert measured(two) == {}


@pytest.mark.parametrize("start", [0, 5])
def test_a_first_credit_by_hand_ends_the_wait_only_without_a_start_credit(
    two: Desk, monkeypatch: pytest.MonkeyPatch, start: int
) -> None:
    """Review 2 of #3481: without an account and without a start credit the first credit entered in the database ends
    the wait, and the time before it is no delay of the device. With a start credit nothing waited for it. The same
    while the prompt waits and at the step."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(start))
    _task, session, _prompt = waiting_with_a_prompt(two, "suspended")
    two.execute("UPDATE hub.session SET state_reason = 'model_quota_exhausted' WHERE id = %s", session)
    charged(two, session)
    device = placed_on(two, session)
    priced(two)
    began = two.hub.clock()
    pass_time(two, 60)
    assert measured(two) == ({} if start == 0 else {device.id: delivery.Waits(1, 60.0)})
    two.execute(  # the trigger keeps the database's time (`test_credit.py`), here it is the hub's
        "INSERT INTO hub.credit_account (org_id, balance_micro_usd, opened_at) VALUES (%s, 12000000, %s)",
        two.org,
        two.hub.clock(),
    )
    pass_time(two, 9)
    assert measured(two) == ({} if start == 0 else {device.id: delivery.Waits(1, 69.0)})
    pass_time(two, 5)
    late = {device.id: delivery.Waits(1, 14.0 if start == 0 else 74.0)}
    assert measured(two) == late
    two.transition(session, "resuming", device=device)
    assert taken(two, began) == late


@pytest.mark.parametrize(
    ("reason", "access"),
    [(None, "subscription"), (None, "platform"), ("model_quota_exhausted", "subscription")],
)
def test_used_up_credit_holds_only_a_session_paused_for_model_quota_that_costs_some(
    two: Desk, monkeypatch: pytest.MonkeyPatch, reason: str | None, access: str
) -> None:
    """Reviews of #3481: a session suspended for want of prompts (without a reason) takes its prompt also while the
    credit is used up, whatever its access, and so does one paused for model quota with an access of its own on a device
    of its organization. A late delivery of it counts, while it waits and at the step."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(0))
    _task, session, _prompt = waiting_with_a_prompt(two, "suspended")
    priced(two)
    device = placed_on(two, session)
    two.execute("UPDATE hub.session SET state_reason = %s, model_access = %s WHERE id = %s", reason, access, session)
    began = two.hub.clock()
    pass_time(two, 60)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    two.transition(session, "resuming", device=device)
    assert taken(two, began) == {device.id: delivery.Waits(1, 60.0)}


@pytest.mark.parametrize("by_hand", [False, True])
def test_credit_that_comes_during_the_measurement_makes_no_late_prompt(
    two: Desk, monkeypatch: pytest.MonkeyPatch, by_hand: bool
) -> None:
    """Review 2 of #3481: the time since when the session could take its prompt was read before the credit came, and
    whether it is used up after it."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(0))
    _task, session, _prompt = waiting_with_a_prompt(two, "suspended")
    two.execute("UPDATE hub.session SET state_reason = 'model_quota_exhausted' WHERE id = %s", session)
    charged(two, session)
    _late_task, _late, device = ready(two)  # another prompt that is late in any case
    priced(two)
    balance(two, 0)
    pass_time(two, 60)
    read = delivery._pending

    def paid(connection: Any, mains: Any) -> dict[str, datetime]:
        if by_hand:
            two.execute("UPDATE hub.credit_account SET balance_micro_usd = 9 WHERE org_id = %s", two.org)
        else:
            balance(two, 12)
        return read(connection, mains)

    monkeypatch.setattr(delivery, "_pending", paid)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}


def test_a_first_prompt_held_by_the_model_access_does_not_count(two: Desk) -> None:
    """Review 1 of #3051: a session whose access waits (quota, an urgency hold) stays in `prompt_delivering` and keeps
    its first prompt on purpose - by its `wait_until`, or by an access order without an access, which has none."""
    _task, session, device = ready(two)
    pass_time(two, 60)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    two.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", two.hub.clock() + timedelta(hours=1), session)
    assert measured(two) == {}
    two.execute("UPDATE hub.session SET wait_until = NULL WHERE id = %s", session)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    order_waits(two, session)
    assert measured(two) == {}


def test_a_session_started_without_a_prompt_waits_at_its_terminal_for_the_person(two: Desk) -> None:
    writer = two.scene.writer
    task = new_id()
    meta = two.scene.wg_event(writer, "task.meta", task=task, scope_id=two.wg, wg=two.wg)
    body = {"task_id": task, "wg_id": two.wg, "events": [meta], "start": True}
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    session = response.json()["session"]["session_id"]
    device = placed_on(two, session)
    two.walk(session, *READY, device=device)
    pass_time(two, 600)
    assert measured(two) == {}
    assert two.prompt(writer, task).json()["session_id"] == session
    pass_time(two, 30)
    assert measured(two) == {device.id: delivery.Waits(1, 30.0)}


def test_a_child_waits_for_its_first_instruction_but_not_while_it_rests(two: Desk) -> None:
    _task, main = two.started()
    device = placed_on(two, main)
    two.walk(main, *READY, "working", device=device)
    child = child_of(two, main)
    two.execute("UPDATE hub.session SET state = 'agent_starting' WHERE id = %s", child)
    two.transition(child, "prompt_delivering", device=device)
    pass_time(two, 45)
    assert measured(two) == {device.id: delivery.Waits(1, 45.0)}
    two.walk(child, "working", "idle", device=device)
    pass_time(two, 45)
    assert measured(two) == {}


def test_only_connected_devices_and_live_starts_count(two: Desk) -> None:
    """The prompt of a session on a disconnected device waits for the device, an interrupted one for its failover."""
    _task, session, device = ready(two)
    pass_time(two, 60)
    assert set(measured(two)) == {device.id}
    two.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", two.hub.clock(), session)
    assert measured(two) == {}
    two.execute("UPDATE hub.session SET interrupted_at = NULL WHERE id = %s", session)
    two.offline(device)
    assert measured(two) == {}


def taken(desk: Desk, since: datetime) -> dict[str, delivery.Waits]:
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        return delivery.delivered(connection, load.online_after(now, 30), since)


@pytest.mark.parametrize("cause", ["connection", "wait", "order", "move"])
def test_a_prompt_waits_only_since_the_session_could_take_it(two: Desk, cause: str) -> None:
    """Review 2 of #3095: a device that just connected again, or a session whose hold or move just ended, had no chance
    to deliver before; the time until then is no delay of its runner."""
    _task, session, device = ready(two)
    pass_time(two, 60)
    assert measured(two) == {device.id: delivery.Waits(1, 60.0)}
    now = two.hub.clock()
    if cause == "connection":
        two.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", now, device.id)
    elif cause == "wait":
        two.execute("UPDATE hub.session SET wait_at = %s WHERE id = %s", now, session)
    elif cause == "order":
        order_waits(two, session)
        two.execute(  # the next order applies now
            "UPDATE hub.session_access SET wait = NULL, decided_at = %s WHERE session_id = %s", now, session
        )
    else:
        two.execute(
            "UPDATE hub.session SET release_requested_at = %s, release_closed_at = %s, release_outcome = 'busy',"
            " release_target = %s, release_cut = false, release_need_mib = 4096 WHERE id = %s",
            now - timedelta(seconds=30),
            now,
            device.id,
            session,
        )
    pass_time(two, delivery.SLOW_SECONDS)
    assert measured(two) == {}
    pass_time(two, 10)
    assert measured(two) == {device.id: delivery.Waits(1, 20.0)}


def test_a_prompt_delivered_late_between_two_measurements_still_counts_for_the_alarm(two: Desk) -> None:
    """Review 2 of #3095: the job measures every 15 seconds, so a prompt that waited 11 to 25 seconds could be delivered
    between two measurements and no figure named it. The alarm counts it once; the placement does not, since nothing
    waits any more."""
    context = two.hub.app.state.hub
    began = two.hub.clock()
    _task, session, device = ready(two)
    assert jobs.measure_delivery(context) == 0
    pass_time(two, 14)
    two.transition(session, "working", device=device)
    pass_time(two, 1)
    assert taken(two, began) == {device.id: delivery.Waits(1, 14.0)}
    assert jobs.measure_delivery(context) == 0
    assert delivery.STATE.counts(two.hub.clock()) == {}
    assert delivery.STATE.worst(two.hub.clock()) == {device.id: delivery.Waits(1, 14.0)}
    pass_time(two, 15)
    assert jobs.measure_delivery(context) == 0  # reads back over the last measurement (`OVERLAP_SECONDS`)
    pass_time(two, 15)
    assert taken(two, delivery.STATE.since(two.hub.clock())) == {}
    assert jobs.measure_delivery(context) == 0
    assert delivery.STATE.worst(two.hub.clock()) == {device.id: delivery.Waits(1, 14.0)}


@pytest.mark.parametrize(("state", "first"), [("idle", "working"), ("suspended", "resuming")])
def test_a_follow_up_taken_up_late_counts_from_its_arrival(two: Desk, state: str, first: str) -> None:
    """The session rested long before the prompt came: only the time since its arrival is the runner's. A suspended one
    has its prompt taken up with the resume; the start of its VM is no wait of the prompt."""
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", "idle", device=device)
    if state == "suspended":
        two.transition(session, "suspended", device=device)
    pass_time(two, 600)
    began = two.hub.clock()
    assert two.prompt(two.scene.writer, task).json()["session_id"] == session
    pass_time(two, 45)
    two.transition(session, first, device=device)
    assert taken(two, began) == {device.id: delivery.Waits(1, 45.0)}
    pass_time(two, 100)
    if first == "resuming":
        two.transition(session, "working", device=device)
    assert taken(two, began) == {device.id: delivery.Waits(1, 45.0)}


@pytest.mark.parametrize("reason", ["terminal_wake", "telegram_wake", "platform_wake", None])
@pytest.mark.parametrize("then", ["idle", "platform turn", "still resuming"])
def test_a_vm_that_started_without_a_prompt_is_no_late_delivery(two: Desk, reason: str | None, then: str) -> None:
    """Review 1 of #3212: a session that rested for hours and woke for a terminal, for Telegram or for the platform
    counted its whole rest as the wait of the prompt delivered before it."""
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", "idle", "suspended", device=device)
    pass_time(two, 3 * 3600)
    began = two.hub.clock()
    pass_time(two, 1)
    two.transition(session, "resuming", reason, device=device)
    pass_time(two, 2)
    if then == "platform turn":
        two.transition(session, "working", prompts.PLATFORM_TURN, device=device)
    if then != "still resuming":
        two.transition(session, "idle", device=device)
    assert taken(two, began) == {}
    # a prompt that comes now is measured by itself: the woken session takes it up at once
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 2)
    two.transition(session, "working", device=device)
    assert taken(two, began) == {}


def test_a_late_prompt_counts_although_the_next_one_came_in_time(two: Desk) -> None:
    """Review 1 of #3212: each step was compared with the newest prompt, so a prompt taken up late dropped out once a
    second one followed in the same window."""
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", "idle", device=device)
    pass_time(two, 600)
    began = two.hub.clock()
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 14)
    two.walk(session, "working", "idle", device=device)
    pass_time(two, 1)
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 1)
    two.transition(session, "working", device=device)
    assert taken(two, began) == {device.id: delivery.Waits(1, 14.0)}


def test_what_no_runner_delayed_is_no_late_delivery(two: Desk) -> None:
    """A prompt held for credit, a turn that no prompt of the queue began, a prompt taken up in time and one of a device
    that is not connected."""
    began = two.hub.clock()
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", device=device)
    two.transition(session, "idle", "credit_exhausted", device=device)
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 60)
    two.walk(session, "working", "idle", device=device)
    assert taken(two, began) == {}
    pass_time(two, 60)
    two.transition(session, "working", prompts.TYPED_TURN, device=device)
    two.transition(session, "idle", device=device)
    assert taken(two, began) == {}
    pass_time(two, 60)
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, delivery.SLOW_SECONDS)
    two.transition(session, "working", device=device)
    assert taken(two, began) == {}
    _task, late_one, other = ready(two)
    pass_time(two, 60)
    two.transition(late_one, "working", device=other)
    assert taken(two, began) == {other.id: delivery.Waits(1, 60.0)}
    two.offline(other)
    assert taken(two, began) == {}


@pytest.mark.parametrize("then", ["failed", "stopped", "paused", "ordered", "connected"])
def test_what_follows_a_late_delivery_does_not_hide_it(two: Desk, then: str) -> None:
    """Review 2 of #3212: a session that failed two seconds after it took its prompt was read no more, and a pause, an
    order or a connection after the delivery passed for the end of a hold before it."""
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", "idle", device=device)
    pass_time(two, 600)
    began = two.hub.clock()
    assert two.prompt(two.scene.writer, task).status_code == 200
    pass_time(two, 14)
    two.transition(session, "working", device=device)
    pass_time(two, 2)
    now = two.hub.clock()
    if then == "failed":
        two.transition(session, "failed", "agent_exited", device=device)
    elif then == "stopped":
        two.walk(session, "idle", "stopping", "stopped", device=device)
    elif then == "paused":
        two.transition(session, "idle", device=device)
        wait = (now + timedelta(hours=1), False)
        two.transition(session, "suspended", "model_quota_exhausted", device=device, wait=wait)
    elif then == "ordered":
        order_waits(two, session)
    else:
        two.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", now, device.id)
    assert taken(two, began) == {device.id: delivery.Waits(1, 14.0)}


@pytest.mark.parametrize(
    "hold",
    [
        "lifted before",
        "lifted meanwhile",
        "still held",
        "still used up",
        "never any credit",
        "paid meanwhile",
        "paid with credit left",
        "paid without prices",
        "paid before the prices",
    ],
)
def test_a_session_resumed_from_a_quota_pause_counts_from_the_end_of_its_hold(
    two: Desk, monkeypatch: pytest.MonkeyPatch, hold: str
) -> None:
    """Review 2 of #3212: the reason `model_quota_exhausted` outlives the wait, so no resume from such a pause counted.
    The resume itself overwrites when the wait was lifted. Review 1 of #3290: a monitor run wakes the session also
    while the credit of its organization is used up, which holds its prompt still."""
    monkeypatch.setattr(binding, "start_credit", lambda: Decimal(0 if hold == "never any credit" else 5))
    task, session = two.started()
    device = placed_on(two, session)
    two.walk(session, *READY, "working", "idle", device=device)
    began = two.hub.clock()
    wait = (began + timedelta(hours=1), False)
    two.transition(session, "suspended", "model_quota_exhausted", device=device, wait=wait)
    charged(two, session)

    def lift() -> None:
        with two.hub.pool.connection() as connection, connection.transaction():
            assert moves.wait(connection, UUID(session), None, False, two.hub.clock())

    pass_time(two, 60)
    if hold not in ("lifted meanwhile", "still held"):
        lift()
    pass_time(two, 60)
    assert two.prompt(two.scene.writer, task).status_code == 200
    if hold in ("paid meanwhile", "paid with credit left", "still used up", "never any credit"):
        priced(two)
    if hold.startswith("paid") or hold == "still used up":
        balance(two, 10 if hold == "paid with credit left" else 0)
    pass_time(two, 60)
    if hold == "lifted meanwhile":
        lift()
    elif hold.startswith("paid"):
        balance(two, 12)
    pass_time(two, 4)
    if hold == "paid before the prices":
        priced(two)
    pass_time(two, 10)
    two.transition(session, "resuming", device=device)
    if hold in ("still held", "still used up", "never any credit"):
        assert taken(two, began) == {}
    else:
        waited = 14.0 if hold in ("lifted meanwhile", "paid meanwhile") else 74.0
        assert taken(two, began) == {device.id: delivery.Waits(1, waited)}


@pytest.mark.parametrize("hold", ["order", "move", "interruption"])
def test_a_prompt_taken_up_during_a_hold_is_no_late_delivery(two: Desk, hold: str) -> None:
    """Review 1 of #3290: a session that held its prompts until the step it took one up with stores no time for it."""
    _task, session, device = ready(two)
    began = two.hub.clock()
    pass_time(two, 60)
    now = two.hub.clock()
    if hold == "order":
        order_waits(two, session)
    elif hold == "move":
        two.execute(
            "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
            " release_need_mib = 4096 WHERE id = %s",
            now,
            device.id,
            session,
        )
    else:
        two.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", now, session)
    two.transition(session, "working", device=device)
    assert two.rows(
        "SELECT ready_since FROM hub.session_transition WHERE session_id = %s ORDER BY seq DESC LIMIT 1", session
    ) == [(None,)]
    assert taken(two, began) == {}


def test_a_child_whose_first_instruction_came_late_counts(two: Desk) -> None:
    _task, main = two.started()
    device = placed_on(two, main)
    two.walk(main, *READY, "working", device=device)
    child = child_of(two, main)
    two.execute("UPDATE hub.session SET state = 'agent_starting' WHERE id = %s", child)
    began = two.hub.clock()
    two.transition(child, "prompt_delivering", device=device)
    pass_time(two, 45)
    two.transition(child, "working", device=device)
    assert taken(two, began) == {device.id: delivery.Waits(1, 45.0)}


def test_the_job_measures_and_the_placement_and_the_textfile_read_it(
    two: Desk, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`LATE` sessions of one device wait for their first prompt: the pass of the job finds them, a new session goes to
    the other device although this one holds less work, and the written textfile names both figures. Once the prompts
    are delivered the next pass gives the device work again."""
    context = two.hub.app.state.hub
    waiting = [ready(two) for _ in range(LATE)]
    device = waiting[0][2]
    other = two.scene.other_device if device.id == two.scene.device.id else two.scene.device
    two.execute("UPDATE hub.session SET device_id = %s", device.id)
    pass_time(two, 60)
    assert jobs.measure_delivery(context) == 1
    with two.hub.pool.connection() as connection:
        found = {item.device_id: item for item in load.candidates(connection, two.wg, two.hub.clock(), 30)}
        written = textfile.write(connection, tmp_path, two.hub.clock().timestamp()).read_text(encoding="utf-8")
    assert (found[device.id].prompts_waiting, found[other.id].prompts_waiting) == (LATE, 0)
    assert f'agent_hub_device_prompts_waiting{{device="{device.id}"}} {LATE}' in written.splitlines()
    assert f'agent_hub_device_prompt_wait_seconds{{device="{device.id}"}} 60.0' in written.splitlines()
    caplog.set_level(logging.INFO)
    _task, session = two.started()
    reschedule(context, [UUID(two.wg)])
    assert two.session(session)["device_id"] == other.id
    assert f"{device.id}:delayed({LATE})" in caplog.text
    for _waiting, ended, _device in waiting:
        two.transition(ended, "working", device=device)
    assert jobs.measure_delivery(context) == 0
    assert delivery.STATE.counts(two.hub.clock()) == {}


def test_the_job_finds_a_device_whose_reports_run_behind(two: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """The newest report of the device is `BEHIND_SECONDS` old or older when the hub takes it: a new session goes to the
    other device, until a report comes in time or the device is gone."""
    context = two.hub.app.state.hub
    _task, first = two.started()
    device = placed_on(two, first)
    other = two.scene.other_device if device.id == two.scene.device.id else two.scene.device
    pass_time(two, 3600)
    edge = two.hub.clock() - timedelta(seconds=delivery.BEHIND_SECONDS)
    two.transition(first, "vm_assigning", device=device, at=edge)
    assert jobs.measure_delivery(context) == 0
    two.transition(first, "vm_ready", device=device, at=edge - timedelta(seconds=1))
    assert jobs.measure_delivery(context) == 1
    assert delivery.STATE.counts(two.hub.clock()) == {}
    assert delivery.STATE.behind(two.hub.clock()) == {device.id: delivery.BEHIND_SECONDS + 1.0}
    with two.hub.pool.connection() as connection:
        found = {item.device_id: item for item in load.candidates(connection, two.wg, two.hub.clock(), 30)}
    assert (found[device.id].reports_behind, found[other.id].reports_behind) == (delivery.BEHIND_SECONDS + 1.0, 0.0)
    caplog.set_level(logging.INFO)
    _task, session = two.started()
    reschedule(context, [UUID(two.wg)])
    assert two.session(session)["device_id"] == other.id
    assert f"{device.id}:behind({delivery.BEHIND_SECONDS + 1}s)" in caplog.text
    two.hub.clock.advance(60)  # no device is connected
    assert jobs.measure_delivery(context) == 0
    online(two)
    assert jobs.measure_delivery(context) == 1
    two.transition(first, "sandbox_ready", device=device)
    assert jobs.measure_delivery(context) == 0
    assert delivery.STATE.behind(two.hub.clock()) == {}


def sampled(desk: Desk, device: Actor, at: datetime) -> None:
    """The newest sample of the device that came through its outbox was taken at `at`."""
    desk.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, '{}', '[]')"
        " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts",
        device.id,
        at,
    )


def reported(desk: Desk, *states: str) -> tuple[str, Actor]:
    """A session whose device reported `states` in time and, half a minute later, a sample; its ID and device."""
    _task, session = desk.started()
    device: Actor = placed_on(desk, session)
    desk.walk(session, *states, device=device)
    pass_time(desk, 30)
    sampled(desk, device, desk.hub.clock())
    return session, device


@pytest.mark.parametrize("states", [(), ("vm_assigning", "vm_ready")], ids=["requested", "vm_ready"])
def test_the_job_finds_a_connected_device_whose_reports_stopped(
    two: Desk, caplog: pytest.LogCaptureFixture, states: tuple[str, ...]
) -> None:
    """The device reported in time and then its outbox stood still, while its heartbeat names the session further on:
    more than `BEHIND_SECONDS` after the first such heartbeat a new session goes to the other device, and it still does
    once no report is fresh any more (`watchdog.LAG_FRESH_SECONDS`). The missing report ends it."""
    context = two.hub.app.state.hub
    session, device = reported(two, *states)
    other = two.scene.other_device if device.id == two.scene.device.id else two.scene.device
    heartbeat_names(two, session, "sandbox_ready")
    assert jobs.measure_delivery(context) == 0
    pass_time(two, delivery.BEHIND_SECONDS)
    heartbeat_names(two, session, "working")  # the time counts from the first heartbeat, not from the newest
    assert jobs.measure_delivery(context) == 0
    pass_time(two, 1)
    assert jobs.measure_delivery(context) == 1
    assert delivery.STATE.behind(two.hub.clock()) == {device.id: delivery.BEHIND_SECONDS + 1.0}
    pass_time(two, watchdog.LAG_FRESH_SECONDS)
    heartbeat_names(two, session, "working")
    assert jobs.measure_delivery(context) == 1
    late = float(watchdog.LAG_FRESH_SECONDS + delivery.BEHIND_SECONDS + 1)
    assert delivery.STATE.behind(two.hub.clock()) == {device.id: late}
    caplog.set_level(logging.INFO)
    _task, new = two.started()
    reschedule(context, [UUID(two.wg)])
    assert two.session(new)["device_id"] == other.id
    assert f"{device.id}:behind({late:.0f}s)" in caplog.text
    two.transition(session, "working", device=device)
    assert jobs.measure_delivery(context) == 0
    # the report came: what the job still keeps of it counts for nothing (`Unheard.missed`)
    assert [owed.missed for owed in delivery.STATE.unheard().values()] == [load.online_after(two.hub.clock(), 30)]


def test_a_device_that_has_nothing_to_report_is_not_delayed(two: Desk) -> None:
    """No report for longer than one counts: the heartbeat names the session as the hub reads it, so none is missing."""
    context = two.hub.app.state.hub
    session, _device = reported(two, *READY, "working", "idle")
    for _ in range(3):
        pass_time(two, watchdog.LAG_FRESH_SECONDS)
        heartbeat_names(two, session, "idle")
        assert jobs.measure_delivery(context) == 0
        assert delivery.STATE.unheard() == {}
    assert delivery.STATE.behind(two.hub.clock()) == {}


@pytest.mark.parametrize("sample", ["later", "none"])
def test_a_report_the_hub_refused_is_no_delay(two: Desk, sample: str) -> None:
    """The hub keeps a state the session no longer has, and nothing waits in the outbox: a sample taken later came
    through it. Without any sample the hub cannot tell, and the device does not count as delayed."""
    context = two.hub.app.state.hub
    session, device = reported(two, "vm_assigning")
    heartbeat_names(two, session, "working")
    jobs.measure_delivery(context)
    pass_time(two, delivery.BEHIND_SECONDS + 1)
    heartbeat_names(two, session, "working")
    assert jobs.measure_delivery(context) == 1
    if sample == "later":
        sampled(two, device, two.hub.clock())
    else:
        two.execute("DELETE FROM hub.device_vm_queue")
    assert jobs.measure_delivery(context) == 0


def unheard(desk: Desk, before: Mapping[str, watchdog.Unheard] | None = None) -> dict[str, watchdog.Unheard]:
    with desk.hub.pool.connection() as connection:
        return watchdog.unheard(connection, load.online_after(desk.hub.clock(), 30), before or {})


def test_which_heartbeats_prove_a_missing_report(two: Desk) -> None:
    """A state the hub read before the frame came and not one it set itself; a frame that crossed the report proves
    nothing, and neither does a device that is gone."""
    session, device = reported(two, "vm_assigning")
    heartbeat_names(two, session, "vm_ready")
    [found] = unheard(two).values()
    assert (found.device, found.first, found.waits) == (device.id, two.hub.clock(), True)
    two.hub.clock.advance(31)
    assert unheard(two) == {}  # not connected
    online(two)
    assert list(unheard(two)) == [session]
    two.transition(session, "vm_ready", device=device)
    two.hub.clock.advance(watchdog.ON_TIME_SECONDS)
    heartbeat_names(two, session, "vm_assigning")
    assert unheard(two) == {}
    two.hub.clock.advance(1)
    heartbeat_names(two, session, "sandbox_ready")
    assert list(unheard(two)) == [session]
    two.transition(session, "stopping", device=device)
    pass_time(two, 20)
    heartbeat_names(two, session, "working")
    assert unheard(two) == {}


def test_a_state_the_hub_set_itself_misses_no_report(two: Desk) -> None:
    session, _device = reported(two, "vm_assigning")
    two.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT session_id, max(seq) + 1, 'vm_ready', %s, %s FROM hub.session_transition"
        " WHERE session_id = %s GROUP BY session_id",
        two.hub.clock(),
        two.hub.clock(),
        session,
    )
    two.execute("UPDATE hub.session SET state = 'vm_ready' WHERE id = %s", session)
    pass_time(two, 20)
    heartbeat_names(two, session, "working")
    assert unheard(two) == {}


def test_a_turn_that_ended_again_unheard_is_a_missing_report(two: Desk) -> None:
    """The heartbeat names the session waiting again, as the hub reads it, but it worked since the hub's last report."""
    session, device = reported(two, *READY, "working", "idle")
    worked = two.hub.clock()
    two.execute(
        "UPDATE hub.device_presence SET worked_at = jsonb_build_object(%s::text, %s::float8) WHERE device_id = %s",
        session,
        worked.timestamp(),
        device.id,
    )
    pass_time(two, 60)
    heartbeat_names(two, session, "idle")
    found = unheard(two)
    assert {name: owed.first for name, owed in found.items()} == {session: worked}
    assert watchdog.unheard_lags(found, two.hub.clock()) == {device.id: timedelta(seconds=60)}


def last_worked(desk: Desk, session: str, device: Actor, at: datetime) -> None:
    """The last heartbeat of the device that named the session `working` came at `at`."""
    desk.execute(
        "UPDATE hub.device_presence SET worked_at = jsonb_build_object(%s::text, %s::float8) WHERE device_id = %s",
        session,
        at.timestamp(),
        device.id,
    )


def test_reports_that_stop_after_a_refused_one_are_found(two: Desk) -> None:
    """The hub refused a report and keeps its state, which a later sample shows: the report did not wait. When the
    outbox stands still afterwards, the time counts from the first frame after that sample that names the session
    further on, not from the frame of the refused report - and not at all while no frame came since."""
    context = two.hub.app.state.hub
    session, device = reported(two, *READY, "working", "idle")
    heartbeat_names(two, session, "working")
    assert jobs.measure_delivery(context) == 0
    pass_time(two, 60)
    sampled(two, device, two.hub.clock())
    assert jobs.measure_delivery(context) == 0
    pass_time(two, delivery.BEHIND_SECONDS + 1)
    assert jobs.measure_delivery(context) == 0  # no frame since the sample
    assert not delivery.STATE.unheard()[session].waits
    heartbeat_names(two, session, "working")
    began = two.hub.clock()
    assert jobs.measure_delivery(context) == 0
    assert (delivery.STATE.unheard()[session].first, delivery.STATE.unheard()[session].waits) == (began, True)
    pass_time(two, delivery.BEHIND_SECONDS)
    heartbeat_names(two, session, "working")  # the count stays at the first frame after the sample
    assert jobs.measure_delivery(context) == 0
    pass_time(two, 1)
    assert jobs.measure_delivery(context) == 1
    assert delivery.STATE.behind(two.hub.clock()) == {device.id: delivery.BEHIND_SECONDS + 1.0}
    sampled(two, device, two.hub.clock())  # the outbox moves again and passed this one too
    assert jobs.measure_delivery(context) == 0
    assert delivery.STATE.unheard()[session].first == began


def test_the_count_begins_anew_with_a_newer_report_and_on_another_device(two: Desk) -> None:
    """A report that came changes since when the hub reads its state: what a heartbeat named before it says nothing of
    the next report, also while the states still differ. Neither does the count of another device."""
    session, device = reported(two, "vm_assigning")
    other = two.scene.other_device if device.id == two.scene.device.id else two.scene.device
    heartbeat_names(two, session, "sandbox_ready")
    first = unheard(two)
    assert first[session].first == two.hub.clock()
    pass_time(two, 200)
    heartbeat_names(two, session, "sandbox_ready")
    assert unheard(two, first) == first  # the same report is still missing
    two.transition(session, "vm_ready", device=device)
    pass_time(two, 20)
    heartbeat_names(two, session, "sandbox_ready")
    [found] = unheard(two, first).values()
    assert (found.first, found.began > first[session].began, found.waits) == (two.hub.clock(), True, True)
    elsewhere = {session: replace(found, device=other.id, first=found.first - timedelta(hours=1))}
    assert unheard(two, elsewhere) == {session: found}


def test_a_session_named_in_both_columns_counts_once_from_its_earliest_frame(two: Desk) -> None:
    """One pass finds the session twice, by its state and by when it last worked: it owes one report, since the earlier
    of the two frames. After a sample that passed that one the later frame counts."""
    session, device = reported(two, *READY, "working", "idle")
    pass_time(two, 20)
    earlier = two.hub.clock()
    last_worked(two, session, device, earlier)
    pass_time(two, 60)
    heartbeat_names(two, session, "working")
    found = unheard(two)
    assert {name: (owed.first, owed.waits) for name, owed in found.items()} == {session: (earlier, True)}
    assert watchdog.unheard_lags(found, two.hub.clock()) == {device.id: timedelta(seconds=60)}
    sampled(two, device, earlier + timedelta(seconds=30))
    [after] = unheard(two, found).values()
    assert (after.first, after.waits) == (two.hub.clock(), True)
    assert not unheard(two)[session].waits  # without the count before, the earliest frame and the sample after it


def test_a_connection_that_drops_between_two_measurements_keeps_the_count(two: Desk) -> None:
    """A measurement does not find the device connected: what it owed counts for nothing then, and from its first frame
    again once the device is back. Kept for `UNHEARD_KEPT_SECONDS`, and not carried past a report that came."""
    context = two.hub.app.state.hub
    session, device = reported(two, "vm_assigning")
    heartbeat_names(two, session, "vm_ready")
    first = two.hub.clock()
    assert jobs.measure_delivery(context) == 0
    two.hub.clock.advance(delivery.BEHIND_SECONDS - 14)  # no device is connected
    away = load.online_after(two.hub.clock(), 30)
    assert jobs.measure_delivery(context) == 0
    kept = delivery.STATE.unheard()
    assert [(owed.first, owed.missed) for owed in kept.values()] == [(first, away)]
    assert watchdog.unheard_lags(kept, two.hub.clock()) == {}
    pass_time(two, 15)
    assert jobs.measure_delivery(context) == 1
    assert delivery.STATE.behind(two.hub.clock()) == {device.id: delivery.BEHIND_SECONDS + 1.0}
    assert [(owed.first, owed.missed) for owed in delivery.STATE.unheard().values()] == [(first, None)]
    two.transition(session, "vm_ready", device=device)
    gone = unheard(two, kept)
    assert gone == kept  # still kept from the first read that missed it
    pass_time(two, watchdog.UNHEARD_KEPT_SECONDS - 16)
    assert unheard(two, gone) == gone
    pass_time(two, 1)
    assert unheard(two, gone) == {}


def test_a_missing_report_counts_up_to_the_cap_of_every_delay() -> None:
    first = NOW - timedelta(hours=5)
    owed = watchdog.Unheard(A, first, first, first)
    assert watchdog.unheard_lags({"one": owed}, NOW) == {A: timedelta(seconds=watchdog.LAG_CAP_SECONDS)}
    passed = replace(owed, passed=first + timedelta(seconds=watchdog.ON_TIME_SECONDS + 1))
    assert watchdog.unheard_lags({"one": passed}, NOW) == {}


def test_the_job_is_registered() -> None:
    [found] = [job for job in jobs.JOBS if job.name == "scheduler.delivery"]
    assert found.interval_seconds == found.initial_delay_seconds == delivery.INTERVAL_SECONDS
    assert delivery.FRESH_SECONDS == 3 * delivery.INTERVAL_SECONDS
