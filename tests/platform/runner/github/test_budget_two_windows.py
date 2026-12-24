"""U-RUNNER ADR-1051: GitHub keeps two overlapping rate-limit windows of the `core` resource of an App installation
(observed, not documented by GitHub: resets at about :20 and :58 of the hour, both count the same calls), and its
answers name either window in turn. The window that binds is the one with the most used, so the client keeps the word
of a live window against an answer of another window that shows less used (`GitHubClient._note_limit`,
`quota.Budget.note`), and the daemon's report names the binding window (`budgets.collect`).

Red on the state before: every answer replaced the budget's word, so the word and the report alternated between the
two windows.
"""

from __future__ import annotations

import httpx

from agent_runner.github import budgets
from agent_runner.github.client import GitHubClient, GitHubSettings, RateGate

LIMIT = 7850
NOW = 3_000_000.0
EARLY = NOW + 300
"""The window that resets in 300 s (09:58 of the recorded hour), with the most used."""
LATE = NOW + 1500
"""The window that resets in 1 500 s (10:20)."""
OWNER = "installation:31"


async def _never(_seconds: float) -> None:
    raise AssertionError("noting an answer never waits")


def client(settings: GitHubSettings, clock: list[float]) -> GitHubClient:
    return GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token=None,
        wall=lambda: clock[0],
        sleep=_never,
        gate=settings.gate(OWNER),
    )


def settings() -> GitHubSettings:
    return GitHubSettings(
        api_url="https://api.example", web_url="https://example", client_id=None, wall=lambda: NOW, sleep=_never
    )


def answer(made: GitHubClient, remaining: int, reset: float) -> float | None:
    """GitHub's answer naming `remaining` of `LIMIT` in the window to `reset`, noted by the client."""
    headers = {
        "x-ratelimit-limit": str(LIMIT),
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-reset": str(int(reset)),
    }
    return made._note_limit(httpx.Headers(headers))


def word(gate: RateGate) -> tuple[int | None, int | None, float | None, float | None]:
    budget = gate.budget("core")
    return budget.limit, budget.remaining, budget.reset, budget.seen


def test_an_answer_of_another_live_window_replaces_the_word_only_when_it_shows_more_used() -> None:
    """The recorded figures: 2 384 left in the window to 09:58, 4 611 in the window to 10:20."""
    found, clock = settings(), [NOW]
    made = client(found, clock)
    answer(made, 2384, EARLY)
    clock[0] = NOW + 1
    answer(made, 4611, LATE)  # less used: the binding word stays
    assert word(found.gate(OWNER)) == (LIMIT, 2384, EARLY, NOW)
    clock[0] = NOW + 2
    answer(made, 2300, LATE)  # more used: that window binds now
    assert word(found.gate(OWNER)) == (LIMIT, 2300, LATE, NOW + 2)


def test_an_answer_of_the_same_window_or_after_the_window_ended_replaces_the_word_as_before() -> None:
    found, clock = settings(), [NOW]
    made = client(found, clock)
    answer(made, 2384, EARLY)
    clock[0] = NOW + 1
    answer(made, 2500, EARLY)  # the same window, whatever it shows
    assert word(found.gate(OWNER)) == (LIMIT, 2500, EARLY, NOW + 1)
    clock[0] = EARLY
    answer(made, 4611, LATE)  # the word's window ended: any word
    assert word(found.gate(OWNER)) == (LIMIT, 4611, LATE, EARLY)


def test_an_exhausted_answer_of_the_less_used_window_still_closes_the_gate() -> None:
    """A 0 of any window: GitHub refuses until that reset; a used-up window shows the most used, so it binds."""
    found, clock = settings(), [NOW]
    made = client(found, clock)
    answer(made, 10, EARLY)
    assert answer(made, 0, LATE) == LATE - NOW
    assert found.gate(OWNER).budget("core").blocked_until == LATE
    assert word(found.gate(OWNER)) == (LIMIT, 0, LATE, NOW)


def test_the_report_names_the_binding_window() -> None:
    """The hub answers the floors of the window the report names (`agent_hub.github_budgets.view.window_for`). Red on
    the state before: after an answer of the later window the report named it, and the hub answered its floors."""
    found, clock = settings(), [NOW]
    made = client(found, clock)
    answer(made, 2384, EARLY)
    clock[0] = NOW + 1
    answer(made, 4611, LATE)
    items, _taken = budgets.collect(found.gates)
    assert [(item["remaining"], item["reset"], item["seen"]) for item in items] == [(2384, int(EARLY), int(NOW))]
