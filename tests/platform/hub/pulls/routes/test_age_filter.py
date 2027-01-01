"""U-HUB-age-filter (ADR-1516 section 11, contracts/changes/PULLS-AGE-FILTER.md): the query `age` (`24h`, `3d`, `7d`) of
the reads of the one page "Pull Requests" keeps only the open pull requests GitHub opened before the hub's time minus
the bound - alone and together with `person` - in `open-counts`, `open-list` and `open-history`, behind the
feature `pulls_age_filter`. Checked here: every read changes with each age, alone and with a person; a pull request
opened exactly 24 hours (3 days, 7 days) before is not older; the snapshots count per age at their own time, never
today's old ones projected back; a snapshot from before the figures by age is `absent`, never a zero; off, `age` is no
parameter of the routes."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.pulls import age, every, history
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview import count, put

Json = dict[str, Any]
AGE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULLS_AGE_FILTER})
"""A hub with every feature on but `pulls_age_filter`."""
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
OPENED = {
    1: HOUR,
    2: 24 * HOUR,
    3: 24 * HOUR + SECOND,
    4: 72 * HOUR,
    5: 72 * HOUR + SECOND,
    6: 168 * HOUR,
    7: 168 * HOUR + SECOND,
    8: 30 * 24 * HOUR,
}
"""How long before the hub's time each open pull request of `example-org/app` was opened: each bound exactly and one
second past it."""
OLDER = {"24h": [3, 4, 5, 6, 7, 8], "3d": [5, 6, 7, 8], "7d": [7, 8]}
"""The pull requests older than each age: exactly the bound is not older."""
WRITERS = (3, 5, 7)
"""The writer's pull requests (by their responsible task); the others are the admin's or have no task."""


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def read(desk: Desk, route: str, status: int = 200, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    params |= {"form": every.FORM_WG} if "person" in params else {}
    response = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/{route}", params=params, extensions=extensions
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def ages_world(desk: Desk, seed: Seed) -> SimpleNamespace:
    """The open pull requests of `OPENED` in `example-org/app`, the writer's (`WRITERS`) and the admin's by a created
    row of their tasks, a merged and a closed old one that count nowhere, and `example-org/docs` with one old pull
    request of no task; both in the setting."""
    now = seed.now
    writer, admin = str(desk.scene.writer.id), str(desk.scene.admin.id)
    mine, theirs = seed.task(desk.scene.wg, writer), seed.task(desk.scene.wg, admin)
    app = seed.repo("example-org/app", read_at=now, reconciled_at=now)
    docs = seed.repo("example-org/docs", read_at=now, reconciled_at=now)
    for number, opened in OPENED.items():
        seed.pull(app, number, created_at=now - opened)
        if number != 1:
            seed.insert(
                "core_pull_task",
                {
                    "id": seed.id(),
                    "org_id": seed.org,
                    "repo_id": app,
                    "number": number,
                    "task_id": mine if number in WRITERS else theirs,
                    "operation_id": seed.id(),
                    "role": "created",
                    "source": "operation",
                    "at": now,
                },
            )
    seed.pull(app, 9, state="merged", merged_by="someone", merged_at=now, closed_at=now, created_at=now - 900 * HOUR)
    seed.pull(app, 10, state="closed", closed_at=now, created_at=now - 900 * HOUR)
    seed.pull(docs, 1, created_at=now - 200 * HOUR)
    put(desk, ["Example-Org/App", "example-org/docs"])
    return SimpleNamespace(app=app, docs=docs, writer=writer, admin=admin, wg=str(desk.scene.wg))


def test_the_counts_follow_each_age_alone_and_with_a_person(desk: Desk, seed: Seed) -> None:
    world = ages_world(desk, seed)
    whole = read(desk, "open-counts")
    assert [row["open"] for row in whole["repos"]] == [8, 1]
    for choice, older in OLDER.items():
        found = read(desk, "open-counts", age=choice)
        assert [row["open"] for row in found["repos"]] == [len(older), 1], choice
        assert (found["total"], found["uncounted"]) == (len(older) + 1, 0)
        mine = read(desk, "open-counts", age=choice, wg=world.wg, person=world.writer)
        writers = [number for number in older if number in WRITERS]
        # the docs pull request has no task: it counts for nobody
        assert [row["open"] for row in mine["repos"]] == [len(writers), 0], choice
        assert mine["total"] == len(writers)
    # every age leaves some out and keeps some, so a read that ignored the age would show
    assert len({len(older) for older in OLDER.values()}) == len(OLDER)


def test_the_list_of_one_repository_follows_each_age(desk: Desk, seed: Seed) -> None:
    world = ages_world(desk, seed)
    for choice, older in OLDER.items():
        found = read(desk, "open-list", repo="example-org/app", age=choice)
        assert found["open"] == len(older)
        assert [row["number"] for row in found["pulls"]] == sorted(older, reverse=True)
        mine = read(desk, "open-list", repo="example-org/app", age=choice, wg=world.wg, person=world.writer)
        writers = sorted((number for number in older if number in WRITERS), reverse=True)
        assert (mine["open"], [row["number"] for row in mine["pulls"]]) == (len(writers), writers)


def test_the_list_of_every_open_pull_request_and_its_total_follow_each_age(desk: Desk, seed: Seed) -> None:
    """The full list of #2021 (`open-all`, ADR-1516 section 10) takes the page's age with the same definition: its rows
    and its total, alone and with a person, agree with the counts of the same age."""
    world = ages_world(desk, seed)
    for choice, older in OLDER.items():
        found = read(desk, "open-all", age=choice)
        expected = {("Example-Org/App", number) for number in older} | {("example-org/docs", 1)}
        assert {(row["repo"], row["number"]) for row in found["pulls"]} == expected, choice
        assert found["total"] == len(expected) == read(desk, "open-counts", age=choice)["total"]
        scope = {"age": choice, "wg": world.wg, "person": world.writer}
        mine = read(desk, "open-all", **scope)
        writers = [number for number in older if number in WRITERS]
        assert sorted(row["number"] for row in mine["pulls"]) == writers, choice
        assert mine["total"] == len(writers) == read(desk, "open-counts", **scope)["total"]
    # the release list follows the same age (it holds none here)
    assert read(desk, "open-all", kind="release", age="24h")["total"] == 0


def test_a_malformed_age_is_refused(desk: Desk, seed: Seed) -> None:
    ages_world(desk, seed)
    for route, extra in (
        ("open-counts", {}),
        ("open-list", {"repo": "example-org/app"}),
        ("open-history", {}),
        ("open-all", {}),
    ):
        for value in ("", "stale", "1d", "24H", "day"):
            answer = read(desk, route, status=400, age=value, **extra)
            assert answer == {"error": "request_invalid", "detail": {"pointers": ["/age"]}}, (route, value)


@pytest.mark.parametrize("switches", [AGE_OFF], ids=["age-off"])
def test_with_the_switch_off_age_is_no_parameter(desk: Desk, seed: Seed) -> None:
    """Off, `age` is refused like any name the routes do not have, and every read without it answers as before."""
    ages_world(desk, seed)
    for route, extra in (("open-counts", {}), ("open-list", {"repo": "example-org/app"}), ("open-history", {})):
        assert read(desk, route, status=400, age="24h", **extra) == {"error": "request_invalid"}, route
        assert "age" not in read(desk, route, status=200, **extra)
    assert "age" not in read(desk, "open-history")
    # the full list keeps its own ages, exactly as #2021 built it, and refuses the page's at `/age`
    refused = read(desk, "open-all", status=400, age="24h")
    assert refused == {"error": "request_invalid", "detail": {"pointers": ["/age"]}}
    assert read(desk, "open-all", age="week")["total"] == 3  # the 168 h + 1 s, the 30 days and the docs one


def now(desk: Desk) -> datetime:
    return desk.hub.clock()


def run(desk: Desk) -> int:
    count(desk)
    return history.run_job(SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))


def next_slot(desk: Desk) -> None:
    target = history.slot_of(now(desk)) + timedelta(seconds=history.SLOT_SECONDS + 5)
    desk.hub.clock.advance((target - now(desk)).total_seconds())


def read_all(desk: Desk, *repos: str) -> None:
    for repo in repos:
        desk.fleet.rows("UPDATE hub.core_repo SET read_at = %s WHERE id = %s RETURNING id", now(desk), repo)


def test_the_snapshots_count_per_age_at_their_own_time(desk: Desk, seed: Seed) -> None:
    """Each snapshot counts the pull requests older than each age at its own time, in total and per person and
    workgroup: the same pull requests are older in a later slot, never today's old ones projected back."""
    world = ages_world(desk, seed)
    assert run(desk) == 1
    first = desk.fleet.rows(
        "SELECT total, older_24h, older_3d, older_7d FROM hub.core_pull_open_snapshot ORDER BY slot"
    )
    assert first == [(9, 7, 5, 3)]
    persons = desk.fleet.rows(
        "SELECT person_id::text, wg_id::text, open, older_24h, older_3d, older_7d FROM hub.core_pull_open_person"
        " ORDER BY person_id"
    )
    assert sorted(persons) == sorted(
        [(world.writer, str(desk.scene.wg), 3, 3, 2, 1), (world.admin, str(desk.scene.wg), 4, 3, 2, 1)]
    )
    # 48 hours later every pull request of the first two days is older than a day: a later point, its own figures
    desk.hub.clock.advance(48 * 3600)
    read_all(desk, world.app, world.docs)
    assert run(desk) == 1
    rows = desk.fleet.rows("SELECT older_24h, older_3d, older_7d FROM hub.core_pull_open_snapshot ORDER BY slot")
    assert rows == [(7, 5, 3), (9, 7, 4)]


def test_the_chart_draws_the_figures_of_each_age_and_a_gap_before_them(desk: Desk, seed: Seed) -> None:
    """A complete snapshot written before the figures by age existed is `absent` with a null count - never a zero -,
    and `age_since` names the first slot that holds them; a person's line counts the person's figures of that time."""
    world = ages_world(desk, seed)
    org = UUID(str(desk.scene.org))
    # a complete snapshot of the slot before, as the job wrote it before the migration: no figures by age
    before = history.slot_of(now(desk)) - timedelta(seconds=history.SLOT_SECONDS)
    seed.insert(
        "core_pull_open_snapshot",
        {
            "id": seed.id(),
            "org_id": org,
            "slot": before,
            "at": before,
            "repos": ["Example-Org/App", "example-org/docs"],
            "total": 9,
            "uncounted": 0,
            "complete": True,
            "unattributed": 2,
        },
    )
    assert run(desk) == 1
    for choice, expected in (("24h", 7), ("3d", 5), ("7d", 3)):
        answer = read(desk, "open-history", days="1", age=choice)
        assert answer["age"] == choice
        assert answer["age_since"] == answer["points"][1]["at"]
        assert [(point["open"], point["state"]) for point in answer["points"]] == [
            (None, "absent"),
            (expected, "complete"),
        ]
        assert [answer[name] for name in ("slots", "complete", "gaps", "absent")] == [2, 1, 1, 1]
    mine = read(desk, "open-history", days="1", age="3d", wg=world.wg, person=world.writer)
    assert [(point["open"], point["state"]) for point in mine["points"]] == [(None, "absent"), (2, "complete")]
    # without the age the same slots are the stock as before, and the answer names no age
    whole = read(desk, "open-history", days="1")
    assert [(point["open"], point["state"]) for point in whole["points"]] == [(9, "complete"), (9, "complete")]
    assert "age" not in whole


def test_an_organization_without_a_snapshot_names_the_age_and_no_first_slot(desk: Desk) -> None:
    assert read(desk, "open-history", age="7d") == {
        "slot_seconds": history.SLOT_SECONDS,
        "days": history.DEFAULT_DAYS,
        "person": None,
        "counts": {"wg": None, "person": None, "age": "7d"},
        "first_at": None,
        "latest_at": None,
        "slots": 0,
        "complete": 0,
        "gaps": 0,
        "absent": 0,
        "stale": False,
        "points": [],
        "coverage": [],
        "age": "7d",
        "age_since": None,
    }


def test_the_age_module() -> None:
    assert list(age.AGES) == ["24h", "3d", "7d"]
    assert [age.hours(choice) for choice in age.AGES] == [24, 72, 168]
    assert (age.check(None), age.hours(None)) == (None, None)
    assert age.check("3d") == "3d"
    with pytest.raises(ValueError, match="stale"):
        age.check("stale")


def test_the_stored_class_is_strictly_older_than_its_bound() -> None:
    at = datetime(2026, 12, 22, 12, tzinfo=UTC)
    classes = {0: None, 24: "24h", 72: "3d", 168: "7d", 720: "7d"}
    for before, reached in itertools.pairwise(classes):
        assert age.bound(at - reached * HOUR, at) == before
        assert age.bound(at - reached * HOUR - SECOND, at) == reached
    assert {hours: age.name(hours) for hours in classes} == classes
