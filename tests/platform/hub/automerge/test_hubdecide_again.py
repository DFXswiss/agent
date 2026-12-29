"""U-HUB-automerge (ADR-695 section 10 point 9, amended on 2026-12-28 by the owner's rule that the hub always merges at
once): the hub decides a waiting link again as soon as its last condition turns true, without a device's report and
without waiting for `hubdecide.TRIED_SECONDS` (`agent_hub.automerge.hubdecide`).

Red on the old state:
- the end of an attempt the executor carried out was taken only by a device's report (`_LINKS_OF` read no `merging`
  link), so a refusal of a head that was pushed over meanwhile (`stale_head`) held the new finished head until a device
  reported;
- a freeze ended, a person's setting, the workgroup switch or a merge order made no new build, so the link waited in
  `TRIED` for a minute;
- more than `SCAN_LIMIT` newer finished pull requests the hub left alone hid a ready one behind the limit;
- a merge state GitHub computed after the waits of `told.AGAIN_S` (79 s) waited for the ordinary rebuild (300 s);
- (Review 1 of #3843) the notice of an outcome the hub took itself was lost, since only a report tells the session.

The merge conditions stay as they are: a refusal of the same head orders nothing again, a held link orders nothing."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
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
from tests.platform.hub.automerge.test_decision import (
    HEAD,
    NEW_HEAD,
    OTHER_FACTS,
    assignment,
    facts,
    full,
    ready,
    setting,
    switch,
)
from tests.platform.hub.automerge.test_executor_handover import core_repo, request_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, hub_rows, requests, state_of
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.automerge.test_merge_orders import end as end_order
from tests.platform.hub.automerge.test_mergerules import put as put_rule
from tests.platform.hub.automerge.test_mergerules import seed_of
from tests.platform.hub.automerge.test_opt_out_per_pull import other_link
from tests.platform.hub.automerge.test_selfmerge import AGENT
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, watched
from tests.platform.hub.merging.support import freeze_path, manage


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.TRIED.clear()
    hubdecide.TRIED_PULLS.clear()
    yield
    hubdecide.TRIED.clear()
    hubdecide.TRIED_PULLS.clear()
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


def test_a_live_attempt_puts_its_pull_request_back_and_its_end_is_taken_in_the_next_pass(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4209, merge blocker 1: while the link's attempt waits in the executor's queue the pass has no link
    of the pull request to decide; the pull request is put back (`TRIED_PULLS`), so it takes no place of a ready one,
    and every pass asks whether its attempt ended (`_LIVE`, `_ended`), so the pass after the end reads it by name,
    wherever the cursor stands. Red on ce3cb1f6: such a pull request was never put back and took a place of
    `SCAN_LIMIT` in every pass."""
    ident = handed(checkpoints)
    pull = (repo_of(checkpoints), NUMBER)
    assert pull in hubdecide._LIVE  # ordered: its end is asked for from now on
    assert hub_pass(checkpoints) == 0  # the request is queued: nothing to decide
    assert pull in hubdecide.TRIED_PULLS
    assert pull in hubdecide._LIVE
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("merged", None, False)
    assert pull not in hubdecide._LIVE


def test_a_window_reads_past_pull_requests_that_are_not_the_hubs(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4109, finding B and the crowding: what the hub may not merge by itself takes no place in
    `SCAN_LIMIT`, and the statement's cursor reads past it, so the hub's pull request is found within a round however
    many pull requests wait for a person before it in the order of the keys."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    ident = handed(checkpoints)
    end(checkpoints, ident, "merged", None)
    hubdecide._LIVE.clear()  # read by its window here, not as due
    repo = repo_of(checkpoints)
    windows: list[hubdecide.FinishedWindow] = []
    hubdecide._FINISHED_AFTER["pulls"] = (repo, NUMBER - 1)  # a window right before the pull request
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        found = hubdecide._candidates(connection, checkpoints.outbox.hub.clock(), None, examined={}, windows=windows)
    assert [pull for _key, _built, pull in found] == [(repo, NUMBER)]
    assert windows == [("pulls", [(repo, NUMBER)], {(repo, NUMBER)}, set())]
    hubdecide._advance_finished(windows, {(repo, NUMBER)})
    assert hubdecide._FINISHED_AFTER["pulls"] == (repo, NUMBER)  # a full window: the next one begins after it
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert hubdecide._candidates(connection, checkpoints.outbox.hub.clock(), None, windows=windows[:0]) == []
    hubdecide._advance_finished([("pulls", [], set(), set())], set())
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
    windows: list[hubdecide.FinishedWindow] = []
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        found = hubdecide._candidates(connection, checkpoints.outbox.hub.clock(), None, examined={}, windows=windows)
    assert found == []
    assert windows == [("pulls", [(repo, earlier)], set(), set())]  # walked, not the hub's to take
    hubdecide._advance_finished(windows, set())
    assert hubdecide._FINISHED_AFTER["pulls"] == (repo, earlier)
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER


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
    and fills the scan (`SCAN_LIMIT`, here one; in production 40 of 41). The pass puts the live one back, and the next
    pass decides the ready one, as develop did in its second sweep. Red on ce3cb1f6: the live one was never put back and
    the cursor stayed before the ready one, so every sweep repeated the same empty selection."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    repo, newer, _built = newer_pull(checkpoints, task)
    monkeypatch.setattr(hubdecide, "_LIVE_OF", live_of(newer))
    assert hub_pass(checkpoints) == 0  # the newest build: its attempt is live, nothing to decide
    assert (repo, newer) in hubdecide.TRIED_PULLS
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
    """Review 2 of #4209, merge blocker 2: the link waits (`TRIED`) and the cursor has passed its pull request; a write
    of its workgroup (`again(wg=...)`) makes the pull request due, and the next pass reads it by name. Red on ce3cb1f6:
    the next windows began behind it, so it waited a whole round (over two minutes with 2,500 after it)."""
    decided = behind_the_cursor(checkpoints, monkeypatch)
    assert hub_pass(checkpoints) == 0
    assert hubdecide._FINISHED_AFTER["pulls"] == (repo_of(checkpoints), NUMBER)  # passed: it waits
    hubdecide.again(wg=decided[0][0])
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


@pytest.mark.usefixtures("woken")
def test_a_wake_of_every_link_begins_the_windows_at_the_start(checkpoints: Checkpoints) -> None:
    """Review 2 of #4209, merge blocker 2: a write that concerns every link (a merge order, a merge rule, a setting of
    the workgroup) may make a pull request no pass remembered eligible; `again(every=True)` begins the windows at the
    start, so the next pass reads it. Red on ce3cb1f6: the window began behind it."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    hubdecide._FINISHED_AFTER["pulls"] = (repo_of(checkpoints), NUMBER)  # a sweep went past it before it qualified
    hubdecide.again(every=True)
    assert hub_pass(checkpoints) == 1


def test_a_link_whose_time_left_alone_ended_is_decided_again_behind_the_cursor(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The safety net of `TRIED_SECONDS` (a condition no write announces): when the time left alone ends, the pull
    request is due and read by name in the next pass, as develop read it. Red on ce3cb1f6: the cursor had passed it,
    so it waited for the next round."""
    monkeypatch.setattr(hubdecide, "TRIED_SECONDS", 0.0)
    decided = behind_the_cursor(checkpoints, monkeypatch)
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


def test_the_end_of_a_live_attempt_behind_the_cursor_is_taken_in_the_next_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209, merge blocker 2: no write wakes the sweep when the executor ends an attempt; the pass after
    the end reads the pull request by name (`_LIVE`, `_ended`), wherever the cursor stands. Red on ce3cb1f6: the
    cursor had passed it, so the merge was taken only in the next round."""
    monkeypatch.setattr(hubdecide, "FINISHED_WINDOW_LIMIT", 1)
    ident = handed(checkpoints)
    task = checkpoints.outbox.desk.rows("SELECT task_id FROM hub.pr_link WHERE tag = %s", TAG)[0][0]
    newer_pull(checkpoints, str(task))
    assert hub_pass(checkpoints) == 0  # the window after it: the newer one, nothing to decide
    end(checkpoints, ident, "merged", None)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("merged", None, False)


def test_a_wake_during_a_pass_moves_no_cursor(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209, merge blocker 2: a write wakes the links after the pass read its windows; the pass remembers
    nothing (`_GENERATION`) and moves no cursor with what it read before the write, so the next pass reads the pull
    request again. Red on ce3cb1f6: the cursor went past it, so it waited a whole round."""
    decided = behind_the_cursor(checkpoints, monkeypatch)
    real = hubdecide._candidates

    def read_then_written(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        hubdecide.again(wg=uuid4())  # a write of any scope, between the read and the end of the pass
        return found

    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    monkeypatch.setattr(hubdecide, "_candidates", read_then_written)
    assert hub_pass(checkpoints) == 0
    assert "pulls" not in hubdecide._FINISHED_AFTER
    monkeypatch.setattr(hubdecide, "_candidates", real)
    assert hub_pass(checkpoints) == 1
    assert [key[2] for key in decided] == [TAG, TAG]


def test_a_pass_reads_at_most_due_limit_by_name_the_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """`DUE_LIMIT` bounds the pull requests a pass reads by name; the rest are read in the next passes, oldest first, so
    the windows keep their places of `SCAN_LIMIT` and the cursor goes on however many are due."""
    monkeypatch.setattr(hubdecide, "DUE_LIMIT", 2)
    pulls = [(uuid4(), number) for number in range(3)]
    with hubdecide._TRIED_LOCK:
        hubdecide._due_locked(pulls)
    assert hubdecide._take_due() == pulls[:2]
    assert hubdecide._take_due() == pulls[2:]
    assert hubdecide._take_due() == []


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
    """`LIVE_LIMIT` bounds the pull requests a pass asks for their live attempt (`_ended`), the longest asked first; one
    whose attempt ended is due and no longer put back, one still live is asked again after the others."""
    monkeypatch.setattr(hubdecide, "LIVE_LIMIT", 2)
    now = parse_time("2026-12-28T10:00:00.000Z")
    pulls = [(uuid4(), number) for number in range(3)]
    hubdecide._put_live(pulls)
    for pull in pulls:
        hubdecide._remember_pull(pull, now, now)
    connection = _Asked([pulls[0]])
    hubdecide._ended(connection)  # type: ignore[arg-type]
    assert connection.asked == [pulls[:2]]
    assert list(hubdecide._LIVE) == [pulls[2], pulls[0]]
    assert list(hubdecide._DUE) == [pulls[1]]
    assert pulls[1] not in hubdecide.TRIED_PULLS
    assert pulls[0] in hubdecide.TRIED_PULLS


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


def test_a_stop_the_hub_takes_reaches_the_session_once_and_orders_nothing(checkpoints: Checkpoints) -> None:
    """The third refusal of one head stops the link in the hub's own pass: the notice `stopped` reaches the session
    with the next report once, and no later pass orders anything for the stopped link (ADR-695 section 7)."""
    ident = handed(checkpoints)
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET refusals = 2 WHERE tag = %s", TAG)
    end(checkpoints, ident, "refused", "github_refused")
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:2] == ("stopped", "stopped")
    assert untold(checkpoints)["event"] == "stopped"
    assert assignment(checkpoints) is not None  # assigned for the notice alone
    told_once(checkpoints, "stopped")
    assert assignment(checkpoints) is None  # nothing is left to report
    for _ in range(3):
        hubdecide.TRIED.clear()
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1
    assert state_of(checkpoints)[:2] == ("stopped", "stopped")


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
        hubdecide.TRIED.clear()
        assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1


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
        hubdecide.TRIED.clear()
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
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 1
    assert hub_rows(checkpoints) == [
        ("ordered", "hub", None, None),
        ("refused", "hub", None, None),
        ("ordered", "hub", None, None),
    ]


def test_the_pull_requests_left_alone_in_one_statement_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hint of Review 1 of #3843: `TRIED_PULLS` may hold up to `TRIED_MAX` pull requests, but the statement names at
    most `TRIED_PULLS_MAX` of them, those of the newest builds; an expired one is dropped."""
    monkeypatch.setattr(hubdecide, "TRIED_PULLS_MAX", 2)
    now = parse_time("2026-12-28T10:00:00.000Z")
    repo = uuid4()
    for number in range(1, 5):
        built = parse_time(f"2026-12-28T09:0{number}:00.000Z")
        hubdecide._remember_pull((repo, number), built, now)
    assert [number for _repo, number, _built in hubdecide._pulls_left_alone(now)] == [3, 4]
    later = now + timedelta(seconds=hubdecide.TRIED_SECONDS)
    assert hubdecide._pulls_left_alone(later) == []
    assert hubdecide.TRIED_PULLS == {}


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


def test_ending_a_merge_order_decides_the_links_again_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    """The end of a merge order (the route) drops every link from `TRIED` and wakes the sweep after its commit, so the
    hub's stop of the order's attempts and the links it no longer covers are decided at once."""
    task, _session, _identity = ready(checkpoints)
    status, made = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, made
    now = checkpoints.outbox.desk.hub.clock()
    hubdecide._remember((str(checkpoints.scene.wg), 9, "left-alone"), now, now, (uuid4(), 9))
    woken.clear()
    assert end_order(checkpoints, made["id"])[0] == 200
    assert hubdecide.TRIED == {}
    assert woken == [hubdecide.JOB]


def test_saving_a_merge_rule_decides_the_links_again_at_once(checkpoints: Checkpoints, woken: list[str]) -> None:
    """A merge rule saved (the route) may let a held link pass: every link is dropped from `TRIED` after the commit and
    the sweep woken; a save that changes nothing wakes nothing."""
    seed_of(checkpoints).repo(AGENT)
    now = checkpoints.outbox.desk.hub.clock()
    hubdecide._remember(("wg", 9, "left-alone"), now, now, (uuid4(), 9))
    woken.clear()
    assert put_rule(checkpoints)[0] == 200
    assert hubdecide.TRIED == {}
    assert woken == [hubdecide.JOB]
    hubdecide._remember(("wg", 9, "left-alone"), now, now, (uuid4(), 9))
    woken.clear()
    assert put_rule(checkpoints)[0] == 200  # the same rule again: nothing changed
    assert len(hubdecide.TRIED) == 1
    assert woken == []


def test_a_persons_setting_wakes_the_links_of_every_workgroup(checkpoints: Checkpoints, woken: list[str]) -> None:
    """Review 1 of #3843: an `off` and a person's wait hold the pull request for the links of every workgroup
    (`store.PULL_OFF`), so a person's setting drops the links of every workgroup from `TRIED`, not only its own."""
    ready(checkpoints)
    now = checkpoints.outbox.desk.hub.clock()
    hubdecide._remember((str(uuid4()), 9, "another-workgroup"), now, now, (uuid4(), 9))
    woken.clear()
    assert setting(checkpoints, "off")[0] == 200
    assert hubdecide.TRIED == {}
    assert hubdecide.JOB in woken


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
    assert kept == hubdecide.TRIED
    hubdecide.again(repo=repo_of(checkpoints))
    assert hubdecide.TRIED == {}
    assert hub_pass(checkpoints) == 0  # decided again, and still held by its red guard
    assert requests(checkpoints) == 0


def test_a_write_during_a_pass_is_never_lost(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, woken: list[str]
) -> None:
    """Review 1 of #3843 (cb911781): a write calls `again` after the pass read its candidates and before it remembers
    them; the pass remembers nothing (`_GENERATION`), so the next pass decides the link again at once instead of
    leaving it alone for `TRIED_SECONDS`."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    real = hubdecide._candidates
    writes: list[int] = []

    def read_then_written(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        hubdecide.again(wg=uuid4())  # a write of any scope, between the read and the remembering
        writes.append(1)
        return found

    monkeypatch.setattr(hubdecide, "_candidates", read_then_written)
    assert hub_pass(checkpoints) == 0
    assert writes
    assert hubdecide.TRIED == {}
    assert hubdecide.JOB in woken
    monkeypatch.setattr(hubdecide, "_candidates", real)
    assert hub_pass(checkpoints) == 0  # decided again, still held by its red guard, and now left alone
    assert hubdecide.TRIED != {}


@pytest.mark.usefixtures("woken")
def test_remembering_with_a_stale_generation_stores_nothing() -> None:
    now = parse_time("2026-12-28T10:00:00.000Z")
    generation = hubdecide._generation()
    hubdecide.again(every=True)
    hubdecide._remember(("wg", 1, "stale"), now, now, (uuid4(), 1), generation)
    assert hubdecide.TRIED == {}
    hubdecide._remember(("wg", 1, "current"), now, now, (uuid4(), 1), hubdecide._generation())
    assert set(hubdecide.TRIED) == {("wg", 1, "current")}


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
    """Review 1 of #4109: what `again` does to the pull requests read after the others (`TRIED_PULLS`) for each scope -
    a repository frees its pull requests, a workgroup those with a link it decided there (the other workgroup both of
    its own), `every` all of them, and a call without a scope none (it only wakes the sweep)."""
    repo, other_repo, wg, other_wg = uuid4(), uuid4(), str(uuid4()), str(uuid4())
    now = parse_time("2026-12-28T10:00:00.000Z")
    pulls = {
        "of the repository": ((repo, 1), {other_wg}),
        "of the workgroup and another repository": ((other_repo, 2), {wg}),
        "of another workgroup": ((other_repo, 3), {other_wg}),
    }
    for pull, wgs in pulls.values():
        hubdecide._remember_pull(pull, now, now, wgs)
    named: dict[Any, Any] = {"repo": repo, "wg": wg, "other": other_wg, True: True}
    hubdecide.again(**{key: named[value] for key, value in scope.items()})
    assert {name for name, (pull, _wgs) in pulls.items() if pull in hubdecide.TRIED_PULLS} == left


def test_the_memory_of_pull_requests_read_after_the_others_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """`TRIED_PULLS` holds at most `TRIED_MAX` pull requests: at the bound it is emptied, which costs only a decision
    again, and a pull request it holds already is renewed in place."""
    monkeypatch.setattr(hubdecide, "TRIED_MAX", 3)
    now = parse_time("2026-12-28T10:00:00.000Z")
    pulls = [(uuid4(), number) for number in range(4)]
    for pull in pulls[:3]:
        hubdecide._remember_pull(pull, now, now, {"wg"})
    hubdecide._remember_pull(pulls[0], now, now, {"wg"})
    assert set(hubdecide.TRIED_PULLS) == set(pulls[:3])
    hubdecide._remember_pull(pulls[3], now, now, {"wg"})
    assert set(hubdecide.TRIED_PULLS) == {pulls[3]}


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
    hubdecide._remember_pull((repo, newer), built, checkpoints.outbox.desk.hub.clock())
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[6] == NUMBER


def test_two_links_under_a_small_budget_behind_a_pull_request_without_a_link_to_decide(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3843, finding 3: one link and one decision per pass (`SCAN_LIMIT`, `DECIDE_PER_PASS`), a newer
    finished pull request without a link to decide, and two links of the ready one, the first decided without an
    order. The pull request without a link is examined in full and read after the others; the ready one is not put
    back for its first link, so its second link is decided in the next pass instead of hiding behind the other one."""
    monkeypatch.setattr(hubdecide, "SCAN_LIMIT", 1)
    monkeypatch.setattr(hubdecide, "DECIDE_PER_PASS", 1)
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
    now = checkpoints.outbox.desk.hub.clock()
    assert hub_pass(checkpoints) == 0  # only the newer pull request is read: nothing to decide of it
    assert decided == []
    assert [(each[0], each[1]) for each in hubdecide._pulls_left_alone(now)] == [(repo, newer)]
    assert hub_pass(checkpoints) == 0  # the ready one: its first link, decided without an order
    assert decided == [TAG]
    assert [(each[0], each[1]) for each in hubdecide._pulls_left_alone(now)] == [(repo, newer)]  # not put back
    assert hub_pass(checkpoints) == 1  # its second link
    assert decided == [TAG, other[2]]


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
