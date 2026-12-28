"""U-HUB-automerge (ADR-695 section 10 point 9, owner decision of 2026-12-28: "ich will das der hub immer sofort instant
merged"): the hub decides a waiting link again as soon as its last condition turns true, without a device's report and
without waiting for `hubdecide.TRIED_SECONDS` (`agent_hub.automerge.hubdecide`).

Red on the old state:
- the end of an attempt the executor carried out was taken only by a device's report (`_LINKS_OF` read no `merging`
  link), so a refusal of a head that was pushed over meanwhile (`stale_head`) held the new finished head until a device
  reported;
- a freeze ended, a person's setting, the workgroup switch or a merge order made no new build, so the link waited in
  `TRIED` for a minute;
- more than `SCAN_LIMIT` newer finished pull requests the hub left alone hid a ready one behind the limit;
- a merge state GitHub computed after the waits of `told.AGAIN_S` (79 s) waited for the ordinary rebuild (300 s).

The merge conditions stay as they are: a refusal of the same head orders nothing again, a held link orders nothing."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.automerge import hubdecide, hubfacts, store
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy
from agent_hub.pulls import handoff, told
from agent_hub.pulls.queue import DirtyQueue, Key
from tests.platform.hub.automerge.support import NUMBER, creation
from tests.platform.hub.automerge.test_decision import NEW_HEAD, OTHER_FACTS, facts, ready, setting, switch
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.merging.support import freeze_path, manage


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.TRIED.clear()
    yield
    hubdecide.TRIED.clear()
    told.TOLD.clear()
    policy.set_hand_over(False)
    policy.configure()


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs the hub's decision wakes (`hubdecide.wake`)."""
    found: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", found.append)
    return found


@pytest.fixture
def decisions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every decision of a link (`store.decide`), kept or rolled back."""
    calls: list[Any] = []
    real = store.decide

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "decide", counted)
    return calls


def repo_of(checkpoints: Checkpoints) -> UUID:
    [(repo,)] = checkpoints.outbox.desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
    return UUID(str(repo))


def end(checkpoints: Checkpoints, ident: Any, state: str, reason: str | None) -> None:
    """The executor ends the request `ident` (`merging.executor`)."""
    sha = "c" * 40 if state == "merged" else None
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = %s, reason = %s, merge_sha = %s, ended_at = now() WHERE id = %s",
        state,
        reason,
        sha,
        ident,
    )


def handed(checkpoints: Checkpoints) -> Any:
    """The hub orders the finished link and hands it to the executor: the request's ID."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 1
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    return request_of(checkpoints)[0]


# --------------------------------------------------------------------------- the executor's end, without a device


def test_a_refused_old_head_is_taken_and_the_new_finished_head_ordered_without_a_report(
    checkpoints: Checkpoints,
) -> None:
    """Finding 1: the executor refuses the head because it was pushed over (`stale_head`), the new head is finished, and
    no device reports: the next pass of the hub takes the refusal and orders the new head."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "stale_head")
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 2
    rows = checkpoints.outbox.desk.rows("SELECT state, id = %s FROM hub.merge_request ORDER BY state", ident)
    assert [tuple(row) for row in rows] == [("queued", False), ("refused", True)]
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert hub_rows(checkpoints) == [
        ("ordered", "hub", None, None),
        ("refused", "hub", None, None),
        ("ordered", "hub", None, None),
    ]


def test_the_same_head_after_a_refusal_is_never_ordered_again(checkpoints: Checkpoints, woken: list[str]) -> None:
    """The refusal is taken without a device, its facts stay (ADR-695 section 7): pass after pass orders nothing on the
    same head, and the link waits `refused` with one refusal counted once."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "github_refused")
    woken.clear()
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    assert woken == []  # no order, no Ready: nothing to wake
    for _ in range(5):
        hubdecide.TRIED.clear()  # even without the memory of the hub
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1
    assert checkpoints.outbox.desk.rows("SELECT state, refusals FROM hub.auto_merge_state") == [("waiting", 1)]
    assert hub_rows(checkpoints) == [("ordered", "hub", None, None), ("refused", "hub", None, None)]


def test_a_merge_of_the_executor_ends_the_link_without_a_report(checkpoints: Checkpoints) -> None:
    ident = handed(checkpoints)
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("merged", None, False)
    assert hub_rows(checkpoints) == [("ordered", "hub", None, None), ("merged", "hub", None, None)]
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 0  # a merged link is no candidate any more
    assert hub_rows(checkpoints)[-1] == ("merged", "hub", None, None)


def test_an_attempt_whose_request_waits_or_runs_is_not_decided(
    checkpoints: Checkpoints, decisions: list[Any]
) -> None:
    ident = handed(checkpoints)
    decisions.clear()
    assert hub_pass(checkpoints) == 0  # queued
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = now() + interval '1 minute', claim_id = %s"
        " WHERE id = %s",
        uuid7(),
        ident,
    )
    assert hub_pass(checkpoints) == 0
    assert decisions == []
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)


# --------------------------------------------------------------------- a condition that turns true without a build


def test_the_end_of_a_freeze_decides_the_link_at_once(
    checkpoints: Checkpoints, woken: list[str], decisions: list[Any]
) -> None:
    """Finding 2: the freeze holds the link and the hub leaves it alone on the same build; its end (the route) lets the
    next pass order it, with the hub's clock standing still."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    manage(checkpoints)
    admin = checkpoints.scene.admin.browser
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    decisions.clear()  # the reports of the setup
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints) == 0  # still frozen: left alone on the same build
    assert len(decisions) == 1
    assert hubdecide.TRIED != {}
    woken.clear()
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    assert hubdecide.JOB in woken
    assert hubdecide.TRIED == {}
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_person_taking_back_off_decides_the_link_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    assert setting(checkpoints, "off")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert hubdecide.TRIED != {}
    woken.clear()
    assert setting(checkpoints, "on")[0] == 200
    assert hubdecide.JOB in woken
    assert hub_pass(checkpoints) == 1


def test_the_workgroup_switch_turned_on_decides_the_link_at_once(checkpoints: Checkpoints) -> None:
    _task, _session, identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    assert switch(checkpoints, enabled=False, identity=identity)[0] == 200
    assert hub_pass(checkpoints) == 0
    assert hubdecide.TRIED != {}
    assert switch(checkpoints, enabled=True, identity=identity)[0] == 200
    assert hub_pass(checkpoints) == 1


def test_a_new_merge_order_decides_the_link_at_once(checkpoints: Checkpoints) -> None:
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(**UNCLASSED))
    assert hub_pass(checkpoints) == 0  # a head in no class waits for a person's order
    assert hubdecide.TRIED != {}
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, body
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[1] == "merge_order"


def test_a_link_still_held_stays_left_alone_after_a_write_of_another_workgroup(checkpoints: Checkpoints) -> None:
    """`again` drops only the links the write concerns: another workgroup's setting keeps this one left alone."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    assert hub_pass(checkpoints) == 0
    kept = dict(hubdecide.TRIED)
    assert kept
    hubdecide.again(wg=uuid4())
    hubdecide.again(repo=uuid4())
    assert hubdecide.TRIED == kept
    hubdecide.again(repo=repo_of(checkpoints))
    assert hubdecide.TRIED == {}
    assert hub_pass(checkpoints) == 0  # decided again, and still held by its red guard
    assert requests(checkpoints) == 0


def test_a_closed_pull_request_lets_the_links_of_its_repository_be_decided_again(woken: list[str]) -> None:
    """An earlier pull request of the repository is closed or merged (`holds.earlier_open`): the delivery's hand-off
    drops the links of the repository's pull requests from `TRIED` and wakes the sweep after its commit."""
    repo, other = uuid4(), uuid4()
    now = parse_time("2026-12-28T10:00:00.000Z")
    hubdecide._remember(("wg", 1, "later"), now, now, (repo, 9))
    hubdecide._remember(("wg", 1, "elsewhere"), now, now, (other, 9))
    handoff.enqueue([handoff.Read(Key.pull(repo, 3), "pull_request")], DirtyQueue())
    assert len(hubdecide.TRIED) == 2  # not closed: nothing is dropped
    assert hubdecide.JOB not in woken
    handoff.enqueue([handoff.Read(Key.pull(repo, 3), "pull_request", closed=True)], DirtyQueue())
    assert set(hubdecide.TRIED) == {("wg", 1, "elsewhere")}
    assert woken == [hubdecide.JOB]


# ------------------------------------------------------------------------------------ the scan limit of the sweep


def test_newer_pull_requests_left_alone_never_hide_a_ready_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 3: a newer finished pull request whose links the hub leaves alone fills the scan (`SCAN_LIMIT`, here one;
    in production 40 of 41): the ready one behind it is decided in the next pass all the same."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    repo = repo_of(checkpoints)
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 second' WHERE number = %s", NUMBER)
    newer = NUMBER + 1
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, review1_on_head,"
        " review1_result, review2_on_head, review2_result, ci) SELECT %s, org_id, repo_id, %s, title, author, draft,"
        " state, base, head, %s, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by,"
        " review1_on_head, review1_result, review2_on_head, review2_result, ci FROM hub.core_pull WHERE number = %s",
        uuid7(),
        newer,
        "b" * 40,
        NUMBER,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, %s, org_id, %s, base_ref, facts, checks_read,"
        " built_at + interval '1 second', source_read_at FROM hub.core_pull_facts WHERE number = %s",
        newer,
        "b" * 40,
        NUMBER,
    )
    creation(checkpoints, str(repo), task, number=newer)  # an admin's pull request as well
    [(built,)] = desk.rows("SELECT built_at FROM hub.core_pull_facts WHERE number = %s", newer)
    now = desk.hub.clock()
    hubdecide._remember((str(desk.wg), 9, "a-link-of-the-newer-one"), built, now, (repo, newer))
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER


def test_without_anything_left_alone_the_newest_build_comes_first(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order of the scan stays the newest build first while the hub leaves nothing alone."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        found = hubdecide._candidates(connection, checkpoints.outbox.desk.hub.clock(), None)
    assert [pull for _key, _built, pull in found] == [(repo_of(checkpoints), NUMBER)]
    assert [key[2] for key, _built, _pull in found] == [TAG]


# ------------------------------------------------------------------------ GitHub computes the merge state


def test_an_uncomputed_merge_state_is_built_again_at_a_steady_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 4: GitHub sends no event when it has computed the merge state, so after the waits of `AGAIN_S` the facts
    are built again every `STEADY_S`, at most `STEADY_TRIES` times, then they wait for the ordinary rebuild; other
    missing facts stop after `AGAIN_S` as before."""
    now = [100.0]
    monkeypatch.setattr("agent_hub.pulls.told._monotonic", lambda: now[0])
    steady, plain = told.Told(), told.Told()
    key = (uuid4(), 1)
    waits: list[float] = []
    while steady.again(key, steady=True):
        waits.append(steady.due_in(key))
        now[0] += waits[-1]
        steady.served(key, steady.last)
    assert tuple(waits) == (*told.AGAIN_S, *([told.STEADY_S] * told.STEADY_TRIES))
    assert sum(waits) - sum(told.AGAIN_S) == told.STEADY_TRIES * told.STEADY_S <= hubfacts.REBUILD_S
    count = 0
    while plain.again(key):
        count += 1
        plain.served(key, plain.last)
    assert count == len(told.AGAIN_S)
    steady.tell([key])  # an event: the tries begin anew
    assert steady.again(key, steady=True)


def test_a_build_that_finds_the_merge_state_uncomputed_asks_for_steady_builds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[Any, bool]] = []
    monkeypatch.setattr(hubfacts, "again", lambda key, *, steady=False: asked.append((key, steady)))
    state = hubfacts._Pass()
    uncomputed, failed = (uuid4(), 1), (uuid4(), 2)
    state.missing.extend([uncomputed, failed])
    state.uncomputed.add(uncomputed)
    assert hubfacts._missed(state, uncomputed)
    assert hubfacts._missed(state, failed)
    assert not hubfacts._missed(state, failed)
    assert asked == [(uncomputed, True), (failed, False)]
    assert state.uncomputed == set()
