"""U-HUB-pull-releases (ADR-1516 section 18): a release pull request of the flow is no open pull request in any count of
the hub, in a core and in a covered repository, with and without a responsible task, by way of `staging` or not; a
pull request of the same branches the other way round counts like every other one; the releases stay in the list of
their own."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.pulls import derive, every, handoff, history, persons
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import put
from tests.platform.hub.pulls.routes.test_title_links import NAME, at, payload_of

Json = dict[str, Any]
RELEASES = (("develop", "staging"), ("staging", "main"), ("develop", "main"), ("develop", "master"))
"""The head and the base of each release pull request: by way of `staging`, and straight into `main` or `master`, which
is a release in every repository, also beside a `staging`."""
OTHERS = (("feature-1", "develop"), ("staging", "develop"), ("develop", "feature-2"), ("release", "main"))
"""Pull requests that are none: work, a merge back, `develop` into a work branch, and a work branch into `main`."""
HOURS = 200
"""The age of every pull request here: past each bound of the age filter."""


@pytest.fixture
def seed(desk: Desk) -> CoveredSeed:
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


@pytest.mark.parametrize(("head", "base"), [*RELEASES, *OTHERS, ("staging", "master"), ("main", "staging")])
def test_the_rule_says_the_same_in_python_and_in_sql(desk: Desk, head: str, base: str) -> None:
    release = (head, base) in {*RELEASES, ("staging", "master")}
    assert derive.flow_release(base, head) is release
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT " + derive.flow_release_sql("p") + " FROM (VALUES (%s::text, %s::text)) p (head, base)",
            (head, base),
        ).fetchone()
    assert row == (release,)


def world(desk: Desk, seed: CoveredSeed, pulls: tuple[tuple[str, str], ...]) -> int:
    """Each of `pulls` in a core and in a covered repository, once with a task of the writer and once without one; how
    many they are in each repository."""
    task = seed.task(str(desk.scene.wg), str(desk.scene.writer.id))
    app = seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now)
    tool = seed.covered("example-org/tool")
    opened = seed.now - timedelta(hours=HOURS)
    number = 0
    for head, base in pulls:
        for responsible in (task, None):
            number += 1
            # the stored `release` of a core row is the wider fact of the reviews and merges: it does not decide
            derived: Json = {"release": head in derive.RELEASE_HEADS, "counted": False}
            seed.pull(app, number, head=head, base=base, created_at=opened, **derived)
            if responsible is not None:
                link = {"id": seed.id(), "org_id": seed.org, "repo_id": app, "number": number, "task_id": task}
                seed.insert("core_pull_task", {**link, "source": "title", "at": seed.now})
            seed.covered_pull(tool, number, head=head, base=base, created_at=opened, responsible_task=responsible)
    put(desk, ["example-org/app"])
    return number


def answer(desk: Desk, route: str, **params: str) -> Json:
    response = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/{route}", params={"form": every.FORM, **params}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.parametrize("age", [None, "24h", "3d", "7d"])
def test_no_count_holds_a_release_and_every_count_holds_the_others(
    desk: Desk, seed: CoveredSeed, age: str | None
) -> None:
    """Red before: the total, the count of each repository, both lists and the bars held the releases."""
    each = world(desk, seed, (*RELEASES, *OTHERS)) // 2
    only: dict[str, str] = {} if age is None else {"age": age}
    writer = str(desk.scene.writer.id)
    counts = answer(desk, "open-counts", **only)
    assert counts["total"] == 2 * each
    assert {row["repo"]: row["open"] for row in counts["repos"]} == {"example-org/app": each, "example-org/tool": each}
    assert {row["person"]: row["open"] for row in counts["people"]} == {writer: each, persons.NOBODY: each}
    assert (counts["figures"]["all"]["open"], counts["figures"]["feature"]["open"]) == (2 * each, 2 * each)
    assert counts["figures"]["release"]["open"] == 2 * each
    others = {*range(each + 1, 2 * each + 1)}
    for kind in ("all", "feature"):
        listed = answer(desk, "open-all", kind=kind, limit="50", **only)
        assert (listed["total"], len(listed["pulls"])) == (2 * each, 2 * each)
        assert {row["number"] for row in listed["pulls"]} == others
    for repo in ("example-org/app", "example-org/tool"):
        page = answer(desk, "open-list", repo=repo, **only)
        assert (page["open"], {row["number"] for row in page["pulls"]}) == (each, others)
    for person in (writer, persons.NOBODY):
        one = answer(desk, "open-counts", person=person, **only)
        assert (one["total"], one["people"]) == (each, [{"person": person, "open": each}])


def test_a_merge_back_has_a_next_actor_the_card_shows(desk: Desk, seed: CoveredSeed) -> None:
    """Only a release has the actor `release`, for which "Who acts next" has no entry, so its entries add up to the
    total; the blocker of a merge back still says that the hub does not merge it by itself."""
    each = world(desk, seed, (*RELEASES, ("staging", "develop"))) - 2 * len(RELEASES)
    counts = answer(desk, "open-counts")
    for kind in ("all", "feature"):
        actors = counts["figures"][kind]["next"]
        assert (actors["release"], sum(actors.values())) == (0, 2 * each)
    assert counts["figures"]["release"]["next"]["release"] == 2 * 2 * len(RELEASES)
    listed = answer(desk, "open-all", kind="all", limit="50")["pulls"]
    core = [row for row in listed if row["repo"] == "example-org/app"]
    assert {(row["task"] is not None, row["next"]) for row in core} == {(True, "session"), (False, "author")}
    assert all("release" in row["blockers"] for row in core)


def test_a_release_stays_in_the_list_of_the_releases(desk: Desk, seed: CoveredSeed) -> None:
    each = world(desk, seed, RELEASES)
    counts = answer(desk, "open-counts")
    assert (counts["total"], counts["people"]) == (0, [])
    listed = answer(desk, "open-all", kind="release", limit="50")
    assert (listed["total"], len(listed["pulls"])) == (2 * each, 2 * each)
    assert {(row["repo"], row["number"]) for row in listed["pulls"]} == {
        (repo, number) for repo in ("example-org/app", "example-org/tool") for number in range(1, each + 1)
    }


def test_a_snapshot_taken_from_now_on_holds_no_release(desk: Desk, seed: CoveredSeed) -> None:
    """The points of a page from before the course (`history`, `form=2`)."""
    each = world(desk, seed, (*RELEASES, *OTHERS)) // 2
    assert history.run_job(cast(Any, SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))) == 1
    assert desk.fleet.rows(
        "SELECT total, unattributed, older_24h, older_3d, older_7d FROM hub.core_pull_open_snapshot"
    ) == [(2 * each, each, 2 * each, 2 * each, 2 * each)]
    assert desk.fleet.rows("SELECT open FROM hub.core_pull_open_person") == [(each,)]


def test_a_delivery_that_makes_a_pull_request_a_release_begins_the_pass_of_the_links(
    desk: Desk, seed: CoveredSeed
) -> None:
    """The counts of a workgroup's links follow a changed base at once (`Reads.moved`), as they follow an end, and a
    delivery that leaves the base as it is begins nothing."""
    repo = seed.repo(NAME)
    seed.pull(repo, 1, head="develop", base="feature-2", title="A title", counted=False, release=True)

    def handed(base: str, seconds: int, before: str | None = None) -> bool:
        payload = payload_of(1, "A title", at(desk, seconds), "edited")
        payload["changes"] = {"body": {"from": ""}} if before is None else {"base": {"ref": {"from": before}}}
        payload["pull_request"]["head"]["ref"] = "develop"
        payload["pull_request"]["base"]["ref"] = base
        with desk.hub.pool.connection() as connection, connection.transaction():
            reads = handoff.hand_off_safely(connection, "pull_request", payload, seconds, at(desk, seconds))
        assert isinstance(reads, handoff.Reads)
        return reads.moved

    assert handed("main", 1, before="feature-2")
    assert not handed("main", 2)
    assert handed("feature-2", 3, before="main")
