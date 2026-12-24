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
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.contexts import obligations, outcomes
from agent_runner.github import watch

from ..operations.kit import WG
from .run10_kit import R10, run10
from .test_merge_base import world
from .test_pull_obligations import UNREAD, ObligedHub, handed, policy, sent_item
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


async def aged(r: R10) -> None:
    """The round's clock past `RECHECK` since every check of the work."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.pr_outcome SET checked_at = checked_at - interval '16 minutes'")


async def unasked(_deliverer: Any) -> None:
    """`watch.assignment` while the hub cannot be asked (a device that woke before its watch reached the hub)."""
    return None


def unread_lines(r: R10) -> list[str]:
    return [entry for entry in r.ok.lines if "pr_outcome_un" in entry]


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


@pytest.mark.parametrize("cause", ["silent", "unopened"])
def test_a_covered_open_link_the_hub_booked_alone_is_read_once_the_assignment_drops_it(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """The flow of #2594 at the device: the hub booked the merge alone (`agent_hub.tasks.hub_outcomes.unwatched`), so
    the link left the watch's assignment, while this device holds a covered open entry of it. `silent`: the device
    slept for more than the hub's `BOUND_S`; its entry's `served_until` passed and no assignment arrived meanwhile, so
    its first round after waking - which may run before the watch asked the hub, and a hub that cannot be asked ends no
    coverage - reads nothing, reports nothing and logs `hub_not_current`. `unopened`: the task's newest main session
    moved to another device and back while the hub's stored reason was `unopened`; the entry is still current, so the
    round takes the open state. From the first current assignment on, which no longer names the link, both are the
    same path at the device (only the hub's cause differs): the coverage ends (`hub_not_assigned`), the round logs
    `pr_outcome_uncovered` once, reads the pull request at GitHub once its check is `RECHECK` old, reports the merge
    and reads and sends the review facts the hub asks for, so the task can complete; no second line and no second
    read of its state after the merge is stored.

    Red on the state of #2495: the entry stayed, so the round read nothing and reported no merge."""
    policy(tmp_path, monkeypatch)
    github = start_github(world=world())
    merge(github)
    handed(monkeypatch, [])
    hub = ObligedHub()
    monkeypatch.setattr(watch, "assignment", unasked)
    state_reads: list[str] = []
    read_state = outcomes._read

    async def counted(env: Any, pull: outcomes.Pull) -> tuple[str, datetime | None]:
        """The round's read of the pull request's state (`outcomes._read`); the review facts read it apart."""
        state_reads.append(pull.operation_id)
        return await read_state(env, pull)

    monkeypatch.setattr(outcomes, "_read", counted)

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        covered(r, "clean", left_s=-60.0 if cause == "silent" else 60.0)
        env = contexts(r, hub, tmp_path)
        assert await watch.run_once(SimpleNamespace(env=r.ok.kit.session_env)) == 0  # the hub cannot be asked yet
        assert await outcomes.round(env) == 0
        assert (reads(github), hub.sent) == (0, [])
        not_current = f"runner.contexts pr_outcome_unread operation_id={op_id} reason=hub_not_current"
        before = [not_current] if cause == "silent" else []
        assert unread_lines(r) == before
        assert [row[0] for row in await rows(r)] == [None if cause == "silent" else "open"]
        watch._keep_covered(watch.memory(r.ok.kit.session_env.context), [])  # the assignment names the link no more
        assert await outcomes.round(env) == 0  # checked this `RECHECK` already: no read yet
        uncovered = f"runner.contexts pr_outcome_uncovered operation_id={op_id} reason=hub_not_assigned"
        assert (reads(github), unread_lines(r)) == (0, [*before, uncovered])
        assert "octo-org" not in uncovered
        await aged(r)
        assert await outcomes.round(env) == 1
        assert (state_reads, sent_item(hub)["outcome"]) == ([op_id], "merged")
        assert sent_item(hub)["reviews"] == UNREAD
        assert obligations.kept(env).facts[op_id] == {"review1": "missing", "review2": "missing"}
        assert await outcomes.round(env) == 1
        assert sent_item(hub)["reviews"] == {"review1": "missing", "review2": "missing"}
        assert (state_reads, unread_lines(r)) == ([op_id], [*before, uncovered])
        assert [row[0] for row in await rows(r)] == ["merged"]

    run10(store_dsn, github, tmp_path, body)


def test_a_covered_link_left_out_by_the_assignments_bound_is_read_at_most_once_per_recheck(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """A link the assignment leaves out only for its bound (`agent_hub.contexts.watch.ASSIGNED_MAX`) ends its coverage
    like any other: the round reads it at GitHub at most once per `RECHECK` and stores GitHub's open state; once the hub
    names it covered again the round takes the hub's state with no read, and nothing else is stored or reported."""
    github = start_github(world=world())
    hub = Hub(state="open")

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        op_id = await opened(r, sid)
        covered(r, "clean")
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 0
        watch._keep_covered(watch.memory(r.ok.kit.session_env.context), [])
        assert await outcomes.round(env) == 0
        assert reads(github) == 0
        await aged(r)
        for _turn in range(2):
            assert await outcomes.round(env) == 0
            assert reads(github) == 1
        covered(r, "clean")  # a later assignment names it covered again
        await aged(r)
        assert await outcomes.round(env) == 0
        assert (reads(github), hub.sent) == (1, [])
        assert await rows(r) == [("open", None, None, None, None, True)]
        line = f"runner.contexts pr_outcome_uncovered operation_id={op_id} reason=hub_not_assigned"
        assert unread_lines(r) == [line]

    run10(store_dsn, github, tmp_path, body)


def test_a_covered_link_whose_task_closed_is_neither_read_nor_logged(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """A link that left the assignment because its task closed: the hub's answer closed the task's reports, so the
    round's work no longer holds it - no read and no line."""
    github = start_github(world=world())
    merge(github)
    hub = Hub(state="open")

    async def body(r: R10) -> None:
        sid = await r.session()
        await session_state(r, sid, "idle")
        await opened(r, sid)
        covered(r, "clean")
        env = contexts(r, hub, tmp_path)
        assert await outcomes.round(env) == 0
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.pr_outcome SET task_state = 'closed'")
        watch._keep_covered(watch.memory(r.ok.kit.session_env.context), [])
        await aged(r)
        assert await outcomes.round(env) == 0
        assert (reads(github), hub.sent, unread_lines(r)) == (0, [], [])

    run10(store_dsn, github, tmp_path, body)
