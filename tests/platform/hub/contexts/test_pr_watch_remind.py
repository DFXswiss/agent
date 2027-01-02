"""U-HUB-contexts ADR-608 section 7 (a conflict that stands still): the hub decides when a resting task is told its
conflicts again (`remind` and `remind_text` of the assignment, `agent_hub.contexts.watch._reminders`), a report
`reminded` starts the time anew and counts, and the reminders end where the guard's wakes end, after which the
attention record shows the task to a person. A report that reads `clean` forgets what was told.

Red on the old state: nothing told a resting session again of a conflict outside the core repositories unless the base
moved, and every commit of the base did; the first version of the reminder came every hour without an end.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import store as attention_store
from agent_hub.contexts import jobs
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.ids import uuid7
from agent_hub.openpulls import wakes
from agent_hub.sessions.prompts import TYPED_TURN
from agent_hub.stream import publish
from tests.platform.hub.attention.support import attention_frames
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, job_context, tied
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import KEY, NEWER, answer, item, links, report, scene, state, watched

pytestmark = without_auto_fix

AGAIN = int(wakes.REPEAT_AFTER.total_seconds())
UNFINISHED = ("blocked", "pulls_unfinished")


def reminds(checkpoints: Checkpoints) -> dict[str, Any]:
    """Tag -> `remind` of the assignment's items that carry one; the answer names the text exactly with one of them."""
    found = watched(checkpoints)
    due = {entry["tag"]: entry["remind"] for entry in found["items"] if "remind" in entry}
    assert found.get("remind_text") == (hub_watch.REMIND_TEXT if due else None)
    return due


def told(checkpoints: Checkpoints, session_state: str = "idle") -> tuple[str, str, str]:
    """A resting session that was told its conflict: the task, the session and the time it was told."""
    task, session = scene(checkpoints)
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    state(checkpoints, session, session_state)
    checkpoints.outbox.desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
    return task, session, links(checkpoints)[0]["watch"]["told_at"]


def reminded(checkpoints: Checkpoints, session: str, times: int, key: str = KEY) -> None:
    """`times` reminders of the conflict `key`, each due an interval after the prompt before it, and handed."""
    for _ in range(times):
        checkpoints.outbox.hub.clock.advance(AGAIN)
        due = reminds(checkpoints)
        assert set(due) == {TAG}
        assert report(checkpoints, item(key=key, told_session_id=session, reminded=due[TAG]))[0] == 200


def counts(checkpoints: Checkpoints) -> tuple[Any, ...]:
    """The reminders of the present head, those over all heads, and whether their limit is recorded."""
    [found] = checkpoints.outbox.desk.rows(
        "SELECT reminders, reminders_total, remind_limit_at IS NOT NULL FROM hub.pr_link_watch"
    )
    return tuple(found)


def typed(checkpoints: Checkpoints, session: str) -> None:
    """A person typed into the session, and its turn ended at once."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
        " SELECT %s, coalesce(max(seq), 0) + 1, 'working', %s, %s, %s FROM hub.session_transition"
        " WHERE session_id = %s",
        session,
        TYPED_TURN,
        checkpoints.outbox.hub.clock(),
        checkpoints.outbox.hub.clock(),
        session,
    )


def record(checkpoints: Checkpoints, task: str) -> tuple[Any, ...] | None:
    found = checkpoints.outbox.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    return tuple(found[0]) if found else None


@pytest.mark.parametrize("session_state", ["idle", "suspended"])
def test_a_standing_conflict_is_due_after_the_interval_and_again_after_the_reminder(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, session_state: str
) -> None:
    """Reports of the same conflict between leave the time as it is; `reminded` starts it anew and shows the readers
    the new time; `clean` ends it."""
    clock = checkpoints.outbox.hub.clock
    _task, session, at = told(checkpoints, session_state)
    for _ in range(5):
        clock.advance(AGAIN // 6)
        assert report(checkpoints, item(told_session_id=session))[0] == 200
        assert reminds(checkpoints) == {}
    clock.advance(AGAIN // 6)
    assert reminds(checkpoints) == {TAG: at}
    assert reminds(checkpoints) == {TAG: at}  # due until the device reports the prompt
    published.clear()
    assert report(checkpoints, item(told_session_id=session, reminded=at)) == (200, {"items": [answer("told")]})
    again = links(checkpoints)[0]["watch"]["told_at"]
    assert again > at
    assert [frame.data["watch"]["told_at"] for frame in published.items() if frame.frame == hub_watch.FRAME] == [again]
    assert reminds(checkpoints) == {}
    clock.advance(AGAIN)
    assert reminds(checkpoints) == {TAG: again}
    assert report(checkpoints, item("clean"))[0] == 200
    assert reminds(checkpoints) == {}
    assert report(checkpoints, item())[0] == 200  # it conflicts again: untold, so told anew and not reminded
    clock.advance(AGAIN)
    assert (reminds(checkpoints), watched(checkpoints)["items"][0]["told_key"]) == ({}, None)


def test_a_task_that_works_or_a_person_interrupted_is_not_reminded(checkpoints: Checkpoints) -> None:
    """Not while the session, a subagent or an operation of the task works; not after a person's interrupt."""
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    _task, session, at = told(checkpoints)
    clock.advance(AGAIN)
    state(checkpoints, session, "working")
    assert reminds(checkpoints) == {}
    state(checkpoints, session, "idle")
    assert reminds(checkpoints) == {TAG: at}
    child, operation = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', %s FROM hub.session"
        " WHERE id = %s",
        child,
        clock(),
        session,
    )
    assert reminds(checkpoints) == {}
    state(checkpoints, child, "stopped")
    desk.execute(
        "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state,"
        " created_at, decided_at) SELECT %s, task_id, id, org_id, wg_id, device_id, owner_id, 'test.run', 'executing',"
        " %s, %s FROM hub.session WHERE id = %s",
        operation,
        clock(),
        clock(),
        session,
    )
    assert reminds(checkpoints) == {}
    desk.execute("UPDATE hub.operation SET state = 'succeeded' WHERE id = %s", operation)
    assert reminds(checkpoints) == {TAG: at}
    state(checkpoints, session, "working")
    stopped = checkpoints.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"})
    assert stopped.status_code == 200, stopped.text
    state(checkpoints, session, "idle")
    assert reminds(checkpoints) == {}


def test_the_conflicts_of_a_task_are_due_together(checkpoints: Checkpoints) -> None:
    """The oldest decides; a conflict nobody was told of and one on a head told before are not among them."""
    clock = checkpoints.outbox.hub.clock
    task, session, at = told(checkpoints)
    body = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, tag=OTHER, sealed=body)[0] == 200
    clock.advance(AGAIN // 2)
    assert report(checkpoints, item(tag=OTHER))[0] == 200  # not told yet
    clock.advance(AGAIN // 2)
    assert set(reminds(checkpoints)) == {TAG}
    assert report(checkpoints, item(tag=OTHER, told_session_id=session))[0] == 200
    due = reminds(checkpoints)
    assert (set(due), due[TAG]) == ({TAG, OTHER}, at)
    assert report(checkpoints, item(key=NEWER))[0] == 200  # a new head: told by its own notice first
    assert reminds(checkpoints) == {}
    assert KEY != NEWER


def test_the_guard_reminds_of_a_core_repository(checkpoints: Checkpoints) -> None:
    """A pull request of a core repository is named by the guard's notices alone (ADR-1517)."""
    told(checkpoints)
    checkpoints.outbox.hub.clock.advance(AGAIN)
    assert set(reminds(checkpoints)) == {TAG}
    repo_id, _pull = tied(checkpoints, TAG)
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 1", repo_id)
    assert reminds(checkpoints) == {}


def test_reminded_belongs_to_a_conflict(checkpoints: Checkpoints) -> None:
    """Only a conflict takes it, and only with a time as the assignment writes one."""
    _task, _session, at = told(checkpoints)
    refused = {"error": "request_invalid", "detail": {"pointers": ["/items/0/reminded"]}}
    assert report(checkpoints, item("clean", reminded=at)) == (400, refused)
    for form in (True, "an hour ago"):
        sent = item(reminded=form)
        assert report(checkpoints, sent, extensions=NOT_CONTRACT) == (400, refused)
    # a conflict on another head than the one told: nothing to start anew, nothing to count and nothing to store
    assert report(checkpoints, item(key=NEWER, reminded=at)) == (200, {"items": [answer("told")]})
    assert links(checkpoints)[0]["watch"]["told_at"] == at
    assert checkpoints.outbox.desk.rows("SELECT conflict_key FROM hub.pr_link_watch") == [(KEY,)]
    assert counts(checkpoints) == (0, 0, False)


@pytest.mark.parametrize("arrived", [True, False], ids=["a second time", "late"])
def test_a_report_of_a_reminder_after_a_clean_read_changes_nothing(checkpoints: Checkpoints, *, arrived: bool) -> None:
    """The report of a reminder comes again, or for the first time, after the pull request was read clean: the conflict
    it names ended, so neither the conflict nor what was told of it comes back; the other items of the report are
    stored. Red before: the link was in conflict and told again, so the conflict that returned was told to nobody."""
    task, session, at = told(checkpoints)
    body = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, tag=OTHER, sealed=body)[0] == 200
    checkpoints.outbox.hub.clock.advance(AGAIN)
    assert reminds(checkpoints) == {TAG: at}
    sent = item(told_session_id=session, reminded=at)
    if arrived:
        assert report(checkpoints, sent)[0] == 200
    assert report(checkpoints, item("clean"))[0] == 200
    assert report(checkpoints, sent, item("clean", tag=OTHER)) == (
        200,
        {"items": [answer("told"), answer(tag=OTHER)]},
    )
    stored = "SELECT state, conflict_key, told_key, told_session_id, reminders FROM hub.pr_link_watch ORDER BY tag = %s"
    assert checkpoints.outbox.desk.rows(stored, OTHER) == [("clean", None, None, None, 0)] * 2
    assert report(checkpoints, item())[0] == 200
    assert watched(checkpoints)["items"][0]["told_key"] is None  # the device tells it anew


def standstills(checkpoints: Checkpoints, number: int) -> list[dict[str, Any]]:
    """`number` idle tasks, each with a conflict whose reminders are used up: what the device reports of them."""
    desk = checkpoints.outbox.desk
    at = checkpoints.outbox.hub.clock() - 2 * wakes.REPEAT_AFTER
    found = []
    for place in range(number):
        task, session = checkpoints.outbox.session()
        state(checkpoints, session, "idle")
        desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
        tag = f"{place:042d}A"
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed)"
            " VALUES (%s, 1, %s, %s, %s, %s, repeat('A', 379))",
            desk.wg,
            tag,
            task,
            session,
            at,
        )
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
            " conflict_since, conflict_at, told_key, told_at, told_session_id, reminders, reminders_total)"
            " VALUES (%s, 1, %s, 'conflict', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            desk.wg,
            tag,
            KEY,
            *[at] * 4,
            KEY,
            at,
            session,
            wakes.MAX_WAKES,
            wakes.MAX_WAKES,
        )
        found.append(item(tag=tag, told_session_id=session))
    return found


def test_a_report_changes_every_record_of_the_standstills_it_names(checkpoints: Checkpoints) -> None:
    """More conflicts than one pass of a job recorded: the report that finds them used up shows every task, and the
    report that reads them clean takes every record back, each in its own transaction and without a job (KONZEPT E-105).
    Red before: twenty of them, the rest with the next pass of the job `attention.recheck`."""
    scene(checkpoints)
    number = 21
    items = standstills(checkpoints, number)
    shown = "SELECT count(*) FROM hub.task_attention WHERE category = %s AND reason = %s"
    assert report(checkpoints, *items)[0] == 200
    assert checkpoints.outbox.desk.rows(shown, *UNFINISHED) == [(number,)]
    assert report(checkpoints, *(item("clean", tag=one["tag"]) for one in items))[0] == 200
    assert checkpoints.outbox.desk.rows(shown, *UNFINISHED) == [(0,)]


def test_a_limit_without_its_record_is_not_kept(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """The attention record cannot be derived, as when the hub stops right then: the end of the reminders is not
    recorded either, so the next pass finds it and shows the task. Red before: the end was committed first, and nothing
    looked for the record any more."""
    task, session, _at = told(checkpoints)
    reminded(checkpoints, session, wakes.MAX_WAKES)
    checkpoints.outbox.hub.clock.advance(AGAIN)

    def stopped(*_args: Any) -> None:
        raise RuntimeError("the hub stopped")

    with monkeypatch.context() as patch:
        patch.setattr(attention_store, "refresh_all", stopped)
        jobs.pr_watch_untold(job_context(checkpoints))
    assert (counts(checkpoints)[2], record(checkpoints, task) == UNFINISHED) == (False, False)
    jobs.pr_watch_untold(job_context(checkpoints))
    assert (counts(checkpoints)[2], record(checkpoints, task)) == (True, UNFINISHED)


def test_a_reminder_reported_twice_counts_once(checkpoints: Checkpoints) -> None:
    """The answer of a report was lost and the device sends the same one again, also much later: it names the time of
    the prompt before the reminder, which is no longer the kept one, so neither the count nor the time moves."""
    clock = checkpoints.outbox.hub.clock
    _task, session, at = told(checkpoints)
    clock.advance(AGAIN)
    assert reminds(checkpoints) == {TAG: at}
    sent = item(told_session_id=session, reminded=at)
    assert report(checkpoints, sent)[0] == 200
    again = links(checkpoints)[0]["watch"]["told_at"]
    for seconds in (1, AGAIN // 2):
        clock.advance(seconds)
        assert report(checkpoints, sent) == (200, {"items": [answer("told")]})
        assert (counts(checkpoints), links(checkpoints)[0]["watch"]["told_at"]) == ((1, 1, False), again)
    clock.advance(AGAIN // 2)
    assert reminds(checkpoints) == {TAG: again}


@pytest.mark.parametrize("ends", ["clean", "head", "person", "outcome"])
def test_after_the_last_reminder_the_task_is_shown_to_a_person_until_something_changes(
    checkpoints: Checkpoints, ends: str
) -> None:
    """`wakes.MAX_WAKES` reminders at one head, counted in the stored row; then no more of them, and an interval after
    the last one the record of the idle task says so, once. A clean read, a new head, a person's input or the end of
    the pull request takes that back, and the first three begin the count anew."""
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, session, _at = told(checkpoints)
    reminded(checkpoints, session, wakes.MAX_WAKES)
    assert counts(checkpoints) == (wakes.MAX_WAKES, wakes.MAX_WAKES, False)
    jobs.pr_watch_untold(job_context(checkpoints))
    assert counts(checkpoints)[2] is False  # the last one still has its time
    for _ in range(3):
        clock.advance(AGAIN)
        assert reminds(checkpoints) == {}
    jobs.pr_watch_untold(job_context(checkpoints))
    assert counts(checkpoints) == (wakes.MAX_WAKES, wakes.MAX_WAKES, True)
    assert record(checkpoints, task) == UNFINISHED
    [recorded] = desk.rows("SELECT remind_limit_at FROM hub.pr_link_watch")
    clock.advance(AGAIN)
    jobs.pr_watch_untold(job_context(checkpoints))
    assert desk.rows("SELECT remind_limit_at FROM hub.pr_link_watch") == [recorded]
    attention_jobs.recheck(checkpoints.outbox.hub.app.state.hub)
    assert record(checkpoints, task) == UNFINISHED

    if ends == "clean":
        assert report(checkpoints, item("clean"))[0] == 200
        assert counts(checkpoints) == (0, 0, False)
    elif ends == "head":
        assert report(checkpoints, item(key=NEWER, told_session_id=session))[0] == 200
        assert counts(checkpoints) == (0, wakes.MAX_WAKES, False)
    elif ends == "person":
        typed(checkpoints, session)
        due = reminds(checkpoints)
        assert set(due) == {TAG}
    else:
        desk.execute("UPDATE hub.pr_link SET outcome = 'closed', outcome_at = now(), outcome_seen_at = now()")
    if ends in {"person", "outcome"}:  # no report says these; the two others changed the record themselves
        attention_jobs.recheck(checkpoints.outbox.hub.app.state.hub)
    assert record(checkpoints, task) != UNFINISHED
    if ends == "person":
        assert report(checkpoints, item(told_session_id=session, reminded=due[TAG]))[0] == 200
        assert counts(checkpoints) == (1, 1, False)
    elif ends == "head":
        reminded(checkpoints, session, 1, NEWER)
        assert counts(checkpoints) == (1, wakes.MAX_WAKES + 1, False)


def sent(published: publish.MemoryPublisher, task: str) -> list[tuple[Any, Any]]:
    """The category and the reason of every frame of the task's attention record since the last look."""
    found = [data for _wg, data in attention_frames(published) if data["task_id"] == task]
    published.clear()
    return [(data["category"], data["reason"]) for data in found]


def test_the_report_that_finds_the_reminders_used_up_shows_the_task_with_its_own_event(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """Without any job: the report that reads the conflict still standing an interval after the last reminder records
    the limit, the attention record and its event in one transaction (KONZEPT E-105), once; not before, since the
    session has the last reminder and an interval to act on it. The report that reads the conflict clean takes the
    record back the same way, alone in its report."""
    clock = checkpoints.outbox.hub.clock
    task, session, _at = told(checkpoints)
    reminded(checkpoints, session, wakes.MAX_WAKES)
    clock.advance(AGAIN // 2)
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert (counts(checkpoints)[2], UNFINISHED in sent(published, task)) == (False, False)
    clock.advance(AGAIN // 2)
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert (counts(checkpoints)[2], record(checkpoints, task)) == (True, UNFINISHED)
    assert sent(published, task) == [UNFINISHED]
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert sent(published, task) == []
    assert report(checkpoints, item("clean"))[0] == 200
    assert record(checkpoints, task) != UNFINISHED
    assert len(sent(published, task)) == 1


def test_the_report_shows_a_reminder_no_session_took_and_takes_it_back_with_it(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """The same without a job for a due reminder that reached no session for `UNTAKEN_AFTER`, and for the report that
    says a session took it after all."""
    clock = checkpoints.outbox.hub.clock
    task, session, at = told(checkpoints, "suspended")
    clock.advance(AGAIN)
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert (counts(checkpoints)[2], UNFINISHED in sent(published, task)) == (False, False)
    clock.advance(AGAIN)
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert (counts(checkpoints), sent(published, task)) == ((0, 0, True), [UNFINISHED])
    assert report(checkpoints, item(told_session_id=session, reminded=at))[0] == 200
    assert counts(checkpoints) == (1, 1, False)
    assert record(checkpoints, task) != UNFINISHED
    assert len(sent(published, task)) == 1


def test_what_one_prompt_does_not_name_waits_for_the_next_interval(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two conflicts are due and a prompt names one: the other one, older than an interval by then, comes with the
    next interval and not with the next read. Red before: it was due in the round after."""
    monkeypatch.setattr(hub_watch, "REMIND_NAMED", 1)
    clock = checkpoints.outbox.hub.clock
    task, session, at = told(checkpoints)
    body = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, tag=OTHER, sealed=body)[0] == 200
    assert report(checkpoints, item(tag=OTHER, told_session_id=session))[0] == 200
    clock.advance(AGAIN)
    assert reminds(checkpoints) == {TAG: at}
    assert report(checkpoints, item(told_session_id=session, reminded=at))[0] == 200
    for _ in range(3):
        assert reminds(checkpoints) == {}
        clock.advance(AGAIN // 4)
    clock.advance(AGAIN // 4)
    assert set(reminds(checkpoints)) == {OTHER}


def moved(checkpoints: Checkpoints, session: str, *states: str) -> None:
    """The session went through `states` now, one transition each, as a turn or a resume reports them."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    for name in states:
        desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
            session,
            name,
            now,
            now,
            session,
        )
    state(checkpoints, session, states[-1])


def test_a_reminder_no_session_took_is_shown_to_a_person_until_one_takes_it(checkpoints: Checkpoints) -> None:
    """The due reminder never reaches the session (its resume fails in every round): `UNTAKEN_AFTER` after the last
    prompt the task's record says so, with no reminder counted. The reminder stays due; a session that takes it after
    all counts it and ends the record."""
    clock = checkpoints.outbox.hub.clock
    task, session, at = told(checkpoints, "suspended")
    clock.advance(AGAIN)
    jobs.pr_watch_untold(job_context(checkpoints))
    assert (counts(checkpoints), set(reminds(checkpoints))) == ((0, 0, False), {TAG})
    clock.advance(AGAIN)
    moved(checkpoints, session, "resuming", "suspended")
    jobs.pr_watch_untold(job_context(checkpoints))
    assert counts(checkpoints) == (0, 0, True)
    assert record(checkpoints, task) == UNFINISHED
    assert reminds(checkpoints) == {TAG: at}
    assert report(checkpoints, item(told_session_id=session, reminded=at))[0] == 200
    assert counts(checkpoints) == (1, 1, False)
    assert record(checkpoints, task) != UNFINISHED


@pytest.mark.parametrize("holds", ["turn", "subagent", "interrupt", "failed"])
def test_a_reminder_that_could_not_be_due_all_that_time_is_not_shown(checkpoints: Checkpoints, holds: str) -> None:
    """A turn that ended within the last interval, a subagent at work, a person's interrupt and an ended session: the
    reminder did not wait for a session that could have taken it."""
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    _task, session, _at = told(checkpoints)
    moved(checkpoints, session, "working")
    if holds == "interrupt":
        path = f"/v1/sessions/{session}/control"
        stopped = checkpoints.scene.writer.browser.post(path, json={"action": "interrupt"})
        assert stopped.status_code == 200, stopped.text
        state(checkpoints, session, "idle")
    elif holds != "turn":
        moved(checkpoints, session, "idle")
    clock.advance(2 * AGAIN)
    if holds == "turn":
        moved(checkpoints, session, "idle")
    elif holds == "subagent":
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
            " state, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', created_at"
            " FROM hub.session WHERE id = %s",
            uuid7(),
            session,
        )
    elif holds == "failed":
        state(checkpoints, session, "failed")
    jobs.pr_watch_untold(job_context(checkpoints))
    assert counts(checkpoints) == (0, 0, False)
    if holds == "turn":
        clock.advance(AGAIN)
        jobs.pr_watch_untold(job_context(checkpoints))
        assert counts(checkpoints) == (0, 0, True)


def test_the_reminded_conflicts_of_a_report_are_one_statement(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two links in one report: both start anew and count with one statement (ADR-1191). A link the report names twice
    is taken item by item and its reminder counts once all the same."""
    task, session, _at = told(checkpoints)
    body = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, tag=OTHER, sealed=body)[0] == 200
    assert report(checkpoints, item(tag=OTHER, told_session_id=session))[0] == 200
    checkpoints.outbox.hub.clock.advance(AGAIN)
    asked: list[int] = []
    kept = hub_watch._reminded

    def counted(connection: Any, taken: Any, now: Any) -> list[tuple[Any, ...]]:
        if taken:
            asked.append(len(taken))
        return kept(connection, taken, now)

    monkeypatch.setattr(hub_watch, "_reminded", counted)
    due = reminds(checkpoints)
    both = [item(tag=tag, told_session_id=session, reminded=due[tag]) for tag in (TAG, OTHER)]
    assert report(checkpoints, *both)[0] == 200
    found = "SELECT reminders, reminders_total FROM hub.pr_link_watch ORDER BY tag"
    assert checkpoints.outbox.desk.rows(found) == [(1, 1), (1, 1)]
    assert asked == [2]
    checkpoints.outbox.hub.clock.advance(AGAIN)
    twice = item(told_session_id=session, reminded=reminds(checkpoints)[TAG])
    assert report(checkpoints, twice, twice)[0] == 200
    assert sorted(checkpoints.outbox.desk.rows(found)) == [(1, 1), (2, 2)]
    assert asked == [2, 1]


def test_the_reminders_over_all_heads_end_too(checkpoints: Checkpoints) -> None:
    """New heads that conflict again bring `wakes.MAX_TOTAL` reminders in all; what a person writes begins them anew."""
    clock = checkpoints.outbox.hub.clock
    _task, session, _at = told(checkpoints)
    reminded(checkpoints, session, wakes.MAX_WAKES)
    heads = [f"{letter * 42}Q" for letter in "EFGH"]
    for key in heads[: wakes.MAX_TOTAL // wakes.MAX_WAKES - 1]:
        assert report(checkpoints, item(key=key, told_session_id=session))[0] == 200
        reminded(checkpoints, session, wakes.MAX_WAKES, key)
    assert report(checkpoints, item(key=heads[2], told_session_id=session))[0] == 200
    assert counts(checkpoints) == (0, wakes.MAX_TOTAL, False)
    clock.advance(AGAIN)
    assert reminds(checkpoints) == {}
    typed(checkpoints, session)
    assert report(checkpoints, item(key=heads[3], told_session_id=session))[0] == 200
    assert counts(checkpoints) == (0, 0, False)
    reminded(checkpoints, session, 1, heads[3])
    assert counts(checkpoints) == (1, 1, False)


def test_a_link_that_moves_to_another_task_begins_the_count_anew(checkpoints: Checkpoints) -> None:
    _task, session, _at = told(checkpoints)
    reminded(checkpoints, session, wakes.MAX_WAKES)
    with checkpoints.outbox.hub.pool.connection() as connection:
        hub_watch.forget_task(connection, checkpoints.outbox.desk.wg, 1, TAG)
    assert counts(checkpoints) == (0, 0, False)
