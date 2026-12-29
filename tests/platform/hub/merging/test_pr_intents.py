"""U-HUB-prflow view (ADR-1661, #1754): `GET /v1/orgs/{org}/pr-intents` shows the shadow of the hub's pull request
orchestration read-only through the Agent API.

A member reads the organization's newest recorded intents, newest first, each with its repository as `owner/name`, the
planner's codes and the outcome of its run (the outcome before the claim, `claimed` while only the claim exists, null
without a run); `summary` counts the listed intents per kind and mode and `cut` says when older ones were left out.
Another organization's intents are never shown, a non-member and an unknown organization get `404 not_found`, and with
the switch `hub_pr_orchestration` off the route does not exist. Every answer is checked against its contract by the
test client.

The plan of the view's statement is judged here on `TOTAL` intents, with the seed and the assertions of the timed test
(`test_pr_intents_timing.py`) and without a clock.

Red on the old state: no route showed the intents (`404` for every caller)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import view
from agent_hub.prflow.plan import intent_key
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.test_pr_intents_timing import SEEDED, assert_plan, seed_intents
from tests.platform.hub.orgs.support import new_id

Owner = psycopg.Connection[Any]
TOTAL, MINE = 4_000, 2_400
"""The intents of the test of the plan and those of the organization it reads, the oldest: the shares of the timed test,
and still more of the organization's than the view shows."""


def path(org: str) -> str:
    return f"/v1/orgs/{org}/pr-intents"


def repo(owner: Owner, org: str, name: str) -> str:
    """A listed core repository of `org`."""
    ident = uuid7()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, now(), 'ok', 60)",
        (ident, org, name),
    )
    return ident


class Seeder:
    """Records intents and runs of one organization through the owner's connection, each a second after the last."""

    def __init__(self, owner: Owner, checkpoints: Checkpoints) -> None:
        self.owner = owner
        self.at = checkpoints.outbox.hub.clock() - timedelta(hours=1)

    def intent(
        self,
        org: str,
        repo_id: str,
        number: int,
        kind: str,
        *,
        mode: str = "shadow",
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.at += timedelta(seconds=1)
        ident, head = uuid7(), f"{number:040x}"
        key = intent_key(str(repo_id), number, head, kind, format_time(self.at))
        self.owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (ident, org, repo_id, number, head, kind, key, mode, json.dumps(detail or {}), self.at),
        )
        return {"id": str(ident), "key": key, "head_sha": head, "recorded_at": format_time(self.at)}

    def run(self, org: str, key: str, outcome: str) -> None:
        self.at += timedelta(seconds=1)
        self.owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            (uuid7(), org, key, outcome, self.at),
        )


def test_a_member_reads_the_newest_intents_with_their_runs_and_only_of_the_organization(
    checkpoints: Checkpoints, owner: Owner
) -> None:
    scene_ = checkpoints.scene
    org, other = scene_.org, new_id()
    seed = Seeder(owner, checkpoints)
    agent, theirs = repo(owner, org, "dfxswiss/agent"), repo(owner, other, "dfxswiss/agent")
    detail = {"description": "review1_missing", "note": "a text", "reason": "Not A Code"}
    shadow = seed.intent(org, agent, 7, "status", detail=detail)
    done = seed.intent(org, agent, 8, "ready", mode="live")
    seed.run(org, done["key"], "claimed")
    seed.run(org, done["key"], "done")
    claimed = seed.intent(org, agent, 9, "ci_dispatch", mode="live", detail={"cycle": "0"})
    seed.run(org, claimed["key"], "claimed")
    refused = seed.intent(org, agent, 9, "merge_request", detail={"needs_person": "false", "route": "ordinary"})
    seed.run(org, refused["key"], "refused:not_mergeable")  # an outcome without a claim, as a stale one is written
    foreign = seed.intent(other, theirs, 7, "status", detail={"description": "conflict"})
    seed.run(other, foreign["key"], "done")
    seed.run(other, shadow["key"], "failed")  # another organization's run of the same key is not this intent's

    def row(made: dict[str, Any], number: int, kind: str, *, mode: str, found: Any, outcome: str | None) -> Any:
        return {
            "id": made["id"],
            "repo": "dfxswiss/agent",
            "number": number,
            "head_sha": made["head_sha"],
            "kind": kind,
            "mode": mode,
            "detail": found,
            "recorded_at": made["recorded_at"],
            "outcome": outcome,
        }

    expected = {
        "intents": [
            row(
                refused,
                9,
                "merge_request",
                mode="shadow",
                found={"needs_person": "false", "route": "ordinary"},
                outcome="refused:not_mergeable",
            ),
            row(claimed, 9, "ci_dispatch", mode="live", found={"cycle": "0"}, outcome="claimed"),
            row(done, 8, "ready", mode="live", found={}, outcome="done"),
            row(shadow, 7, "status", mode="shadow", found={"description": "review1_missing"}, outcome=None),
        ],
        "summary": {
            "kinds": {"ci_dispatch": 1, "merge_request": 1, "ready": 1, "status": 1},
            "modes": {"live": 2, "shadow": 2},
        },
        "cut": False,
    }
    assert error(scene_.reader.browser.get(path(org))) == (200, expected)
    assert error(scene_.admin.browser.get(path(org))) == (200, expected)


def test_an_organization_without_intents_answers_empty(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    assert error(scene_.writer.browser.get(path(scene_.org))) == (
        200,
        {"intents": [], "summary": {"kinds": {}, "modes": {}}, "cut": False},
    )


def test_cut_and_the_summary_count_only_the_listed_intents(
    checkpoints: Checkpoints, owner: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_ = checkpoints.scene
    org = scene_.org
    seed = Seeder(owner, checkpoints)
    agent = repo(owner, org, "dfxswiss/agent")
    made = [seed.intent(org, agent, 1, "ci_cancel"), seed.intent(org, agent, 2, "status")]
    made += [seed.intent(org, agent, 3, "status", mode="live")]
    monkeypatch.setattr(view, "SHOWN", 3)
    exact = error(scene_.reader.browser.get(path(org)))[1]
    assert (len(exact["intents"]), exact["cut"]) == (3, False)  # exactly as many as shown: nothing left out
    made += [seed.intent(org, agent, 4, "review_1"), seed.intent(org, agent, 5, "status")]
    listed = error(scene_.reader.browser.get(path(org)))[1]
    assert [intent["id"] for intent in listed["intents"]] == [made[4]["id"], made[3]["id"], made[2]["id"]]
    assert listed["cut"] is True
    assert listed["summary"] == {"kinds": {"review_1": 1, "status": 2}, "modes": {"live": 1, "shadow": 2}}


def test_the_view_of_the_intents_reads_by_its_indexes_in_their_order(checkpoints: Checkpoints, owner: Owner) -> None:
    """The view reads an organization's newest intents by `core_pull_intent_org_recorded` and their runs by an index of
    the runs, never a table whole, without statistics and with them, there in the order of the index, past none of the
    other organizations' newer intents; it reads one row more than it shows and says that it cut the list."""
    seed_intents(checkpoints, owner, TOTAL, MINE)
    org, pool = str(checkpoints.scene.org), checkpoints.outbox.hub.pool

    def connect() -> Owner:
        return psycopg.connect(pool.conninfo, **{**(pool.kwargs or {}), "autocommit": True})

    assert_plan(connect, org, "no statistics", ordered=False)
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    assert_plan(connect, org, "analyzed", ordered=True)
    with connect() as connection:
        assert len(view.read(connection, UUID(org))) == view.SHOWN + 1
    body = error(checkpoints.scene.reader.browser.get(path(org)))[1]
    assert (len(body["intents"]), body["cut"]) == (view.SHOWN, True)


def test_a_non_member_and_an_unknown_organization_get_not_found(checkpoints: Checkpoints, owner: Owner) -> None:
    scene_ = checkpoints.scene
    seed = Seeder(owner, checkpoints)
    seed.intent(scene_.org, repo(owner, scene_.org, "dfxswiss/agent"), 1, "status")
    assert error(scene_.stranger.browser.get(path(scene_.org))) == (404, {"error": "not_found"})
    assert error(scene_.admin.browser.get(path(new_id()))) == (404, {"error": "not_found"})


@switched_off
def test_switched_off_the_route_does_not_exist(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    assert error(scene_.admin.browser.get(path(scene_.org)))[0] == 404
    assert error(scene_.reader.browser.get(path(scene_.org)))[0] == 404
