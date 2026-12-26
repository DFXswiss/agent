"""U-HUB-contexts (ADR-2032): with the switches `rounds_from_hub` and `pr_outcomes_book` off, the assignment of
`GET /v1/device/pr-watch` is exactly as before: it runs the statement of before (`watch._ASSIGNED`, no column of
ADR-2032), and the `pull` of an item names neither `ended_at` nor `served_until` nor `covered`, so a device's outcome
round reads every pull request at GitHub as before; the mark of the title and text holds the base tip with the switches
on and off (ADR-2032 leaves it alone). The switched-on assignment is tested in `test_pr_watch_pull.py` (the test hub's
own state) and `test_pr_watch_covered.py`."""

from __future__ import annotations

import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.contexts import watch_text
from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, PR_OUTCOMES_BOOK, ROUNDS_FROM_HUB, Switches
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report, watched
from tests.platform.hub.contexts.test_pr_watch_pull import BASE, HEAD, CoreOrg, bound, core_org, named

OFF = frozenset(FEATURES) - {AUTO_FIX_CONFLICTS, ROUNDS_FROM_HUB, PR_OUTCOMES_BOOK}
pytestmark = pytest.mark.parametrize("switches", [Switches(LOCAL, OFF)], ids=["rounds-off"])
__all__ = ["core_org"]


def test_switched_off_the_item_is_as_before(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    # off, the assignment runs the statement of before: `PULL_COLUMNS` alone, no column of ADR-2032; on, exactly the
    # `END_COLUMNS` and the hub's own judgement of the title and text after them
    assert "merged_at" not in hub_watch._ASSIGNED
    assert "GREATEST(cp.read_at" not in hub_watch._ASSIGNED
    assert hub_watch._assignment(hub_watch.PULL_COLUMNS) == hub_watch._ASSIGNED
    # what the hub's own judgement reads (`watch_text`, #3054) is in no part of the switched-off statement either
    before = hub_watch._ASSIGNED_ENDS
    for part in (f", {hub_watch.END_COLUMNS}", f", {watch_text.COLUMNS}", watch_text.JOIN, ", w.text_at"):
        assert part not in hub_watch._ASSIGNED
        assert before.count(part) == 1
        before = before.replace(part, "")
    assert before == hub_watch._ASSIGNED
    repo_id, updated = bound(checkpoints, core_org)
    (entry,) = watched(checkpoints)["items"]
    assert ("ended_at" in entry["pull"], "served_until" in entry["pull"]) == (False, False)
    mark = hub_watch.text_mark(HEAD, "develop", updated, BASE)
    assert entry["pull"]["text_mark"] == mark
    assert report(checkpoints, item(text=[], pull=named(text_mark=mark)))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is False
    # a base that moves makes the text due again, as with the switch on
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.core_pull SET mergeable_base_sha = '{'e' * 40}' WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["text_due"], "ended_at" in entry["pull"]) == (True, False)
    # an end names no time either: the device reads the pull request itself
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = read_at WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["state"], "ended_at" in entry["pull"], "covered" in entry["pull"]) == ("merged", False, False)
