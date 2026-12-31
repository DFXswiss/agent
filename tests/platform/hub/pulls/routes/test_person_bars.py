"""U-HUB-person-bars (ADR-1516 section 16, contracts/changes/PULLS-PERSON-BARS.md): the open pull requests per
responsible person (`people` of `open-counts`) and the reads of one bar (`form=3` with `person`: a person's ID, `none`
or `hidden`) over every workgroup the caller reads.

Checked here against a count over the list the test wrote (`expected`), which knows neither the stored rows nor the
stored figures: every person, `none` and `hidden`, with every age and kind, for a member, for another member and for an
admin who reads one workgroup more; the bars add up to the total, which is the number of the rows of the lists. A bar
never names whose a pull request of a workgroup is that the caller does not read. A changed access is in effect at once:
until the next pass of the job has counted the new workgroups the answer names no figure, and never the one of
before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.http import limits
from agent_hub.pulls import age, every, persons
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import count, put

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


def bar_of(pull: Made, wgs: Iterable[str]) -> str:
    """Whose bar a pull request belongs to for a caller who reads `wgs`."""
    if pull.wg is None:
        return "none"
    return str(pull.person) if pull.wg in wgs else "hidden"


def older(pulls: Iterable[Made], choice: str | None) -> list[Made]:
    """The pull requests of `pulls` older than `choice` (none of `OPENED` lies on a bound)."""
    least = 0 if choice is None else {"24h": 24, "3d": 72, "7d": 168}[choice]
    return [pull for pull in pulls if pull.hours > least]


@pytest.fixture
def seed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> CoveredSeed:
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def world_of(desk: Desk, seed: CoveredSeed) -> World:
    """Pull requests of the writer in three workgroups and of the admin in two, and some without a task, in a core and
    in a covered repository, of every age and of both kinds, each bar with another number of them."""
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
        seed.covered_pull(repo, pull.number, created_at=opened, release=pull.release, responsible_task=task)
        return
    release: Json = {"release": True, "counted": False, "class": "release", "head": "develop", "base": "staging"}
    seed.pull(repo, pull.number, created_at=opened, **(release if pull.release else {}))
    if task is not None:
        link = {"id": seed.id(), "org_id": seed.org, "repo_id": repo, "number": pull.number, "operation_id": seed.id()}
        seed.insert(
            "core_pull_task", {**link, "task_id": task, "role": "created", "source": "operation", "at": seed.now}
        )


def ask(desk: Desk, route: str, actor: Any = None, status: int = 200, **params: str | None) -> Json:
    """The answer to the present client; a parameter of None is left out."""
    response = (actor or desk.scene.reader).browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/{route}",
        params={"form": every.FORM, **{name: value for name, value in params.items() if value is not None}},
        extensions=NOT_CONTRACT if status != 200 else {},
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def listed(desk: Desk, route: str, actor: Any = None, **params: str | None) -> tuple[list[Json], int]:
    """Every row of a list over all of its pages, and the total each page names."""
    rows: list[Json] = []
    totals: set[int] = set()
    after: str | None = None
    while True:
        page = ask(desk, route, actor, 200, **params, after=after)
        rows += page["pulls"]
        totals.add(page["total" if route == "open-all" else "open"])
        if page["next"] is None:
            [total] = totals
            return rows, total
        after = str(page["next"])


def people(answer: Json) -> dict[str, int]:
    """The bars of an answer by person; each is named once, the largest first."""
    bars = answer["people"]
    assert len({bar["person"] for bar in bars}) == len(bars)
    assert [bar["open"] for bar in bars] == sorted((bar["open"] for bar in bars), reverse=True)
    return {bar["person"]: bar["open"] for bar in bars}


def check(desk: Desk, actor: Any, pulls: Iterable[Made], wgs: Iterable[str], others: Iterable[str]) -> None:
    """Every answer to `actor`, who reads `wgs`, for each age and each bar - `none`, `hidden` and each of `others`,
    also one without a pull request - against a count over `pulls`."""
    every_pull = list(pulls)
    for choice in AGES:
        kept = older(every_pull, choice)
        expected = Counter(bar_of(pull, wgs) for pull in kept)
        whole = ask(desk, "open-counts", actor, age=choice)
        assert people(whole) == dict(expected), choice
        assert whole["total"] == sum(expected.values()) == len(kept), choice
        for who in (persons.NOBODY, persons.HIDDEN, *others):
            mine = [pull for pull in kept if bar_of(pull, wgs) == who]
            said = (choice, who)
            one = ask(desk, "open-counts", actor, age=choice, person=who)
            assert one["total"] == len(mine) == expected[who], said
            assert one["people"] == ([{"person": who, "open": len(mine)}] if mine else []), said
            assert {row["repo"]: row["open"] for row in one["repos"]} == {
                repo: sum(pull.repo == repo for pull in mine) for repo in (CORE, COVERED)
            }, said
            for kind, of_kind in (
                ("all", mine),
                ("feature", [pull for pull in mine if not pull.release]),
                ("release", [pull for pull in mine if pull.release]),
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


def test_every_bar_age_and_kind_is_the_count_of_its_pull_requests_for_each_reader(
    desk: Desk, seed: CoveredSeed
) -> None:
    world = world_of(desk, seed)
    shared, scene = (world.default, world.wg), desk.scene
    everybody = (world.writer, world.admin, str(scene.reader.id))
    check(desk, scene.reader, world.pulls, shared, everybody)
    check(desk, scene.writer, world.pulls, shared, everybody)
    check(desk, scene.admin, world.pulls, (*shared, world.secret), everybody)
    # the two readers of different workgroups get different bars and the same total
    [member, admin] = [ask(desk, "open-counts", actor) for actor in (scene.reader, scene.admin)]
    assert people(member) != people(admin)
    assert (member["total"], persons.HIDDEN in people(admin)) == (admin["total"], False)


def test_a_figure_of_a_person_within_a_workgroup_stays_that_of_the_workgroup(desk: Desk, seed: CoveredSeed) -> None:
    """A page that was open during the deployment (`every.FORM_WG`), and a read of the present form with a `wg`."""
    world = world_of(desk, seed)

    def of(wg: str) -> int:
        return sum(pull.wg == wg and pull.person == world.writer for pull in world.pulls)

    for form in every.FORMS:
        for wg in (world.wg, world.default):
            found = ask(desk, "open-counts", wg=wg, person=world.writer, form=form)
            assert (found["total"], found["people"]) == (of(wg), None), form
    before = ask(desk, "open-counts", person=world.writer, form=every.FORM_WG)
    assert (before["total"], before["people"]) == (of(world.default), None)
    assert ask(desk, "open-counts", person=world.writer)["total"] == of(world.wg) + of(world.default)
    # neither group is a person of a workgroup, and a page from before knows none of them
    refused = {"error": "request_invalid", "detail": {"pointers": ["/person"]}}
    for route, more in (("open-counts", {}), ("open-list", {"repo": CORE}), ("open-all", {})):
        for who in persons.GROUPS:
            assert ask(desk, route, status=400, wg=world.wg, person=who, **more) == refused, (route, who)
        assert ask(desk, route, status=400, person="hidden", form=every.FORM_WG, **more) == refused, route
        assert ask(desk, route, status=400, person="nobody", **more) == refused, route


def test_a_changed_access_is_in_effect_at_once_and_names_no_figure_of_before(desk: Desk, seed: CoveredSeed) -> None:
    world = world_of(desk, seed)
    reader = desk.scene.reader
    row = {"wg": world.wg, "user": str(reader.id)}
    assert people(ask(desk, "open-counts"))[world.admin] > 0
    seed.run(
        "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(user)s", row
    )
    # nobody read exactly the default workgroup before, so these figures are not counted yet
    found = ask(desk, "open-counts")
    assert (found["people"], found["total"]) == (None, len(world.pulls))
    one = ask(desk, "open-counts", person=world.admin)
    assert (one["people"], one["total"], one["figures"]) == (None, None, None)
    assert {entry["open"] for entry in one["repos"]} == {None}
    rows = ask(desk, "open-all", kind="all", person=world.admin)
    assert (rows["total"], rows["pulls"]) == (None, [])
    count(desk)
    check(desk, reader, world.pulls, (world.default,), (world.writer, world.admin))
    # given back: the figures of the members who read the same workgroups are there already
    seed.run("UPDATE hub.wg_access SET revoked_seq = NULL WHERE wg_id = %(wg)s AND user_id = %(user)s", row)
    check(desk, reader, world.pulls, (world.default, world.wg), (world.writer, world.admin))


def test_a_bar_goes_with_its_last_pull_request(desk: Desk, seed: CoveredSeed) -> None:
    """The figure falls to 0 with the next pass, and the bar is gone rather than one of nothing."""
    world = world_of(desk, seed)
    for closed in (
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %(now)s"
        " WHERE org_id = %(org)s AND responsible_task IS NULL",
        "UPDATE hub.covered_pull SET state = 'closed', closed_at = %(now)s"
        " WHERE org_id = %(org)s AND responsible_task IS NULL",
    ):
        seed.run(closed, {"now": seed.now, "org": seed.org})
    count(desk)
    left = [pull for pull in world.pulls if pull.wg is not None]
    check(desk, desk.scene.reader, left, (world.default, world.wg), (world.writer, world.admin))
    assert persons.NOBODY not in people(ask(desk, "open-counts"))
