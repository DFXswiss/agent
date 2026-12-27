"""U-HUB-sessions prompt delivery by time (`agent_hub.sessions.prompts`, "Delivery"): a step of a session - a
transition into `working` or a refusal - delivers only a prompt the hub received before it.

On 2026-12-03 a prompt sent to an idle task at 10:14:59Z was taken as delivered because the session had one more
counted `working` transition (09:23:58Z, a turn without a prompt of a person) than delivered prompts; the device was
never handed the prompt, the watchdog saw nothing pending, `task queue` showed nothing, and only the same prompt sent
again 25 minutes later started work.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.failover import watchdog
from agent_hub.sessions import prompts
from tests.platform.hub.tasks.support import Desk

T0 = datetime(2026, 12, 3, 8, 55, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def prompt(n: int, seconds: float) -> prompts.Prompt:
    return prompts.Prompt(f"p{n}", "wg", n, at(seconds))


def test_a_step_delivers_only_a_prompt_received_before_it() -> None:
    # the incident: prompts at 08:55, 09:59:50 and 10:14:59; steps at 08:55:06, 09:23:58 (a turn without a prompt of a
    # person) and 09:59:53
    one, two, three = prompt(1, 0), prompt(2, 3830), prompt(3, 4799)
    steps = (at(6), at(1738), at(3833))
    assert prompts.delivered_count([one, two, three], steps) == 2
    main = prompts.Main("s1", at(-1), 0, "idle", done_at=steps, since=at(-1))
    (routed,) = prompts.route([one, two, three], [main], "t")
    assert (routed.delivered, routed.pending) == ((one, two), (three,))
    assert routed.steps == (at(6), at(3833))  # the step that delivered each of them
    # counted without times: the first n prompts, as before (the old rule took the third prompt as delivered)
    (counted,) = prompts.route([one, two, three], [prompts.Main("s1", at(-1), 3, "idle")], "t")
    assert (counted.pending, counted.steps) == ((), (None, None, None))
    # the hub's processes may record a step up to `STEP_SKEW` before the prompt it delivered
    assert prompts.delivered_count([one], (at(0) - prompts.STEP_SKEW,)) == 1
    assert prompts.delivered_count([one], (at(0) - prompts.STEP_SKEW - timedelta(microseconds=1),)) == 0
    # more steps than prompts never deliver more than there are
    assert prompts.delivered_count([one], (at(1), at(2), at(3))) == 1
    assert prompts.delivered_count([], (at(1),)) == 0


def test_steps_before_the_time_matching_began_are_counted_as_before() -> None:
    """The routing recorded under the counting rule stays: the incident with its resend (10:40:46, delivered at
    10:40:51) shows nothing pending - the never delivered prompt of 10:14:59 stays taken, the resend stays delivered -
    so nothing is delivered twice after the deploy."""
    one, two, three, resend = prompt(1, 0), prompt(2, 3830), prompt(3, 4799), prompt(4, 6346)
    since = at(7200)  # the deploy, after all of it
    assert prompts.delivered_count([one, two, three, resend], (), counted=4, since=since) == 4
    main = prompts.Main("s1", at(-1), 4, "idle", done_at=(), since=since)
    (routed,) = prompts.route([one, two, three, resend], [main], "t")
    assert routed.pending == ()


def test_a_turn_counted_before_the_time_matching_takes_no_later_prompt() -> None:
    """A session idle at the deploy with one turn counted more than it had prompts: the next prompt stays pending."""
    one, later = prompt(1, 0), prompt(2, 7300)
    since = at(7200)
    assert prompts.delivered_count([one, later], (), counted=2, since=since) == 1
    # and a step after the deploy delivers it
    assert prompts.delivered_count([one, later], (at(7305),), counted=2, since=since) == 2


def started_on_its_device(desk: Desk, *, since: timedelta | None = timedelta(0)) -> tuple[str, str, str]:
    """A task whose main session delivered its first prompt and is idle; `(task, session, device ID)`. The time
    matching began `since` from now (`hub.prompt_steps_by_time`; None: no row)."""
    if since is None:
        desk.execute("DELETE FROM hub.prompt_steps_by_time")
    else:
        desk.execute("UPDATE hub.prompt_steps_by_time SET since = %s", desk.hub.clock() + since)
    task, first = desk.started()
    placed = desk.session(first)["device_id"]
    device = desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    return task, first, placed


def test_a_prompt_after_an_uncounted_turn_is_pending_and_the_watchdog_delivers_it(desk: Desk) -> None:
    """The incident through the real store: a session that went `working` once more than it was given prompts
    (reported without the platform's reason) and is idle again; the next prompt of a person stays pending, so its
    device is handed it and the watchdog starts a new attempt for it after `PROMPT_SECONDS`."""
    task, first, placed = started_on_its_device(desk)
    device = desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device
    desk.hub.clock.advance(60)
    desk.walk(first, "working", "idle", device=device)  # a turn no prompt of a person started
    desk.hub.clock.advance(60)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == first
    follow_id = str(follow["header"]["id"])
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[first].pending] == [follow_id]
        assert prompts.device_pending(connection, placed) == [follow_id]
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    assert watchdog.run(desk.hub.app.state.hub) == 1
    with desk.hub.pool.connection() as connection:
        found = prompts.routing(connection, [task])
    attempt = next(sid for sid in found if sid != first)
    assert [p.event_id for p in found[attempt].pending] == [follow_id]


@pytest.mark.parametrize("since", [timedelta(days=1), None])
def test_history_before_the_time_matching_stays_as_it_was(desk: Desk, since: timedelta | None) -> None:
    """Recorded before the time matching began (or without its row): the same history is routed by the counting rule
    as before - the prompt after the uncounted turn counts as delivered, nothing becomes pending, the watchdog ends
    nothing and nothing is delivered twice."""
    task, first, placed = started_on_its_device(desk, since=since)
    device = desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device
    desk.hub.clock.advance(60)
    desk.walk(first, "working", "idle", device=device)
    desk.hub.clock.advance(60)
    desk.prompt(desk.scene.writer, task, desk.prompt_event(desk.scene.writer, task))
    with desk.hub.pool.connection() as connection:
        assert prompts.routing(connection, [task])[first].pending == ()
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    assert watchdog.run(desk.hub.app.state.hub) == 0


def test_a_delivery_after_the_prompt_still_counts(desk: Desk) -> None:
    task, first, placed = started_on_its_device(desk)
    device = desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device
    desk.hub.clock.advance(60)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    desk.hub.clock.advance(5)
    desk.walk(first, "working", device=device)  # the device delivered it
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])[first]
    assert routed.pending == ()
    assert routed.delivered[-1].event_id == str(follow["header"]["id"])
