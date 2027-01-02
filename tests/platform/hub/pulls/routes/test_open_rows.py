"""U-HUB-open-rows (ADR-1516 section 10, contracts/changes/PULLS-OPEN-ROWS.md): the rows behind every count of open pull
requests come from one read, `GET /v1/orgs/{org}/pulls/open-all`, and hold exactly what `open-counts` counts for the
same person and age, with repositories kept or left out and with or without the release pull requests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.coordinator import nextstep
from agent_hub.pulls import every, persons
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.bars_support import (
    AGES,
    CORE,
    COVERED,
    Json,
    World,
    bar,
    bar_of,
    bars_world,
    listed,
    older,
)
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import count, put

FREE = "third-org/free"
RESPONSE = Path(__file__).parents[5] / "contracts/api/pulls-open-all.response.json"


@pytest.fixture
def seed(desk: Desk) -> CoveredSeed:
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def chosen() -> tuple[tuple[dict[str, str], tuple[str, ...]], ...]:
    """Each choice of repositories as a query, and the repositories whose pull requests it keeps."""
    both = f"{CORE},{COVERED}"
    return (
        ({}, (CORE, COVERED)),
        ({"repo": CORE}, (CORE,)),
        ({"repo": both.upper()}, (CORE, COVERED)),
        ({"not_repo": CORE}, (COVERED,)),
        ({"not_repo": COVERED}, (CORE,)),
        ({"not_repo": both}, ()),
        ({"repo": both, "not_repo": COVERED}, (CORE,)),
    )


def agree(desk: Desk, actor: Any, world: World, wgs: tuple[str, ...], who: str | None) -> None:
    """For `who` (None: everybody) and every age the rows of each choice of repositories are as many as `open-counts`
    counts in them, and those without the release pull requests are the ones the test wrote."""
    for choice in AGES:
        counts = {row["repo"]: row["open"] for row in bar(desk, "open-counts", actor, age=choice, person=who)["repos"]}
        mine = [pull for pull in older(world.pulls, choice) if who is None or bar_of(pull, wgs) == who]
        for asked, repos in chosen():
            said = (choice, who, asked)
            rows, total = listed(desk, "open-all", actor, kind="all", age=choice, person=who, **asked)
            assert len(rows) == sum(counts[repo] for repo in repos), said
            assert {row["repo"] for row in rows} <= set(repos), said
            # the hub stores a figure for one repository and for all of them, and counts nothing for another choice
            stored = asked in ({}, {"repo": CORE})
            assert total == (len(rows) if stored else None), said
            features, _total = listed(desk, "open-all", actor, kind="feature", age=choice, person=who, **asked)
            expected = {(pull.repo, pull.number) for pull in mine if not pull.release and pull.repo in repos}
            assert {(row["repo"], row["number"]) for row in features} == expected, said
            assert len(features) == len(expected), said
            assert [row for row in features if row["release"]] == [], said


def test_the_rows_are_as_many_as_every_count_says(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, scene = bars_world(desk, seed, monkeypatch), desk.scene
    shared = (world.default, world.wg)
    for who in (None, persons.NOBODY, persons.HIDDEN, world.writer, world.admin):
        agree(desk, scene.reader, world, shared, who)
    agree(desk, scene.admin, world, (*shared, world.secret), world.admin)


def test_a_row_names_its_address_its_task_and_nobody_without_one(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = bars_world(desk, seed, monkeypatch)
    made = {(pull.repo, pull.number): pull for pull in world.pulls}
    rows, _total = listed(desk, "open-all", desk.scene.reader, kind="all")
    seen: set[str] = set()
    for row in rows:
        pull = made[row["repo"], row["number"]]
        assert row["url"] == f"https://github.com/{row['repo']}/pull/{row['number']}"
        assert row["unknown_reason"] is None
        kind = "none" if pull.wg is None else "hidden" if pull.wg == world.secret else "task"
        seen.add(kind)
        assert row["task_hidden"] == (kind == "hidden")
        if kind == "task":
            assert (row["person_id"], row["task"]["state"]) == (pull.person, "working")
        else:
            assert (row["person_id"], row["task"]) == (None, None)
    assert seen == {"none", "hidden", "task"}
    mine, _total = listed(desk, "open-all", desk.scene.reader, kind="all", person="none")
    assert {(row["repo"], row["number"]) for row in mine} <= {key for key, pull in made.items() if pull.wg is None}
    assert mine


@pytest.mark.parametrize(
    ("repo", "reason"),
    [
        ({"read_failure": "unavailable"}, "read_failed"),
        ({"read_failure": "rate_limited"}, "read_throttled"),
        ({"state": "not_installed"}, "read_failed"),
        ({"state": "forbidden", "read_error": "forbidden"}, "read_failed"),
    ],
)
def test_one_of_a_repository_the_hub_cannot_read_says_that_its_state_is_unknown(
    desk: Desk, seed: CoveredSeed, *, repo: dict[str, Any], reason: str
) -> None:
    """Also to a member who does not read the workgroup of its task."""
    secret = seed.id()
    wg = {"id": secret, "org": seed.org}
    seed.run("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)", wg)
    kept = seed.covered(FREE, only_created=True, **repo)
    seed.covered_pull(kept, 1, platform=True)
    seed.covered_pull(kept, 2, platform=True, responsible_task=seed.task(secret, str(desk.scene.writer.id)))
    known = seed.covered("third-org/read", only_created=True)
    seed.covered_pull(known, 3, platform=True)
    count(desk)
    rows, total = listed(desk, "open-all", desk.scene.reader, kind="all")
    assert total == len(rows)
    reasons = {row["number"]: row["unknown_reason"] for row in rows}
    assert reasons.pop(3) is None
    assert set(reasons.values()) <= {reason}
    if "state" not in repo:  # whether one of a repository the hub lost altogether counts is not this rule's matter
        assert sorted(reasons) == [1, 2]


def test_the_reasons_are_those_of_the_reader() -> None:
    assert every.READING == nextstep.READING
    row = json.loads(RESPONSE.read_text())["properties"]["pulls"]["items"]["properties"]
    assert set(row["unknown_reason"]["enum"]) == {*every.READING, None}


def refused(desk: Desk, status: int, **params: str) -> Json:
    response = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/open-all", params=params, extensions=NOT_CONTRACT
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def test_a_choice_of_repositories_never_answers_a_wider_list(desk: Desk, seed: CoveredSeed) -> None:
    app = seed.repo(CORE, read_at=seed.now, reconciled_at=seed.now)
    seed.pull(app, 1)
    seed.repo("example-org/unread")
    put(desk, [CORE, "example-org/unread", "example-org/never"])
    many = ",".join(f"example-org/r{number}" for number in range(every.REPOS_MAX + 1))
    for name in ("repo", "not_repo"):
        invalid = {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}}
        for value in ("", "tool", f"{CORE},", f"{CORE}, {CORE}", many):
            assert refused(desk, 400, form=every.FORM, **{name: value}) == invalid, (name, value)
        assert refused(desk, 404, form=every.FORM, **{name: f"{CORE},example-org/other"}) == {"error": "not_found"}
    # a client from before `form` reads a number for every total, and the hub stores none for these
    for asked in ({"not_repo": CORE}, {"repo": f"{CORE},example-org/unread"}):
        assert refused(desk, 409, **asked) == {"error": "client_outdated"}, asked
    # a repository the hub never read has no row to leave out. Red before: it left out every pull request
    for name in ("example-org/unread", "example-org/never"):
        found = bar(desk, "open-all", not_repo=name)
        assert ([row["number"] for row in found["pulls"]], found["total"], found["uncounted"]) == ([1], None, 2), name
    both = bar(desk, "open-all", repo=f"{CORE},example-org/never")
    assert ([row["number"] for row in both["pulls"]], both["total"]) == ([1], None)
