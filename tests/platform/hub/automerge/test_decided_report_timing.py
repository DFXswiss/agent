"""ADR-1191 sections 1 and 6 for V17 (`docs/platform/hub-call-inventory.md`): `POST /v1/device/pr-watch` answers every
single report within the maximum when each report decides and writes many links, at the volume of
`tests/platform/hub/automerge/reasons_timing.py` (its module docstring).

`FINISHED` of the report's 50 candidates are finished (passing kept facts of their current head, pull requests open
into `develop`, not drafts) and the hand-over is off. Before each call, outside the measurement, their auto-merge states
are removed, so every measured report decides all of them anew and writes `FINISHED` state rows and `FINISHED` audit
rows `pr.auto_merge` in its one transaction (the scene of Review 2 of #1938).

A second scene has the hand-over on and the settings of the workgroup saved but not published, so the hub does not judge
the workgroup (ADR-1316 D-7): every finished link waits `constraints_unjudged`, and each measured report also reads why
(`mergepolicy.constraints.CAUSES`, `automerge.store._cause`). In a third one every finished link is held by its files
(`automerge.store.FILE_HOLDS`) and tells it to a device that announced `hold.files`.

Each call is measured by the timer around the hub app's whole ASGI stack (`reasons_timing.measure`): `WARM` calls first,
then `CALLS`, every one below the maximum (ADR-1191 section 1, no percentile); the hub's own check of every statement
(`hub.statement`) holds the report's statements, its COMMIT included. Marked `timing`: it runs only in a measuring
run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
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
from tests.platform.hub.automerge.test_handover_report_timing import ELIGIBLE, FRESH, MANDATE, PASSING
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.merging.test_merge_constraints import settings_event
from tests.platform.hub.quiet import quiet

FINISHED = 24
ROUTE = f"POST /v1/device/pr-watch ({FINISHED} decided anew)"
FORGET = "DELETE FROM hub.auto_merge_state WHERE wg_id = %s AND tag = ANY(%s)"
"""The finished links' states removed before each call (outside the measurement), so the report decides them anew."""
UNJUDGED = f"POST /v1/device/pr-watch ({FINISHED} of a workgroup that is not judged)"
HELD = f"POST /v1/device/pr-watch ({FINISHED} told of a hold by their files)"
CAUSED = (
    "SELECT reason_detail->>'code', count(*)::int FROM hub.auto_merge_state WHERE reason = 'constraints_unjudged'"
    " GROUP BY 1"
)


@pytest.fixture(autouse=True)
def hand_over_reset() -> Iterator[None]:
    yield
    policy.set_hand_over(False)


@pytest.mark.timing
def test_the_report_that_decides_many_links_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy.set_hand_over(False)
    # with the hand-over off the ordered attempt goes to no one (WP-29a, `store._not_handed`)
    within(ROUTE, decide_anew(checkpoints, owner, migrated_db, monkeypatch, reason="executor_unavailable"))


@pytest.mark.timing
def test_the_report_of_a_workgroup_that_is_not_judged_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_event(checkpoints)  # saved, never published: the hub keeps no constraints of it (`stale`)
    policy.set_hand_over(True)
    found = decide_anew(checkpoints, owner, migrated_db, monkeypatch, reason="constraints_unjudged", repo=MANDATE)
    # the report read why (`constraints.CAUSES`), and each link says it
    assert owner.execute(CAUSED).fetchall() == [("stale", FINISHED)]
    within(UNJUDGED, found)


@pytest.mark.timing
def test_the_report_that_tells_many_file_holds_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each finished link waits `rules_mixed` and tells it, which reads what the device announced (`store._words`)."""
    policy.set_hand_over(False)
    owner.execute("UPDATE hub.device SET features = %s", (["hold.files", "ready.hub"],))
    found = decide_anew(
        checkpoints, owner, migrated_db, monkeypatch, reason="rules_mixed", held={"rules_files": "mixed"}, told=True
    )
    within(HELD, found)


def within(route: str, durations: list[float]) -> None:
    """Print the figures of `route` and hold its bound for every call."""
    print("ms max/p99/median", route, [round(value, 1) for value in figures(durations)])
    over = [round(value * 1000, 1) for value in durations if value >= rt.BOUND_SECONDS]
    assert not over, {route: over}


def decide_anew(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    database: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    *,
    reason: str,
    repo: str = rt.REPO,
    held: Mapping[str, Any] | None = None,
    told: bool = False,
) -> list[float]:
    """The durations of the report whose `FINISHED` finished links are all decided anew and wait with `reason` (module
    docstring), the seed's repository renamed to `repo`, their facts changed by `held`; `told`: each tells the
    reason."""
    timer, _routes = rt.prepare(checkpoints, owner, monkeypatch)
    owner.execute("UPDATE hub.core_repo SET full_name = %s WHERE full_name = %s", (repo, rt.REPO))
    hub, org = checkpoints.outbox.hub, str(checkpoints.scene.org)
    wg, device = str(checkpoints.outbox.desk.wg), checkpoints.client()
    candidates = [rt.NUMBER - index for index in range(rt.CANDIDATES)]  # the measured link's, then `candidates`
    eligible = {
        int(row[0]) for row in owner.execute(ELIGIBLE, {"org": org, "numbers": candidates, "repo": repo}).fetchall()
    }
    positions = [index for index, number in enumerate(candidates) if number in eligible][:FINISHED]
    assert len(positions) == FINISHED, "the seed holds too few candidates open into develop"
    numbers = [candidates[index] for index in positions]
    tags = [TAG if index == 0 else rt.tag_of(index) for index in positions]
    values = {"org": org, "numbers": numbers, "repo": repo}
    # kept as a build of the hub keeps them, with the mark of the switch `records_decide` while it is on
    kept = {name: value for name, value in facts(**(held or {})).items() if name not in LINK_ONLY}
    kept |= {checks.ROWS: "success"} | review_columns.mark()
    owner.execute(PASSING, {**values, "facts": Jsonb(kept), "at": hub.clock()})
    item = merge_item(None)
    body = {"items": [item] + [{**item, "tag": rt.tag_of(index)} for index in range(1, rt.CANDIDATES)]}
    quiet(database, *rt.SEEDED, "hub.core_pull_facts", "hub.auto_merge_state")

    def decided() -> None:
        hub.clock.advance(1)
        owner.execute(FRESH, {**values, "at": hub.clock()})
        owner.execute(FORGET, (wg, tags))
        answer = rt.ok(device.post(TARGET, json=body, extensions=NOT_CONTRACT))
        ordered = [answer["items"][index]["auto_merge"] for index in positions]
        # every finished link decided anew, its state row and its audit row written: each waits without an attempt
        assert all(
            (found["state"], found["reason"], found["attempt"]) == ("waiting", reason, None) for found in ordered
        ), ordered
        if told:
            assert all((found["tell"] or {}).get("reason") == reason for found in ordered), ordered

    return rt.measure(timer, decided)
