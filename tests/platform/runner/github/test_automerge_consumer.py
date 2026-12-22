"""The auto-merge reads are their own consumer (incident of 2026-12-15, `agent_runner.github.automerge`, "Consumer"):
the round's reads of a link are the background work `auto_merge` (`watch._auto_merge`). An attempt, once the type of
work `auto_merge_attempt` in the read lane, is no longer carried out on a device (RG-04, WP-29a).

On 2026-12-15 the App installation's `core` budget (7 850 an hour) was used up twice. The watch read the facts of
every auto-merge candidate after the link's round had reset its type of work, so the meter counted them as `other`
and the scheduler held them only at the reads' floor, never at the background floor. Red on the old state: the reads
ran as `other` in the read lane.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from agent_runner.github import automerge, quota, watch
from tests.platform.runner.github.test_automerge import REPO, SESSION, TARGET


def replace_link(link: Any, auto_merge: object) -> Any:
    return SimpleNamespace(**{**vars(link), "auto_merge": auto_merge})


def test_the_auto_merge_reads_are_their_own_background_consumer(monkeypatch: Any) -> None:
    seen: list[tuple[str, str | None]] = []

    async def item(env: Any, target: Any, raw: object, heads: Any = None) -> dict[str, Any]:
        seen.append(quota.CALLER.get())
        if raw == "fails":
            raise RuntimeError("records")
        return {"attempt": None}

    monkeypatch.setattr(automerge, "item", item)
    lines: list[str] = []
    env: Any = SimpleNamespace(log=lines.append, context=SimpleNamespace())
    monkeypatch.setattr(watch, "_line", lambda env, text: lines.append(text))
    link: Any = SimpleNamespace(
        wg_id=TARGET.wg_id,
        epoch=TARGET.epoch,
        tag=TARGET.tag,
        task_id=TARGET.task_id,
        session_id=SESSION,
        repo=REPO,
        number=5,
        merge_keys=TARGET.keys,
        auto_merge={},
    )

    async def body() -> None:
        assert await watch._auto_merge(env, link) == {"attempt": None}
        assert await watch._auto_merge(env, replace_link(link, "fails")) == {"facts": None, "attempt": None}

    asyncio.run(body())
    assert seen == [(automerge.KIND, SESSION)] * 2
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the call, also after a failure
    assert lines == [f"auto_merge_failed session_id={SESSION} error=RuntimeError"]
    assert automerge.KIND in quota.BACKGROUND_KINDS
    assert quota.lane_of("GET", automerge.KIND) == "background"
    assert quota.lane_of("PUT", automerge.KIND) == "write"


def test_the_auto_merge_reads_count_for_no_sessions_fair_share() -> None:
    """Background work done for a session is not the session's own (`quota.Budget.spend`): the auto-merge reads never
    use up the fair share of the session whose link they read."""
    budget = quota.Budget(limit=100, remaining=50, reset=2_000_000.0)
    budget.spend(automerge.KIND, SESSION, quota.lane_of("GET", automerge.KIND))
    assert budget.spent == {}
    assert budget.counted == {"background": 1}


def test_no_type_of_work_of_an_attempt_is_left() -> None:
    """RG-04 (WP-29a): the device carries out no attempt, so no type of work of one is kept: only `github.merge` reads
    the gates of a merge as they are now (`quota.UNFRESH_KINDS`)."""
    assert not hasattr(automerge, "ATTEMPT_KIND")
    assert not hasattr(automerge, "carry_out")
    assert sorted(quota.UNFRESH_KINDS) == ["github.merge"]
