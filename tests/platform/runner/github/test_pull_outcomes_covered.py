"""U-RUN-contexts (ADR-2032, the hub's switch `pr_outcomes_book`): the outcome round reads nothing at GitHub of a pull
request whose link the hub covers (`agent_runner.contexts.outcomes`, "Covered"; what the conflict watch keeps of it,
`agent_runner.github.watch.Memory.covered`), against the GitHub double, the runner store and a hub that answers like
`POST /v1/device/pr-outcomes`.

Red on the state before the close rule (Review 1 of #2495): an outdated covered close was reported as ended.

Red on the old state: the round read every covered close, every covered state without a current row and every merge
that left the watch's assignment at GitHub (`GET /repos/{r}/pulls/{n}`, 273 of the measured hour of the outcome
rounds), and a reopen after a reported close was never taken back.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import outcomes
from agent_runner.github import watch

from ..operations.kit import WG
from .run10_kit import R10, run10
from .test_merge_base import world
from .test_pull_outcomes import TAG, Hub, contexts, merge, opened, reads, rows, session_state

ENDED = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
"""GitHub's time of an end the hub named, unlike the GitHub double's."""
ENDED_TEXT = "2026-12-23T10:00:00.000Z"


def covered(r: R10, state: str, ended: datetime | None = None, *, left_s: float | None = 60.0) -> None:
    """What the hub named of the link `(WG, 1, TAG)` to this daemon's conflict watch while it covers its outcome, with
    the hub's `served_until` `left_s` seconds after now on the outcome round's clock (negative: passed; None: none)."""
    env = r.ok.kit.session_env
    now = datetime.fromtimestamp(env.wall(), UTC)
    until = None if left_s is None else now + timedelta(seconds=left_s)
    watch.memory(env.context).covered[(WG, 1, TAG)] = watch.Covered(state, ended, until, "a" * 40, "main")


def requests(github: Any) -> int:
    return len(github.paths())


@pytest.mark.parametrize(("state", "left_s"), [("merged", None), ("closed", 60.0)])
def test_a_covered_end_is_reported_at_githubs_time_without_a_read(
    store_dsn: str, start_github: Any, tmp_path: Path, state: str, left_s: float | None
) -> None:
    """A merge the hub named, also without a current row, and a close it named from a current row are the outcome at
    GitHub's time: the round sends no request to GitHub, and the double still shows the pull request open, so a read
    would have reported nothing."""
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "working")  # a working session holds no read; the hub's word costs none
        await opened(r, sid)
        covered(r, state, ENDED, left_s=left_s)
        env = contexts(r, hub, tmp_path)
        before = requests(github)
        assert await outcomes.round(env) == 1
        assert requests(github) == before
        [item] = hub.sent[0]["items"]
        assert (item["outcome"], item["at"]) == (state, ENDED_TEXT)
        assert await rows(r) == [(state, 1, TAG, "completed", None, True)]

    run10(store_dsn, github, tmp_path, body)


def test_a_covered_open_state_is_taken_every_round_without_a_read(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    merge(github)  # a read would report the merge: the hub's state is taken
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        covered(r, "clean")
        env = contexts(r, hub, tmp_path)
        before = requests(github)
        for _turn in range(2):
            assert await outcomes.round(env) == 0
        assert (requests(github), hub.sent) == (before, [])
        assert await rows(r) == [("open", None, None, None, None, True)]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize(
    "case",
    [
        ("clean", None, -60.0),  # an open state past the hub's `served_until`
        ("checking", None, None),  # an open state the hub named no `served_until` of
        ("merged", None, None),  # an end without GitHub's time
        ("closed", ENDED, None),  # a close from a row that is not current: a pull request may be reopened
        ("closed", ENDED, -60.0),  # a close past the hub's `served_until`
    ],
)
def test_nothing_current_of_a_covered_link_is_logged_and_never_read(
    store_dsn: str, start_github: Any, tmp_path: Path, case: tuple[str, datetime | None, float | None]
) -> None:
    """Fail closed: no read at GitHub and no outcome, one line with the reason and no repository or number, asked again
    next round (logged once per `RECHECK`)."""
    state, ended, left_s = case
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        covered(r, state, ended, left_s=left_s)
        env = contexts(r, hub, tmp_path)
        before = requests(github)
        assert await outcomes.round(env) == 0
        assert await outcomes.round(env) == 0
        assert (requests(github), hub.sent) == (before, [])
        line = f"runner.contexts pr_outcome_unread operation_id={op_id} reason=hub_not_current"
        assert [entry for entry in r.ok.lines if "pr_outcome_unread" in entry] == [line]
        assert "octo-org" not in line
        # the hub names the end next round: taken at once
        covered(r, "merged", ENDED, left_s=None)
        assert await outcomes.round(env) == 1
        assert (requests(github), hub.sent[0]["items"][0]["at"]) == (before, ENDED_TEXT)

    run10(store_dsn, github, tmp_path, body)


def test_a_covered_close_counts_only_from_a_current_row_and_a_merge_from_any(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """An outdated close never counts as ended: no outcome, no read and the line `hub_not_current`; the same close from
    a current row is reported at GitHub's time, and a merge from an outdated row is reported as before (final)."""
    github = start_github(world=world())
    hub = Hub(state="open")

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        env = contexts(r, hub, tmp_path)
        before = requests(github)
        covered(r, "closed", ENDED, left_s=None)
        assert await outcomes.round(env) == 0
        assert (requests(github), hub.sent) == (before, [])
        line = f"runner.contexts pr_outcome_unread operation_id={op_id} reason=hub_not_current"
        assert [entry for entry in r.ok.lines if "pr_outcome_unread" in entry] == [line]
        covered(r, "closed", ENDED)
        assert await outcomes.round(env) == 1
        assert (hub.sent[0]["items"][0]["outcome"], hub.sent[0]["items"][0]["at"]) == ("closed", ENDED_TEXT)
        covered(r, "merged", ENDED, left_s=None)
        assert await outcomes.round(env) == 1
        assert (hub.sent[1]["items"][0]["outcome"], requests(github)) == ("merged", before)

    run10(store_dsn, github, tmp_path, body)


def test_a_reopen_after_a_covered_close_is_taken_back(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The hub named a close, the round reported it; the pull request is reopened and the hub names the open state of
    the same link: the round stores it open and reports the close no more - all without a read."""
    github = start_github(world=world())
    hub = Hub(state="open")

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        covered(r, "closed", ENDED)
        env = contexts(r, hub, tmp_path)
        before = requests(github)
        assert await outcomes.round(env) == 1
        assert await rows(r) == [("closed", 1, TAG, "open", None, True)]
        covered(r, "clean")
        assert await outcomes.round(env) == 0
        assert (len(hub.sent), requests(github)) == (1, before)
        assert (await rows(r))[0][0] == "open"
        # a close the round took while it was current stays reported once nothing is current
        covered(r, "closed", ENDED)
        assert await outcomes.round(env) == 1
        covered(r, "clean", left_s=-60.0)
        assert await outcomes.round(env) == 1
        assert [item["items"][0]["outcome"] for item in hub.sent] == ["closed", "closed", "closed"]
        assert requests(github) == before

    run10(store_dsn, github, tmp_path, body)


def test_a_link_the_hub_does_not_cover_is_read_as_before(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """An older hub, the switch off or a link the hub does not cover: nothing is kept for it, and the round reads the
    pull request at GitHub - also while another link of the daemon is covered."""
    github = start_github(world=world())
    merge(github)
    hub = Hub()

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid, link=(1, "r" * 42 + "o"))
        covered(r, "merged", ENDED, left_s=None)  # covered, but another link: dropped as no work of the round
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert reads(github) == 1
        assert hub.sent[0]["items"][0]["at"] == "2027-01-15T08:01:40.000Z"  # GitHub's answer
        assert watch.memory(r.ok.kit.session_env.context).covered == {}

    run10(store_dsn, github, tmp_path, body)


def test_a_covered_open_link_that_leaves_the_assignment_is_read_again_and_logged_once(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The hub's watch no longer asks this device for a covered open link (`watch._keep_covered` without it): the hub
    books its end without the watch's report, and the round reads the pull request at GitHub again, with one line that
    names why and no repository or number.

    Red on the state of #2495: the link kept its entry, so the round read nothing and logged `hub_not_current` once its
    `served_until` passed."""
    github = start_github(world=world())
    merge(github)
    hub = Hub(state="open")  # the task stays open: the next round reports the merge again

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        covered(r, "clean", left_s=-60.0)
        context = r.ok.kit.session_env.context
        watch._keep_covered(watch.memory(context), [])  # the next assignment names the link no more
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 1
        assert reads(github) == 1
        assert hub.sent[0]["items"][0]["outcome"] == "merged"
        line = f"runner.contexts pr_outcome_uncovered operation_id={op_id} reason=hub_not_assigned"
        assert [entry for entry in r.ok.lines if "pr_outcome_un" in entry] == [line]
        assert "octo-org" not in line
        assert await outcomes.round(env) == 1  # merged: never read again, and the line is not repeated
        assert reads(github) == 1
        assert [entry for entry in r.ok.lines if "pr_outcome_un" in entry] == [line]

    run10(store_dsn, github, tmp_path, body)
