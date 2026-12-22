"""U-RUN-github ADR-608, amendment of 2026-12-12: the device tells a conflict to the session in every live state and
reports why it did not read a link or did not tell its conflict (`reason`), against the GitHub double, the real guest
file code and a hub that records what it is told.

Red on the old state: an idle or suspended session of an assigned link was left to the branch keeper's round alone -
whatever the hub knew -, and a report said only `conflict` or `checking`, never why nothing was told or read. Since
ADR-1316 P9a the keeper is gone and the hub's `tell` changes nothing on this device: the watch tells every session.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import pulls, watch

from .run10_kit import R10, run10
from .test_merge_base import advance, world
from .test_watch import NOTICE, Hub, assign, checked_out, confirmed, conflicting, taken, with_hub
from .watch_kit import SIGNED, guest, state


async def _async(value: Any) -> Any:
    return value


@pytest.mark.parametrize("tell", [None, False, True])
def test_the_watch_tells_every_session_and_says_why_not(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tell: bool | None
) -> None:
    """Causes b and c: the watch hands the notice to the idle session itself - after a person's prompt, which comes
    first (`waiting`) -, whatever the hub's `tell` says (an older runner's keeper needed it), and every report says why
    the conflict is not told yet (`pending`, `waiting`, `handed`, `in_turn`) until the session's agent took it."""
    github = start_github(world=world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        if tell is not None:
            hub.items[0]["tell"] = tell
        conflicting(github)
        deliverer.wanted.add(sid)
        await confirmed(deliverer, hub)
        assert (hub.reports[-1]["state"], hub.reports[-1].get("reason"), files.prompts) == ("conflict", "waiting", [])
        deliverer.wanted.clear()
        await watch.run_once(deliverer)
        [(to, _id, text, line)] = files.prompts
        assert (to, line) == (sid, watch.LINE)
        assert text.startswith(NOTICE)
        assert hub.reports[-1].get("reason") == "handed"
        await watch.run_once(deliverer)  # handed, not taken yet: not handed again
        assert (hub.reports[-1].get("reason"), len(files.prompts)) == ("handed", 1)
        await taken(r)
        await watch.run_once(deliverer)
        assert hub.reports[-1]["told_session_id"] == sid
        assert "reason" not in hub.reports[-1]
        # in its turn, a session that took this conflict is not asked to end it for each new base tip: `in_turn`
        await state(r, sid, "working")
        hub.items[0]["session_state"] = "working"
        advance(github, "main", {"docs/other.md": "y\n"})
        await confirmed(deliverer, hub)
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
