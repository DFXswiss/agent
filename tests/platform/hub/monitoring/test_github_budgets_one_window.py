"""U-HUB ADR-1051 addendum of 2026-12-24 through the store and the route: each executor is answered the view of the
window its own scheduler goes by, with that window's sessions and floors, and the platform's view stays the newest
word's window. The limit, remainders and resets are the recorded ones of 2026-12-24; the order of `seen` (the word of
the window to 01:58:07 newer) is the case set here. Red on the old state: the executor of the earlier window was
answered the newest window's view.
"""

from __future__ import annotations

from typing import Any

from agent_hub.github_budgets import view
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin

PATH = "/v1/device/github-budgets"
VIEW = "/v1/platform/github-budgets"
LANES = {"write": 0, "read": 0, "background": 0}
SESSION_A = "01930099-0000-7000-8000-0000000000a1"
SESSION_B = "01930099-0000-7000-8000-0000000000b2"


def budget(remaining: int, reset: int, seen: int, session: str) -> dict[str, Any]:
    """One budget of a report of the DFX App installation's `core` (limit 7 850)."""
    return {
        "identity": "installation:189561978",
        "resource": "core",
        "limit": 7850,
        "remaining": remaining,
        "reset": reset,
        "seen": seen,
        "counted": dict(LANES),
        "held": dict(LANES),
        "longest": dict(LANES),
        "sessions": [session],
    }


def test_each_executor_gets_the_view_of_its_own_window_and_the_platform_the_newest(watch: Watch) -> None:
    first, now = watch.shared, int(watch.now().timestamp())
    second, _ = watch.fleet.platform_device()
    watch.desk.online(second)
    newest = budget(7587, now + 3307, now - 1, SESSION_B)  # the window to 01:58:07, seen last in this case
    assert watch.fleet.client(second).post(PATH, json={"budgets": [newest]}).status_code == 200
    older = budget(3691, now + 1024, now - 10, SESSION_A)  # the window to 01:20:04, which shows more used
    answer = watch.fleet.client(first).post(PATH, json={"budgets": [older]})
    assert answer.status_code == 200, answer.text
    [core] = answer.json()["budgets"]
    assert (core["reset"], core["remaining"], core["sessions"]) == (now + 1024, 3691, 1)
    rates = {"write": 0.0, "read": 0.0, "background": 0.0}  # nothing counted
    reset = float(now + 1024)
    assert core["floors"] == view.floors(7850, reset, rates, watch.now().timestamp())
    assert core["following"] == view.floors(7850, reset + 3600, rates, reset)
    again = watch.fleet.client(second).post(PATH, json={"budgets": [newest]})
    assert again.status_code == 200, again.text
    [other] = again.json()["budgets"]
    assert (other["reset"], other["remaining"], other["sessions"]) == (now + 3307, 7587, 1)
    [shown] = admin(watch).browser.get(VIEW).json()["budgets"]
    assert (shown["remaining"], shown["sessions"], shown["devices"]) == (7587, 1, 2)
