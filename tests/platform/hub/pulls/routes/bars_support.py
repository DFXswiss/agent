"""The open pull requests per responsible person (ADR-1516 section 16, contracts/changes/PULLS-PERSON-BARS.md) for the
tests of the page "Pull Requests": a world of them in both tables, and `check`, which holds every answer of the hub
against a count over the list the test wrote. That count knows neither the stored rows nor the stored figures."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.http import limits
from agent_hub.pulls import age, every, persons
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import put

Json = dict[str, Any]
AGES = (None, *age.AGES)
OPENED = (1, 30, 100, 200)
"""The hours since GitHub opened a pull request: one before the first age, one past each."""
CORE, COVERED = "example-org/app", "example-org/tool"


@dataclass(frozen=True)
class Made:
    """An open pull request the test wrote: its repository, number, age in hours and kind, and the workgroup and person
    of its responsible task (both None without one)."""

    repo: str
    number: int
    hours: int
    release: bool
    wg: str | None
    person: str | None


@dataclass(frozen=True)
class World:
    pulls: tuple[Made, ...]
    default: str
    wg: str
    secret: str
    """A workgroup only the admin reads."""
    writer: str
    admin: str


def bar_of(pull: Made, wgs: Collection[str]) -> str:
    """Whose bar a pull request belongs to for a caller who reads `wgs`."""
    if pull.wg is None:
        return "none"
    return str(pull.person) if pull.wg in wgs else "hidden"


def older(pulls: Iterable[Made], choice: str | None) -> list[Made]:
    """The pull requests of `pulls` older than `choice` (none of `OPENED` lies on a bound)."""
    least = 0 if choice is None else {"24h": 24, "3d": 72, "7d": 168}[choice]
    return [pull for pull in pulls if pull.hours > least]


def bars_world(desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch) -> World:
    """Pull requests of the writer in three workgroups and of the admin in two, and some without a task, in a core and
    in a covered repository, of every age and of both kinds. `check` asks more often than the hub allows a session."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    writer, admin, wg = str(desk.scene.writer.id), str(desk.scene.admin.id), str(desk.scene.wg)
    [(default,)] = desk.fleet.rows("SELECT id::text FROM hub.wg WHERE org_id = %s AND is_default", seed.org)
    secret = seed.id()
    seed.run(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)",
        {"id": secret, "org": seed.org},
    )
    seed.run(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, inherited)"
        " VALUES (%(wg)s, %(user)s, 'read', 0, true)",
        {"wg": secret, "user": admin},
    )
    app = seed.repo(CORE, read_at=seed.now, reconciled_at=seed.now)
    tool = seed.covered(COVERED)
    # the workgroup, the person and the ages of their pull requests, each age once per kind and repository
    shares: tuple[tuple[str | None, str | None, tuple[int, ...]], ...] = (
        (wg, writer, OPENED),
        (default, writer, (30, 200)),
        (secret, writer, (1, 100)),
        (wg, admin, (1, 30, 200)),
        (secret, admin, (200,)),
        (None, None, (1, 1, 100)),
    )
    made: list[Made] = []
    for group, person, ages in shares:
        task = None if group is None or person is None else seed.task(group, person)
        for hours in ages:
            for release in (False, True):
                if release and hours == 100:
                    continue  # the kinds differ in number
                for repo in (CORE, COVERED):
                    pull = Made(repo, len(made) + 1, hours, release, group, person)
                    made.append(pull)
                    write(seed, app if repo == CORE else tool, pull, task)
    put(desk, [CORE])
    return World(tuple(made), default, wg, secret, writer, admin)


def write(seed: CoveredSeed, repo: str, pull: Made, task: str | None) -> None:
    """The row of `pull` as the hub's readers write it, and its link to the responsible task."""
    opened = seed.now - timedelta(hours=pull.hours)
    if pull.repo == COVERED:
        flow: Json = {"release": True, "head": "develop", "base": "main"} if pull.release else {}
        seed.covered_pull(repo, pull.number, created_at=opened, responsible_task=task, **flow)
        return
    release: Json = {"release": True, "counted": False, "class": "release", "head": "develop", "base": "staging"}
    seed.pull(repo, pull.number, created_at=opened, **(release if pull.release else {}))
    if task is not None:
        link = {"id": seed.id(), "org_id": seed.org, "repo_id": repo, "number": pull.number, "operation_id": seed.id()}
        seed.insert(
            "core_pull_task", {**link, "task_id": task, "role": "created", "source": "operation", "at": seed.now}
        )


def bar(desk: Desk, route: str, actor: Any = None, status: int = 200, **params: str | None) -> Json:
    """The answer to the present client (`every.FORM`); a parameter of None is left out."""
    response = (actor or desk.scene.reader).browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/{route}",
        params={"form": every.FORM, **{name: value for name, value in params.items() if value is not None}},
        extensions=NOT_CONTRACT if status != 200 else {},
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def listed(desk: Desk, route: str, actor: Any, **params: str | None) -> tuple[list[Json], int]:
    """Every row of a list over all of its pages, and the total each page names."""
    rows: list[Json] = []
    totals: set[int] = set()
    after: str | None = None
    while True:
        page = bar(desk, route, actor, 200, **params, after=after)
        rows += page["pulls"]
        totals.add(page["total" if route == "open-all" else "open"])
        if page["next"] is None:
            [total] = totals
            return rows, total
        after = str(page["next"])


def people(answer: Json) -> dict[str, int]:
    """The bars of an answer by person; each is named once, the largest first."""
    bars = answer["people"]
    assert len({one["person"] for one in bars}) == len(bars)
    assert [one["open"] for one in bars] == sorted((one["open"] for one in bars), reverse=True)
    return {one["person"]: one["open"] for one in bars}


def check(desk: Desk, actor: Any, pulls: Collection[Made], wgs: Collection[str], others: Iterable[str]) -> None:
    """Every answer to `actor`, who reads `wgs`, for each age and each bar - `none`, `hidden` and each of `others`,
    also one without a pull request - against a count over `pulls`: the bars add up to the total, and each figure is the
    number of the rows of its list. No release pull request is in any of them but in the figures and the list of the
    kind `release` (ADR-1516 section 18)."""
    whose = (persons.NOBODY, persons.HIDDEN, *others)
    for choice in AGES:
        every_kind = older(pulls, choice)
        kept = [pull for pull in every_kind if not pull.release]
        expected = Counter(bar_of(pull, wgs) for pull in kept)
        whole = bar(desk, "open-counts", actor, age=choice)
        assert people(whole) == dict(expected), choice
        assert whole["total"] == sum(expected.values()) == len(kept), choice
        for who in whose:
            mine = [pull for pull in kept if bar_of(pull, wgs) == who]
            said = (choice, who)
            one = bar(desk, "open-counts", actor, age=choice, person=who)
            assert one["total"] == len(mine) == expected[who], said
            assert one["people"] == ([{"person": who, "open": len(mine)}] if mine else []), said
            assert {row["repo"]: row["open"] for row in one["repos"]} == {
                repo: sum(pull.repo == repo for pull in mine) for repo in (CORE, COVERED)
            }, said
            for kind, of_kind in (
                ("all", mine),
                ("feature", mine),
                ("release", [pull for pull in every_kind if pull.release and bar_of(pull, wgs) == who]),
            ):
                split = one["figures"][kind]
                assert split["open"] == len(of_kind), (*said, kind)
                assert sum(split["states"].values()) == sum(split["next"].values()) == len(of_kind), (*said, kind)
                rows, total = listed(desk, "open-all", actor, kind=kind, age=choice, person=who)
                assert total == len(rows) == len(of_kind), (*said, kind)
                assert {(row["repo"], row["number"]) for row in rows} == {(pull.repo, pull.number) for pull in of_kind}
            for repo in (CORE, COVERED):
                numbers = sorted((pull.number for pull in mine if pull.repo == repo), reverse=True)
                rows, total = listed(desk, "open-list", actor, repo=repo, age=choice, person=who)
                assert (total, [row["number"] for row in rows]) == (len(numbers), numbers), (*said, repo)
