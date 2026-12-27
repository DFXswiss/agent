"""ADR-1822: one sentence per blocker code. The agent tool cannot import the hub, so `pr merge` keeps its own copy of
the sentences of the codes the hub explains as well (`prmerge.LOCAL_TEXTS`); this test keeps both word for word equal,
and keeps the codes only the tool reports apart from every code the hub knows."""

from __future__ import annotations

from agent_hub.merging import requests
from agent_platform import prmerge

TOOL_ONLY = {
    "not_kept",
    "release_pull",
    "no_task",
    "task_unreadable",
    "forbidden",
    "mode_needs_instruction",
    "frozen",
    "not_found",
    "not_draft",
    "led_by_other",
}


def test_the_tool_says_what_the_hub_says_for_every_shared_code() -> None:
    shared = set(prmerge.LOCAL_TEXTS) & set(requests.BLOCKER_TEXTS)
    assert shared == set(prmerge.LOCAL_TEXTS) - TOOL_ONLY
    for code in shared:
        assert prmerge.LOCAL_TEXTS[code] == requests.BLOCKER_TEXTS[code], code


def test_the_tools_own_codes_are_no_code_of_the_hub() -> None:
    assert set(prmerge.LOCAL_TEXTS) >= TOOL_ONLY
    assert not TOOL_ONLY & set(requests.BLOCKER_TEXTS)
