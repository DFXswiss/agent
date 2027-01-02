"""U-HUB-created-pulls (ADR-4675): the page "Pull Requests" and `GET /v1/orgs/{org}/pulls/states` show every open pull
request the platform created, whatever the hub can read of its repository, and nothing else of a repository that no
owner webhook covers; with the filters of a person and an age as every other row."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.pulls import every, shown
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_covered_pulls import ask, every_row, names, outside_pass
from tests.platform.hub.pulls.routes.test_pull_overview import count, counts_path, get, open_list

FREE = "third-org/free"
UNREAD: dict[str, Any] = {"read_at": None, "reconciled_at": None}
READY: dict[str, Any] = {
    "platform": True,
    "ci": "success",
    "mergeable": "clean",
    "mergeable_current": True,
    "merge_ready": True,
    "review1_result": "no_defect",
    "review1_on_head": True,
    "review2_result": "no_defect",
    "review2_on_head": True,
}


@pytest.fixture
def seed(desk: Desk) -> CoveredSeed:
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def test_a_repository_without_a_webhook_shows_only_what_the_platform_created(desk: Desk, seed: CoveredSeed) -> None:
    free = seed.covered(FREE, only_created=True)
    seed.covered_pull(free, 1, **READY)
    seed.covered_pull(free, 2)  # kept from a time with a webhook
    seed.covered_pull(free, 3, platform=True, state="merged", merged_at=seed.now, closed_at=seed.now)
    count(desk)
    found = get(desk, counts_path(desk))
    assert (found["repos"], found["total"], found["uncounted"]) == ([{"repo": FREE, "open": 1}], 1, 0)
    [row], total = every_row(desk)
    assert (row["repo"], row["number"], row["state"], row["work"]["step"], total) == (FREE, 1, "ready", "not_core", 1)
    listed = open_list(desk, repo=FREE)
    assert (listed["open"], [pull["number"] for pull in listed["pulls"]]) == (1, [1])
    answer = ask(desk, "states")
    assert names(answer["pulls"]) == [(FREE, 1)]
    assert [(repo["repo"], repo["reader"], repo["read_error"]) for repo in answer["repos"]] == [(FREE, "ok", None)]
    # it is merged: the page and the states have it no longer
    seed.run("UPDATE hub.covered_pull SET state = 'merged', closed_at = %(at)s, changed_at = %(at)s", {"at": seed.now})
    count(desk)
    assert every_row(desk)[0] == ask(desk, "states")["pulls"] == []


@pytest.mark.parametrize(
    ("repo", "step", "reader", "error"),
    [
        ({"state": "not_installed", **UNREAD}, "read_failed", "ok", "not_installed"),
        ({"state": "not_installed", "read_failure": "not_configured", **UNREAD}, "read_failed", "not_configured", None),
        ({"state": "forbidden", "read_error": "forbidden"}, "read_failed", "ok", "forbidden"),
        ({"state": "archived"}, "read_failed", "failing", None),
        ({"read_failure": "rate_limited", **UNREAD}, "read_throttled", "throttled", None),
        ({"read_failure": "unavailable", **UNREAD}, "read_failed", "failing", None),
        (UNREAD, "not_read_yet", "ok", None),
    ],
)
@pytest.mark.parametrize("webhook", [False, True])
def test_one_the_hub_cannot_read_is_shown_with_the_reason(
    desk: Desk, seed: CoveredSeed, *, repo: dict[str, Any], step: str, reader: str, error: str | None, webhook: bool
) -> None:
    """To every member, with its last stored state and never as ready; the other pull requests of the repository stay
    out, and it makes no total incomplete."""
    kept = seed.covered(FREE, only_created=not webhook, **repo)
    seed.covered_pull(kept, 1, platform=True, read_at=repo.get("read_at", seed.now))
    seed.covered_pull(kept, 2)
    count(desk)
    [row], total = every_row(desk)
    assert (names([row]), row["title"], total) == ([(FREE, 1)], "Pull 1", 1)
    assert row["state"] != "ready"
    assert row["work"]["step"] == step
    found = get(desk, counts_path(desk))
    assert (found["total"], found["uncounted"]) == (1, 0)
    # it stands there for the platform's own pull requests alone: none of the repositories without a current count
    assert [one["repo"] for one in found["repos"]] == [FREE]
    assert get(desk, counts_path(desk) + "?show=uncounted")["repos"] == []
    answer = ask(desk, "states")
    assert names(answer["pulls"]) == [(FREE, 1)]
    assert [(one["repo"], one["reader"], one["read_error"]) for one in answer["repos"]] == [(FREE, reader, error)]


def test_the_page_of_one_person_and_an_age_holds_it(desk: Desk, seed: CoveredSeed) -> None:
    """What the page asks for with `person=mine&age=24h`: the rows and figures of the caller and the chart."""
    writer = desk.scene.writer
    task = seed.task(desk.scene.wg, str(writer.id))
    free = seed.covered(FREE, only_created=True, state="not_installed", **UNREAD)
    old, young = seed.now - timedelta(hours=25), seed.now - timedelta(hours=1)
    seed.covered_pull(free, 1, platform=True, responsible_task=task, created_at=old)
    seed.covered_pull(free, 2, platform=True, responsible_task=task, created_at=young)
    seed.covered_pull(free, 3, platform=True, created_at=old)
    count(desk)
    scope: dict[str, Any] = {"wg": str(desk.scene.wg), "person": str(writer.id), "age": "24h"}
    rows, total = every_row(desk, **scope)
    assert (names(rows), rows[0]["task"]["id"], total) == ([(FREE, 1)], task, 1)
    assert ask(desk, "open-counts", writer, form=every.FORM, **scope)["total"] == 1
    chart = ask(desk, "open-history", writer, days="1", form=every.FORM_WG, **{**scope, "person": "mine"})
    assert chart["person"] == str(writer.id)


def test_the_repository_follows_its_webhook(desk: Desk, seed: CoveredSeed) -> None:
    """While a webhook covers it and its reading is current all of its pull requests count; without a current one the
    platform's own go on alone."""
    kept = seed.covered(FREE)
    seed.covered_pull(kept, 1, platform=True)
    seed.covered_pull(kept, 2)
    count(desk)
    assert get(desk, counts_path(desk))["repos"] == [{"repo": FREE, "open": 2}]
    seed.run("UPDATE hub.covered_repo SET state = 'forbidden'", {})
    count(desk)
    assert names(every_row(desk)[0]) == [(FREE, 1)]
    assert get(desk, counts_path(desk))["total"] == 1
    seed.run("UPDATE hub.covered_repo SET state = 'covered'", {})
    count(desk)
    assert len(every_row(desk)[0]) == 2


@pytest.mark.parametrize("stale", [{"read_failure": "unavailable"}, {"reconciled_at": "old"}])
def test_a_repository_without_a_current_count_still_counts_what_the_platform_created(
    desk: Desk, seed: CoveredSeed, *, stale: dict[str, Any]
) -> None:
    """Review 2 of #5076: a covered repository the hub once read completely and whose read is no longer current is one
    of the repositories without a current count (`uncounted`, named by `show=uncounted`). Its pull requests are not all
    out of the figures: the ones the platform created count by themselves, the others wait for the next read. So the
    page may not say that no pull request of such a repository is in a figure (`pulls.one.uncounted`)."""
    old = seed.now - timedelta(days=1)
    kept = seed.covered(FREE, **{key: old if value == "old" else value for key, value in stale.items()})
    seed.covered_pull(kept, 1, platform=True)
    seed.covered_pull(kept, 2)
    count(desk)
    found = get(desk, counts_path(desk))
    assert (found["repos"], found["total"], found["uncounted"]) == ([{"repo": FREE, "open": None}], 1, 1)
    only = get(desk, counts_path(desk) + "?show=uncounted")
    assert (only["repos"], only["uncounted_named"]) == ([{"repo": FREE, "open": None}], True)
    rows, total = every_row(desk)
    assert (names(rows), total) == ([(FREE, 1)], 1)


def test_the_numbers_beside_the_totals_do_not_wait_for_such_a_repository(desk: Desk, seed: CoveredSeed) -> None:
    """The hub never lists it, so it is no repository whose first reading is still to come."""
    seed.covered_pull(seed.covered(FREE, only_created=True, **UNREAD), 1, platform=True, read_at=None)
    count(desk)
    outside_pass(desk)
    answer = ask(desk, "states", desk.scene.admin)
    assert {field: answer[field] for field in shown.OUTSIDE} == {
        "unreadable_total": 0,
        "unreadable": [],
        "pending_total": 0,
        "pending": [],
    }
