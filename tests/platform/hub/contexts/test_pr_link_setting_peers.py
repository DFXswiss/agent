"""U-HUB-contexts (KONZEPT E-105, contracts/changes/PULLS-LINKS-FRAME.md): an auto-merge `off` holds the whole pull
request, so every link of it shows the setting. After the setting of one link the pass it wakes stores that of the
others too - in every workgroup, whatever group they are in, and ended ones, which a pass does not look at by itself and
the walk reaches only later (Review 2 of #5191)."""

from __future__ import annotations

import logging
import threading
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.contexts import linkstates
from agent_hub.contexts.linkstates import LinkStates
from agent_hub.pulls import handoff
from agent_hub.stream import publish
from tests.platform.hub.contexts.support import Checkpoints, error, job_context, link_pass, tied
from tests.platform.hub.contexts.test_pr_involvement import path as involvement
from tests.platform.hub.contexts.test_pr_link_frames import told
from tests.platform.hub.contexts.test_pr_stale_people import BODY, path, tag
from tests.platform.hub.contexts.test_pr_who import ask, at, hidden_workgroup, ops  # noqa: F401
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

NAMED = "example-org/outside"


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """No link another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "SETTINGS", linkstates.Asked())
    monkeypatch.setattr(linkstates, "HOLDING", linkstates.Asked())
    monkeypatch.setattr(linkstates, "LEFT_PULLS", linkstates.Pulls())


@dataclass(frozen=True)
class Scene:
    """`own`: the link whose setting changes. `peers`: another link of its merged pull request in the same workgroup and
    one in another workgroup, each in a group of its own. `first`: an ended link of another pull request, the first one
    of the walk."""

    wg: str
    other_wg: str
    own: str
    peers: dict[str, str]
    first: str


def _link(desk: Any, wg: str, task: str, link: str) -> None:
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, now() - interval '1 hour')",
        *(wg, link, task, new_id(), BODY),
    )


def _name(desk: Any, org: str, wg: str, link: str) -> None:
    """The link named as the one merged pull request outside the core repositories."""
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state, github_at,"
        " read_at) VALUES (%s, 1, %s, %s, %s, 7, 'device', now(), 'merged', now(), now())",
        *(wg, link, org, NAMED),
    )


def _tie(desk: Any, org: str, wg: str, task: str, link: str, *, repo: str, how: str) -> None:
    """The link tied to the core pull request 1 of `repo`: by its involvement row, or by its watch row and its task."""
    row = new_id()
    if how == "involved":
        desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
            *(row, wg, link, task, new_id(), BODY),
        )
    else:
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
            " VALUES (%s, 1, %s, 'clean', now(), now(), %s, 1)",
            *(wg, link, repo),
        )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, 1, %s, %s, 'pushed', 'operation', now())",
        *(row, org, repo, task, row),
    )


def _scene(checkpoints: Checkpoints, ops: Ops, how: str) -> Scene:  # noqa: F811
    desk, scene = checkpoints.outbox.desk, ops.scene
    org, wg, other_wg = str(scene.org), str(scene.wg), hidden_workgroup(ops)
    first, own, peer, far = sorted(tag(number) for number in range(1, 5))
    tasks = {link: scene.new_task() for link in (first, own, peer)}
    for link, task in tasks.items():
        _link(desk, wg, task, link)
    desk.execute(
        "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now() WHERE tag = %s", first
    )
    far_task = scene.new_task(other_wg)
    _link(desk, other_wg, far_task, far)
    peers = {wg: peer, other_wg: far}
    if how == "named":
        for each, link in ((wg, own), *peers.items()):
            _name(desk, org, each, link)
    else:
        repo, _pull = tied(checkpoints, own, state="merged")
        for each, task in ((wg, tasks[peer]), (other_wg, far_task)):
            _tie(desk, org, each, task, peers[each], repo=repo, how=how)
    link_pass(checkpoints)
    assert desk.rows("SELECT DISTINCT state, reason FROM hub.pr_link_state") == [("ended", "merged")]
    order = desk.rows("SELECT tag FROM hub.pr_link_state ORDER BY wg_id, epoch, tag")
    assert order[0][0] == first
    return Scene(wg, other_wg, own, peers, first)


def _put(checkpoints: Checkpoints, link: str, setting: str, epoch: int = 1) -> None:
    target = f"{path(checkpoints)}/{epoch}/{link}/auto-merge"
    status, answer = error(checkpoints.scene.writer.browser.put(target, json={"setting": setting}))
    assert (status, answer["setting"]) == (200, setting)


def _answered(checkpoints: Checkpoints, scene: Scene) -> dict[str, str]:
    """The setting `GET /v1/me/pr-involvement` answers of each of the other links, by workgroup."""
    places = [at(wg, link) for wg, link in scene.peers.items()]
    status, body = ask(checkpoints.scene.writer.browser, *places)
    assert status == 200, body
    return {place["wg_id"]: place["answer"]["link"]["auto_merge"]["setting"] for place in body["places"]}


@pytest.mark.parametrize("how", ["involved", "watched", "named"])
def test_every_ended_link_of_the_pull_request_shows_a_setting_after_the_pass_it_wakes(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """The walk looks at one link a pass, always the first one here, so it reaches none of the others: red before, the
    answer kept the setting of before. The readers of each workgroup are told once."""
    scene = _scene(checkpoints, ops, how)
    monkeypatch.setattr(linkstates, "WALK", 1)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    before = "inherit"
    for setting in ("off", "inherit"):
        _put(checkpoints, scene.own, setting)
        assert woken == [linkstates.JOB]
        assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, before)
        told(published)
        link_pass(checkpoints)
        assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, setting)
        assert sorted(str(frame.wg_id) for frame in told(published)) == sorted(scene.peers)
        assert link_pass(checkpoints) == 0
        before = setting
        woken.clear()
    workgroup = checkpoints.scene.reader.browser.get(involvement(ops, scene.peers[scene.wg]))
    status, single = error(workgroup)
    assert (status, single["link"]["auto_merge"]["setting"]) == (200, "inherit")


@pytest.mark.parametrize("how", ["involved", "watched", "named"])
def test_the_pass_asks_for_the_links_of_that_pull_request_alone(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    how: str,
) -> None:
    scene = _scene(checkpoints, ops, how)
    linkstates.SETTINGS.leave(UUID(scene.wg), [(1, scene.own)])
    with checkpoints.outbox.hub.pool.connection() as connection:
        found = LinkStates()._peers(connection)
    expected = {
        scene.wg: [(1, scene.own), (1, scene.peers[scene.wg])],
        scene.other_wg: [(1, scene.peers[scene.other_wg])],
    }
    assert {str(wg): sorted(links) for wg, links in found.items()} == expected
    assert linkstates.SETTINGS.take() == {}


def _outcome(checkpoints: Checkpoints, scene: Scene, value: str) -> None:
    """A device's committed report of the own link's outcome, as `POST /v1/device/pr-outcomes` stores it after its
    commit."""
    hub = checkpoints.outbox.hub
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now() WHERE tag = %s",
        *(value, scene.own),
    )
    linkstates.store_report(hub.pool, {UUID(scene.wg): {(1, scene.own): True}}, now=hub.clock(), online=120)


@pytest.mark.parametrize("how", ["involved", "watched", "named"])
def test_every_ended_link_shows_that_the_off_of_a_merged_link_holds_no_more(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Red before: a reported merge ends the hold of the link's `off`, and the ended links of the pull request kept
    showing it until the walk came to them."""
    scene = _scene(checkpoints, ops, how)
    monkeypatch.setattr(linkstates, "WALK", 1)
    _put(checkpoints, scene.own, "off")
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")
    _outcome(checkpoints, scene, "merged")
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "inherit")
    _outcome(checkpoints, scene, "closed")  # a close is no merge: its `off` holds again
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")


@pytest.mark.parametrize("ends", ["renamed", "removed"])
def test_every_ended_link_of_the_pull_request_a_link_was_shows_that_its_off_holds_no_more(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ends: str,
) -> None:
    """Red before: nothing stored leads from the link to the pull request it was named as, so its other ended links
    kept showing the `off`. Named as it again, the link's `off` shows there again."""
    scene, desk = _scene(checkpoints, ops, "named"), checkpoints.outbox.desk
    monkeypatch.setattr(linkstates, "WALK", 1)
    desk.execute("UPDATE hub.pr_link_pull SET source = 'member' WHERE tag = %s", scene.own)
    browser = checkpoints.scene.writer.browser

    def name(number: int) -> None:
        item = {"epoch": 1, "tag": scene.own, "repo": NAMED, "number": number}
        status, answer = error(browser.post(f"{path(checkpoints)}/pulls", json={"items": [item]}))
        assert (status, answer["named"]) == (200, 1)

    _put(checkpoints, scene.own, "off")
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")
    if ends == "renamed":
        name(8)
    else:
        # a person removes only a link a person made
        desk.execute(
            "UPDATE hub.pr_link SET linked_by = %s, session_id = NULL WHERE tag = %s",
            *(checkpoints.scene.writer.id, scene.own),
        )
        assert error(browser.delete(f"{path(checkpoints)}/1/{scene.own}"))[0] == 200
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "inherit")
    assert linkstates.LEFT_PULLS.take() == []
    if ends == "renamed":
        name(7)
        link_pass(checkpoints)
        assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")


def test_every_ended_link_shows_the_off_of_a_link_marked_same_with_one_of_its_pull_request(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Red before: a mark alone makes the `off` of a link of another key epoch, which nothing else ties, hold the pull
    request, and only the links of the marked group showed it."""
    scene = _scene(checkpoints, ops, "named")
    monkeypatch.setattr(linkstates, "WALK", 1)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_link SELECT (jsonb_populate_record(l, jsonb_build_object('epoch', 2, 'outcome', 'closed')))"
        ".* FROM hub.pr_link l WHERE l.tag = %s",
        scene.first,
    )
    _put(checkpoints, scene.first, "off", epoch=2)
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "inherit")
    places = [{"epoch": 2, "tag": scene.first}, {"epoch": 1, "tag": scene.own}]
    answer = error(checkpoints.scene.writer.browser.post(f"{path(checkpoints)}/same", json={"places": places}))
    assert answer == (200, {"changed": 1})
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")


def test_a_change_of_a_link_without_an_off_asks_for_no_other_link(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Names, marks, ties and ends are many, and only an `off` shows on other links. What a statement that fails was
    asked for is left to the next pass."""
    scene = _scene(checkpoints, ops, "named")
    job, wg, own = LinkStates(), UUID(scene.wg), (1, scene.own)
    pool = checkpoints.outbox.hub.pool
    with pool.connection() as connection:
        linkstates.HOLDING.leave(wg, [own])
        assert job._peers(connection) == {}
        assert linkstates.held_pulls(connection, wg, own) == []
    _put(checkpoints, scene.own, "off")
    linkstates.SETTINGS.take()
    linkstates.HOLDING.leave(wg, [own])
    with pool.connection() as connection, monkeypatch.context() as broken:
        pull = (UUID(str(ops.scene.org)), NAMED, 7)
        assert linkstates.held_pulls(connection, wg, own) == [pull]
        linkstates.LEFT_PULLS.leave([pull])
        for statement in ("_PEERS_OFF", "_LEFT_PEERS"):
            broken.setattr(linkstates, statement, "SELECT 1 / 0")
        with caplog.at_level(logging.ERROR, logger="agent_hub.contexts"):
            assert job._peers(connection) == {}
    assert [record.getMessage() for record in caplog.records] == [
        f"{linkstates.JOB} looks for the links a setting of workgroup {scene.wg} holds: failed",
        f"{linkstates.JOB} looks for the links of 1 pull requests a link was: failed",
    ]
    assert linkstates.LEFT_PULLS.waiting()
    with pool.connection() as connection:
        assert {str(each) for each in job._peers(connection)} == set(scene.peers)
    assert not linkstates.LEFT_PULLS.waiting()


def test_a_run_without_the_lock_comes_again_soon_while_a_setting_waits(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #5255: another process held the lock of the passes when the wake came, and no event follows when it
    gives the lock back, so the other links kept the setting of before until the interval. Red before: no run asked for
    an earlier next one."""
    scene = _scene(checkpoints, ops, "involved")
    monkeypatch.setattr(linkstates, "WALK", 1)
    monkeypatch.setattr(linkstates, "MARKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "TELL", linkstates.Tell())
    monkeypatch.setattr(linkstates, "MOVED", threading.Event())
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(linkstates, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    job, context = LinkStates(), job_context(checkpoints)
    steps = [*linkstates.MISSED, linkstates.MISSED[-1]]
    with checkpoints.outbox.hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        assert job(context) == 0
        assert asked == []  # nothing of this process waits
        _put(checkpoints, scene.own, "off")
        for _ in steps:
            assert job(context) == 0
        assert asked == [(linkstates.JOB, seconds) for seconds in steps]
        assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "inherit")
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
        asked.clear()
        job(context)  # the run it asked for, without a wake
        assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")
        assert asked == []
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        _put(checkpoints, scene.own, "inherit")
        job(context)
        assert asked == [(linkstates.JOB, linkstates.MISSED[0])]  # a run with the lock begins the steps anew
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
    assert linkstates.MISSED[-1] < 1  # KONZEPT E-105


@pytest.mark.parametrize("fails", [False, True], ids=["well", "with-an-error"])
def test_a_moved_pull_request_is_looked_at_soon_after_another_process_had_the_lock(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """Review 2 of #5367: a delivery that opens, ends or names a pull request leaves no link to the pass, so a run that
    got no lock forgot its wake, while the process with the lock may have read the links before. The run asks for an
    earlier next one until a pass of this process ended well."""
    monkeypatch.setattr(linkstates, "MARKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "TELL", linkstates.Tell())
    monkeypatch.setattr(linkstates, "MOVED", threading.Event())
    monkeypatch.setattr(linkstates, "UNNAMED", threading.Event())
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(linkstates, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    job, context, missed = LinkStates(), job_context(checkpoints), (linkstates.JOB, linkstates.MISSED[0])
    read = handoff.Reads((), moved=True)
    with checkpoints.outbox.hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        job(context)
        assert asked == []  # nothing moved yet
        handoff.enqueue(read)
        job(context)
        assert asked == [missed]
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
        with monkeypatch.context() as broken:
            if fails:
                broken.setattr(linkstates, "_GONE", "SELECT 1 / 0")
            with pytest.raises(psycopg.errors.DivisionByZero) if fails else nullcontext():
                job(context)
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        job(context)
        assert asked == [missed] * (2 if fails else 1)
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))


@pytest.mark.parametrize("names", [False, True], ids=["no-link-named", "its-link-named"])
def test_a_change_the_hub_made_is_looked_at_soon_after_another_process_had_the_lock(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    names: bool,
) -> None:
    """The run without the lock asks for an earlier next one also for a change the hub made without a request, whether
    or not its caller names the links it shows on, until a pass of this process had the lock."""
    for name, value in (("MARKED", linkstates.Asked()), ("TELL", linkstates.Tell())):
        monkeypatch.setattr(linkstates, name, value)
    for name in ("MOVED", "UNNAMED"):
        monkeypatch.setattr(linkstates, name, threading.Event())
    scene = _scene(checkpoints, ops, "involved")
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(linkstates, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    job, context, missed = LinkStates(), job_context(checkpoints), (linkstates.JOB, linkstates.MISSED[0])
    links = [(UUID(scene.wg), (1, scene.own))] if names else None
    job(context)
    asked.clear()
    with checkpoints.outbox.hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        linkstates.wake_to_tell([(UUID(str(ops.scene.org)), UUID(scene.wg))], links)
        assert (linkstates.UNNAMED.is_set(), linkstates.ASKED.waiting() != set()) == (not names, names)
        job(context)
        assert asked == [missed]
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))
        job(context)
        holder.execute("SELECT pg_advisory_lock(%s)", (linkstates.LOCK_KEY,))
        job(context)
        assert asked == [missed]  # nothing waits any more
        holder.execute("SELECT pg_advisory_unlock(%s)", (linkstates.LOCK_KEY,))


def test_links_a_failed_statement_did_not_find_are_left_to_the_next_pass(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _scene(checkpoints, ops, "involved")
    monkeypatch.setattr(linkstates, "WALK", 1)
    _put(checkpoints, scene.own, "off")
    with monkeypatch.context() as broken, caplog.at_level(logging.ERROR, logger="agent_hub.contexts"):
        broken.setattr(linkstates, "_PEERS", "SELECT 1 / 0")
        link_pass(checkpoints)
    assert [record.getMessage() for record in caplog.records] == [
        f"{linkstates.JOB} looks for the links a setting of workgroup {scene.wg} holds: failed"
    ]
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "inherit")
    link_pass(checkpoints)
    assert _answered(checkpoints, scene) == dict.fromkeys(scene.peers, "off")
