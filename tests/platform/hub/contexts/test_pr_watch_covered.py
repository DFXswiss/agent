"""U-HUB-contexts (ADR-2032, switch `pr_outcomes_book`): the assignment of `GET /v1/device/pr-watch` names for every
link whose state the hub's reader serves that the hub covers its outcome (`covered`), with GitHub's time of a merge
whatever the age of the reader's row and of a close only from a current row (`covered_ended_at`), so the device's
outcome round reads nothing of it at GitHub (`agent_hub.contexts.watch._covered`, `agent_runner.contexts.outcomes`).

Red on the state before the close rule: a close from an outdated row named GitHub's time, so it counted as ended.

Red on the old state: the item named no coverage, `ended_at` only for a merge and only from a current row, so the device
read every close, every outdated row and every link that left its assignment at GitHub.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, PR_OUTCOMES_BOOK, Switches
from agent_hub.pulls.device_pull import FRESH_S
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import watched
from tests.platform.hub.contexts.test_pr_watch_pull import CoreOrg, bound, core_org

__all__ = ["core_org"]


@without_auto_fix
@pytest.mark.parametrize(("state", "ended"), [("merged", True), ("closed", False)])
def test_from_an_outdated_row_a_merge_is_covered_with_githubs_time_and_a_close_without_one(
    checkpoints: Checkpoints, core_org: CoreOrg, state: str, ended: bool
) -> None:
    """A merge names GitHub's time in `covered_ended_at` also from an outdated row (a merge is final); a close from an
    outdated row names none, so the device takes no end: a pull request may be reopened, and an outdated close never
    counts as ended."""
    repo_id, _updated = bound(checkpoints, core_org)
    old = checkpoints.outbox.hub.clock() - timedelta(seconds=FRESH_S + 60)
    merged_at, closed_at = (old, old) if state == "merged" else (None, old)
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.core_pull SET state = '{state}', read_at = %s, merged_at = %s, closed_at = %s WHERE repo_id = %s",
        old,
        merged_at,
        closed_at,
        repo_id,
    )
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    expected = format_time(old) if ended else None
    assert (pull["state"], pull["covered"], pull["covered_ended_at"]) == (state, True, expected)
    assert ("ended_at" in pull, "served_until" in pull) == (False, False)  # nothing current to take an open state from


@without_auto_fix
def test_a_close_from_a_current_row_is_covered_with_githubs_time(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", updated, repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["state"], pull["covered"], pull["covered_ended_at"]) == ("closed", True, format_time(updated))
    assert pull["served_until"] == format_time(updated + timedelta(seconds=FRESH_S))


@without_auto_fix
def test_an_open_link_is_covered_and_its_state_served_until_the_hubs_time(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    _repo_id, updated = bound(checkpoints, core_org)
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["covered"], pull["covered_ended_at"]) == (True, None)
    assert pull["served_until"] == format_time(updated + timedelta(seconds=FRESH_S))


@without_auto_fix
def test_an_end_without_githubs_time_is_covered_without_one(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo_id)
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["state"], pull["covered"], pull["covered_ended_at"]) == ("closed", True, None)


@pytest.mark.parametrize(
    "switches", [Switches(LOCAL, frozenset(FEATURES) - {AUTO_FIX_CONFLICTS, PR_OUTCOMES_BOOK})], ids=["book-off"]
)
def test_without_the_switch_no_link_is_covered(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """The switch off: `covered` and `covered_ended_at` are absent, and the item is that of `rounds_from_hub` alone."""
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = read_at WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert ("covered" in pull, "covered_ended_at" in pull, pull["ended_at"]) == (False, False, None)
