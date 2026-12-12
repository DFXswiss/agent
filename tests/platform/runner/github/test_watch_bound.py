"""U-RUN-github ADR-608, amendment of 2026-12-12: the device carries out the hub's order to tell a conflict (`tell`)
and reports why it did not read a link or did not tell its conflict (`reason`), against the GitHub double, the real
guest file code and a hub that records what it is told.

Red on the old state: an idle or suspended session of an assigned link was left to the branch keeper's round alone -
whatever the hub knew -, and a report said only `conflict` or `checking`, never why nothing was told or read.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import keeper, pulls, watch

from .run10_kit import R10, run10
from .test_keeper import SIGNED, guest, state
from .test_merge_base import advance, world
from .test_watch import Hub, assign, checked_out, conflicting, taken, with_hub


async def _async(value: Any) -> Any:
    return value


def test_the_watch_tells_what_the_hub_orders_and_says_why_not(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Causes b and c: the keeper's round was the only one to tell an idle session; the hub's `tell` makes the watch
    hand it itself - after a person's prompt, which comes first (`waiting`) -, and every report says why the conflict
    is not told yet (`keeper`, `waiting`, `handed`, `in_turn`) until the session's agent took it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        conflicting(github)
        assert await watch.run_once(deliverer) == 1
        assert (hub.reports[-1]["state"], hub.reports[-1].get("reason"), files.prompts) == ("conflict", "keeper", [])
        # the hub orders it told: the watch hands it to the idle session itself, after a person's prompt
        hub.items[0]["tell"] = True
        deliverer.wanted.add(sid)
        await watch.run_once(deliverer)
        assert (hub.reports[-1].get("reason"), files.prompts) == ("waiting", [])
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, keeper.LINE)
        assert "Conflicting files (1): src/app.py" in text
        assert hub.reports[-1].get("reason") == "handed"
        await watch.run_once(deliverer)  # handed, not taken yet: not handed again
        assert (hub.reports[-1].get("reason"), len(files.prompts)) == ("handed", 1)
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        assert "reason" not in hub.reports[-1]
        # in its turn, a session that took these very files is not asked to end it for each new base tip: `in_turn`
        await state(r, sid, "working")
        hub.items[0]["session_state"] = "working"
        advance(github, "main", {"docs/other.md": "y\n"})
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1].get("reason"), len(files.prompts)) == (
            "conflict",
            "in_turn",
            1,
        )
        # GitHub has not computed whether it merges: `pending`
        pull = {
            "state": "open",
            "mergeable": None,
            "head": {"ref": "feature", "sha": "a" * 40},
            "base": {"ref": "main"},
        }
        monkeypatch.setattr(pulls, "read_pull", lambda *_a: _async(pull))
        await watch.run_once(deliverer)
        assert (hub.reports[-1]["state"], hub.reports[-1].get("reason")) == ("checking", "pending")

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_an_assignment_without_tell_leaves_the_idle_session_to_the_keeper(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older hub sends no `tell` (and `tell` false is the same): the keeper's round tells the idle session, as
    before; the link's `tell` follows the assignment item exactly."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        for value in (None, False, "yes"):
            if value is not None:
                hub.items[0]["tell"] = value
            [link] = (await watch.assignment(deliverer) or ([], []))[0]
            assert link.tell is False
        hub.items[0]["tell"] = True
        [link] = (await watch.assignment(deliverer) or ([], []))[0]
        assert link.tell is True
        hub.items[0]["tell"] = False
        conflicting(github)
        await watch.run_once(deliverer)
        assert files.prompts == []
        await keeper.run_once(deliverer)
        assert len(files.prompts) == 1

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)
