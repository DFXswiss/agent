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
the pass is measured as the job's. Every single request and statement within 100 ms; the figures are printed first.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import PATH, SHA, create, relayed, secret_of
from tests.platform.hub.pulls.routes import test_pull_overview_timing as volume
from tests.platform.hub.pulls.timing_links import job_summary

DELIVERIES = 100
"""Deliveries per event, each relayed in a pass of its own."""
WARM = 5
"""Deliveries per event before the measured ones."""
BOUND_MS = 100.0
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
def test_a_delivery_of_a_repository_of_the_setting_is_stored_and_handed_on_within_100_ms(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hook = create(admin(watch), OWNER, watch)
    desk = watch.desk
    volume.seeded(desk, owner, migrated_db)
    saved = desk.scene.admin.browser.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": volume.SETTING})
    assert saved.status_code == 200, saved.text
    [(in_effect,)] = owner.execute(
        "SELECT count(*) FROM hub.core_repo WHERE full_name = 'example-org/repo-1' AND NOT coordinated"
        " AND unlisted_at IS NULL"
    ).fetchall()
    assert in_effect == 1  # in effect by the setting alone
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
        for item in snapshot.routes:
            if (item.method, item.route) == ROUTE:
                assert item.count == DELIVERIES, item
                lines.append(f"{event}: {item.count} requests, slowest {item.largest * 1000:.1f} ms at the hub")
                over, slowest = over + item.over, max(slowest, item.largest * 1000)
        listed = [item for item in snapshot.statements if item.owner == RELAY and item.shape.text.startswith(LISTED)]
        assert listed, "the relay never read the listed repositories in effect"
        for item in sorted(snapshot.statements, key=lambda one: -one.largest):
            if item.owner in (RELAY, f"{ROUTE[0]} {ROUTE[1]}"):
                lines.append(
                    f"{event}: {item.owner} {item.shape.text[:80]!r} x{item.count}, slowest"
                    f" {item.largest * 1000:.1f} ms"
                )
                over, slowest = over + item.over, max(slowest, item.largest * 1000)
        lines.append(
            f"{event}: `handoff.listed_repos` x{sum(item.count for item in listed)}, slowest"
            f" {max(item.largest for item in listed) * 1000:.1f} ms"
        )
    print("\n".join(lines))
    job_summary("`monitoring/test_github_webhooks_overview_timing.py`: " + "; ".join(lines))
    assert over == 0, lines
    assert slowest <= BOUND_MS, lines
