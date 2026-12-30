"""ADR-1191 sections 1 and 6 for V17 (`docs/platform/hub-call-inventory.md`): `POST /v1/device/pr-watch` answers every
single report within the maximum when each report decides and writes many links, at the volume of
`tests/platform/hub/automerge/reasons_timing.py` (its module docstring).

`FINISHED` of the report's 50 candidates are finished (passing kept facts of their current head, pull requests open
into `develop`, not drafts) and the hand-over is off. Before each call, outside the measurement, their auto-merge states
are removed, so every measured report decides all of them anew and writes `FINISHED` state rows and `FINISHED` audit
rows `pr.auto_merge` in its one transaction (the scene of Review 2 of #1938).

Each call is measured by the timer around the hub app's whole ASGI stack (`reasons_timing.measure`): `WARM` calls first,
then `CALLS`, every one below the maximum (ADR-1191 section 1, no percentile); the hub's own check of every statement
(`hub.statement`) holds the report's statements, its COMMIT included. Marked `timing`: it runs only in a measuring
run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import review_columns
from agent_hub.automerge.rules import checks
from agent_hub.merging import policy
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.automerge import reasons_timing as rt
from tests.platform.hub.automerge.support import LINK_ONLY
from tests.platform.hub.automerge.test_decision import facts, merge_item
from tests.platform.hub.automerge.test_handover_report_timing import ELIGIBLE, FRESH, PASSING
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.quiet import quiet

FINISHED = 24
ROUTE = f"POST /v1/device/pr-watch ({FINISHED} decided anew)"
FORGET = "DELETE FROM hub.auto_merge_state WHERE wg_id = %s AND tag = ANY(%s)"
"""The finished links' states removed before each call (outside the measurement), so the report decides them anew."""


@pytest.mark.timing
def test_the_report_that_decides_many_links_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timer, _routes = rt.prepare(checkpoints, owner, monkeypatch)
    hub, org = checkpoints.outbox.hub, str(checkpoints.scene.org)
    wg, device = str(checkpoints.outbox.desk.wg), checkpoints.client()
    candidates = [rt.NUMBER - index for index in range(rt.CANDIDATES)]  # the measured link's, then `candidates`
    eligible = {
        int(row[0]) for row in owner.execute(ELIGIBLE, {"org": org, "numbers": candidates, "repo": rt.REPO}).fetchall()
    }
    positions = [index for index, number in enumerate(candidates) if number in eligible][:FINISHED]
    assert len(positions) == FINISHED, "the seed holds too few candidates open into develop"
    numbers = [candidates[index] for index in positions]
    tags = [TAG if index == 0 else rt.tag_of(index) for index in positions]
    values = {"org": org, "numbers": numbers, "repo": rt.REPO}
    # kept as a build of the hub keeps them, with the mark of the switch `records_decide` while it is on
    kept = {name: value for name, value in facts().items() if name not in LINK_ONLY}
    kept |= {checks.ROWS: "success"} | review_columns.mark()
    owner.execute(PASSING, {**values, "facts": Jsonb(kept), "at": hub.clock()})
    item = merge_item(None)
    body = {"items": [item] + [{**item, "tag": rt.tag_of(index)} for index in range(1, rt.CANDIDATES)]}
    policy.set_hand_over(False)
    quiet(migrated_db, *rt.SEEDED, "hub.core_pull_facts", "hub.auto_merge_state")

    def decided() -> None:
        hub.clock.advance(1)
        owner.execute(FRESH, {**values, "at": hub.clock()})
        owner.execute(FORGET, (wg, tags))
        answer = rt.ok(device.post(TARGET, json=body, extensions=NOT_CONTRACT))
        ordered = [answer["items"][index]["auto_merge"] for index in positions]
        # every finished link decided anew, its state row and its audit row written: with the hand-over off the ordered
        # attempt goes to no one (WP-29a, `store._not_handed`), so each link waits `executor_unavailable` without one
        assert all(
            (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
            for found in ordered
        ), ordered

    durations = rt.measure(timer, decided)
    print("ms max/p99/median", ROUTE, [round(value, 1) for value in figures(durations)])
    over = [round(value * 1000, 1) for value in durations if value >= rt.BOUND_SECONDS]
    assert not over, {ROUTE: over}
