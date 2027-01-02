"""U-HUB-openpulls-conflict (ADR-1517 section 14): the guard's notice of a conflict that stands still.

A conflict has a prompt of its own, auto-fix's order (ADR-1088) or the conflict watch's notice (ADR-608). The guard
orders none beside it, tells the conflict again an hour after it while the session rests and the head does not move,
whatever the base does, and one notice names every pull request of the task that is due. A task that also has a conflict
outside the core repositories hears of both kinds in one prompt, the conflict watch's.

Red before: the guard told the conflict ten minutes after the turn of its order ended, and every conflicting pull
request of a task woke the session on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import chain
from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.ids import uuid7
from agent_hub.notices import pull
from agent_hub.openpulls import jobs, store, wakes
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NEXT_HEAD,
    NUMBER,
    REPO,
    _delivered,
    _notices,
    _now,
    _post,
    _pull,
    _session,
    _steps,
    _sweep,
)
from tests.platform.hub.openpulls.test_wakes import (
    AGAIN,
    APP,
    Scene,
    _base_moved,
    _head,
    _idle,
    _kinds,
    _moved,
    _opened_by,
    _shown,
)
from tests.platform.hub.operations.support import Ops

MINUTE = timedelta(minutes=1)
KEY = "B" * 42 + "Q"
CORE, OUTSIDE = "T" * 42 + "Q", "S" * 42 + "Q"
"""The tags of the link of the scene's pull request and of one outside the core repositories (`_watched`)."""


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """Every test starts the sweep at the first pull request (the position is the process's own)."""
    jobs._after[0] = store.FIRST
    jobs.LEFT.clear()


def _other(ops: Ops, scene: Scene, name: str) -> Scene:
    """Another own pull request of the scene's task, in a repository of its own, in conflict as well."""
    repo = _opened_by(ops, _pull(ops, scene.task, role=None, name=name), APP)
    other = Scene(scene.task, scene.session, repo, scene.ended)
    _head(ops, other, "created", scene.ended - timedelta(hours=1))
    _shown(ops, other, "conflict")
    return other


def _ordered(ops: Ops, scene: Scene, state: str, at: datetime, *, cleared: bool = False) -> None:
    """Auto-fix's order of the conflict at the head, ordered at `at` and taken then when `state` says so."""
    ops.desk.execute(
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, text, ordered_at,"
        " taken_at, cleared_at) SELECT %s, p.id, p.org_id, %s, p.head_sha, %s, 'develop', %s, 'Fix it', %s,"
        " CASE WHEN %s THEN %s::timestamptz END, CASE WHEN %s THEN %s::timestamptz END"
        " FROM hub.core_pull p WHERE p.repo_id = %s",
        str(uuid7()),
        scene.task,
        "a" * 40,
        state,
        at,
        state == "taken",
        at,
        cleared,
        at,
        scene.repo,
    )


def _watched(ops: Ops, scene: Scene, at: datetime, *, told: bool, tag: str = CORE) -> None:
    """The conflict watch's row of the pull request: in conflict since `at`, told to the scene's session then or not.
    The one of the tag `OUTSIDE` is in no core repository, so the hub knows no name of it."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed)"
        " VALUES (%s, 1, %s, %s, %s, %s, repeat('A', 379))",
        ops.scene.wg,
        tag,
        scene.task,
        scene.session,
        at,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since,"
        " conflict_at, told_key, told_at, told_session_id, told_head, repo_id, number)"
        " VALUES (%s, 1, %s, 'conflict', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        ops.scene.wg,
        tag,
        KEY,
        at,
        at,
        at,
        at,
        KEY if told else None,
        at if told else None,
        scene.session if told else None,
        HEAD if told and tag != OUTSIDE else None,
        None if tag == OUTSIDE else scene.repo,
        None if tag == OUTSIDE else NUMBER,
    )


def _clock(ops: Ops, at: datetime) -> None:
    """The hub's clock stands at `at`, for what the device asks and reports."""
    ops.hub.clock.advance((at - _now(ops)).total_seconds())


def _reminds(ops: Ops) -> dict[str, str]:
    """Tag -> `remind` of the device's assignment: the conflicts the conflict watch's next prompt names."""
    answer = ops.fleet.client(ops.device).get("/v1/device/pr-watch", extensions=NOT_CONTRACT)
    assert answer.status_code == 200, answer.text
    return {entry["tag"]: entry["remind"] for entry in answer.json()["items"] if "remind" in entry}


def _taken(ops: Ops, scene: Scene, due: dict[str, str], *, head: str | None = None) -> None:
    """The device reports that the scene's session took the prompt that names the conflicts `due`; with `head` it names
    the head of the core pull request it told."""
    items = [
        {
            "wg_id": str(ops.scene.wg),
            "epoch": 1,
            "tag": tag,
            "state": "conflict",
            "conflict_key": KEY,
            "told_session_id": scene.session,
            "reminded": named,
            **({"pull": {"repo": REPO, "number": NUMBER, "head_sha": head}} if head and tag == CORE else {}),
        }
        for tag, named in due.items()
    ]
    answer = ops.fleet.client(ops.device).post("/v1/device/pr-watch", json={"items": items}, extensions=NOT_CONTRACT)
    assert answer.status_code == 200, answer.text


def test_a_task_with_conflicts_of_both_kinds_gets_one_reminder_for_all(ops: Ops) -> None:
    """A conflict in a core repository and one outside, told at the same time: the watch's prompt names both an hour
    later, the guard leaves its own notice out and counts that prompt as one. So the task hears once an hour, and the
    conflict of the core repository ends at the guard's limit. Red before: both reminded on a clock of their own."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    for tag in (CORE, OUTSIDE):
        _watched(ops, scene, scene.ended, told=True, tag=tag)
    at = scene.ended + store.REPEAT_AFTER
    for times in range(1, wakes.MAX_WAKES + 1):
        assert _sweep(ops, at) == {"left": 1}
        _clock(ops, at)
        due = _reminds(ops)
        assert set(due) == {CORE, OUTSIDE}
        _taken(ops, scene, due)
        _taken(ops, scene, due)  # the same report again counts nothing
        assert _kinds(ops, scene) == [("notice", "conflict")] * times
        assert _steps(ops, scene.task).count("notice") == times
        assert _notices(ops) == []  # the session has it: nothing is left to hand over
        assert _reminds(ops) == {}
        assert "notice" not in _sweep(ops, at + 59 * MINUTE)
        assert _kinds(ops, scene) == [("notice", "conflict")] * times
        at += store.REPEAT_AFTER
    _clock(ops, at)
    assert _reminds(ops) == {}
    assert "notice" not in _sweep(ops, at + LATER)
    assert _kinds(ops, scene)[-1][0] == "limit"


@pytest.mark.parametrize("head", [HEAD, None], ids=["named", "an older runner"])
def test_a_reminder_of_the_head_before_counts_for_none_of_the_new_one(ops: Ops, head: str | None) -> None:
    """The session took the reminder, then pushed, and then the report of the reminder arrives: it is no notice of the
    new head, whose conflict nobody was told of, so the guard's first one follows once the task's hour is over. The head
    counts that the report names, else the one the conflict was told of. Red before: the report was stored as the
    notice of the new head."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    for tag in (CORE, OUTSIDE):
        _watched(ops, scene, scene.ended, told=True, tag=tag)
    at = scene.ended + store.REPEAT_AFTER
    _clock(ops, at)
    due = _reminds(ops)
    assert set(due) == {CORE, OUTSIDE}
    _moved(ops, scene, "conflict")
    _taken(ops, scene, due, head=head)
    assert _kinds(ops, scene) == []
    assert ops.desk.rows("SELECT told_head FROM hub.pr_link_watch WHERE tag = %s", CORE) == [(HEAD,)]
    assert _sweep(ops, at + store.REPEAT_AFTER) == {"notice": 1}
    assert ops.desk.rows("SELECT head_sha FROM hub.core_pull_order") == [(NEXT_HEAD,)]


def test_what_the_watch_told_of_an_earlier_head_holds_no_notice_back(ops: Ops) -> None:
    """Until the device reports again, the watch row says told of the head before the push: the guard gives the new one
    the ten minutes of every conflict nobody was told of, not the hour of a told one."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    _watched(ops, scene, scene.ended, told=True)
    _moved(ops, scene, "conflict")
    assert _sweep(ops, scene.ended + 9 * MINUTE) == {"left": 1}
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}


def test_a_notice_handed_late_is_repeated_an_hour_after_its_hand_over(ops: Ops) -> None:
    """The device took the notice forty minutes after its order: the hour of the next one counts from then. Red before:
    it counted from the order, so the session was told again after twenty minutes."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    handed = at + 40 * MINUTE
    _clock(ops, handed)
    _delivered(ops, scene.session, handed)
    for later in (at + AGAIN, handed + 59 * MINUTE):
        assert "notice" not in _sweep(ops, later)
    assert _sweep(ops, handed + store.REPEAT_AFTER) == {"notice": 1}


def test_the_limit_of_a_listing_never_splits_the_conflicts_of_a_task(ops: Ops) -> None:
    """Two tasks, one with three conflicts: a listing of fewer notices than orders names whole notices, the same ones a
    longer one names first. Red before: the limit counted orders, so a notice named some of its task's conflicts and the
    next listing gave the session a second prompt with the rest."""
    scene, single = _idle(ops), _idle(ops, name="invented-org/invented-single")
    for one in (scene, single):
        _shown(ops, one, "conflict")
    for word in ("second", "third"):
        _other(ops, scene, f"invented-org/invented-{word}")
    at = max(scene.ended, single.ended) + LATER
    _sweep(ops, at)
    hub = ops.hub.app.state.hub

    def listed(limit: int) -> list[dict[str, Any]]:
        with ops.hub.pool.connection() as connection:
            return pull.listed(connection, UUID(str(ops.device.id)), limit, hub.config.features, at)

    every = listed(50)
    assert sorted(len(notice["covers"]) for notice in every) == [1, 3]
    assert [listed(limit) for limit in (1, 2, 3)] == [every[:1], every, every]


def test_the_guard_tells_its_conflict_when_the_watch_does_not(ops: Ops) -> None:
    """It waits ten minutes longer than the watch's reminder is due, for a device that hands none. Its notice then
    holds that reminder back for an hour from its hand-over."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    for tag in (CORE, OUTSIDE):
        _watched(ops, scene, scene.ended, told=True, tag=tag)
    due = scene.ended + store.REPEAT_AFTER
    assert _sweep(ops, due + 9 * MINUTE) == {"left": 1}
    at = due + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _clock(ops, at)
    assert _reminds(ops) == {}
    _delivered(ops, scene.session, at)
    _clock(ops, at + 59 * MINUTE)
    assert _reminds(ops) == {}
    _clock(ops, at + store.REPEAT_AFTER)
    assert set(_reminds(ops)) == {CORE, OUTSIDE}


@pytest.mark.parametrize("by", ["order", "watch"])
def test_a_told_conflict_is_told_again_after_an_hour_whatever_the_base_does(ops: Ops, by: str) -> None:
    """The conflict's own prompt is the first notice. The guard orders none beside it, a push to the base neither
    brings one nor moves the time, and an hour after that prompt the resting session is told once."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    told = scene.ended
    if by == "order":
        _ordered(ops, scene, "taken", told)
    else:
        _watched(ops, scene, told, told=True)
    for minutes in (11, 25, 40, 59):
        _base_moved(ops, scene)
        _shown(ops, scene, "conflict")
        assert _sweep(ops, told + minutes * MINUTE) == {"left": 1}, minutes
    assert _kinds(ops, scene) == []
    at = told + store.REPEAT_AFTER + MINUTE
    assert _sweep(ops, at) == {"notice": 1}
    assert pull.NEXT["conflict"] in _delivered(ops, scene.session, at)["text"]
    assert _sweep(ops, at + LATER) == {"told": 1}
    assert _sweep(ops, at + AGAIN) == {"notice": 1}


def test_a_session_that_works_is_not_told_again(ops: Ops) -> None:
    """Work that progresses is not disturbed, however old the conflict's prompt is; the end of the turn starts the ten
    minutes of every notice of the guard."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    _ordered(ops, scene, "taken", scene.ended)
    _session(ops, scene.session, "working", scene.ended + MINUTE)
    assert _sweep(ops, scene.ended + timedelta(hours=3)) == {"left": 1}
    ended = scene.ended + timedelta(hours=3)
    _session(ops, scene.session, "idle", ended)
    assert _sweep(ops, ended + MINUTE) == {"left": 1}
    assert _sweep(ops, ended + LATER) == {"notice": 1}


@pytest.mark.parametrize("state", ["ordered", "handed"])
def test_an_order_nobody_took_yet_holds_the_notice_back_for_an_hour(ops: Ops, state: str) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    _ordered(ops, scene, state, scene.ended)
    assert _sweep(ops, scene.ended + LATER) == {"left": 1}
    assert _sweep(ops, scene.ended + store.REPEAT_AFTER + MINUTE) == {"notice": 1}


def test_a_conflict_nobody_was_told_of_has_ten_minutes_for_its_prompt(ops: Ops) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    seen = scene.ended + timedelta(hours=1)
    _watched(ops, scene, seen, told=False)
    assert _sweep(ops, seen + 9 * MINUTE) == {"left": 1}
    assert _sweep(ops, seen + LATER) == {"notice": 1}


@pytest.mark.parametrize("ended", ["head", "clean"])
def test_the_prompt_of_an_ended_conflict_holds_nothing_back(ops: Ops, ended: str) -> None:
    """An order of an earlier head, or one a clean read cleared, was the prompt of another conflict."""
    scene = _idle(ops)
    _ordered(ops, scene, "taken", scene.ended, cleared=ended == "clean")
    if ended == "head":
        _moved(ops, scene, "conflict")
    else:
        _shown(ops, scene, "conflict")
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}


def test_another_step_does_not_wait_for_the_prompt_of_the_conflict(ops: Ops) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "checks_red")
    _ordered(ops, scene, "taken", scene.ended)
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}


@pytest.mark.parametrize("state", ["ordered", "taken"])
def test_a_notice_no_device_took_is_not_handed_beside_a_later_order(ops: Ops, state: str) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    assert len(_notices(ops)) == 1
    _ordered(ops, scene, state, at + MINUTE)
    assert _notices(ops) == []


def test_one_notice_names_every_conflict_of_the_task(ops: Ops) -> None:
    """Three pull requests of one task stand in conflict: the pass orders all three, the device gets one prompt with
    every one of them, and its one report delivers all. The next prompt comes an hour later, again one."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    others = [_other(ops, scene, f"invented-org/invented-{word}") for word in ("second", "third")]
    at = scene.ended + LATER
    for _hour in range(wakes.MAX_WAKES):
        found = _sweep(ops, at)
        assert (found["notice"], sum(found.values())) == (1, 3)
        [notice] = _notices(ops)
        rows = ops.desk.rows(
            "SELECT id::text FROM hub.core_pull_order WHERE delivered_at IS NULL ORDER BY ordered_at, id"
        )
        assert notice["covers"] == [row[0] for row in rows]
        assert notice["id"] == notice["covers"][0]
        assert notice["prompt_id"] == str(prompt_id(UUID(notice["id"]), UUID(scene.session)))
        for name in (REPO, "invented-org/invented-second", "invented-org/invented-third"):
            assert f"{name}#{NUMBER} (head {HEAD[:12]})" in notice["text"]
        assert notice["text"].endswith(pull.RULE)
        _delivered(ops, scene.session, at)
        assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_order WHERE delivered_at IS NULL") == [(0,)]
        at += AGAIN
    for one in (scene, *others):
        assert _kinds(ops, one) == [("notice", "conflict")] * wakes.MAX_WAKES
    assert _steps(ops, scene.task).count("delivered") == 3 * wakes.MAX_WAKES


def test_the_audit_rows_of_the_others_are_one_append(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pass holds the audit lock while it orders the others, so their rows are written at once (ADR-1191)."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    for word in ("second", "third", "fourth"):
        _other(ops, scene, f"invented-org/invented-{word}")
    appends: list[int] = []

    def counted(connection: Any, rows: Any) -> Any:
        appends.append(len(rows))
        return chain.append_audits(connection, rows)

    monkeypatch.setattr(store, "append_audits", counted)
    _sweep(ops, scene.ended + LATER)
    assert appends == [3]
    assert _steps(ops, scene.task).count("notice") == 4


def test_a_conflict_due_soon_after_the_notice_of_others_waits_for_the_next_one(ops: Ops) -> None:
    """A conflict told by its own order half an hour after the others: due half an hour after their notice, it waits
    until they are due again, and one prompt names both."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    other = _other(ops, scene, "invented-org/invented-second")
    at = scene.ended + LATER
    _ordered(ops, other, "taken", at - timedelta(minutes=30))
    assert _sweep(ops, at) == {"notice": 1, "left": 1}
    _delivered(ops, scene.session, at)
    assert _kinds(ops, other) == []
    assert _sweep(ops, at + timedelta(minutes=40)) == {"told": 1, "left": 1}
    again = at + AGAIN
    found = _sweep(ops, again)
    assert found["notice"] >= 1
    assert [len(notice["covers"]) for notice in _notices(ops)] == [2]


def test_a_conflict_the_watch_sees_after_the_notice_takes_nothing_from_it(ops: Ops) -> None:
    """The guard's notice is the conflict's first prompt: a watch that reads the conflict later and told nobody does
    not hide it, so the conflict never waits for two prompts that wait for each other."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _watched(ops, scene, at + MINUTE, told=False)
    assert len(_notices(ops)) == 1


def test_a_conflict_another_pass_decides_or_the_supervision_leads_is_left_out(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The others are read before the audit lock: one whose turn another transaction holds and one the supervision woke
    the task for are left to their own passes."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    taken, led, free = (_other(ops, scene, f"invented-org/invented-{word}") for word in ("taken", "led", "free"))
    asked = store._rule_5

    def rule(connection: Any, pull_: store.Pull, now: datetime) -> store.Step | None:
        if pull_.repo_id == UUID(led.repo):
            return store.Step("left", why="supervision")
        return asked(connection, pull_, now)

    monkeypatch.setattr(store, "_rule_5", rule)
    at = scene.ended + LATER
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert store._turn(connection, UUID(taken.repo), NUMBER)
        _sweep(ops, at)
    [covers] = [notice["covers"] for notice in _notices(ops)]
    assert len(covers) == 2
    assert [len(_kinds(ops, one)) for one in (scene, taken, led, free)] == [1, 0, 0, 1]


def test_a_conflict_told_while_the_pass_waited_for_the_lock_is_not_ordered(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was read before the audit lock is asked again under it: auto-fix's order of another conflict, made while the
    pass waited, leaves that one out of the notice."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    other = _other(ops, scene, "invented-org/invented-second")
    at, waited, orders = scene.ended + LATER, chain.wait_audit_lock, [other]

    def waiting(connection: Any) -> None:
        while orders:
            _ordered(ops, orders.pop(), "taken", at)
        waited(connection)

    monkeypatch.setattr(store, "wait_audit_lock", waiting)
    _sweep(ops, at)
    assert (_kinds(ops, scene), _kinds(ops, other)) == ([("notice", "conflict")], [])
    assert [len(notice["covers"]) for notice in _notices(ops)] == [1]


def test_a_pull_request_with_another_step_or_author_keeps_its_own_notice(ops: Ops) -> None:
    """Only own pull requests whose next step is the conflict share a prompt."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    red = _other(ops, scene, "invented-org/invented-second")
    _shown(ops, red, "checks_red")
    foreign = _other(ops, scene, "invented-org/invented-third")
    _opened_by(ops, foreign.repo, "dev-two")
    assert _sweep(ops, scene.ended + LATER) == {"notice": 3}
    assert sorted(len(notice["covers"]) for notice in _notices(ops)) == [1, 1, 1]


def test_a_report_delivers_only_orders_of_its_session(ops: Ops) -> None:
    """What `covers` names beside the order is delivered only where it is an order of the same session."""
    scene, stranger = _idle(ops), _idle(ops, name="invented-org/invented-second")
    for one in (scene, stranger):
        _shown(ops, one, "conflict")
    assert _sweep(ops, max(scene.ended, stranger.ended) + LATER) == {"notice": 2}
    listed: dict[str, Any] = {notice["session_id"]: notice["id"] for notice in _notices(ops)}
    own, foreign = listed[scene.session], listed[stranger.session]
    assert _post(ops, own, scene.session, covers=[own, foreign]).json() == {"state": "delivered"}
    assert ops.desk.rows("SELECT id::text FROM hub.core_pull_order WHERE delivered_at IS NOT NULL") == [(own,)]


def test_a_new_head_is_a_new_conflict_of_the_guard_too(ops: Ops) -> None:
    """The notice of an earlier head says nothing of the new one, whose own prompt auto-fix or the watch gives."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _delivered(ops, scene.session, at)
    _moved(ops, scene, "conflict")
    _ordered(ops, scene, "taken", at)
    assert ops.desk.rows("SELECT head_sha FROM hub.pr_fix") == [(NEXT_HEAD,)]
    assert _sweep(ops, at + LATER) == {"left": 1}
    assert _sweep(ops, at + store.REPEAT_AFTER + MINUTE) == {"notice": 1}
