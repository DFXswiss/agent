"""U-HUB-automerge (ADR-695 section 10 point 9, amended on 2026-12-28 by the owner's rule that the hub always merges at
once): the hub decides a waiting link again as soon as its last condition turns true, without a device's report and
without waiting for `hubdecide.TRIED_SECONDS` (`agent_hub.automerge.hubdecide`).

Red on the old state:
- the end of an attempt the executor carried out was taken only by a device's report (`_LINKS_OF` read no `merging`
  link), so a refusal of a head that was pushed over meanwhile (`stale_head`) held the new finished head until a device
  reported;
- a freeze ended, a person's setting, the workgroup switch or a merge order made no new build, so the link waited a
  minute (`TRIED_SECONDS`);
- more than `SCAN_LIMIT` newer finished pull requests the hub left alone hid a ready one behind the limit;
- a merge state GitHub computed after the waits of `told.AGAIN_S` (79 s) waited for the ordinary rebuild (300 s);
- (Review 1 of #3843) the notice of an outcome the hub took itself was lost, since only a report tells the session.

The merge conditions stay as they are: a refusal of the same head orders nothing again, a held link orders nothing."""

from __future__ import annotations

import bisect
import contextlib
import inspect
import itertools
import math
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_hub.automerge import heads, hubdecide, hubfacts, store, unlinked
from agent_hub.coordinator import noted
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from agent_hub.pulls import handoff, told
from agent_hub.pulls.queue import DirtyQueue, Key
from tests.platform.hub.automerge.support import NUMBER, creation, sha_of
from tests.platform.hub.automerge.test_decision import (
    HEAD,
    NEW_HEAD,
    OTHER_FACTS,
    assignment,
    facts,
    full,
    ready,
    setting,
    shown,
    switch,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import (
    due,
    finished,
    hub_pass,
    hub_rows,
    put_to_wait,
    requests,
    state_of,
    waiting_at,
    waits,
)
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.automerge.test_merge_orders import end as end_order
from tests.platform.hub.automerge.test_mergerules import put as put_rule
from tests.platform.hub.automerge.test_mergerules import seed_of
from tests.platform.hub.automerge.test_opt_out_per_pull import other_link
from tests.platform.hub.automerge.test_selfmerge import AGENT
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, watched
from tests.platform.hub.merging.support import ask, freeze_path, grant, manage


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.WAITING.clear()
    yield
    hubdecide.WAITING.clear()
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
        hubdecide.WAITING.clear()  # even without the memory of the hub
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
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0  # a merged link is no candidate any more
    assert hub_rows(checkpoints)[-1] == ("merged", "hub", None, None)


def test_an_attempt_whose_request_waits_or_runs_is_not_decided(checkpoints: Checkpoints, decisions: list[Any]) -> None:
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


def test_a_live_attempt_is_asked_in_turn_and_its_end_is_taken_in_the_next_pass(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4209: while the link's attempt waits in the executor's queue the pass has no link of the pull
    request to decide; the pull request is not due but asked in turn whether its attempt ended (`Waiting.live`,
    `_asked_live`), so it takes no place of a ready one, and the pass after the end decides it."""
    ident = handed(checkpoints)
    pull = (repo_of(checkpoints), NUMBER)
    assert hubdecide.WAITING[pull].live  # ordered: its end is asked for from now on
    assert hub_pass(checkpoints) == 0  # the request is queued: nothing to decide
    assert hubdecide.WAITING[pull].live
    assert pull not in due(checkpoints)
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("merged", None, False)
    assert not hubdecide.WAITING[pull].live
    assert pull in waits(checkpoints)  # decided: the merge was taken


def test_a_window_finds_and_moves_on(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209 at 75dffb98: a window only finds - the hub's pull requests go into the waiting list due now -
    and the cursor moves past its last key whatever is decided; a window shorter than `FINISHED_WINDOW_LIMIT` ends the
    round."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    ident = handed(checkpoints)
    end(checkpoints, ident, "merged", None)
    hubdecide.WAITING.clear()  # a restart: found by its window
    repo = repo_of(checkpoints)
    hubdecide._FINISHED_AFTER["pulls"] = (repo, NUMBER - 1)  # a window right before the pull request
    now = checkpoints.outbox.hub.clock()
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert list(hubdecide._scan(connection, now, windows=1)) == [(repo, NUMBER)]
    assert hubdecide._FINISHED_AFTER["pulls"] == (repo, NUMBER)  # a full window: the next one begins after it
    assert due(checkpoints) == {(repo, NUMBER)}
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert hubdecide._scan(connection, now, windows=1) == {}
    assert "pulls" not in hubdecide._FINISHED_AFTER  # a short window ends the round


def test_a_window_walks_keys_that_do_not_qualify(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4209 (a, c): a window is a number of keys of the partial index, whether they qualify or not - here
    one without kept facts before the ready one -, so thousands without a task link or fresh facts cost a window no
    more than any other (`test_hubdecide_timing.py`), and the cursor passes them: the ready one is decided in the next
    pass. Red on ce3cb1f6 only for the window: there it read the keys that qualify, however many it walked for them."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    repo, earlier, _built = newer_pull(checkpoints, task, number=NUMBER - 1)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day' WHERE number = %s", earlier
    )  # its facts are no longer fresh
    now = checkpoints.outbox.hub.clock()
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert hubdecide._scan(connection, now, windows=1) == {}  # walked, not the hub's to take
    assert hubdecide._FINISHED_AFTER["pulls"] == (repo, earlier)
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER


def test_an_attempt_that_ends_while_a_pass_reads_is_seen_live_by_both_reads(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209 at 75dffb98, finding 2: the attempt ends after the pass began to read and before it read the
    links (`_LINKS_OF`) and the live attempts (`_LIVE_OF`) of the pull request it finds for the first time. One
    snapshot (`SNAPSHOT`) shows both reads the attempt live, so the pull request is asked in turn and its end decided in
    the next pass. Red on 75dffb98: the links read it live and left the link out, the live read saw it ended, and the
    pull request waited `TRIED_SECONDS` with no link decided."""
    ident = handed(checkpoints)
    pull = (repo_of(checkpoints), NUMBER)
    hubdecide.WAITING.clear()  # a restart: found for the first time
    real = hubdecide._asked_live

    def asked_then_ended(connection: Any) -> None:
        real(connection)
        end(checkpoints, ident, "refused", "github_refused")  # committed by another connection

    monkeypatch.setattr(hubdecide, "_asked_live", asked_then_ended)
    assert hub_pass(checkpoints) == 0
    assert hubdecide.WAITING[pull].live  # both reads saw the attempt live
    assert pull not in waits(checkpoints)
    monkeypatch.setattr(hubdecide, "_asked_live", real)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)  # the end is taken in the next pass


# ------------------------------------------ after how many sweeps a finished pull request is decided again (#4209)


def live_of(number: int) -> str:
    """A `_LIVE_OF` that names the pull request `number` as one with a live attempt, whatever its links hold."""
    return (
        "SELECT d.repo, d.number FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) d(repo, number)"
        f" WHERE d.number = {int(number)}"
    )


def test_pull_requests_with_live_attempts_never_hide_a_ready_one_with_the_first_key(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209, merge blocker 1: the ready pull request has the first key, a newer one holds a live attempt
    and fills the scan (`SCAN_LIMIT`, here one; in production 40 of 41). The pass makes the live one wait for the end
    of its attempt, asked in turn, and the next pass decides the ready one, as develop did in its second sweep. Red on
    ce3cb1f6: the live one was never set aside and the cursor stayed before the ready one, so every sweep repeated the
    same empty selection."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    repo, newer, _built = newer_pull(checkpoints, task)
    monkeypatch.setattr(hubdecide, "_LIVE_OF", live_of(newer))
    assert hub_pass(checkpoints) == 0  # the newest build: its attempt is live, nothing to decide
    assert hubdecide.WAITING[(repo, newer)].live
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER


def behind_the_cursor(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The ready pull request first in the order of the keys and a newer one after it, a window of one key, and a
    decision that holds the link the first time and orders it after that (`_decided`): the keys of the links decided."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    newer_pull(checkpoints, task)
    decided: list[Any] = []

    def decide(_pool: Any, key: Any, *_args: Any, **_kwargs: Any) -> list[str] | None:
        decided.append(key)
        return None if len(decided) == 1 else ["ordered"]

    monkeypatch.setattr(hubdecide, "_decided", decide)
    return decided


@pytest.mark.usefixtures("woken")
def test_a_wake_of_a_workgroup_reads_its_pull_request_behind_the_cursor(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209, merge blocker 2: the link waits and the cursor has passed its pull request; a write of its
    workgroup (`again(wg=...)`) makes the pull request due, and the next pass reads it by name. Red on ce3cb1f6: the
    next windows began behind it, so it waited a whole round (over two minutes with 2,500 after it)."""
    decided = behind_the_cursor(checkpoints, monkeypatch)
    assert hub_pass(checkpoints) == 0
    assert (repo_of(checkpoints), NUMBER) in waits(checkpoints)
    hubdecide.again(wg=decided[0][0])
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


@pytest.mark.usefixtures("woken")
def test_a_pull_request_no_pass_decided_is_found_wherever_the_cursor_stands(checkpoints: Checkpoints) -> None:
    """Review 2 of #4209, merge blocker 2: a write that concerns every link (a merge order, a merge rule, a setting of
    the workgroup) may make a pull request no pass decided eligible; a window that ends the round begins the next one at
    the start in the same sweep, so the next pass finds and decides it. Red on ce3cb1f6: the window began behind it."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    hubdecide._FINISHED_AFTER["pulls"] = (repo_of(checkpoints), NUMBER)  # a sweep went past it before it qualified
    hubdecide.again(every=True)
    assert hub_pass(checkpoints) == 1


def test_a_link_whose_time_left_alone_ended_is_decided_again_behind_the_cursor(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The safety net of `TRIED_SECONDS` (a condition no write announces): when the time ends, the pull request is due
    again and read by name in the next pass, wherever the cursor stands. Red on ce3cb1f6: the cursor had passed it, so
    it waited for the next round."""
    monkeypatch.setattr(hubdecide, "TRIED_SECONDS", 0.0)
    decided = behind_the_cursor(checkpoints, monkeypatch)
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


def test_the_end_of_a_live_attempt_behind_the_cursor_is_taken_in_the_next_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209, merge blocker 2: no write wakes the sweep when the executor ends an attempt; the pass after
    the end reads the pull request by name (`_asked_live`), wherever the cursor stands. Red on ce3cb1f6: the cursor had
    passed it, so the merge was taken only in the next round."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    ident = handed(checkpoints)
    task = checkpoints.outbox.desk.rows("SELECT task_id FROM hub.pr_link WHERE tag = %s", TAG)[0][0]
    newer_pull(checkpoints, str(task))
    assert hub_pass(checkpoints) == 0  # the window after it: the newer one, nothing to decide
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("merged", None, False)


def test_a_wake_during_a_pass_lets_nothing_wait(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209, merge blocker 2: a write wakes the links after the pass read its candidates; the pass lets
    none of them wait (`_GENERATION`), so the next pass reads the pull request again. Red on ce3cb1f6: the cursor went
    past it, so it waited a whole round."""
    decided = behind_the_cursor(checkpoints, monkeypatch)
    real = hubdecide._candidates

    def read_then_written(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        hubdecide.again(wg=uuid4())  # a write of any scope, between the read and the end of the pass
        return found

    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    monkeypatch.setattr(hubdecide, "_candidates", read_then_written)
    assert hub_pass(checkpoints) == 0
    assert waits(checkpoints) == set()
    monkeypatch.setattr(hubdecide, "_candidates", real)
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


def ready_one(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> tuple[UUID, int]:
    """The ready pull request of the scene in a window of one key, and the sweep's wakes kept to the test."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    return repo_of(checkpoints), NUMBER


def overtaken(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`_candidates` followed by a write of any scope (`again`) before the pass decides: the real one, to restore."""
    real = hubdecide._candidates

    def read_then_written(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        hubdecide.again(wg=uuid4())
        return found

    monkeypatch.setattr(hubdecide, "_candidates", read_then_written)
    return real


def test_a_builds_pass_that_another_lock_ends_makes_its_pull_request_due(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4209 at 75dffb98, (a): a build's own pass ends at a lock another transaction holds before it decided
    the link; its pull request is due, so the next sweep decides it, as the pass's comment says, wherever the cursor
    stands. Red on 75dffb98: only a due pull request was made due again, never a build's, so it waited a round."""
    pull = ready_one(checkpoints, monkeypatch)
    real = hubdecide._decided

    def held(*_args: Any, **_kwargs: Any) -> list[str] | None:
        raise psycopg.errors.LockNotAvailable("held")

    monkeypatch.setattr(hubdecide, "_decided", held)
    assert hub_pass(checkpoints, pulls=[pull]) == 0
    assert pull in due(checkpoints)
    monkeypatch.setattr(hubdecide, "_decided", real)
    hubdecide._FINISHED_AFTER["pulls"] = pull  # the cursor has passed it
    assert hub_pass(checkpoints) == 1


def test_a_builds_pass_that_decides_only_one_of_two_links_makes_its_pull_request_due(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4209 at 75dffb98, (a): `DECIDE_PER_PASS` (here one) ends a build's pass before the second link of
    its pull request; the pull request is due and the next sweep, with the real limit, goes through it in full. Red on
    75dffb98. No entry is in the waiting list before the build's pass: it puts one in with the link it decided."""
    limit = hubdecide.DECIDE_PER_PASS
    monkeypatch.setattr(hubdecide, "DECIDE_PER_PASS", 1)
    pull = ready_one(checkpoints, monkeypatch)
    [(task,)] = checkpoints.outbox.desk.rows("SELECT task_id FROM hub.pr_link WHERE tag = %s", TAG)
    other = other_link(checkpoints, str(task), epoch=2, value=None)
    decided: list[str] = []

    def decide(_pool: Any, key: Any, *_args: Any, **_kwargs: Any) -> list[str] | None:
        decided.append(key[2])
        return None if key[2] == TAG else ["ordered"]  # the scene's link waits, the other one is handed over

    monkeypatch.setattr(hubdecide, "_decided", decide)
    assert hub_pass(checkpoints, pulls=[pull]) == 0
    assert decided == [TAG]
    assert pull in due(checkpoints)
    monkeypatch.setattr(hubdecide, "DECIDE_PER_PASS", limit)  # the real limit
    hubdecide._FINISHED_AFTER["pulls"] = pull  # the cursor has passed it
    assert hub_pass(checkpoints) == 1
    # gone through in full: the link the build's pass decided on the same build and generation is not decided twice
    # (`Waiting.decided`, since #4209); the expectation [TAG, TAG, other] was red on develop since #4209 as well
    assert decided == [TAG, other[2]]


def test_a_write_that_overtakes_a_builds_pass_makes_its_pull_request_due(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4209 at 75dffb98, (b): a write overtakes a build's pass that decides the link on the state before
    it; the pass remembers nothing, and the pull request is due, so the next sweep decides it on the new state. Red on
    75dffb98: it waited a round of the cursor."""
    pull = ready_one(checkpoints, monkeypatch)
    decided: list[Any] = []

    def decide(_pool: Any, key: Any, *_args: Any, **_kwargs: Any) -> list[str] | None:
        decided.append(key)
        return None if len(decided) == 1 else ["ordered"]  # held on the old state, ordered on the new one

    monkeypatch.setattr(hubdecide, "_decided", decide)
    real = overtaken(monkeypatch)
    assert hub_pass(checkpoints, pulls=[pull]) == 0
    assert waits(checkpoints) == set()
    assert pull in due(checkpoints)
    monkeypatch.setattr(hubdecide, "_candidates", real)
    hubdecide._FINISHED_AFTER["pulls"] = pull  # the cursor has passed it
    assert hub_pass(checkpoints) == 1
    assert len(decided) == 2


def test_a_write_that_overtakes_the_pass_of_a_due_pull_request_makes_it_due_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4209 at 75dffb98, (b): a woken pull request behind the cursor is read by name, and a second write
    overtakes that pass while it decides the link on the state before; the pull request is due again, so the next
    sweep decides it. Red on 75dffb98: the pass went through it in full, so it was not due again and waited a round."""
    decided = behind_the_cursor(checkpoints, monkeypatch)
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    pull = (repo_of(checkpoints), NUMBER)

    def decide(_pool: Any, key: Any, *_args: Any, **_kwargs: Any) -> list[str] | None:
        decided.append(key)
        return None if len(decided) <= 2 else ["ordered"]

    monkeypatch.setattr(hubdecide, "_decided", decide)
    assert hub_pass(checkpoints) == 0  # held: it waits, and the cursor passes it
    assert pull in waits(checkpoints)
    hubdecide.again(wg=decided[0][0])
    real = overtaken(monkeypatch)
    assert hub_pass(checkpoints) == 0  # read by name, decided on the state before the second write
    assert len(decided) == 2
    assert pull in due(checkpoints)
    monkeypatch.setattr(hubdecide, "_candidates", real)
    assert hub_pass(checkpoints) == 1
    assert len(decided) == 3


def test_a_pass_takes_at_most_scan_limit_due_ones_in_their_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209 at ac436270: the order of a pass (`_taken`). First the newest build, due now before due again
    (`_newest`), then the longest due: those due now in the order they became due, then those due again (`_place`);
    never one that waits or has a live attempt. `SCAN_LIMIT` bounds what a pass takes; the rest stay due."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 3)
    now = parse_time("2026-12-28T10:00:00.000Z")
    second = timedelta(seconds=1)
    longest, newer, newest, again, waiting, live = ((uuid4(), number) for number in range(6))
    hubdecide.WAITING.update(
        {
            newer: hubdecide.Waiting(now, 5),
            longest: hubdecide.Waiting(now - 2 * second, 1),
            newest: hubdecide.Waiting(now + second, 7),
            again: hubdecide.Waiting(now + 2 * second, 4, again=True, until=now - 10 * second),
            waiting: hubdecide.Waiting(now + 3 * second, 2, again=True, until=now + 10 * second),
            live: hubdecide.Waiting(now + 4 * second, 3, live=True),
        }
    )
    assert hubdecide._taken(now) == [newest, longest, newer]
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 40)
    assert hubdecide._taken(now) == [newest, longest, newer, again]
    assert hubdecide._taken(now + 10 * second) == [newest, longest, newer, again, waiting]


def test_a_wake_keeps_the_order_in_which_the_woken_ones_were_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209 at 75dffb98, merge blocker 1: a write (`again`) makes the pull requests it concerns due now in
    the order they were due before - the longest due first -, behind one never decided, so it never puts a woken one
    behind one that stood after it. The turns of the process start after those written here, as when the test is the
    first of its worker."""
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    monkeypatch.setattr(hubdecide, "_TURNS", itertools.count(5))
    now = parse_time("2026-12-28T10:00:00.000Z")
    second = timedelta(seconds=1)
    never, waiting, longer, due_again = ((uuid4(), number) for number in range(4))
    hubdecide.WAITING.update(
        {
            waiting: hubdecide.Waiting(now, 1, again=True, until=now + 10 * second, wgs=frozenset({"wg"})),
            never: hubdecide.Waiting(now, 2),
            due_again: hubdecide.Waiting(now, 3, again=True, until=now - 10 * second, wgs=frozenset({"wg"})),
            longer: hubdecide.Waiting(now, 4, again=True, until=now - 20 * second),
        }
    )
    hubdecide.again(wg="wg")
    assert hubdecide._taken(now) == [never, longer, due_again, waiting]


class _Asked:
    """A connection that answers `_LIVE_OF` with `still` and records what it was asked."""

    def __init__(self, still: list[Any]) -> None:
        self.still = still
        self.asked: list[list[Any]] = []

    def execute(self, _text: str, values: dict[str, Any]) -> Any:
        self.asked.append(list(zip(values["repos"], values["numbers"], strict=True)))
        return self

    def fetchall(self) -> list[Any]:
        return self.still


def test_a_pass_asks_at_most_live_limit_attempts_and_the_ended_ones_are_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209 at 75dffb98, finding 4: `LIVE_LIMIT` (here two, with three pull requests) bounds the pull
    requests a pass asks for their live attempt (`_asked_live`), the longest asked first; one whose attempt ended is due
    now, as a woken one, before every one due again, one still live is asked again after the others, so the third is
    asked in the next pass, and the ended ones are due in the order they were asked."""
    monkeypatch.setattr(hubdecide, "LIVE_LIMIT", 2)
    now = parse_time("2026-12-28T10:00:00.000Z")
    pulls = [(uuid4(), number) for number in range(3)]
    for pull in pulls:
        hubdecide.WAITING[pull] = hubdecide.Waiting(now, next(hubdecide._TURNS), live=True)
    again = (uuid4(), 9)  # due again since long before: it comes after the ended ones
    hubdecide.WAITING[again] = hubdecide.Waiting(now, 0, again=True, until=now - timedelta(hours=1))
    connection = _Asked([pulls[0]])
    hubdecide._asked_live(connection)  # type: ignore[arg-type]
    assert connection.asked == [pulls[:2]]
    assert hubdecide.WAITING[pulls[0]].live
    entry = hubdecide.WAITING[pulls[1]]
    assert (entry.live, entry.again, entry.until) == (False, False, None)
    assert hubdecide._taken(now) == [pulls[1], again]
    connection = _Asked([])
    hubdecide._asked_live(connection)  # type: ignore[arg-type]
    assert connection.asked == [[pulls[2], pulls[0]]]  # the one not asked yet first
    assert not any(entry.live for entry in hubdecide.WAITING.values())
    assert hubdecide._taken(now) == [pulls[1], pulls[2], pulls[0], again]


def untold(checkpoints: Checkpoints) -> Any:
    """The notice the hub keeps for the next report (`hub.auto_merge_state.untold`)."""
    [(found,)] = checkpoints.outbox.desk.rows("SELECT untold FROM hub.auto_merge_state WHERE tag = %s", TAG)
    return found


def reported(checkpoints: Checkpoints) -> Any:
    """The `auto_merge` answer of the device's next report of the link: no attempt of its own, the hub's facts as the
    hub keeps them (no facts sent, so `full` changes none)."""
    [found] = full(checkpoints, item("clean", auto_merge={"attempt": None}))
    return found


def told_once(checkpoints: Checkpoints, event: str) -> None:
    """The device's next report hands the kept notice over as its `tell`, the report after it tells nothing."""
    first = reported(checkpoints)
    assert first["tell"] is not None
    assert (first["tell"]["event"], first["tell"]["head_key"]) == (event, HEAD)
    assert untold(checkpoints) is None
    second = reported(checkpoints)
    assert second["tell"] is None or second["tell"]["event"] != event
    assert untold(checkpoints) is None


def test_a_refusal_the_hub_takes_reaches_the_session_with_the_next_report_once(checkpoints: Checkpoints) -> None:
    """Review 1 of #3843: the hub takes the refusal in its own pass, and the notice of it is not lost - it is kept with
    the state, the link stays assigned, the next report tells it once and the one after it does not."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert hub_rows(checkpoints)[-1] == ("refused", "hub", None, None)
    assert untold(checkpoints)["event"] == "refused"
    assert assignment(checkpoints) is not None
    told_once(checkpoints, "refused")


def test_a_refusal_and_the_next_order_of_the_hub_keep_the_notice_for_the_next_report(
    checkpoints: Checkpoints,
) -> None:
    """The outcome and the new order are kept at once (the head was pushed over): the notice of the refused old head
    still reaches the session once."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "stale_head")
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    assert hub_pass(checkpoints) == 1
    assert state_of(checkpoints)[0] == "merging"
    assert untold(checkpoints)["event"] == "refused"
    first = reported(checkpoints)
    assert (first["tell"]["event"], first["tell"]["head_key"]) == ("refused", HEAD)
    assert reported(checkpoints)["tell"] is None
    assert untold(checkpoints) is None


def test_a_stop_the_hub_takes_reaches_the_session_once_and_orders_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The third refusal of one head stops the link in the hub's own pass: the notice `stopped` reaches the session
    with the next report once, and no later pass orders anything for the stopped link (ADR-695 section 7). The
    coordinator's step of the pull request is due at once (`noted`; red before: it waited for a sweep)."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = 2 WHERE tag = %s", TAG)
    end(checkpoints, ident, "refused", "github_refused")
    assert notes.take()[0] == []  # an order is no end
    assert hub_pass(checkpoints) == 0
    assert notes.take()[0] == [(repo_of(checkpoints), NUMBER)]
    assert state_of(checkpoints)[:2] == ("stopped", "stopped")
    assert untold(checkpoints)["event"] == "stopped"
    assert assignment(checkpoints) is not None  # assigned for the notice alone
    told_once(checkpoints, "stopped")
    assert assignment(checkpoints) is None  # nothing is left to report
    for _ in range(3):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1
    assert state_of(checkpoints)[:2] == ("stopped", "stopped")


def stopped_by_the_hub(checkpoints: Checkpoints) -> None:
    """The third refusal of one head stopped the link."""
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = 2 WHERE tag = %s", TAG)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:2] == ("stopped", "stopped")
    hubdecide.WAITING.clear()


def test_a_new_head_starts_a_link_the_hub_stopped_again(checkpoints: Checkpoints) -> None:
    """The hub stopped the link for the refusals of one head: the same head stays stopped, also with new facts, and a
    new finished head is decided anew in the hub's own pass and handed over (red before: it stayed stopped for ever).
    Each hold of the core's other merge paths sees the link open again as well (`merging.requests.OPEN_LINK`)."""
    stopped_by_the_hub(checkpoints)
    finished(checkpoints, facts(facts_key=OTHER_FACTS))
    assert hub_pass(checkpoints) == 0
    assert (requests(checkpoints), assignment(checkpoints) is not None) == (1, True)  # assigned for its notice alone
    assert open_links(checkpoints) == 0
    view = {name: shown(checkpoints)[name] for name in ("effective", "state", "reason", "refusals")}
    assert view == {"effective": False, "state": "stopped", "reason": "stopped", "refusals": 3}
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    assert open_links(checkpoints) == 1
    # shown as the link the hub decides next, not as stopped (red before: effective and stopped at once)
    view = {name: shown(checkpoints)[name] for name in view}
    assert view == {"effective": True, "state": "waiting", "reason": "not_read_yet", "refusals": 0}
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 2
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert refusals_of(checkpoints) == ("merging", 0)


@pytest.mark.parametrize("told_before", [False, True])
@pytest.mark.parametrize("build", [False, True])
def test_a_new_head_after_a_stop_is_handed_over_by_the_first_pass_that_sees_it(
    checkpoints: Checkpoints, build: bool, told_before: bool
) -> None:
    """The first pass that sees the new head hands it over and keeps its order (red before: the answer still showed the
    link as before the decision, so the pass took its own order back): the pass of the new head's build, and the sweep
    of a hub that started again and remembers nothing. The notice of the stop may be told already or not: it reaches the
    session exactly once, and the device's report shows the order."""
    stopped_by_the_hub(checkpoints)  # the hub's memory is empty from here on, as after a restart
    if told_before:
        told_once(checkpoints, "stopped")
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    options: dict[str, Any] = {"pulls": [(repo_of(checkpoints), NUMBER)]} if build else {}
    assert hub_pass(checkpoints, **options) == 1
    assert requests(checkpoints) == 2
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert refusals_of(checkpoints) == ("merging", 0)
    assert [row[0] for row in hub_rows(checkpoints)].count("ordered") == 2
    assert (untold(checkpoints) is None) is told_before
    first = reported(checkpoints)
    assert (first["state"], first["reason"]) == ("merging", None)
    if told_before:
        assert first["tell"] is None
    else:
        assert (first["tell"]["event"], first["tell"]["head_key"]) == ("stopped", HEAD)
    assert reported(checkpoints)["tell"] is None
    assert requests(checkpoints) == 2


def test_a_new_head_after_a_stop_that_misses_a_condition_is_not_ordered_and_says_why(checkpoints: Checkpoints) -> None:
    """The stop of the old head lifts no condition of the new one: with a failed guard nothing is ordered, and the
    device's report names that condition (red before: `not_read_yet`, as if no decision had been made)."""
    stopped_by_the_hub(checkpoints)
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS, guard="failure", guard_source="approval"))
    found = reported(checkpoints)
    assert (found["state"], found["reason"]) == ("waiting", "guard")
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("off_first", [True, False])
def test_a_new_head_never_lifts_a_persons_off(checkpoints: Checkpoints, off_first: bool) -> None:
    """A person's `off` is a setting, no end of the hub: the new head of a stopped link that was set off, before the
    new head or after it, is neither decided nor handed over, by the sweep or by the pass of its build."""
    stopped_by_the_hub(checkpoints)
    if off_first:
        assert setting(checkpoints, "off")[0] == 200
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    if not off_first:
        assert setting(checkpoints, "off")[0] == 200
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints, pulls=[(repo_of(checkpoints), NUMBER)]) == 0
    assert requests(checkpoints) == 1
    assert shown(checkpoints)["effective"] is False


def open_links(checkpoints: Checkpoints) -> int:
    """The links of the pull request auto-merge would still take (`merging.requests.OPEN_LINK`)."""
    statement = merge_requests.OPEN_LINK.format(repo="p.repo_id", number="p.number")
    [(count,)] = checkpoints.outbox.desk.rows(
        f"SELECT (SELECT count(*) FROM {statement}) FROM hub.core_pull p WHERE p.number = %s", NUMBER
    )
    return int(count)


def test_a_merge_the_hub_takes_reaches_the_session_once(checkpoints: Checkpoints) -> None:
    ident = handed(checkpoints)
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert untold(checkpoints)["event"] == "merged"
    told_once(checkpoints, "merged")


def test_a_report_of_a_link_the_device_cannot_open_keeps_the_notice(checkpoints: Checkpoints) -> None:
    """Review 2 of #3843, finding 2: a device that cannot open the link reports it `checking` with the reason
    `unopened` and hands no tell to the session (`agent_runner.github.watch.answered`); such a report hands the kept
    notice not over and consumes it not (`store.Report.unopened`), so the link stays assigned and the first report of a
    device that opens the link again tells it once."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert untold(checkpoints)["event"] == "refused"
    for _ in range(2):
        [found] = full(checkpoints, item("checking", reason="unopened", auto_merge={"attempt": None}))
        assert found is not None
        assert found["tell"] is None or found["tell"]["event"] != "refused"
        assert untold(checkpoints)["event"] == "refused"
        assert assignment(checkpoints) is not None
    told_once(checkpoints, "refused")


def test_a_guard_a_device_cannot_open_the_link_for_is_told_after_the_kept_refusal(checkpoints: Checkpoints) -> None:
    """Review 2 of #4109, finding A: the hub keeps a refusal, and the guard of the head fails since. A device that
    cannot open the link hands no tell to the session, so its report marks the guard as told no more than the refusal
    (`State.told_key`): the next report of a device that opens the link tells the refusal, the one after it the guard,
    each once. Red on 104dbc05: the report of `unopened` set `told_key`, so the guard was never told."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert untold(checkpoints)["event"] == "refused"
    finished(checkpoints, facts(guard="failure", guard_source="approval", facts_key=OTHER_FACTS))
    [unopened] = full(checkpoints, item("checking", reason="unopened", auto_merge={"attempt": None}))
    assert unopened["tell"] is None or unopened["tell"]["event"] != "refused"
    [(told_key,)] = checkpoints.outbox.desk.rows("SELECT told_key FROM hub.auto_merge_state WHERE tag = %s", TAG)
    assert told_key is None or not str(told_key).endswith(" guard")  # nothing was handed to the session
    first = reported(checkpoints)
    assert (first["tell"]["event"], first["tell"]["head_key"]) == ("refused", HEAD)
    second = reported(checkpoints)
    assert second["tell"] is not None
    assert (second["tell"]["event"], second["tell"]["reason"]) == ("waiting", "guard")
    third = reported(checkpoints)
    assert third["tell"] is None or third["tell"]["reason"] != "guard"


def test_a_later_merge_a_report_tells_drops_the_kept_refusal(checkpoints: Checkpoints) -> None:
    """Hint of Review 1 of #3843 (cb911781): the hub keeps the refusal of the old head and orders the new one; the
    executor merges the new head, and the device's report takes that merge itself. It tells the merge and drops the
    kept refusal, so the session is never told an old refusal after the later merge."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "stale_head")
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    assert hub_pass(checkpoints) == 1
    assert untold(checkpoints)["event"] == "refused"
    [(second,)] = checkpoints.outbox.desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    end(checkpoints, second, "merged", None)
    first = reported(checkpoints)
    assert (first["tell"]["event"], first["tell"]["head_key"]) == ("merged", NEW_HEAD)
    assert untold(checkpoints) is None
    later = reported(checkpoints)
    assert later["tell"] is None or later["tell"]["event"] not in {"merged", "refused"}


def test_a_kept_notice_of_a_closed_task_keeps_no_link_assigned(checkpoints: Checkpoints) -> None:
    """Hint of Review 1 of #3843 (cb911781): a closed task is told nothing, so its kept notice is no pending outcome -
    the watch assigns the link no longer (`store.OUTCOME_PENDING`, the third part of `watch._FOUND`)."""
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = 2 WHERE tag = %s", TAG)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert untold(checkpoints)["event"] == "stopped"
    assert assignment(checkpoints) is not None
    [(task,)] = checkpoints.outbox.desk.rows("SELECT task_id FROM hub.pr_link WHERE tag = %s", TAG)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert [entry for entry in watched(checkpoints)["items"] if entry["tag"] == TAG] == []


def test_a_request_a_person_cancelled_is_not_ordered_again_by_the_hub(checkpoints: Checkpoints) -> None:
    """A person cancelled the executor's request: the hub's pass takes it as a refusal of the head's facts and orders
    nothing again on the same facts, pass after pass."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "cancelled", "cancelled")
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    for _ in range(3):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


@pytest.mark.parametrize(("state", "reason"), [("refused", "grant_revoked"), ("cancelled", "cancelled")])
def test_a_link_whose_request_gave_way_is_ordered_again_once_the_persons_request_ended(
    checkpoints: Checkpoints, state: str, reason: str
) -> None:
    """ADR-1660 section 4: a person's request takes the place of the hub's, then ends without the merge (its grant
    ended, or the person cancelled it) on unchanged facts. While it lives the hub orders nothing beside it; afterwards
    the next pass orders the head again, exactly once, and no round counts as a refusal, however many follow (red
    before: the first one refused the head's facts for good)."""
    handed(checkpoints)
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id)[0] == 200
    for done in range(1, store.MAX_REFUSALS + 2):
        status, body = ask(checkpoints, writer, NUMBER, head_sha=sha_of(HEAD))
        assert status == 200, body
        for _ in range(2):
            hubdecide.WAITING.clear()
            assert hub_pass(checkpoints) == 0
            assert state_of(checkpoints)[:3] == ("waiting", "outdated", False)
        assert requests(checkpoints) == 2 * done
        end(checkpoints, body["id"], state, reason)
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 1
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
        assert requests(checkpoints) == 2 * done + 1
        assert refusals_of(checkpoints) == ("merging", 0)


def refused_by_the_queue(checkpoints: Checkpoints) -> None:
    """The hub's queue refuses the next order of the link for a reason that is neither a freeze nor another live
    request (a release base it never takes, as `test_executor_handover.py` refuses it)."""
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET base = 'main' WHERE number = %s", NUMBER)


def refusals_of(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, refusals FROM hub.auto_merge_state WHERE tag = %s", TAG)
    return tuple(row)


@pytest.mark.parametrize("earlier", [0, 2])
def test_a_first_order_the_queue_refuses_is_rolled_back_in_the_hubs_pass(
    checkpoints: Checkpoints, woken: list[str], decisions: list[Any], earlier: int
) -> None:
    """Review 2 of #3843, finding 1: the queue refuses the hub's first order (the facts moved between the read and the
    hand-over). Its `outdated` is no outcome of an attempt handed over before, so the pass rolls the decision back as
    before #3843: no event, no refusal counted, nothing counted as handed - and after two earlier refusals of the head
    the link is never stopped for the queue's answer, however many passes follow."""
    ready(checkpoints)
    core_repo(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = %s WHERE tag = %s", earlier, TAG)
    before = refusals_of(checkpoints)
    refused_by_the_queue(checkpoints)
    finished(checkpoints, facts())
    woken.clear()
    decisions.clear()  # the first report of `core_repo` decided once already
    for _ in range(4):
        hubdecide.WAITING.clear()
        assert hub_pass(checkpoints) == 0
    assert len(decisions) == 4  # decided every pass, and rolled back every time
    assert refusals_of(checkpoints) == before
    assert requests(checkpoints) == 0
    assert hub_rows(checkpoints) == []
    assert woken == []  # nothing reached the executor


def test_an_outcome_followed_by_an_order_the_queue_refuses_is_rolled_back_in_the_hubs_pass(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #3843, finding 1: the outcome of an attempt handed over before and a new order the queue refuses come
    in one decision: the order never reached the executor, so the pass keeps none of it and counts nothing; once the
    queue takes the order, the pass keeps the outcome and the order."""
    ident = handed(checkpoints)
    end(checkpoints, ident, "refused", "stale_head")
    finished(checkpoints, facts(head_key=NEW_HEAD, facts_key=OTHER_FACTS))
    refused_by_the_queue(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert hub_rows(checkpoints) == [("ordered", "hub", None, None)]
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET base = 'develop' WHERE number = %s", NUMBER)
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 1
    assert hub_rows(checkpoints) == [
        ("ordered", "hub", None, None),
        ("refused", "hub", None, None),
        ("ordered", "hub", None, None),
    ]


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
    assert waits(checkpoints)
    woken.clear()
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    assert hubdecide.JOB in woken
    assert waits(checkpoints) == set()
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_person_taking_back_off_decides_the_link_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    assert setting(checkpoints, "off")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert waits(checkpoints)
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
    assert waits(checkpoints)
    assert switch(checkpoints, enabled=True, identity=identity)[0] == 200
    assert hub_pass(checkpoints) == 1


def test_a_new_merge_order_decides_the_link_at_once(checkpoints: Checkpoints) -> None:
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(**UNCLASSED))
    assert hub_pass(checkpoints) == 0  # a head in no class waits for a person's order
    assert waits(checkpoints)
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, body
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[1] == "merge_order"


def test_ending_a_merge_order_decides_the_links_again_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    """The end of a merge order (the route) makes every waiting pull request due and wakes the sweep after its commit,
    so the hub's stop of the order's attempts and the links it no longer covers are decided at once."""
    task, _session, _identity = ready(checkpoints)
    status, made = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, made
    now = checkpoints.outbox.desk.hub.clock()
    put_to_wait((uuid4(), 9), now, [str(checkpoints.scene.wg)])
    woken.clear()
    assert end_order(checkpoints, made["id"])[0] == 200
    assert waits(checkpoints) == set()
    assert woken == [hubdecide.JOB]


def test_saving_a_merge_rule_decides_the_links_again_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    """A merge rule saved (the route) may let a held link pass: every waiting pull request is due after the commit and
    the sweep woken; a save that changes nothing wakes nothing."""
    seed_of(checkpoints).repo(AGENT)
    now = checkpoints.outbox.desk.hub.clock()
    put_to_wait((uuid4(), 9), now)
    woken.clear()
    assert put_rule(checkpoints)[0] == 200
    assert waits(checkpoints) == set()
    assert woken == [hubdecide.JOB]
    put_to_wait((uuid4(), 9), now)
    woken.clear()
    assert put_rule(checkpoints)[0] == 200  # the same rule again: nothing changed
    assert len(waits(checkpoints)) == 1
    assert woken == []


def test_a_persons_setting_wakes_the_links_of_every_workgroup(checkpoints: Checkpoints, woken: list[str]) -> None:
    """Review 1 of #3843: an `off` and a person's wait hold the pull request for the links of every workgroup
    (`store.PULL_OFF`), so a person's setting makes the pull requests of every workgroup due, not only its own."""
    ready(checkpoints)
    now = checkpoints.outbox.desk.hub.clock()
    put_to_wait((uuid4(), 9), now, [str(uuid4())])
    woken.clear()
    assert setting(checkpoints, "off")[0] == 200
    assert waits(checkpoints) == set()
    assert hubdecide.JOB in woken


def test_a_link_still_held_stays_left_alone_after_a_write_of_another_workgroup(checkpoints: Checkpoints) -> None:
    """`again` makes due only the pull requests the write concerns: another workgroup's setting keeps this one
    waiting."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    assert hub_pass(checkpoints) == 0
    kept = waits(checkpoints)
    assert kept
    hubdecide.again(wg=uuid4())
    hubdecide.again(repo=uuid4())
    assert kept == waits(checkpoints)
    hubdecide.again(repo=repo_of(checkpoints))
    assert waits(checkpoints) == set()
    assert hub_pass(checkpoints) == 0  # decided again, and still held by its red guard
    assert requests(checkpoints) == 0


def test_a_write_during_a_pass_is_never_lost(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """Review 1 of #3843 (cb911781): a write calls `again` after the pass read its candidates and before it settles
    them; the pass lets none wait (`_GENERATION`), so the next pass decides the link again at once instead of after
    `TRIED_SECONDS`."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    real = hubdecide._candidates
    writes: list[int] = []

    def read_then_written(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        hubdecide.again(wg=uuid4())  # a write of any scope, between the read and the settling
        writes.append(1)
        return found

    monkeypatch.setattr(hubdecide, "_candidates", read_then_written)
    assert hub_pass(checkpoints) == 0
    assert writes
    assert waits(checkpoints) == set()
    assert hubdecide.JOB in woken
    monkeypatch.setattr(hubdecide, "_candidates", real)
    assert hub_pass(checkpoints) == 0  # decided again, still held by its red guard, and now it waits
    assert waits(checkpoints)


@pytest.mark.usefixtures("woken")
def test_settling_with_a_stale_generation_lets_nothing_wait() -> None:
    now = parse_time("2026-12-28T10:00:00.000Z")
    pull = (uuid4(), 1)
    read = hubdecide.Read(taken=[pull], pulled={pull: now}, examined={pull: set()})
    generation = hubdecide._generation()
    hubdecide.again(every=True)
    hubdecide._settle(read, set(), set(), now, generation)
    assert hubdecide._taken(now) == [pull]
    hubdecide._settle(read, set(), set(), now, hubdecide._generation())
    assert waiting_at(now) == {pull}


@pytest.mark.usefixtures("woken")
def test_an_older_pass_never_lets_a_live_attempt_wait() -> None:
    """Review 1 of #4209 at 0d8224c9: a build's pass hands an attempt over after a sweep took its snapshot, which read
    the pull request's links still waiting; the sweep settles after it and keeps the live attempt (`_mark`), so its end
    is asked in turn instead of after `TRIED_SECONDS`. A pass whose snapshot came after the attempt settles it."""
    now = parse_time("2026-12-28T10:00:00.000Z")
    pull = (uuid4(), 1)
    read = hubdecide.Read(taken=[pull], pulled={pull: now}, examined={pull: set()})
    generation, mark = hubdecide._generation(), hubdecide._mark()  # the sweep, before its snapshot
    hubdecide._settle(read, set(), {pull}, now, hubdecide._generation(), mark=hubdecide._mark())  # the build's pass
    hubdecide._settle(read, set(), set(), now, generation, mark=mark)
    assert hubdecide.WAITING[pull].live
    hubdecide._settle(read, set(), set(), now, hubdecide._generation(), mark=hubdecide._mark())  # a later snapshot
    assert not hubdecide.WAITING[pull].live
    assert pull in waiting_at(now)


FIRST = ("wg", 1, "first")
SECOND = ("wg", 1, "second")
NOW = parse_time("2026-12-28T10:00:00.000Z")


def split(pull: Any) -> Any:
    """A pass that read both links of `pull` and decided only the first (`DECIDE_PER_PASS`, a lock)."""
    found = [(FIRST, NOW, pull)]
    return hubdecide.Read(taken=[pull], pulled={pull: NOW}, examined={pull: {FIRST, SECOND}}, found=found)


def through(pull: Any) -> Any:
    """A pass that read and decided both links of `pull` without an order."""
    found = [(FIRST, NOW, pull), (SECOND, NOW, pull)]
    return hubdecide.Read(taken=[pull], pulled={pull: NOW}, examined={pull: {FIRST, SECOND}}, found=found)


@pytest.mark.usefixtures("woken")
def test_a_split_pull_request_due_again_is_due_now_in_its_turn() -> None:
    """Review 2 of #4209 at ac436270, finding 3: a pass splits a pull request that was due again; it is due now with
    its turn, so one woken later never overtakes it."""
    pull, woken = (uuid4(), 1), (uuid4(), 2)
    hubdecide.WAITING[pull] = hubdecide.Waiting(NOW, 1, again=True, until=NOW - timedelta(seconds=1))
    hubdecide._settle(split(pull), {FIRST}, set(), NOW, hubdecide._generation())
    entry = hubdecide.WAITING[pull]
    assert (entry.again, entry.until, entry.turn, entry.decided) == (False, None, 1, frozenset({FIRST}))
    hubdecide.WAITING[woken] = hubdecide.Waiting(NOW, 2)
    assert hubdecide._taken(NOW)[0] == pull


@pytest.mark.usefixtures("woken")
def test_a_pull_request_a_pass_took_but_never_reached_stays_due_again() -> None:
    """Review 1 of #4320 at 3eb9e02f, finding 1: a pass took a pull request that was due again but ended (a lock,
    `DECIDE_PER_PASS`, `HAND_OVERS_PER_PASS`) before its first link; it stays due again, so one a write wakes later
    stands ahead of it."""
    pull, woken = (uuid4(), 1), (uuid4(), 2)
    hubdecide.WAITING[pull] = hubdecide.Waiting(NOW, 1, again=True, until=NOW - timedelta(seconds=1))
    taken = hubdecide.Read(taken=[pull], pulled={pull: NOW}, examined={pull: {FIRST, SECOND}})
    hubdecide._settle(taken, set(), set(), NOW, hubdecide._generation(), mark=hubdecide._mark())
    entry = hubdecide.WAITING[pull]
    assert (entry.again, entry.until, entry.turn) == (True, NOW - timedelta(seconds=1), 1)
    hubdecide.WAITING[woken] = hubdecide.Waiting(NOW - timedelta(hours=1), 2)  # woken with an older build
    assert hubdecide._taken(NOW) == [woken, pull]


@pytest.mark.usefixtures("woken")
def test_an_older_pass_never_lets_a_split_a_builds_pass_left_due_wait() -> None:
    """Review 1 of #4209 at ac436270, finding 4a: after the hub's Ready the build carries its facts (`hubfacts._carry`)
    and its own pass splits the pull request after a sweep took its snapshot; the sweep, which decided both links on the
    state before, settles after it and leaves it due, so it waits no `TRIED_SECONDS`."""
    pull = (uuid4(), 1)
    generation, mark = hubdecide._generation(), hubdecide._mark()  # the sweep, before its snapshot
    hubdecide._settle(split(pull), {FIRST}, set(), NOW, hubdecide._generation(), mark=hubdecide._mark())
    hubdecide._settle(through(pull), {FIRST, SECOND}, set(), NOW, generation, mark=mark)
    assert hubdecide._taken(NOW) == [pull]


@pytest.mark.usefixtures("woken")
def test_a_newer_pass_that_settles_after_an_older_one_is_kept() -> None:
    """Review 1 of #4320 at 3eb9e02f, finding 2: the reversed order. A sweep takes its mark, then a build's own pass
    takes a later one and sees newer facts; the sweep settles first (on the older state its pull request waits), the
    build's pass after it splits the pull request: its result counts, as its snapshot is the newer one
    (`Waiting.settled` holds the settling pass's mark, not the turn of its settling), so the ready link waits no
    `TRIED_SECONDS`."""
    pull = (uuid4(), 1)
    generation, mark = hubdecide._generation(), hubdecide._mark()  # the sweep, before its snapshot
    builds, later = hubdecide._generation(), hubdecide._mark()  # the build's pass, after it
    hubdecide._settle(through(pull), {FIRST, SECOND}, set(), NOW, generation, mark=mark)
    assert hubdecide._taken(NOW) == []  # the sweep let it wait
    hubdecide._settle(split(pull), {FIRST}, set(), NOW, builds, mark=later)
    assert hubdecide._taken(NOW) == [pull]


@pytest.mark.usefixtures("woken")
def test_a_pass_that_took_the_outcome_makes_a_newer_live_entry_due() -> None:
    """Review 1 of #4209 at ac436270, finding 4e: a build's pass hands an attempt over after a sweep's mark, the attempt
    ends before the sweep's snapshot, and the sweep takes its outcome (`ended`): the pull request is due now, not asked
    for its live attempt one more round."""
    pull = (uuid4(), 1)
    generation, mark = hubdecide._generation(), hubdecide._mark()
    handed = hubdecide.Read(taken=[pull], pulled={pull: NOW}, examined={pull: set()})
    hubdecide._settle(handed, set(), {pull}, NOW, hubdecide._generation(), mark=hubdecide._mark())
    assert hubdecide.WAITING[pull].live
    hubdecide._settle(through(pull), {FIRST, SECOND}, set(), NOW, generation, mark=mark, ended={pull})
    assert hubdecide._taken(NOW) == [pull]


def test_a_new_build_of_a_due_pull_request_skips_none_of_its_links() -> None:
    """Review 1 of #4209 at ac436270, finding 4b: the windows find a newer build of a due pull request a pass split
    (`_enter`): the links that pass decided were decided on the older build, so the next pass skips none of them."""
    pull = (uuid4(), 1)
    hubdecide.WAITING[pull] = hubdecide.Waiting(NOW, 1, decided=frozenset({FIRST}), generation=hubdecide._generation())
    hubdecide._enter({pull: NOW + timedelta(seconds=1)}, NOW)
    entry = hubdecide.WAITING[pull]
    assert (entry.built, entry.turn, entry.decided) == (NOW + timedelta(seconds=1), 1, frozenset())


OLD_BUILD, NEW_BUILD = NOW - timedelta(minutes=10), NOW - timedelta(minutes=5)
OUTCOMES = ("ordered", "live", "waiting", "refused", "split", "not reached", "ended", "removed")
"""What one pass did with the pull request of the links `FIRST` and `SECOND`: handed the attempt of `SECOND` over; went
through it and saw a live attempt (of `SECOND`); went through it without an order (it waits); went through it and the
executor's queue refused the hand-over of `SECOND` (rolled back, `_unhanded_order`); decided `FIRST`, then a lock at
`SECOND` ended it (or `DECIDE_PER_PASS`, its share of `HAND_OVERS_PER_PASS`); a lock at `FIRST` ended it before any
link; took the outcome of `FIRST` and the queue refused the hand-over of `SECOND` (Review 2 of #4320, finding 2); read
it no longer finished (a pull request merged, closed or pushed over)."""
LOWER_NEWER = (NEW_BUILD, OLD_BUILD)
BUILDS = ((OLD_BUILD, OLD_BUILD), (OLD_BUILD, NEW_BUILD), (NEW_BUILD, NEW_BUILD), LOWER_NEWER)
"""The builds the pass of the lower and the pass of the higher mark read. A pass takes its mark before its snapshot
begins, so the lower mark may read the newer build (`LOWER_NEWER`): its snapshot began after the build's commit, and
then the build's own pass takes a mark above both (`Waiting` rule 1), the third pass of `THIRD`."""
THIRD = ("first", "between", "last")
"""Where the third pass of `LOWER_NEWER` settles among the other two: the build's own pass of the newer build, which a
lock ended before its first link (`not reached`, the outcome that writes least)."""
STARTS = ("none", "due now", "due again")
NAMED = ("none", "older", "newer")
"""Which pass is a build's own pass (`Read.named`, `decide_finished` with `pulls`): its build may carry facts under the
same build time (`hubfacts._carry` after the hub's Ready), so on the same build it is a carried Ready."""


def one_pass(pull: Any, outcome: str, built: Any, *, named: bool) -> tuple[Any, set[Any], set[Any], set[Any]]:
    """The read, the links decided, the pull requests ordered and those whose outcome was taken of one pass."""
    found = [(FIRST, built, pull), (SECOND, built, pull)]
    decided = {FIRST, SECOND}
    if outcome == "split":
        found, decided = found[:1], {FIRST}
    elif outcome == "not reached":
        decided = set()
    live = {pull} if outcome == "live" else set()
    # develop before Review 2 of #4320 has no `named`: there every pass reads as a sweep
    extra: dict[str, Any] = {"named": named} if "named" in hubdecide.Read.__dataclass_fields__ else {}
    if outcome == "removed":
        read = hubdecide.Read(taken=[pull], **extra)
    else:
        examined = {pull: {FIRST, SECOND}}
        read = hubdecide.Read(taken=[pull], pulled={pull: built}, found=found, examined=examined, live=live, **extra)
    return read, decided, {pull} if outcome == "ordered" else set(), {pull} if outcome == "ended" else set()


def kind(entry: Any) -> str:
    """Where the entry stands after both passes."""
    if entry is None:
        return "gone"
    if entry.live:
        return "live"
    if entry.until is None:
        return "due now"
    return "due again" if entry.until <= NOW else "waits"


def marked(pull: Any, *, named: bool) -> int:
    """The mark a pass takes before its snapshot (`_mark`); a build's own pass names its pull request, whose skipped
    links its mark voids (`Waiting` rule 7, the carry revision; develop before it names none)."""
    if named and "carried" in inspect.signature(hubdecide._mark).parameters:
        return hubdecide._mark([pull])
    return hubdecide._mark()


def interleaved(
    start: str, older: str, newer: str, builds: Any, *, older_first: bool, named: str = "none", third: str | None = None
) -> tuple[Any, Any, bool]:
    """Two passes that overlap - both marks before both settlings - settled in one order, and the third pass of
    `THIRD` where `third` says where it settles: the entry before and after, and whether a pass whose mark is below a
    build's own pass wrote skipped links on the way, which a sweep reading at that moment would skip although the build
    may carry new facts under the same build time (`Waiting` rules 7 and 8, Review 2 of #4426)."""
    hubdecide.WAITING.clear()
    hubdecide._GONE.clear()
    pull = (uuid4(), 1)
    if start != "none":
        due_again: dict[str, Any] = {"again": True, "until": NOW - timedelta(seconds=1)} if start == "due again" else {}
        hubdecide.WAITING[pull] = hubdecide.Waiting(OLD_BUILD, next(hubdecide._TURNS), **due_again)
    before = hubdecide.WAITING.get(pull)
    generation = hubdecide._generation()
    first = (one_pass(pull, older, builds[0], named=named == "older"), marked(pull, named=named == "older"))
    second = (one_pass(pull, newer, builds[1], named=named == "newer"), marked(pull, named=named == "newer"))
    passes = [first, second] if older_first else [second, first]
    if third is not None:  # the build's own pass of the newer build, its mark above both
        carried = (one_pass(pull, "not reached", NEW_BUILD, named=True), marked(pull, named=True))
        passes.insert(THIRD.index(third), carried)
    carries = [mark for (read, *_rest), mark in passes if read.named]
    with_ended = "ended" in inspect.signature(hubdecide._settle).parameters  # develop has no `ended`
    stale = False
    for (read, decided, ordered, ended), mark in passes:
        extra: dict[str, Any] = {"ended": ended} if with_ended else {}
        cached: frozenset[Any] = getattr(hubdecide.WAITING.get(pull), "decided", frozenset())
        hubdecide._settle(read, decided, ordered, NOW, generation, mark=mark, **extra)
        written: frozenset[Any] = getattr(hubdecide.WAITING.get(pull), "decided", frozenset())
        stale = stale or (bool(written) and written != cached and any(mark < carry for carry in carries))
    return before, hubdecide.WAITING.get(pull), stale


def broken(
    start: str, older: str, newer: str, builds: Any, *, before: Any, entry: Any, named: str, third: str | None = None
) -> list[str]:
    """The invariants the entry breaks after the passes and in the sweep after them (`next_sweep`)."""
    passes = ((older, builds[0]), (newer, builds[1]), *((("not reached", NEW_BUILD),) if third else ()))
    read = [built for outcome, built in passes if outcome != "removed"]
    top = max(read) if read else OLD_BUILD
    attempt = "ordered" in (older, newer) or newer == "live"
    if entry is None:
        # only the newest read may find it no longer finished, and never while an attempt handed over is live
        return [] if newer == "removed" and older != "ordered" and third is None else ["disappeared"]
    found = kind(entry)
    held = {"live", "due now"}
    out: list[str] = []
    if attempt and found not in held:
        out.append("live attempt forgotten")
    if newer == "split" and found not in held:
        out.append("newer result lost")
    if not entry.live and entry.built < top:
        out.append("older build written back")
    newly = start == "none" or top > OLD_BUILD or named == "newer"
    if newer in ("split", "not reached") and newly and found not in held:
        out.append("newly built one not due now")
    if named == "newer" and newer in ("split", "not reached") and found == "waits":
        out.append("carried Ready made to wait")  # Review 2 of #4320, finding 3
    if older == "split" and newer == "not reached" and builds[0] == builds[1] and found not in held:
        out.append("split not due now")
    # a link the next sweep skips was decided by a pass on the entry's build
    allowed = {key for outcome, built in passes if built == entry.built for key in links(outcome)}
    if not entry.decided <= allowed:
        out.append("decided on another build")
    unreached = older == newer == "not reached" and builds == (OLD_BUILD, OLD_BUILD) and named == "none"
    if unreached and before is not None and (found, entry.turn) != (kind(before), before.turn):
        out.append("not reached but moved")
    if attempt:
        out += next_sweep(entry, top)
    return out


def next_sweep(entry: Any, top: Any) -> list[str]:
    """The sweep after both passes, once the attempt of `SECOND` ended (Review 2 of #4320, finding 2): `_asked_live`
    makes a live entry due now, so the sweep must take it and read `SECOND`, which `_candidates` skips while the entry
    names it decided on the build it reads (`top`) in the same generation (`Waiting.decided`)."""
    if entry.live:
        entry = entry._replace(live=False, turn=next(hubdecide._TURNS))  # `_asked_live`: the attempt ended
    out: list[str] = []
    if not hubdecide._due(entry, NOW):
        out.append("ended attempt waits")
    same = (entry.generation, entry.built) == (hubdecide._generation(), top)
    if same and SECOND in entry.decided:
        out.append("ended attempt skipped")
    return out


def links(outcome: str) -> set[Any]:
    """The links a pass with this outcome decided (`one_pass`)."""
    return {"split": {FIRST}, "not reached": set(), "removed": set()}.get(outcome, {FIRST, SECOND})


def overlaps() -> Iterator[tuple[str, str, str, Any, bool, str, str | None]]:
    """Every scene of `test_two_overlapping_passes_keep_every_invariant`: start, outcomes, builds, order, named pass and
    the place of the third pass, which comes only where the lower mark read the newer build (`LOWER_NEWER`). The lower
    mark may be a build's own pass there too: the pass of the older build takes its mark after that build's commit, and
    its snapshot may begin after the newer build's commit, while the higher mark's began before it (Review 1 and 2 of
    #4426)."""
    for start, older, newer, builds, older_first, named in itertools.product(
        STARTS, OUTCOMES, OUTCOMES, BUILDS, (True, False), NAMED
    ):
        for third in THIRD if builds == LOWER_NEWER else (None,):
            yield start, older, newer, builds, older_first, named, third


@pytest.mark.usefixtures("woken")
def test_two_overlapping_passes_keep_every_invariant() -> None:
    """Review 1 of #4320 at 2fed9df8 and Review 2 of #4320: every order of two passes that overlap for one pull request
    - each with an outcome of `OUTCOMES` (locks at each of its two places, refused hand-overs, an outcome taken, a pull
    request removed) on the same or a newer build (`BUILDS`), either of them a build's own pass (`NAMED`, on the same
    build a carried Ready), from no entry, one due now or one due again - and the sweep after them (`next_sweep`) keep
    the invariants: a live attempt is never forgotten and its end is neither skipped nor left to wait, a newer
    snapshot's result is never lost to an older one, a newer build is never replaced by an older one, a split or newly
    built one is due now, a carried Ready never waits, nothing disappears that the newer read found, and a sweep that
    reached nothing moves nothing. Red at 3eb9e02f (a newer split lost, not reached but moved), at 2fed9df8 (an attempt
    handed over forgotten, an older build written back) and at b1ad6ace (an ended attempt skipped, a carried Ready made
    to wait, an entry an older read removed). Where the lower mark read the newer build, the build's own pass of that
    build settles as a third one in each place (`THIRD`, Review 1 of #4391). After every settling no pass whose mark is
    below a build's own pass has written skipped links, also where the pull request had no entry (Review 2 of #4426,
    red before `Waiting` rule 8). Prints both orders from one due now on one build."""
    failures: list[str] = []
    table: dict[tuple[bool, str, str], str] = {}
    for start, older, newer, builds, older_first, named, third in overlaps():
        before, entry, stale = interleaved(
            start, older, newer, builds, older_first=older_first, named=named, third=third
        )
        if start == "due now" and builds == (OLD_BUILD, OLD_BUILD) and named == "none":
            table[(older_first, older, newer)] = kind(entry)
        found = broken(start, older, newer, builds, before=before, entry=entry, named=named, third=third)
        for invariant in found + (["skipped links from before a carry"] if stale else []):
            build = {OLD_BUILD: "same", NEW_BUILD: "both newer"}[builds[0]] if builds[0] == builds[1] else "newer"
            build = "lower mark newer" if builds == LOWER_NEWER else build
            first = "older first" if older_first else "newer first"
            of = "" if named == "none" else f", the {named} a build's pass"
            of += "" if third is None else f", the third settles {third}"
            failures.append(f"{invariant}: from {start}, older {older}, newer {newer}, {build} build, {first}{of}")
    for older_first in (True, False):
        print(f"interleavings: {'older' if older_first else 'newer'} pass settles first (rows older, columns newer)")
        for older in OUTCOMES:
            print(f"interleavings: {older:>11} | " + " | ".join(table[(older_first, older, n)] for n in OUTCOMES))
    for invariant in sorted({failure.split(":")[0] for failure in failures}):
        print(f"interleavings: broken {invariant}: {sum(f.startswith(invariant) for f in failures)}")
    for failure in failures[:24]:
        print(f"interleavings: {failure}")
    assert failures == []


class _Reads:
    """A connection for the reads of a pass (`_named`, `_LINKS_OF`, `_LIVE_OF`) over pull requests in memory: their
    builds and their links to decide, none live; `tried` names the links `sweeps_until` tried, in order."""

    def __init__(self) -> None:
        self.built: dict[Any, Any] = {}
        self.links: dict[Any, list[str]] = {}
        self.rows: list[Any] = []
        self.tried: list[str] = []

    def execute(self, text: str, values: Any = None) -> Any:
        named = list(zip(values["repos"], values["numbers"], strict=True)) if isinstance(values, dict) else []
        if text == hubdecide._LINKS_OF:
            rows = [
                ("wg", 1, tag, turn, *pull)
                for turn, pull in enumerate(named, start=1)
                for tag in self.links.get(pull, [])
            ]
            self.rows = rows[: values["limit"]]
        elif text == hubdecide._LIVE_OF:
            self.rows = []
        else:  # `_named`; `SNAPSHOT` and `NO_JIT` name nothing
            self.rows = [(*pull, self.built[pull], True) for pull in named if pull in self.built]
        return self

    def fetchall(self) -> list[Any]:
        return self.rows


def sweeps_until(monkeypatch: pytest.MonkeyPatch, reads: _Reads, before: Any) -> int | None:
    """Sweeps of `decide_finished` over `reads` until its link `ready` is handed over, at most `CONTENDED_SWEEPS`;
    `before` runs before each sweep. A link `contended...` meets another transaction's lock at every try, a link
    `refused...` is a hand-over the executor's queue refuses (counted against `HAND_OVERS_PER_PASS`), `ready` is
    handed over."""

    @contextlib.contextmanager
    def transaction(_pool: Any) -> Iterator[_Reads]:
        yield reads

    def decide(_pool: Any, key: Any, _now: Any, tried: list[bool], **_kwargs: Any) -> list[str] | None:
        reads.tried.append(key[2])
        if key[2].startswith("contended"):
            raise psycopg.errors.LockNotAvailable("held")
        tried.append(True)
        if key[2].startswith("refused"):
            return None
        for links in reads.links.values():
            if key[2] in links:
                links.remove(key[2])  # handed over: its attempt is live, no link to decide
        return ["ordered"]

    monkeypatch.setattr("agent_hub.db.pool.transaction", transaction)
    monkeypatch.setattr(policy, "hands_over", lambda: True)  # the module `hubdecide` imports as `merging_policy`
    monkeypatch.setattr(heads, "expire", lambda *_args: [])  # the pass's own sign of age reads no `_Reads`
    monkeypatch.setattr(hubdecide, "_scan", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(hubdecide, "_asked_live", lambda *_args: None)
    monkeypatch.setattr(hubdecide, "_unlinked", lambda *_args: ([], []))
    monkeypatch.setattr(unlinked, "decide", lambda *_args: 0)
    monkeypatch.setattr(hubdecide, "_decided", decide)
    for sweep in range(1, CONTENDED_SWEEPS + 1):
        before(sweep)
        if hubdecide.decide_finished(None, lambda: NOW):
            return sweep
    return None


CONTENDED_SWEEPS = 10
"""The most sweeps of `sweeps_until`: one that has not handed the ready one over by then is printed as never."""


@pytest.mark.usefixtures("woken")
def test_a_lock_or_refusals_at_the_newest_place_never_end_the_pass_for_the_longest_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #4320, finding 1: the newest build takes the first place of every sweep (`_taken`). The longest due
    behind it is handed over in the first sweep all the same, when the newest one's link meets another transaction's
    lock in every sweep (lock), and when a new newest build with ten links whose hand-overs the queue refuses comes
    before every sweep (refusals). Red at b1ad6ace: the lock ended every pass and the refusals took all ten tries, so
    the ready one was never handed over. The newest one set aside at its lock tries no further link of it while the
    longest due is handed over (Review 2 of #4391). Prints the sweeps of each scene."""
    older = (uuid4(), 1)
    scenes: dict[str, int | None] = {}
    reads = _Reads()
    reads.built[older], reads.links[older] = OLD_BUILD, ["ready"]
    newest = (uuid4(), 2)
    reads.built[newest], reads.links[newest] = NEW_BUILD, ["contended", "behind"]
    hubdecide.WAITING.update({older: hubdecide.Waiting(OLD_BUILD, 1), newest: hubdecide.Waiting(NEW_BUILD, 2)})
    scenes["lock"] = sweeps_until(monkeypatch, reads, lambda _sweep: None)
    set_aside = reads.tried
    hubdecide.WAITING.clear()
    reads = _Reads()
    reads.built[older], reads.links[older] = OLD_BUILD, ["ready"]
    hubdecide.WAITING[older] = hubdecide.Waiting(OLD_BUILD, 1)

    def newer_build(sweep: int) -> None:
        pull, built = (uuid4(), 100 + sweep), NEW_BUILD + timedelta(seconds=sweep)
        reads.built[pull] = built
        reads.links[pull] = [f"refused-{sweep}-{link}" for link in range(hubdecide.HAND_OVERS_PER_PASS)]
        hubdecide.WAITING[pull] = hubdecide.Waiting(built, next(hubdecide._TURNS))

    scenes["refusals"] = sweeps_until(monkeypatch, reads, newer_build)
    print()
    for scene, taken in scenes.items():
        print(f"sweeps: {scene} {'never' if taken is None else taken}")
    assert scenes == {"lock": 1, "refusals": 1}
    assert set_aside == ["contended", "ready"]


@pytest.mark.usefixtures("woken")
@pytest.mark.parametrize("start", ["split cache", "no entry"])
@pytest.mark.parametrize("named_first", [True, False], ids=["build's pass settles first", "sweep settles first"])
def test_a_carried_ready_voids_the_links_a_split_cached_before_it(named_first: bool, start: str) -> None:
    """Review 2 of #4391: a sweep split the pull request and cached its first link (`Waiting.decided`); then the hub's
    Ready is carried under the same build time (`hubfacts._carry`) and the build's own pass takes its mark while a sweep
    that read before the carry still runs. That sweep settles after the mark and writes no cache back, and a newer
    sweep that reads before the build's pass settles skips no link (`Waiting` rule 7). The build's pass meets a lock,
    the newer sweep one at its first link, and in either order of their settling the pull request is due now with no
    link counted as decided, so the link decided before the carry is decided again and nothing waits `TRIED_SECONDS`
    on the carried Ready. Red before the carry revision: the older sweep restored the cache, the newer one skipped
    `FIRST`. Review 2 of #4426: the same three passes where the pull request had no entry when the carry took its mark,
    so the older sweep enters it first (`Waiting` rule 8); red before rule 8, as the older sweep entered `FIRST`."""
    pull = (uuid4(), 1)
    reads: Any = _Reads()
    reads.built[pull], reads.links[pull] = NOW, ["first", "second"]
    generation = hubdecide._generation()
    if start == "split cache":
        hubdecide._settle(split(pull), {FIRST}, set(), NOW, generation, mark=hubdecide._mark())
        assert hubdecide.WAITING[pull].decided == frozenset({FIRST})
    older = hubdecide._mark()  # a sweep that read before the carry and split the pull request as well
    carried = marked(pull, named=True)  # the build's own pass after the carried Ready
    hubdecide._settle(split(pull), {FIRST}, set(), NOW, generation, mark=older)
    assert hubdecide.WAITING[pull].decided == frozenset()
    newer = hubdecide._mark()
    read = hubdecide._candidates(reads, NOW, None)
    assert (read.before, [key for key, _built, _pull in read.found]) == ({}, [FIRST, SECOND])
    named = hubdecide.Read(taken=[pull], pulled={pull: NOW}, examined={pull: {FIRST, SECOND}}, named=True)
    passes = [(named, carried), (read, newer)]
    for settling, mark in passes if named_first else passes[::-1]:
        hubdecide._settle(settling, set(), set(), NOW, generation, mark=mark)
    entry = hubdecide.WAITING[pull]
    assert (kind(entry), entry.decided) == ("due now", frozenset())


@pytest.mark.usefixtures("woken")
def test_the_marks_of_pull_requests_without_an_entry_are_bounded_and_never_let_a_pass_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Waiting` rule 8: at most `WAITING_MAX` pull requests keep marks without an entry, the oldest is forgotten into
    the floor of all, so an older pass then enters the forgotten one due now without skipped links - it decides again
    and never skips -, and the marks leave once an entry is made."""
    monkeypatch.setattr(hubdecide, "WAITING_MAX", 1)
    first, second = (uuid4(), 1), (uuid4(), 2)
    generation, older = hubdecide._generation(), hubdecide._mark()
    carried = hubdecide._mark([first, second])
    assert ({second: carried}, [carried]) == (hubdecide._GONE, hubdecide._GONE_FLOOR)
    hubdecide._settle(split(first), {FIRST}, set(), NOW, generation, mark=older)
    entry = hubdecide.WAITING[first]
    assert (kind(entry), entry.decided, entry.settled) == ("due now", frozenset(), carried)
    monkeypatch.setattr(hubdecide, "WAITING_MAX", 2)  # room for both entries
    hubdecide._settle(split(second), {FIRST}, set(), NOW, generation, mark=hubdecide._mark())
    assert hubdecide.WAITING[second].decided == frozenset({FIRST})  # a newer pass caches as before
    assert not hubdecide._GONE


# ------------------------------------------------------------------------- no fixed wait after an input changed


def undecidable_then_kept(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> tuple[tuple[UUID, int], Any]:
    """A finished pull request decided on facts that could not be decided on yet, so its link waits `not_read_yet`, and
    then the facts that let it merge, kept under the same build time (`hubfacts._carry`): the windows see no newer
    build. Its key, and the wakes from now on."""
    pull = ready_one(checkpoints, monkeypatch)
    finished(checkpoints, facts(**{hubfacts.MERGEABLE_UNREAD: True}))
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:2] == ("waiting", "not_read_yet")
    assert waits(checkpoints) == {pull}
    finished(checkpoints, facts())
    found: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", found.append)
    return pull, found


def test_facts_kept_after_a_decision_without_them_are_ordered_in_the_pass_of_their_build(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link decided `not_read_yet` and facts kept seconds later: the pass of their build hands the order to the
    executor and begins it, though the pull request still waits (`TRIED_SECONDS`) for every sweep."""
    pull, found = undecidable_then_kept(checkpoints, monkeypatch)
    assert hub_pass(checkpoints) == 0  # a sweep sees unchanged inputs: the wait damps it
    assert hub_pass(checkpoints, pulls=[pull]) == 1
    assert (requests(checkpoints), merge_requests.EXECUTE_JOB in found) == (1, True)
    assert hubdecide.JOB not in found  # decided: no sweep is asked for


@pytest.mark.parametrize("ends", ["before its mark", "after its mark"])
def test_facts_whose_own_pass_failed_are_ordered_by_a_sweep_that_begins_at_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The pass of the build that kept the facts ends with an error (no free connection): the pull request is due now
    and the sweep begins at once. Red before: it kept the wait of the decision before the facts, up to
    `TRIED_SECONDS`, since facts kept under the same build time are no newer build for the windows."""
    pull, found = undecidable_then_kept(checkpoints, monkeypatch)

    def busy(*_args: Any, **_kwargs: Any) -> Any:
        raise PoolTimeout("no connection")

    with monkeypatch.context() as patch:
        if ends == "before its mark":
            patch.setattr(heads, "expire", busy)
        else:
            patch.setattr(hubdecide, "_read_pass", busy)
        with pytest.raises(PoolTimeout):
            hub_pass(checkpoints, pulls=[pull])
    assert (pull in due(checkpoints), found) == (True, [hubdecide.JOB])
    assert hub_pass(checkpoints) == 1


def test_facts_whose_own_pass_met_a_lock_begin_the_sweep_and_the_sweep_is_patient(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass of a build in the reader waits for no lock; the sweep begins at once instead of after its period, and
    asks again while the lock is held for a moment. Red before: nothing began the sweep, and a lock held at its one try
    cost another period."""
    pull, found = undecidable_then_kept(checkpoints, monkeypatch)
    monkeypatch.setattr(hubdecide, "PATIENCE", (0.0,))
    real = hubdecide._decide_one
    tries: list[Any] = []

    def held_twice(*args: Any, **kwargs: Any) -> Any:
        tries.append(args)
        if len(tries) <= 2:
            raise psycopg.errors.LockNotAvailable("held")
        return real(*args, **kwargs)

    monkeypatch.setattr(hubdecide, "_decide_one", held_twice)
    assert hub_pass(checkpoints, pulls=[pull]) == 0
    assert (len(tries), found) == (1, [hubdecide.JOB])
    assert hubdecide.sweep(checkpoints.outbox.desk.hub) == 1
    assert len(tries) == 3


def test_a_lock_in_a_builds_pass_leaves_no_pull_request_without_a_link_alone(
    monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """The path without a link (`unlinked`): one a build named that a lock kept from its decision is left alone no
    longer (`LEFT`), and the sweep begins at once; one that was decided, and every one of a sweep, stays as it is."""

    @contextlib.contextmanager
    def transaction(_pool: Any) -> Iterator[None]:
        yield None

    missed, decided = (uuid4(), 1), (uuid4(), 2)
    left = (NOW, NOW + timedelta(seconds=unlinked.LEFT_SECONDS))
    monkeypatch.setattr(unlinked, "LEFT", {missed: left, decided: left})
    monkeypatch.setattr(hubdecide, "_unlinked", lambda *_args: ([decided, missed], []))

    def decide(_pool: Any, _now: Any, _pulls: Any, seen: list[Any]) -> int:
        seen.append(decided)
        return 0

    monkeypatch.setattr(unlinked, "decide", decide)
    assert hubdecide._decide_unlinked(transaction, None, NOW, None) == 0
    assert (set(unlinked.LEFT), woken) == ({missed, decided}, [])
    assert hubdecide._decide_unlinked(transaction, None, NOW, [decided, missed]) == 0
    assert (set(unlinked.LEFT), woken) == ({decided}, [hubdecide.JOB])


class _Keys:
    """A connection for the windows of `_scan` (`_window`) over `count` finished keys of one statement's index."""

    def __init__(self, count: int) -> None:
        self.keys = [(UUID(int=1), number) for number in range(1, count + 1)]
        self.rows: list[Any] = []

    def execute(self, _text: str, values: dict[str, Any]) -> Any:
        start = bisect.bisect_right(self.keys, (values["after_repo"], values["after_number"]))
        window = self.keys[start : start + hubdecide.FINISHED_WINDOW_LIMIT]
        self.rows = [(repo, number, NOW, True) for repo, number in window]
        return self

    def fetchall(self) -> list[Any]:
        return self.rows


@pytest.mark.parametrize("count", [450, 500, 501, 12_500])
def test_a_round_takes_the_sweeps_the_text_names(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    """Review 2 of #4320, finding 4: a key of `count` finished ones is found again after at most
    ceil((floor(count / 100) + 1) / 5) sweeps (`_FINISHED_AFTER`), since a round ends at its first short window, an
    empty one when `count` is a multiple of 100: 500 keys take 2, as key 500 of the second round comes in sweep three,
    and 12,500 take 26, not ceil(count / 500). Prints the sweeps of each size."""
    monkeypatch.setattr(hubdecide, "_FINISHED_AFTER", {})
    monkeypatch.setattr(hubdecide, "_statements", lambda: ("pulls",))
    found: list[set[Any]] = []
    monkeypatch.setattr(hubdecide, "_enter", lambda pulls, *_args: found.append(set(pulls)))
    named = max(1, math.ceil((count // hubdecide.FINISHED_WINDOW_LIMIT + 1) / hubdecide.WINDOWS_PER_SWEEP))
    connection = _Keys(count)
    for _sweep in range(4 * named + 2):
        hubdecide._scan(connection, NOW)  # type: ignore[arg-type]
    gaps = []
    for key in connection.keys:
        sweeps = [sweep for sweep, pulls in enumerate(found, start=1) if key in pulls]
        assert sweeps[0] <= named
        gaps.append(max(later - earlier for earlier, later in itertools.pairwise(sweeps)))
    print()
    print(f"rounds: {count} keys, found again after at most {max(gaps)} sweeps, the text names {named}")
    if count == 500:
        assert [sweep for sweep, pulls in enumerate(found, start=1) if (UUID(int=1), 500) in pulls][:2] == [1, 3]
    assert max(gaps) == named


@pytest.mark.usefixtures("woken")
@pytest.mark.parametrize(
    ("scope", "left"),
    [
        ({"repo": "repo"}, {"of the workgroup and another repository", "of another workgroup"}),
        ({"wg": "wg"}, {"of the repository", "of another workgroup"}),
        ({"wg": "other"}, {"of the workgroup and another repository"}),
        ({"every": True}, set()),
        ({}, {"of the repository", "of the workgroup and another repository", "of another workgroup"}),
    ],
)
def test_again_frees_the_pull_requests_of_its_scope(scope: dict[str, Any], left: set[str]) -> None:
    """Review 1 of #4109: what `again` does to the waiting pull requests for each scope - a repository makes its pull
    requests due, a workgroup those with a link it decided there (the other workgroup both of its own), `every` all of
    them, and a call without a scope none (it only wakes the sweep)."""
    repo, other_repo, wg, other_wg = uuid4(), uuid4(), str(uuid4()), str(uuid4())
    now = parse_time("2026-12-28T10:00:00.000Z")
    pulls = {
        "of the repository": ((repo, 1), {other_wg}),
        "of the workgroup and another repository": ((other_repo, 2), {wg}),
        "of another workgroup": ((other_repo, 3), {other_wg}),
    }
    for pull, wgs in pulls.values():
        put_to_wait(pull, now, wgs)
    named: dict[Any, Any] = {"repo": repo, "wg": wg, "other": other_wg, True: True}
    hubdecide.again(**{key: named[value] for key, value in scope.items()})
    assert {name for name, (pull, _wgs) in pulls.items() if pull in waiting_at(now)} == left


def test_a_closed_pull_request_lets_the_links_of_its_repository_be_decided_again(woken: list[str]) -> None:
    """An earlier pull request of the repository is closed or merged (`holds.earlier_open`): the delivery's hand-off
    makes the waiting pull requests of the repository due and wakes the sweep after its commit."""
    repo, other = uuid4(), uuid4()
    now = parse_time("2026-12-28T10:00:00.000Z")
    put_to_wait((repo, 9), now)
    put_to_wait((other, 9), now)
    handoff.enqueue([handoff.Read(Key.pull(repo, 3), "pull_request")], DirtyQueue())
    assert waiting_at(now) == {(repo, 9), (other, 9)}  # not closed: nothing is due
    assert hubdecide.JOB not in woken
    handoff.enqueue([handoff.Read(Key.pull(repo, 3), "pull_request", closed=True)], DirtyQueue())
    assert waiting_at(now) == {(other, 9)}
    assert woken == [hubdecide.JOB]


# ------------------------------------------------------------------------------------ the scan limit of the sweep


def newer_pull(checkpoints: Checkpoints, task: str, *, number: int = NUMBER + 1) -> tuple[UUID, int, Any]:
    """A finished admin's pull request `number` of the scene's repository built a second after the scene's one, without
    a link to decide (no session's involvement names it): its repository, number and build."""
    desk = checkpoints.outbox.desk
    repo = repo_of(checkpoints)
    desk.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 second' WHERE number = %s", NUMBER)
    newer = number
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
    return repo, newer, built


def test_newer_pull_requests_left_alone_never_hide_a_ready_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 3: a newer finished pull request a pass examined in full fills the scan (`SCAN_LIMIT`, here one; in
    production 40 of 41): the ready one behind it is decided in the next pass all the same."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    repo, newer, built = newer_pull(checkpoints, task)
    put_to_wait((repo, newer), checkpoints.outbox.desk.hub.clock(), built=built)
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER
    assert (repo, newer) in waits(checkpoints)  # found again on the same build: it keeps waiting


def test_two_links_behind_a_pull_request_without_a_link_to_decide(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3843, finding 3: two links per pass (`SCAN_LIMIT`), a newer finished pull request without a link to
    decide first in the list, and two links of the ready one, the first decided without an order. The pull request
    without a link takes no place of a link: the pass goes through the ready one in full and hands its second link
    over, and the other one waits."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 2)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    other = other_link(checkpoints, task, epoch=2, value=None)
    repo, newer, _built = newer_pull(checkpoints, task)
    decided: list[str] = []

    def decide(_pool: Any, key: Any, *_args: Any, **_kwargs: Any) -> list[str] | None:
        decided.append(key[2])
        return None if key[2] == TAG else ["ordered"]  # the first link waits, the second is handed over

    monkeypatch.setattr(hubdecide, "_decided", decide)
    assert hub_pass(checkpoints) == 1
    assert decided == [TAG, other[2]]
    assert waits(checkpoints) == {(repo, newer)}
    assert hubdecide.WAITING[(repo, NUMBER)].live


def test_of_pull_requests_found_at_once_the_newest_build_comes_first(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pull requests one sweep finds are due in the order of their builds, the newest first (`_enter`)."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    repo, newer, _built = newer_pull(checkpoints, task)
    now = checkpoints.outbox.desk.hub.clock()
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        hubdecide._scan(connection, now)
        assert hubdecide._taken(now) == [(repo, newer)]
        hubdecide.WAITING.pop((repo, newer))
        read = hubdecide._candidates(connection, now, None)
    assert [pull for _key, _built, pull in read.found] == [(repo, NUMBER)]
    assert [key[2] for key, _built, _pull in read.found] == [TAG]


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
