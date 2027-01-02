"""U-HUB-webhooks-overview (timing, ADR-1191 sections 2 and 6, V50, V51): a GitHub delivery of a repository of the
pull overview setting at the volume of `tests/platform/hub/pulls/routes/test_pull_overview_timing.py` - 50 core
repositories with 1,000 pull requests each (45,000 open), all of them listed only for the organization's setting, so
each is in effect by the setting alone (`agent_hub.github_access.IN_EFFECT`, ADR-1191 V51), 100,000 rows waiting in
`hub.audit_read_wait`.

`DELIVERIES` deliveries each of a `push` of a pull request's head branch and of a `pull_request` (`synchronize`) of an
open pull request of the first repository go through an `owner` hook of the repositories' owner. Each request of
`POST /v1/github/webhooks` is measured whole at the hub (`agent_hub.http.timing`), and after each one the job
`webhooks.relay` hands the delivery on in a pass of its own, as it does after the request's commit: its read of the
listed repositories in effect (`agent_hub.pulls.handoff.listed_repos`, with `IN_EFFECT`) and every other statement of
the pass is measured as the job's. Every single request and statement within `BOUND_MS`; the figures are printed first.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import handoff
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import PATH, SHA, create, relayed, secret_of
from tests.platform.hub.pulls.routes import test_pull_overview_timing as volume
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

DELIVERIES = 100
"""Deliveries per event, each relayed in a pass of its own."""
WARM = 5
"""Deliveries per event before the measured ones."""
BOUND_MS = maximum.of_ms("POST /v1/github/webhooks")
"""The maximum of the route in the list of the response times (ADR-4525), held for each of its statements and for
those of the relay's pass as well."""
ROUTE = ("POST", "/v1/github/webhooks")
RELAY = "job webhooks.relay"
LISTED = "SELECT r.id, r.org_id, r.default_branch, COALESCE(array_agg(b.name)"
"""The start of the read of `handoff.listed_repos` as the shape of a statement keeps it."""
OWNER = "example-org"
"""The GitHub owner of the repositories of the volume (`volume.SETTING`)."""


def _repo() -> tuple[Repo, Pull]:
    """The first repository of the volume and its open pull request 1, whose head is `feature-1`."""
    found = Repo(OWNER, "repo-1", 7001, 70, "Organization", False, "develop", None, 0)
    found.refs["refs/heads/feature-1"] = SHA
    pull = Pull(1, 100_001, "Pull 1", None, "feature-1", "develop", False, "open", "author-1", 0)
    found.pulls[1] = pull
    return found, pull


@pytest.mark.timing
def test_a_delivery_of_a_repository_of_the_setting_is_stored_and_handed_on_within_the_maximum(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hook = create(admin(watch), OWNER, watch)
    org, now = watch.desk.org, watch.hub.clock()
    for part in volume.SEED.split(";"):
        if part.strip():
            owner.execute(part, {"org": org, "now": now})
    # listed for the setting alone, as a repository the core organization's overview names and `core_repos.json` not
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE org_id = %s", (org,))
    owner.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
        (org, volume.SETTING, org, now),
    )
    quiet(migrated_db, "hub.core_repo", "hub.core_pull", "hub.audit_read_wait", "hub.core_pull_overview")
    # in effect by the setting alone: no row of the volume is coordinated
    coordinated = owner.execute("SELECT count(*) FROM hub.core_repo WHERE org_id = %s AND coordinated", (org,))
    assert coordinated.fetchone() == (0,)
    assert len(handoff.listed_repos(owner, "example-org/repo-1")) == 1
    repo, pull = _repo()
    payloads: dict[str, Callable[[int], dict[str, Any]]] = {
        "push": lambda n: gh.push(repo, "refs/heads/feature-1", "0" * 40, SHA, 1000 + n),
        "pull_request": lambda n: gh.pull_request(repo, pull, "synchronize", 1000 + n),
    }

    def delivered(event: str, n: int) -> None:
        sent = gh.deliver(event, payloads[event](n), secret_of(hook))
        answer = watch.hub.anon.post(PATH, content=sent.body, headers=sent.headers)
        assert answer.status_code == 200, answer.text
        with timing.attributed("webhooks.relay"):
            assert relayed(watch) == 1

    lines: list[str] = []
    over, slowest = 0, 0.0
    for event in payloads:
        for n in range(WARM):
            delivered(event, n)
        found = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", found)
        for n in range(WARM, WARM + DELIVERIES):
            delivered(event, n)
        snapshot = found.snapshot()
        # the case is judged only with its requests and the statements of both owners measured: none counts as 0 ms
        requests = sum(route.count for route in snapshot.routes if (route.method, route.route) == ROUTE)
        assert requests == DELIVERIES, (event, snapshot.routes)
        sampled = dict.fromkeys((f"{ROUTE[0]} {ROUTE[1]}", RELAY), 0)
        for statement in snapshot.statements:
            if statement.owner in sampled:
                sampled[statement.owner] += statement.count
        assert all(sampled.values()), (event, sampled)
        for route in snapshot.routes:
            if (route.method, route.route) == ROUTE:
                assert route.count == DELIVERIES, route
                lines.append(f"{event}: {route.count} requests, slowest {route.largest * 1000:.1f} ms at the hub")
                over, slowest = over + route.over, max(slowest, route.largest * 1000)
        listed = [item for item in snapshot.statements if item.owner == RELAY and item.shape.text.startswith(LISTED)]
        assert listed, "the relay never read the listed repositories in effect"
        for statement in sorted(snapshot.statements, key=lambda one: -one.largest):
            if statement.owner in (RELAY, f"{ROUTE[0]} {ROUTE[1]}"):
                lines.append(
                    f"{event}: {statement.owner} {statement.shape.text[:80]!r} x{statement.count}, slowest"
                    f" {statement.largest * 1000:.1f} ms"
                )
                over, slowest = over + statement.over, max(slowest, statement.largest * 1000)
        lines.append(
            f"{event}: `handoff.listed_repos` x{sum(item.count for item in listed)}, slowest"
            f" {max(item.largest for item in listed) * 1000:.1f} ms"
        )
    print("\n".join(lines))
    job_summary("`monitoring/test_github_webhooks_overview_timing.py`: " + "; ".join(lines))
    assert over == 0, lines
    assert slowest <= BOUND_MS, lines
