"""U-HUB-contexts (ADR-608): the central conflict watch - the hub assigns every linked pull request of an open task to
the device of the task's newest main session, keeps the merge state it reports, keeps a conflict notice no live
session could take and starts a new main session of a failed task for it (`agent_hub.contexts.watch`).

Red on the old state: there was no assignment and no stored state - only the device that opened a pull request
watched it, only for a live session, and `pr list` read every state live through one device.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import store as automerge_store
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.db.whole import WholeCursor
from agent_hub.device.features import AGENT_CODEX, PROGRAM_SESSIONS
from agent_hub.http import timing
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import reach, settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_kinds, prompts, recovery
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error, shown_now
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import link as person_link
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
from tests.platform.hub.kept import history
from tests.platform.hub.scheduler import access_cases
from tests.platform.hub.scheduler.test_after_answer import MODEL_KIND, model_record
from tests.platform.hub.scheduler_hold import held
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

TARGET = "/v1/device/pr-watch"
KEY = "B" * 42 + "Q"
NEWER = "C" * 42 + "g"
NOTICE = "D" * 400


HERE = " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
"""The advisory locks of the test's own database only: `pg_locks` lists the advisory locks of every database of the
server, also those of the tests other workers run beside this one at the same time."""


def watched(checkpoints: Checkpoints, device: Any = None) -> dict[str, Any]:
    status, body = error(checkpoints.client(device).get(TARGET))
    assert status == 200, body
    return dict(body)


def report(checkpoints: Checkpoints, *items: dict[str, Any], device: Any = None, **options: Any) -> tuple[int, Any]:
    """One report; the sessions it started are placed by the scheduler's worker right after its answer (ADR-2431),
    whose work is finished before the test reads on."""
    checkpoints.outbox.hub.clock.advance(1)
    found = error(checkpoints.client(device).post(TARGET, json={"items": list(items)}, **options))
    scheduler_signals.wait()
    return found


def item(state: str = "conflict", *, tag: str = TAG, key: str | None = KEY, **extra: Any) -> dict[str, Any]:
    wg = checkpoints_wg[0]
    return {
        "wg_id": wg,
        "epoch": 1,
        "tag": tag,
        "state": state,
        "conflict_key": key if state == "conflict" else None,
        **extra,
    }


checkpoints_wg: list[str] = [""]
"""The workgroup of the scene (set by `scene`)."""


def scene(checkpoints: Checkpoints) -> tuple[str, str]:
    """A task with a working session on the device and a device link of it."""
    checkpoints_wg[0] = str(checkpoints.outbox.desk.wg)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, sealed=sealed(task, f"device:{session}"))[0] == 200
    return task, session


def state(checkpoints: Checkpoints, session: str, value: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", value, session)


def failed(checkpoints: Checkpoints, session: str, reason: str) -> None:
    checkpoints.outbox.desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = %s", reason, session
    )


def links(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    """The workgroup's links as the list shows them once what a row shows is stored anew (`shown_now`)."""
    shown_now(checkpoints)
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links"
    status, body = error(checkpoints.scene.reader.browser.get(path))
    assert status == 200, body
    return list(body["items"])


def answer(wake: str | None = None, *, tag: str = TAG, found: bool = True) -> dict[str, Any]:
    body: dict[str, Any] = {"wg_id": checkpoints_wg[0], "epoch": 1, "tag": tag, "found": found}
    if wake is not None:
        body["wake"] = wake
    return body


def test_every_link_of_an_open_task_goes_to_the_device_of_its_newest_main_session(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    task, session = scene(checkpoints)
    # a pull request a person linked to the same task (another task's or a person's pull request) is watched too
    person = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 99)
    body = sealed(task, f"user:{scene_.writer.id}", tag=person)
    assert person_link(checkpoints, task, tag=person, sealed=body)[0] == 201
    found = watched(checkpoints)
    assert sorted((entry["tag"], entry["origin"]) for entry in found["items"]) == sorted(
        [(TAG, f"device:{session}"), (person, f"user:{scene_.writer.id}")]
    )
    for entry in found["items"]:
        assert (entry["task_id"], entry["session_id"], entry["session_state"]) == (task, session, "working")
        assert (entry["state"], entry["told_key"], entry["checked_at"]) == (None, None, None)
    assert found["notices"] == []
    # another device holds no session of the task: nothing for it, and its report changes nothing
    assert watched(checkpoints, scene_.other_device) == {"items": [], "notices": [], "core_repos": []}
    assert report(checkpoints, item(), device=scene_.other_device) == (200, {"items": [answer(found=False)]})
    # a failed newest main session is still watched by its device
    state(checkpoints, session, "failed")
    assert {entry["session_state"] for entry in watched(checkpoints)["items"]} == {"failed"}
    # the least recently reported come first (`polled_at`), so a device with more links than one read assigns reads them
    # all in turn
    assert report(checkpoints, item("clean", tag=person), item("clean")) == (
        200,
        {"items": [answer(tag=person), answer()]},
    )
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [person, TAG]
    assert report(checkpoints, item("clean", tag=person))[0] == 200
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG, person]
    # a link the device could not read (`checking`) goes behind the others but keeps the time its state was read, so
    # `pr list` does not take an old state for a recent one (defect 2 of review 1 round 4)
    read = {entry["tag"]: entry["watch"]["checked_at"] for entry in links(checkpoints)}
    assert report(checkpoints, item("checking"))[0] == 200
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [person, TAG]
    assert {entry["tag"]: entry["watch"]["checked_at"] for entry in links(checkpoints)} == read


def test_the_read_runs_no_transaction_and_receives_its_answers_whole(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 (#2703): the route's work is the device's view, the links, their auto-merge state (and the setting
    before it that keeps the database from compiling that read, `automerge.store.NO_JIT`) and the notices (no
    organization's core repositories here), each a statement of its own received in one call (`db.whole`), without the
    `BEGIN`, isolation level and `COMMIT` that each waited for the interpreter once more under the hub's load; the
    connection goes back with the hub's own cursors, transactions and settings."""
    scene(checkpoints)
    expected = watched(checkpoints)
    sent: list[str] = []
    execute = WholeCursor._execute_gen

    def counted(self: Any, query: Any, *args: Any, **options: Any) -> Any:
        sent.append(str(query))
        return execute(self, query, *args, **options)

    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    monkeypatch.setattr(WholeCursor, "_execute_gen", counted)
    assert watched(checkpoints) == expected
    assert len(sent) == 5, sent
    assert sent[1] in (hub_watch._ASSIGNED, hub_watch._ASSIGNED_ENDS)
    assert sent[2:4] == [automerge_store.NO_JIT, automerge_store._LINKS]
    mine = [entry.shape.text for entry in figures.snapshot().statements if entry.owner.endswith(f"GET {TARGET}")]
    assert mine
    assert not [text for text in mine if "ISOLATION LEVEL" in text], mine
    pool = checkpoints.outbox.hub.pool
    for _ in range(pool.max_size):
        with pool.connection() as connection:
            assert (connection.autocommit, connection.cursor_factory) == (False, timing.TimedCursor)
            assert connection.execute("SELECT reset_val = setting FROM pg_settings WHERE name = 'jit'").fetchone() == (
                True,
            )


def test_closed_tasks_ended_pull_requests_and_links_without_a_body_are_not_watched(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    _other_task, other_session = checkpoints.outbox.session()
    assert device_link(checkpoints, other_session, tag=OTHER)[0] == 200  # an older runner: no sealed body
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [TAG]
    desk.execute("UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()")
    assert watched(checkpoints)["items"] == []
    desk.execute("UPDATE hub.pr_link SET outcome = NULL, outcome_at = NULL, outcome_seen_at = NULL")
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert watched(checkpoints)["items"] == []
    # a report of a closed task is not found: the conflict stays where the last report left it, nothing is reopened
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer(found=False)]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    del session


def test_the_state_is_kept_and_shown_with_the_link(checkpoints: Checkpoints) -> None:
    _task, session = scene(checkpoints)
    assert [entry["watch"] for entry in links(checkpoints)] == [None]
    assert report(checkpoints, item("checking")) == (200, {"items": [answer()]})
    first = links(checkpoints)[0]["watch"]
    assert (first["state"], first["conflict_since"], first["told_at"]) == ("checking", None, None)
    assert first["current"] is False  # `checking` is no state yet: a client reads it fresh
    assert report(checkpoints, item()) == (200, {"items": [answer()]})
    since = links(checkpoints)[0]["watch"]["conflict_since"]
    assert since is not None
    # the same conflict reported again keeps its start; the session told is shown with its time
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    shown = links(checkpoints)[0]["watch"]
    assert (shown["state"], shown["conflict_since"]) == ("conflict", since)
    assert shown["told_at"] is not None
    assert watched(checkpoints)["items"][0]["told_key"] == KEY
    # the time of the stored state goes with the assignment: a device that forgot when it read the pull request clean
    # takes it for that read (review 1 round 22)
    assert watched(checkpoints)["items"][0]["checked_at"] == shown["checked_at"]
    # a new conflict is not told yet and keeps the start of the unbroken conflict; a clean state ends it
    assert report(checkpoints, item(key=NEWER)) == (200, {"items": [answer()]})
    shown = links(checkpoints)[0]["watch"]
    assert (shown["conflict_since"], shown["told_at"]) == (since, None)
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    [row] = links(checkpoints)
    shown = row["watch"]
    assert (shown["state"], shown["conflict_since"], shown["told_at"]) == ("clean", None, None)
    # the link of ADR-650's involvement answer, which `pr show` reads, carries the same state
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-involvement/{row['epoch']}/{TAG}"
    status, body = error(checkpoints.scene.reader.browser.get(path))
    assert (status, body["link"]["watch"]) == (200, shown)
    # a pull request with an outcome is no longer assigned: the link shows the outcome, not its last report (review 1
    # round 19: a merged pull request stayed `clean`), and no conflict of it
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    assert links(checkpoints)[0]["watch"]["state"] == "conflict"
    # the hub says on its own clock whether a stored state is current (KONZEPT E-58; review 1 round 25: the tool
    # compared the hub's time with its own clock): a settled one while its report is at most `CURRENT_S` old
    assert links(checkpoints)[0]["watch"]["current"] is True
    checkpoints.outbox.hub.clock.advance(hub_watch.CURRENT_S + 1)
    assert links(checkpoints)[0]["watch"]["current"] is False
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()")
    [row] = links(checkpoints)
    shown = row["watch"]
    assert (shown["state"], shown["conflict_since"], shown["told_at"]) == ("merged", None, None)
    assert shown["current"] is True  # merged never changes: current at any age


def test_a_changed_state_goes_live_to_the_readers_of_the_workgroup(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """PR-LIST-OPEN: a report that changes what a reader is shown of a link sends `pr_watch` `{wg_id, epoch, tag,
    watch}` after the commit, restricted to the link's workgroup and equal to the list's `watch`, so an open "Pull
    requests" view updates the row as the device's read arrives; a report that changes nothing shown sends none."""
    scene(checkpoints)
    wg = checkpoints_wg[0]

    def frames() -> list[dict[str, Any]]:
        found = [item for item in published.items() if item.frame == hub_watch.FRAME]
        published.clear()
        for item in found:
            assert (item.audience.kind, str(item.audience.id), str(item.wg_id)) == ("org", checkpoints.scene.org, wg)
            contracts_registry().validate("ws/sse/pr_watch.json", item.data)
        return [dict(item.data) for item in found]

    published.clear()
    assert report(checkpoints, item("checking"))[0] == 200  # the first report
    [first] = frames()
    assert (first["wg_id"], first["epoch"], first["tag"], first["watch"]["state"]) == (wg, 1, TAG, "checking")
    assert first["watch"] == links(checkpoints)[0]["watch"]
    assert report(checkpoints, item("checking"))[0] == 200  # a stored state not read again: nothing shown changes
    assert frames() == []
    assert report(checkpoints, item())[0] == 200  # a conflict
    [conflict] = frames()
    assert conflict["watch"] == links(checkpoints)[0]["watch"]
    assert (conflict["watch"]["state"], conflict["watch"]["current"]) == ("conflict", True)
    assert report(checkpoints, item())[0] == 200  # the same conflict, still current: nothing
    assert frames() == []
    assert report(checkpoints, item(key=NEWER))[0] == 200  # another conflict
    assert [frame["watch"]["state"] for frame in frames()] == ["conflict"]
    checkpoints.outbox.hub.clock.advance(hub_watch.CURRENT_S + 1)  # no longer current, then read again
    assert report(checkpoints, item(key=NEWER))[0] == 200
    [again] = frames()
    assert again["watch"]["current"] is True
    assert report(checkpoints, item("clean"))[0] == 200
    assert [frame["watch"]["state"] for frame in frames()] == ["clean"]
    # a report the hub does not take sends nothing
    assert report(checkpoints, item("merged"), device=checkpoints.scene.other_device)[0] == 200
    assert frames() == []


def test_a_notice_for_a_live_session_waits_for_it_once_per_conflict(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("live")]})
    notices = watched(checkpoints)["notices"]
    assert notices == [
        {
            "wg_id": checkpoints_wg[0],
            "epoch": 1,
            "tag": TAG,
            "task_id": task,
            "conflict_key": KEY,
            "sealed": NOTICE,
            "session_id": session,
        }
    ]
    # the same conflict again keeps the one notice; a stopping session takes none meanwhile
    assert report(checkpoints, item(notice="E" * 400)) == (200, {"items": [answer("live")]})
    assert [entry["sealed"] for entry in watched(checkpoints)["notices"]] == [NOTICE]
    state(checkpoints, session, "stopping")
    assert watched(checkpoints)["notices"] == []
    state(checkpoints, session, "idle")
    # told: the notice goes, and the same conflict is never kept again
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    assert watched(checkpoints)["notices"] == []
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("told")]})
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    # a newer conflict replaces nothing told and waits; a clean report drops it
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("live")]})
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]


def test_a_conflict_is_told_once_until_a_clean_report(checkpoints: Checkpoints) -> None:
    """The told conflict (the pull request on one head: the key names no base tip) stays told however often it is
    reported, also over `checking`; a report that reads `clean` forgets it, so the same key is a new conflict."""
    desk = checkpoints.outbox.desk
    _task, session = scene(checkpoints)
    state(checkpoints, session, "idle")
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    for _tip in range(3):  # the base moved: GitHub works the merge out again, and the head still conflicts
        assert report(checkpoints, item("checking")) == (200, {"items": [answer()]})
        checkpoints.outbox.hub.clock.advance(hub_watch.TELL_AFTER_S)
        assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("told")]})
        [entry] = watched(checkpoints)["items"]
        assert (entry["told_key"], entry["tell"]) == (KEY, False)
    assert watched(checkpoints)["notices"] == []
    told = "SELECT told_key, told_at, told_session_id FROM hub.pr_link_watch"
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    assert desk.rows(told) == [(None, None, None)]
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("live")]})
    assert [entry["conflict_key"] for entry in watched(checkpoints)["notices"]] == [KEY]


def test_a_notice_that_cannot_be_handed_out_goes_behind_the_others(checkpoints: Checkpoints) -> None:
    """Defect of review 1 round 32: the kept notices of links the device read with its last report come first, so the
    notices of links it cannot read (`checking`: the task owner or the person no longer writes in the workgroup)
    never hold the page of `NOTICES_MAX` against a notice that can be handed out; read again, a link is back in
    its place."""
    scene_ = checkpoints.scene
    task, _session = scene(checkpoints)
    person = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 99)
    body = sealed(task, f"user:{scene_.writer.id}", tag=person)
    assert person_link(checkpoints, task, tag=person, sealed=body)[0] == 201
    assert report(checkpoints, item(notice=NOTICE))[0] == 200
    assert report(checkpoints, item(tag=person, notice=NOTICE))[0] == 200
    assert [entry["tag"] for entry in watched(checkpoints)["notices"]] == [TAG, person]
    # the first notice's link is reported again without being read: its notice goes behind the other
    assert report(checkpoints, item("checking"))[0] == 200
    assert [entry["tag"] for entry in watched(checkpoints)["notices"]] == [person, TAG]
    assert report(checkpoints, item())[0] == 200
    assert [entry["tag"] for entry in watched(checkpoints)["notices"]] == [TAG, person]


def test_a_failed_task_gets_a_new_session_for_its_conflict(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    failed(checkpoints, session, "guest_unreachable")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})
    rows = desk.rows(
        "SELECT s.id::text, s.triggered_by, t.reason FROM hub.session s JOIN hub.session_transition t"
        " ON t.session_id = s.id AND t.seq = 1 WHERE s.task_id = %s AND s.id <> %s",
        task,
        session,
    )
    assert [(row[1], row[2]) for row in rows] == [(None, "platform_branch")]
    started = rows[0][0]
    # round 9: like HOT-51's attempt, the new session takes over the prompts the failed one did not deliver, and
    # HOT-51's count of attempts goes on across it (no restart loop of the watch and HOT-51 in turn)
    with desk.hub.pool.connection() as connection:
        assert [main.retry for main in prompts.main_sessions(connection, [task])[task]] == [False, True]
    # the device the new session is placed on gets the notice once the session lives there
    desk.execute(
        "UPDATE hub.session SET device_id = %s, state = 'prompt_delivering' WHERE id = %s",
        checkpoints.outbox.device.id,
        started,
    )
    assert [entry["session_id"] for entry in watched(checkpoints)["notices"]] == [started]
    # the failed session is no longer the newest: its report is not found; the new one's report of the told conflict is
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer(found=False)]})
    assert report(checkpoints, item(told_session_id=started)) == (200, {"items": [answer("told")]})
    assert watched(checkpoints)["notices"] == []
    # one start per conflict: the same report again starts nothing more
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("told")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]
    # no loop: the session the watch started fails as well - a newer conflict waits for a person or HOT-51
    failed(checkpoints, started, "guest_unreachable")
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("waits")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]
    assert desk.rows("SELECT conflict_key FROM hub.pr_link_notice") == [(NEWER,)]


def test_a_link_that_moves_to_another_task_forgets_what_the_old_task_was_told(checkpoints: Checkpoints) -> None:
    """Defect 2 of review 1 round 2: a device's link replaces a person's link of another task; the conflict a session
    of the old task was told and the notice kept for it go, the stored merge state stays - the new task's session is
    told. A device link of the same task keeps both."""
    desk = checkpoints.outbox.desk
    checkpoints_wg[0] = str(desk.wg)
    old_task, old_session = checkpoints.outbox.session()
    assert person_link(checkpoints, old_task)[0] == 201
    assert report(checkpoints, item(told_session_id=old_session)) == (200, {"items": [answer("told")]})
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("live")]})
    assert device_link(checkpoints, old_session, sealed=sealed(old_task, f"device:{old_session}"))[0] == 200
    assert desk.rows("SELECT told_key FROM hub.pr_link_watch") == [(KEY,)]  # the same task: nothing to forget
    desk.execute("UPDATE hub.pr_link SET session_id = NULL, linked_by = %s", checkpoints.scene.writer.id)
    new_task, new_session = checkpoints.outbox.session()
    assert device_link(checkpoints, new_session, sealed=sealed(new_task, f"device:{new_session}"))[0] == 200
    assert desk.rows("SELECT state, told_key, told_session_id FROM hub.pr_link_watch") == [("conflict", None, None)]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    # rule E-66: what the old task was told and the notice kept for it are in row_history (by the workgroup)
    forgotten = [row[2] for row in history(desk.hub.pool, "pr_link_watch") if "told_session_id" in row[2]]
    assert forgotten[-1] == {"told_key": KEY, "told_at": forgotten[-1]["told_at"], "told_session_id": old_session}
    [(op, _key, old, kind, sel)] = history(desk.hub.pool, "pr_link_notice", "delete")
    assert (op, old["task_id"], old["conflict_key"], kind, sel) == ("delete", old_task, NEWER, "wg", str(desk.wg))


def test_a_failure_a_person_must_change_starts_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 2 and defect 3 of round 3: a session is started again for a notice only where HOT-51
    would start one - never after a failure a person or the organization must change (credit, budget, a refused prompt,
    a model access without the owner's credential), without a reason, or once HOT-51 gave up on the task after
    `recovery.MAX_ATTEMPTS`; within that limit a platform failure is."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    # `model_access_unavailable` counts only while the owner holds a model credential (HOT-51), and the scene has none
    for reason in ("credit_exhausted", "budget_exceeded", "prompt_refused", "model_access_unavailable"):
        failed(checkpoints, session, reason)
        assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]}), reason
    desk.execute("UPDATE hub.session SET state_reason = NULL WHERE id = %s", session)
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("waits")]})
    # HOT-51 gave up on the task (its next attempt would be past `MAX_ATTEMPTS`, its own count `attempt_number`): the
    # task stays `failed` for a person's "Retry"; within the limit a platform failure gets its session
    failed(checkpoints, session, "agent_exited")
    monkeypatch.setattr(recovery, "attempt_number", lambda *_a: recovery.MAX_ATTEMPTS + 1)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    monkeypatch.setattr(recovery, "attempt_number", lambda *_a: recovery.MAX_ATTEMPTS)
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("started")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


@pytest.mark.parametrize("case", access_cases.PROGRAMS.values(), ids=access_cases.PROGRAMS)
def test_a_missing_access_starts_a_session_only_with_the_credential_that_serves_it(
    checkpoints: Checkpoints, case: access_cases.Case
) -> None:
    """A session of either agent program that found no access is started again for a notice while its owner holds the
    credential of that program, which the platform could not use (HOT-51); the other program's changes nothing."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    if case.pin is not None:
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            task,
            *case.pin,
            desk.hub.clock(),
        )
    failed(checkpoints, session, case.reason)
    access_cases.lacking(desk, case, session)
    other = access_cases.SECOND if case is access_cases.FIRST else access_cases.FIRST
    owner = str(desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])
    settings.bind(desk.hub.config)
    access_cases.stored(desk, owner, other.kind, desk.hub.clock())
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    access_cases.stored(desk, owner, case.kind, desk.hub.clock())
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


@pytest.mark.parametrize("ended", [True, False])
@pytest.mark.parametrize("case", [access_cases.FIRST_PINNED, access_cases.SECOND], ids=access_cases.PROGRAMS)
def test_an_own_api_key_beside_a_logged_out_own_subscription_starts_no_session(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, case: access_cases.Case, ended: bool
) -> None:
    """The hub chooses the program of the task again and never takes the key then, so the task takes no place of the
    report's starts either (`_startable`). Without such a subscription the key starts it."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.device SET features = features || %s::text[]", [AGENT_CODEX, PROGRAM_SESSIONS])
    task, session = scene(checkpoints)
    access_cases.unpinned(desk, task)
    assert case.pin is not None
    desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, by_hub, created_at)"
        " VALUES (%s, %s, %s, %s, true, %s)",
        task,
        *case.pin,
        desk.hub.clock(),
    )
    desk.execute("UPDATE hub.session SET first_working_at = NULL WHERE task_id = %s", task)
    desk.execute("UPDATE hub.task SET model_id = NULL, model_by_role = false WHERE id = %s", task)
    failed(checkpoints, session, case.reason)
    access_cases.lacking(desk, case, session)
    settings.bind(desk.hub.config)
    owner = str(desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])
    if ended:
        access_cases.stored(desk, owner, case.kind, desk.hub.clock())
        desk.execute("UPDATE hub.credential SET ended_version = version WHERE owner_id = %s", owner)
    for key in (access_cases.FIRST, access_cases.SECOND_KEY):
        access_cases.stored(desk, owner, key.kind, desk.hub.clock())
    admitted: list[list[UUID]] = []
    startable = hub_watch._startable

    def judged(*asked: Any) -> list[UUID]:
        admitted.append(startable(*asked))
        return admitted[-1]

    monkeypatch.setattr(hub_watch, "_startable", judged)
    expected = answer("waits" if ended else "started")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [expected]})
    assert admitted == [[] if ended else [UUID(task)]]


@pytest.mark.parametrize("release", access_cases.RELEASES.values(), ids=access_cases.RELEASES)
@pytest.mark.parametrize("case", access_cases.WALKS.values(), ids=access_cases.WALKS)
def test_a_further_subscription_starts_a_session_only_when_it_serves_the_task(
    checkpoints: Checkpoints, case: access_cases.Case, release: str | None
) -> None:
    """The watch counts what the platform's own attempt counts (`recovery._applies`): a further subscription of the
    owner only when the access decision gives it to the task's sessions (`access_cases.walked`)."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    if case.pin is not None:
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            task,
            *case.pin,
            desk.hub.clock(),
        )
    failed(checkpoints, session, case.reason)
    access_cases.lacking(desk, case, session)
    settings.bind(desk.hub.config)
    owner = str(desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])
    access_cases.further(desk, case, owner, desk.hub.clock(), release)
    serves = access_cases.walked(release)
    expected = answer("started" if serves else "waits")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [expected]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1 + serves,)]


@pytest.mark.parametrize("served", [True, False])
@pytest.mark.parametrize("case", access_cases.PROGRAMS.values(), ids=access_cases.PROGRAMS)
def test_a_hosted_orchestrator_is_started_only_while_an_organization_serves_it(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, case: access_cases.Case, served: bool
) -> None:
    """Its owner holds no access: the subscriptions of the organization that serves it on a device its task may run on
    count (`reach.hosted_records`) while they hold a login (`model_kinds.pooled`). The stored one is released to nobody,
    so it starts a session only where that organization names it."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.device SET features = features || %s::text[]", [AGENT_CODEX, PROGRAM_SESSIONS])
    task, session = scene(checkpoints)
    if case.pin is not None:
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            task,
            *case.pin,
            desk.hub.clock(),
        )
    desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", Jsonb(BUILTIN[ORCHESTRATOR].as_json()), task)
    failed(checkpoints, session, case.reason)
    access_cases.lacking(desk, case, session)
    settings.bind(desk.hub.config)
    owner = str(desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])
    subscription = access_cases.FIRST_SUBSCRIPTION if case.pin is None else case
    record = access_cases.further(desk, subscription, owner, desk.hub.clock(), None)
    on = {str(checkpoints.scene.device.id): frozenset({record})} if served else {}
    monkeypatch.setattr(reach, "hosted_records", lambda *_asked, **_platform: on)
    expected = answer("started" if served else "waits")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [expected]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1 + served,)]


@pytest.mark.parametrize("used", [True, False])
@pytest.mark.parametrize("case", access_cases.PROGRAMS.values(), ids=access_cases.PROGRAMS)
def test_a_hosted_orchestrator_is_started_for_an_own_login_only_with_a_kind_a_device_uses(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, case: access_cases.Case, used: bool
) -> None:
    """Beside what an organization serves the owner's own login counts by its kind (`model_kinds.Served.own`), in the
    report's own read as in the decision under its locks."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    if case.pin is not None:
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            task,
            *case.pin,
            desk.hub.clock(),
        )
    failed(checkpoints, session, case.reason)
    access_cases.lacking(desk, case, session)
    settings.bind(desk.hub.config)
    owner = str(desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])
    access_cases.stored(desk, owner, case.kind, desk.hub.clock())
    other = access_cases.SECOND if case is access_cases.FIRST else access_cases.FIRST
    found = model_kinds.Served(False, frozenset({case.kind if used else other.kind}))
    monkeypatch.setattr(model_kinds, "pooled", lambda _connection, asked, **_since: dict.fromkeys(asked, found))
    expected = answer("started" if used else "waits")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [expected]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1 + used,)]


def test_a_session_that_stopped_gets_a_new_session_for_its_conflict(checkpoints: Checkpoints) -> None:
    """A session that stopped without a person's stop (its idle end) is followed by a session for the notice."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    state(checkpoints, session, "stopped")
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_a_started_session_is_placed_right_after_the_answer(checkpoints: Checkpoints) -> None:
    """ADR-2431: the report creates the task's next main session waiting and answers `started`; the scheduler's worker
    places it right after the answer, by the rule of `scheduler.reschedule`."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    state(checkpoints, session, "stopped")
    with counts_the_occupancy(), held():
        checkpoints.outbox.hub.clock.advance(1)
        found = error(checkpoints.client().post(TARGET, json={"items": [item(notice=NOTICE)]}))
        assert found == (200, {"items": [answer("started")]})
        query = "SELECT device_id FROM hub.session WHERE task_id = %s AND id <> %s"
        assert desk.rows(query, task, session) == [(None,)]
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
    [(device,)] = desk.rows(query, task, session)
    assert device is not None
    assert desk.task(task)["state"] == "starting"


def test_a_report_starts_a_bounded_number_and_the_next_report_the_rest(checkpoints: Checkpoints) -> None:
    """ADR-2431: one report starts at most `STARTS_PER_REPORT` tasks, in the order of its items; the notices of the
    others are kept and answered `waits`, and the device's next report, which names the untold conflicts again, starts
    them - each task once."""
    desk = checkpoints.outbox.desk
    checkpoints_wg[0] = str(desk.wg)
    # the new sessions land on the reporting device, whose next report names them
    desk.offline(desk.scene.other_device)
    key = context.pr_link_key(WK)
    count = 2 * hub_watch.STARTS_PER_REPORT
    linked = []
    for number in range(500, 500 + count):
        task, session = checkpoints.outbox.session()
        tag = context.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        state(checkpoints, session, "stopped")
        linked.append((task, tag))
    items = [item(tag=tag, notice=NOTICE) for _task, tag in linked]
    starts = hub_watch.STARTS_PER_REPORT
    tags = [tag for _task, tag in linked]
    status, body = report(checkpoints, *items)
    assert status == 200, body
    assert body["items"] == [answer("started", tag=tag) for tag in tags[:starts]] + [
        answer("waits", tag=tag) for tag in tags[starts:]
    ]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(count,)]
    # the next report: the started tasks' new sessions live (their notices wait for them), the others start now
    status, body = report(checkpoints, *items)
    assert status == 200, body
    assert body["items"] == [answer("live", tag=tag) for tag in tags[:starts]] + [
        answer("started", tag=tag) for tag in tags[starts:]
    ]
    tasks = [task for task, _tag in linked]
    counted = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0 GROUP BY task_id", tasks
    )
    assert counted == [(2,)] * count
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0 AND state <> 'stopped'"
        " AND device_id IS NOT NULL",
        tasks,
    )
    assert placed == [(count,)]


REFUSED_AHEAD = 5
"""The refused tasks ahead of a startable one in the two scenes below, one of each kind they build (a person's stop,
three failures a person must change, a closing; three told conflicts and two held task rows): at least
`STARTS_PER_REPORT`, so they would fill the bound if they took places of it."""


def test_refused_tasks_ahead_take_no_place_of_the_bound(checkpoints: Checkpoints) -> None:
    """Defect 1 of Review 1 at 03edd84 (ADR-2431 decision 7): `REFUSED_AHEAD` tasks the conditions of a start refuse,
    at least `STARTS_PER_REPORT`, ahead of a task that may start in the order of the items - a session a person
    stopped, failures a person must change, a session the closing of its task ended - take no place of the bound: the
    startable task starts in the same report, and the refused tasks' notices wait for their next session in this report
    and the next one."""
    assert REFUSED_AHEAD >= hub_watch.STARTS_PER_REPORT
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    checkpoints_wg[0] = str(desk.wg)
    # the new session lands on the reporting device, whose next report names it
    desk.offline(desk.scene.other_device)
    key = context.pr_link_key(WK)
    linked = []
    for number in range(600, 601 + REFUSED_AHEAD):
        task, session = checkpoints.outbox.session()
        tag = context.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        linked.append((task, session, tag))
    refused, (task, session, tag) = linked[:-1], linked[-1]
    stopped = refused[0][1]
    response = scene_.writer.browser.post(f"/v1/sessions/{stopped}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    state(checkpoints, stopped, "stopped")
    # `model_access_unavailable` counts only while the owner holds a model credential (HOT-51), and the scene has none
    for (_task, failing, _tag), reason in zip(
        refused[1:4], ("credit_exhausted", "budget_exceeded", "model_access_unavailable"), strict=True
    ):
        failed(checkpoints, failing, reason)
    closed_task, closed_session, _tag = refused[4]
    closed = scene_.writer.browser.post(f"/v1/tasks/{closed_task}/close", json={})
    assert closed.status_code == 200, closed.text
    state(checkpoints, closed_session, "stopped")
    reopened = scene_.writer.browser.put(f"/v1/tasks/{closed_task}/fields", json={"status": "todo"})
    assert reopened.status_code == 200, reopened.text
    state(checkpoints, session, "stopped")
    items = [item(tag=entry[2], notice=NOTICE) for entry in linked]
    waiting = [answer("waits", tag=entry[2]) for entry in refused]
    assert report(checkpoints, *items) == (200, {"items": [*waiting, answer("started", tag=tag)]})
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(len(linked),)]
    # the next report: the started session lives and takes its notice, the refused ones wait again
    assert report(checkpoints, *items) == (200, {"items": [*waiting, answer("live", tag=tag)]})
    counted = desk.rows(
        "SELECT task_id::text, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
        " GROUP BY task_id",
        [entry[0] for entry in linked],
    )
    assert sorted(counted) == sorted([(entry[0], 1) for entry in refused] + [(task, 2)])


def test_a_task_the_platform_gave_up_on_is_refused_by_the_one_read_of_the_report(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2431 decision 7 (`_startable`): `REFUSED_AHEAD` tasks HOT-51 gave up on - their session failed for want of
    model access as its own attempt `recovery.MAX_ATTEMPTS`, though the owner holds a model credential, so HOT-51's
    decision is taken in full - take no place of the bound: the startable task behind them starts in the same report
    and is placed, their notices are kept. The count of attempts is part of the report's one read of its candidates
    (`start_facts`), never a statement per task (`recovery.attempt_number`)."""
    desk = checkpoints.outbox.desk
    checkpoints_wg[0] = str(desk.wg)
    # stored before any session failed, so the write continues no task
    path = f"/v1/me/credentials/{MODEL_KIND}"
    credential = {"record": model_record(desk, uuid7(), 1), "expected_version": 0}
    stored = desk.scene.writer.browser.put(path, json=credential)
    assert stored.status_code == 200, stored.text
    key = context.pr_link_key(WK)
    linked = []
    for number in range(700, 701 + REFUSED_AHEAD):
        task, session = checkpoints.outbox.session()
        tag = context.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        linked.append((task, session, tag))
    refused, (task, session, tag) = linked[:-1], linked[-1]
    state(checkpoints, session, "stopped")
    for _task, given_up, _tag in refused:
        failed(checkpoints, given_up, model_kinds.REASONS[0])
        # the session as HOT-51 creates its last attempt (`recovery.start`): the scene's sessions have no transition yet
        desk.execute("UPDATE hub.session SET recovery_attempt = %s WHERE id = %s", recovery.MAX_ATTEMPTS, given_up)
        desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " VALUES (%s, 1, 'requested', %s, %s, %s)",
            given_up,
            recovery.REASON,
            desk.hub.clock(),
            desk.hub.clock(),
        )
    # each refusal is HOT-51's own decision: the failure applies, and the next attempt would be past the limit
    with desk.hub.pool.connection() as connection:
        for refused_task, given_up, _tag in refused:
            [row] = connection.execute(
                "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (refused_task,)
            ).fetchall()
            now = desk.hub.clock()
            assert recovery._applies(connection, TaskRow(*row), UUID(given_up), model_kinds.REASONS[0], now)
            assert recovery.attempt_number(connection, row[0]) == recovery.MAX_ATTEMPTS + 1
    counted: list[UUID] = []
    real = recovery.attempt_number

    def attempt_number(connection: Any, task_id: UUID) -> int:
        counted.append(task_id)
        return real(connection, task_id)

    monkeypatch.setattr(recovery, "attempt_number", attempt_number)
    waiting = [answer("waits", tag=entry[2]) for entry in refused]
    found = report(checkpoints, *(item(tag=entry[2], notice=NOTICE) for entry in linked))
    assert found == (200, {"items": [*waiting, answer("started", tag=tag)]})
    assert counted == []
    live = desk.rows(
        "SELECT task_id::text, device_id IS NOT NULL FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
        " AND state NOT IN ('stopped', 'failed')",
        [entry[0] for entry in linked],
    )
    assert live == [(task, True)]
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(len(linked),)]


def test_told_conflicts_and_held_task_rows_ahead_take_no_place_of_the_bound(checkpoints: Checkpoints) -> None:
    """Gap of Review 1 at 3c4e9bf (ADR-2431 decision 7): `_conflict` starts nothing for a notice whose conflict a
    session of the task was told of (the notice is dropped and answered `told`) nor for a task whose row another
    transaction holds (`_task_free`, answered `waits`), so `_startable` refuses both before the report's locks.
    `REFUSED_AHEAD` such tasks, at least `STARTS_PER_REPORT`, ahead of a startable one take no place of the bound: the
    startable task starts in the same report, the others start nothing, and the probe of the held rows never waits for
    them."""
    assert REFUSED_AHEAD >= hub_watch.STARTS_PER_REPORT
    desk = checkpoints.outbox.desk
    checkpoints_wg[0] = str(desk.wg)
    # the new session lands on the reporting device
    desk.offline(desk.scene.other_device)
    key = context.pr_link_key(WK)
    linked = []
    for number in range(700, 701 + REFUSED_AHEAD):
        task, session = checkpoints.outbox.session()
        tag = context.pr_link_tag(key, "example-org/example-repo", number)
        assert device_link(checkpoints, session, tag=tag, sealed=sealed(task, f"device:{session}", tag=tag))[0] == 200
        linked.append((task, session, tag))
    told, held_rows, (task, _session, tag) = linked[:3], linked[3:-1], linked[-1]
    # a live session of each of the first tasks was told of the conflict, then the session ended
    for _task, live, entry_tag in told:
        told_item = item(tag=entry_tag, told_session_id=live)
        assert report(checkpoints, told_item) == (200, {"items": [answer("told", tag=entry_tag)]})
    for entry in linked:
        state(checkpoints, entry[1], "stopped")
    items = [item(tag=entry[2], notice=NOTICE) for entry in linked]
    expected = [
        *(answer("told", tag=entry[2]) for entry in told),
        *(answer("waits", tag=entry[2]) for entry in held_rows),
        answer("started", tag=tag),
    ]
    # another transaction holds the rows of the next tasks `FOR UPDATE` (a write of a task's rank) while the report runs
    lock = "SELECT 1 FROM hub.task WHERE id = ANY(%s::uuid[]) FOR UPDATE"
    assert _beside(checkpoints, lock, ([entry[0] for entry in held_rows],), *items) == (
        True,
        (200, {"items": expected}),
    )
    counted = desk.rows(
        "SELECT task_id::text, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
        " GROUP BY task_id",
        [entry[0] for entry in linked],
    )
    assert sorted(counted) == sorted([(entry[0], 1) for entry in linked[:-1]] + [(task, 2)])
    # the told notices are dropped, the held tasks' notices are not kept (the device reports them again), and the
    # started task's notice waits for its new session
    assert desk.rows("SELECT tag FROM hub.pr_link_notice") == [(tag,)]


def test_a_resting_session_gets_a_new_session_for_its_conflict(checkpoints: Checkpoints) -> None:
    """Addendum of 2026-12-14 to ADR-076: the task's idle main session failed `agent_exited` after a device restart, so
    the task waits `idle`; a conflict of its pull request starts the task's next main session for the notice, so the
    wake-up the task waits for is not lost."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    desk.transition(session, "idle")
    desk.transition(session, "suspended", "device_restart")
    desk.transition(session, "failed", "agent_exited")
    assert desk.task(task)["state"] == "idle"
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(2,)]


def test_a_stop_sent_to_a_resting_session_makes_its_conflict_wait(checkpoints: Checkpoints) -> None:
    """Addendum of 2026-12-14 to ADR-076: a person's stop of a session that already rests moves nothing and the task
    stays `idle`, but its audit row `session.control` reads as a person's stop (`failover.held`), so a conflict of the
    pull request waits for a person instead of starting the task's next main session."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    desk.transition(session, "idle")
    desk.transition(session, "suspended", "device_restart")
    desk.transition(session, "failed", "agent_exited")
    checkpoints.outbox.hub.clock.advance(1)
    response = checkpoints.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert desk.task(task)["state"] == "idle"
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert desk.rows("SELECT conflict_key FROM hub.pr_link_notice") == [(KEY,)]


def test_a_session_the_closing_of_its_task_ended_is_not_started_again(checkpoints: Checkpoints) -> None:
    """Defect 3 of review 1 round 5: a person closed the task (its session ended `stopped`) and reopened it later
    without a session (a change of its status, ADR-108); a conflict waits for the person instead of starting one."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    task, session = scene(checkpoints)
    closed = scene_.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    state(checkpoints, session, "stopped")
    reopened = scene_.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "todo"})  # without a session
    assert reopened.status_code == 200, reopened.text
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", task) != [("closed",)]
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert desk.rows("SELECT conflict_key FROM hub.pr_link_notice") == [(KEY,)]


def test_a_session_a_person_stopped_is_not_started_again(checkpoints: Checkpoints) -> None:
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    task, session = scene(checkpoints)
    response = scene_.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    state(checkpoints, session, "stopped")
    assert report(checkpoints, item(key=NEWER, notice=NOTICE)) == (200, {"items": [answer("waits")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    # the notice waits for the next session of the task
    assert desk.rows("SELECT conflict_key FROM hub.pr_link_notice") == [(NEWER,)]


def test_a_full_page_of_sealed_notices_is_taken(checkpoints: Checkpoints) -> None:
    """Defect 1 of review 1 round 6: a sealed notice is always 21883 characters, so a page of 100 items with notices is
    about 2.2 MB - more than the default body limit of 1 MiB; the route takes the event batch limit."""
    checkpoints_wg[0] = str(checkpoints.outbox.desk.wg)
    sealed_text = "N" * 21883
    items = [item(tag=f"{index:042d}A", notice=sealed_text) for index in range(100)]
    status, body = report(checkpoints, *items)
    assert status == 200, body
    assert [entry["found"] for entry in body["items"]] == [False] * 100  # none of them is a link of the device


def test_reports_the_hub_does_not_take_and_repeats(checkpoints: Checkpoints) -> None:
    """A workgroup the device does not serve is not found; a told conflict told again changes nothing and audits
    nothing; a workgroup without links lists none."""
    checkpoints_wg[0] = str(checkpoints.outbox.desk.wg)
    assert links(checkpoints) == []
    desk = checkpoints.outbox.desk
    _task, session = scene(checkpoints)
    foreign = {**item(), "wg_id": "01930033-0000-7000-8000-0000000000ff"}
    assert report(checkpoints, foreign)[1]["items"][0]["found"] is False
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    told_at = links(checkpoints)[0]["watch"]["told_at"]
    assert report(checkpoints, item(told_session_id=session)) == (200, {"items": [answer("told")]})
    assert links(checkpoints)[0]["watch"]["told_at"] == told_at
    events = [row[3]["event"] for row in audit_rows(desk, "pr.conflict")]
    assert events == ["detected", "told"]


def test_a_start_is_decided_again_under_the_task_lock(checkpoints: Checkpoints) -> None:
    """The start for a notice reads the task's newest main session again under the task's lock: a session that
    lives again, a newer one or a closed task starts nothing (a report that raced with a follow-up)."""
    from uuid import UUID  # noqa: PLC0415

    from agent_hub.contexts import watch  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    hub = desk.hub

    def wake(session_id: str) -> str:
        with hub.pool.connection() as connection, connection.transaction():
            return watch._wake(
                connection, UUID(task), UUID(session_id), now=hub.clock(), online_seconds=60, effects=Effects()
            )

    assert wake(session) == "waits"  # the session lives (it works again)
    failed(checkpoints, session, "guest_unreachable")
    assert wake("01930033-0000-7000-8000-0000000000ee") == "waits"  # a report of a session that is not the newest
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert wake(session) == "waits"  # the task was closed meanwhile
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]


def test_a_start_keeps_the_lock_order_and_the_order_of_a_follow_up(checkpoints: Checkpoints) -> None:
    """Defect 1 of review 1 round 9: the report takes the prompt lock of a task it may start a session for before any
    other lock (the lock order of `tasks.service.add_prompt`), and the new session comes at least one tick after the
    task's newest main session - also when the clock was read before the locks."""
    from datetime import timedelta  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415
    from uuid import UUID  # noqa: PLC0415

    from agent_hub.contexts import watch  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    failed(checkpoints, session, "guest_unreachable")
    created = desk.rows("SELECT created_at FROM hub.session WHERE id = %s", session)[0][0]
    view = SimpleNamespace(reads_wg=lambda _wg: True)
    entry = watch.Item(checkpoints_wg[0], 1, TAG, "conflict", KEY, None, NOTICE)
    with desk.hub.pool.connection() as connection, connection.transaction():
        answer = watch.report(
            connection,
            cast(Any, view),
            UUID(str(checkpoints.outbox.device.id)),
            [entry],
            now=created - timedelta(seconds=5),
            online_seconds=60,
            effects=Effects(),
        )
        held = connection.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid::bigint = %s"
            " AND pid = pg_backend_pid()",
            (PROMPT_LOCK,),
        ).fetchone()
    assert answer["items"][0]["wake"] == "started"
    assert held == (1,)
    started = desk.rows("SELECT created_at FROM hub.session WHERE task_id = %s AND id <> %s", task, session)
    assert started[0][0] > created


def test_the_report_takes_the_prompt_and_audit_locks_before_any_row(checkpoints: Checkpoints) -> None:
    """Defect 2 of review 1 round 10 (and the test gap of defect 1): while another writer holds the audit lock, the
    report already holds the prompt lock of the task it may start a session for and holds no row yet - neither the
    link's watch row nor the task row - so it never waits for the audit lock with a row a writer that audits first
    needs (no deadlock)."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415
    from uuid import UUID  # noqa: PLC0415

    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415
    from agent_hub.contexts import watch  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    assert report(checkpoints, item("checking")) == (200, {"items": [answer()]})  # the link's watch row exists
    failed(checkpoints, session, "guest_unreachable")
    view = SimpleNamespace(reads_wg=lambda _wg: True)
    entry = watch.Item(checkpoints_wg[0], 1, TAG, "conflict", KEY, None, NOTICE)
    found: dict[str, Any] = {}

    def run() -> None:
        try:
            with desk.hub.pool.connection() as connection, connection.transaction():
                found["answer"] = watch.report(
                    connection,
                    cast(Any, view),
                    UUID(str(checkpoints.outbox.device.id)),
                    [entry],
                    now=desk.hub.clock(),
                    online_seconds=60,
                    effects=Effects(),
                )
        except Exception as error:  # reported by the assertion below
            found["error"] = error

    pool = desk.hub.pool
    with pool.connection() as blocker, pool.connection() as probe, blocker.transaction():
        kept = probe.autocommit
        probe.autocommit = True
        blocker.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        worker = threading.Thread(target=run)
        worker.start()
        waiting = 0
        for _ in range(100):
            waiting = cast(
                tuple[int],
                probe.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s" + HERE,
                    (AUDIT_LOCK,),
                ).fetchone(),
            )[0]
            if waiting:
                break
            time.sleep(0.05)
        assert waiting == 1  # the report waits for the audit lock
        prompt = probe.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND classid::bigint = %s" + HERE,
            (PROMPT_LOCK,),
        ).fetchone()
        assert prompt == (1,)  # ... with the task's prompt lock taken first
        with probe.transaction():
            probe.execute(
                "SELECT 1 FROM hub.pr_link_watch WHERE wg_id = %s AND epoch = 1 AND tag = %s FOR UPDATE NOWAIT",
                (checkpoints_wg[0], TAG),
            )
            probe.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE NOWAIT", (task,))
        probe.autocommit = kept
    worker.join(10)  # the blocker's transaction ended with the block: the audit lock went, the report went on
    assert "error" not in found, found
    assert found["answer"]["items"][0]["wake"] == "started"


def test_a_writer_that_locks_the_link_first_never_deadlocks_with_the_report(checkpoints: Checkpoints) -> None:
    """Defect 1 of review 1 round 11: `link_pr` and `pr unlink` lock the link's row and then take the audit lock. The
    report takes its key share of the link's row before the audit lock, so it waits for such a writer instead of
    holding the audit lock that writer needs while it waits for the row (the foreign key of its insert)."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415
    from uuid import UUID  # noqa: PLC0415

    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415
    from agent_hub.contexts import watch  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    _task, _session = scene(checkpoints)  # a link without a watch row: the report inserts one
    view = SimpleNamespace(reads_wg=lambda _wg: True)
    entry = watch.Item(checkpoints_wg[0], 1, TAG, "conflict", KEY, None, NOTICE)
    found: dict[str, Any] = {}

    def run() -> None:
        try:
            with desk.hub.pool.connection() as connection, connection.transaction():
                found["answer"] = watch.report(
                    connection,
                    cast(Any, view),
                    UUID(str(checkpoints.outbox.device.id)),
                    [entry],
                    now=desk.hub.clock(),
                    online_seconds=60,
                    effects=Effects(),
                )
        except Exception as error:  # reported by the assertion below
            found["error"] = error

    pool = desk.hub.pool
    with pool.connection() as blocker, pool.connection() as probe, blocker.transaction():
        kept = probe.autocommit
        probe.autocommit = True
        blocker.execute(
            "SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND epoch = 1 AND tag = %s FOR UPDATE", (checkpoints_wg[0], TAG)
        )
        worker = threading.Thread(target=run)
        worker.start()
        waiting = 0
        for _ in range(100):
            waiting = cast(tuple[int], probe.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone())[0]
            if waiting:
                break
            time.sleep(0.05)
        assert waiting  # the report waits for the link's row ...
        probe.autocommit = kept
        blocker.execute("SET LOCAL lock_timeout = '5s'")
        blocker.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # ... and does not hold the audit lock
    worker.join(10)
    assert "error" not in found, found
    assert found["answer"]["items"][0]["wake"] == "live"


def _beside(checkpoints: Checkpoints, lock: str, args: tuple[Any, ...], *items: dict[str, Any]) -> tuple[bool, Any]:
    """Run a report while another transaction holds `lock`: whether it finished without waiting for that lock, and its
    answer (the other transaction ends before the answer is read)."""
    import threading  # noqa: PLC0415

    found: dict[str, Any] = {}

    def run() -> None:
        found["answer"] = report(checkpoints, *items)

    with checkpoints.outbox.desk.hub.pool.connection() as blocker:
        with blocker.transaction():
            blocker.execute(lock, args)
            worker = threading.Thread(target=run)
            worker.start()
            worker.join(5)
            finished = not worker.is_alive()
        worker.join(10)
    return finished, found.get("answer")


def test_a_report_without_a_conflict_takes_the_links_before_any_watch_row(checkpoints: Checkpoints) -> None:
    """Defect 1 of review 1 round 12: also a report without a conflict takes its key shares of the links' rows first -
    while a writer holds a link's row (`pr unlink`, `link_pr`), the report holds no watch row of another link (which
    that writer's other half may need after its audit)."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    other = sealed(task, f"device:{session}", tag=OTHER)
    assert device_link(checkpoints, session, sealed=other, tag=OTHER)[0] == 200
    assert report(checkpoints, item("checking")) == (200, {"items": [answer()]})  # the first link's watch row exists
    found: dict[str, Any] = {}

    def run() -> None:
        found["answer"] = report(checkpoints, item("clean"), item("checking", tag=OTHER))

    pool = desk.hub.pool
    with pool.connection() as blocker, pool.connection() as probe, blocker.transaction():
        kept = probe.autocommit
        probe.autocommit = True
        blocker.execute(
            "SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND epoch = 1 AND tag = %s FOR UPDATE",
            (checkpoints_wg[0], OTHER),
        )
        worker = threading.Thread(target=run)
        worker.start()
        waiting = 0
        for _ in range(100):
            waiting = cast(tuple[int], probe.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone())[0]
            if waiting:
                break
            time.sleep(0.05)
        assert waiting  # the report waits for the other link's row ...
        with probe.transaction():  # ... and holds no watch row
            probe.execute(
                "SELECT 1 FROM hub.pr_link_watch WHERE wg_id = %s AND epoch = 1 AND tag = %s FOR UPDATE NOWAIT",
                (checkpoints_wg[0], TAG),
            )
        probe.autocommit = kept
    worker.join(10)
    assert found["answer"] == (200, {"items": [answer(), answer(tag=OTHER)]})


def test_a_task_row_another_writer_holds_is_never_waited_for(checkpoints: Checkpoints) -> None:
    """Defect 2 of review 1 round 12: a session's transition and `pr-outcomes` lock the task row first and audit
    afterwards; the report holds the audit lock by the time it needs the task row, so it never waits for it - the
    notice waits for the next report: no notice kept while the row is held `FOR UPDATE` (a delete), no start while a
    writer holds it (`taskstate.ROW_LOCK`). A foreign key's share (an insert that names the task) and a writer's lock do
    not conflict, so neither holds the other back: a start goes on beside a share."""
    from agent_hub.sessions.taskstate import ROW_LOCK  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    held = "SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE"
    assert _beside(checkpoints, held, (task,), item(notice=NOTICE)) == (True, (200, {"items": [answer("waits")]}))
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    # a link the report names twice is taken item by item (`watch._one`), outside the batch's one probe of the notices'
    # task rows (`watch._kept_notices`): each item probes the row itself, and neither waits for it nor keeps the notice
    assert _beside(checkpoints, held, (task,), item(notice=NOTICE), item(notice=NOTICE)) == (
        True,
        (200, {"items": [answer("waits"), answer("waits")]}),
    )
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    failed(checkpoints, session, "guest_unreachable")
    writer = f"SELECT 1 FROM hub.task WHERE id = %s {ROW_LOCK}"
    assert _beside(checkpoints, writer, (task,), item(key=NEWER, notice=NOTICE)) == (
        True,
        (200, {"items": [answer("waits")]}),
    )
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    shared = "SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE"
    assert _beside(checkpoints, shared, (task,), item(key=NEWER, notice=NOTICE)) == (
        True,
        (200, {"items": [answer("started")]}),
    )


def test_a_session_that_ended_after_the_locks_waits_for_the_next_report(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1 of review 1 round 10: the report starts a session only for a task whose prompt lock it took before any
    other lock; a newest main session that ended after that (the device's failing transition arrives at the same time)
    gets no start in this report - it waits for the next one, which locks it first."""
    import dataclasses  # noqa: PLC0415

    from agent_hub.contexts import watch  # noqa: PLC0415

    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    failed(checkpoints, session, "guest_unreachable")
    # the scope `_lock` reads first (`_scope_of` of its one read of the links) still sees the session live
    real = watch._scope_of
    calls: list[int] = []

    def live_at_the_locks(*args: Any) -> Any:
        scope = real(*args)
        calls.append(1)
        return dataclasses.replace(scope, session_state="working") if len(calls) == 1 and scope else scope

    monkeypatch.setattr(watch, "_scope_of", live_at_the_locks)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("waits")]})
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task) == [(1,)]
    monkeypatch.setattr(watch, "_scope_of", real)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})


def test_pending_data_changes_nothing_and_ended_pull_requests_settle(checkpoints: Checkpoints) -> None:
    """Conformity 4 and defect 5 of review 1, defect 1 of round 8: `checking` keeps a stored conflict, its start and
    its notice; a notice is handed out while the link is in a conflict - also a newer one (the device then takes only
    the person sealed into it) - and not once the conflict is resolved; `merged`/`closed` drop the notice, and a merged
    pull request is no longer assigned; a session told of a newer conflict ends an older waiting notice."""
    desk = checkpoints.outbox.desk
    _task, _session = scene(checkpoints)
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("live")]})
    since = links(checkpoints)[0]["watch"]["conflict_since"]
    assert report(checkpoints, item("checking")) == (200, {"items": [answer()]})
    kept = links(checkpoints)[0]["watch"]
    assert (kept["state"], kept["conflict_since"]) == ("conflict", since)
    assert [entry["conflict_key"] for entry in watched(checkpoints)["notices"]] == [KEY]
    # a newer conflict without a notice of its own: the old notice is still handed out (for its person), a told
    # session ends it
    assert report(checkpoints, item(key=NEWER)) == (200, {"items": [answer()]})
    assert [entry["conflict_key"] for entry in watched(checkpoints)["notices"]] == [KEY]
    assert desk.rows("SELECT conflict_key FROM hub.pr_link_notice") == [(KEY,)]
    assert report(checkpoints, item(key=NEWER, told_session_id=_session)) == (200, {"items": [answer("told")]})
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    # ended: the notice goes; closed stays assigned (it may be reopened), merged does not
    assert report(checkpoints, item(key=KEY, notice=NOTICE)) == (200, {"items": [answer("live")]})
    assert report(checkpoints, item("closed")) == (200, {"items": [answer()]})
    assert desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]
    assert [entry["state"] for entry in watched(checkpoints)["items"]] == ["closed"]
    assert report(checkpoints, item("merged")) == (200, {"items": [answer()]})
    assert watched(checkpoints)["items"] == []
    assert links(checkpoints)[0]["watch"]["state"] == "merged"


def test_malformed_reports_are_refused(checkpoints: Checkpoints) -> None:
    _task, session = scene(checkpoints)
    cases = [
        (item(key=None), "/items/0/conflict_key"),
        (item("clean", conflict_key=KEY), "/items/0/conflict_key"),
        (item("clean", notice=NOTICE), "/items/0/state"),
        (item("clean", told_session_id=session), "/items/0/state"),
    ]
    for body, pointer in cases:
        found = report(checkpoints, body, extensions=NOT_CONTRACT)
        assert found == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}}), body


def test_a_report_stores_its_links_without_a_statement_per_link(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 (`watch._batch`): a report reads the scopes and stores the watch rows of its links in one statement each
    for all of them - here the statements of the item-by-item way (`_LINK`, `_UPSERT`) would fail -, with the states,
    conflict starts and dropped notices the item-by-item way stores; a link the report names twice still goes item by
    item, each item seeing the one before."""
    desk = checkpoints.outbox.desk
    task, session = scene(checkpoints)
    assert device_link(checkpoints, session, sealed=sealed(task, f"device:{session}", tag=OTHER), tag=OTHER)[0] == 200
    assert report(checkpoints, item(tag=OTHER, notice=NOTICE)) == (200, {"items": [answer("live", tag=OTHER)]})
    with monkeypatch.context() as patched:
        patched.setattr(hub_watch, "_LINK", "SELECT 1 / 0")
        patched.setattr(hub_watch, "_UPSERT", "SELECT 1 / 0")
        status, body = report(checkpoints, item(), item("clean", tag=OTHER))
    assert (status, body) == (200, {"items": [answer(), answer(tag=OTHER)]})
    rows = desk.rows("SELECT tag, state, conflict_key, conflict_since IS NOT NULL FROM hub.pr_link_watch ORDER BY tag")
    assert sorted(tuple(row) for row in rows) == sorted([(TAG, "conflict", KEY, True), (OTHER, "clean", None, False)])
    assert desk.rows("SELECT 1 FROM hub.pr_link_notice") == []  # `clean` dropped the waiting notice
    # the same link twice: item by item, the second sees the first's conflict and keeps its start
    [(since,)] = desk.rows("SELECT conflict_since FROM hub.pr_link_watch WHERE tag = %s", TAG)
    assert report(checkpoints, item(), item(key=NEWER)) == (200, {"items": [answer(), answer()]})
    assert desk.rows("SELECT conflict_key, conflict_since FROM hub.pr_link_watch WHERE tag = %s", TAG) == [
        (NEWER, since)
    ]


def test_a_link_named_twice_goes_item_by_item_also_checking_and_unwatched(checkpoints: Checkpoints) -> None:
    """The item-by-item way of a link the report names twice (`watch._one`): `checking` of a stored state renews only
    `polled_at` and the reason (`_watch`, `_polled`), and a link of a workgroup the device does not read is not found
    either time (`_watched`)."""
    desk = checkpoints.outbox.desk
    scene(checkpoints)
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    [(polled,)] = desk.rows("SELECT polled_at FROM hub.pr_link_watch WHERE tag = %s", TAG)
    checking = item("checking", reason="pending")
    assert report(checkpoints, checking, checking) == (200, {"items": [answer(), answer()]})
    [(state, reason, renewed)] = desk.rows("SELECT state, reason, polled_at FROM hub.pr_link_watch WHERE tag = %s", TAG)
    assert (state, reason) == ("clean", "pending")
    assert renewed > polled
    elsewhere = {**item("clean"), "wg_id": str(checkpoints.scene.org)}  # no workgroup the device reads
    unread = {"wg_id": elsewhere["wg_id"], "epoch": 1, "tag": TAG, "found": False}
    assert report(checkpoints, elsewhere, elsewhere) == (200, {"items": [unread, unread]})
