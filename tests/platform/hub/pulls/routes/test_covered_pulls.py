"""U-HUB-covered-pulls: the page "Pull Requests" and `GET /v1/orgs/{org}/pulls/states` cover every repository of a
GitHub owner with an active webhook as completely as the core repositories (ADR-1516, `agent_hub.pulls.shown`).

Checked here: every open pull request of such a repository, also one without a task, is in the lists and in every total,
a total is the number of the rows of both tables, and the pages run over both; a repository that becomes a core one
counts once; the machine is never asked for one, and its row is worked out again only when it is due; the history counts
such a repository from its time on, leaves every older snapshot as it is and says how many repositories the line counts;
what the hub cannot read or has not read completely yet is outside the totals and named to an admin only; and the list
of the core repositories, `/pulls/summary`, names the same ones as before."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from agent_hub import jobs as hub_jobs
from agent_hub.coordinator import jobs, nextstep, nextstore, readers, signals
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.pulls import every, frames, history, persons, shown, states
from agent_hub.pulls.covered import created
from agent_hub.stream import publish
from agent_hub.stream.bus import RELAY_JOB
from agent_hub.webhooks import relay
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.bars_support import CORE, bar, bars_world, check, people
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import count, counts_path, get, open_list, put
from tests.platform.hub.pulls.routes.test_pull_overview import frames as sent_frames

Json = dict[str, Any]
NOBODY = {"unreadable_total": 0, "pending_total": 0}
NOT_CORE = {"kind": "idle", "step": "not_core", "unknown": None, "by": None, "since": None, "until": None}


@pytest.fixture
def seed(desk: Desk) -> CoveredSeed:
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def outside_pass(desk: Desk) -> None:
    """What a pass of the job `pulls.covered_repos` stores of the repositories outside the figures
    (`shown.keep_outside`): the requests read that row and work nothing of it out."""
    with transaction(desk.hub.pool) as connection:
        shown.keep_outside(connection, UUID(str(desk.scene.org)))


def pulls_path(desk: Desk, route: str) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/{route}"


def ask(desk: Desk, route: str, actor: Any = None, status: int = 200, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(pulls_path(desk, route), params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def every_row(desk: Desk, **params: str) -> tuple[list[Json], int]:
    """Every row of `open-all` over all of its pages, and the total every page names."""
    rows: list[Json] = []
    totals: set[int] = set()
    after: str | None = None
    while True:
        more = {} if after is None else {"after": after}
        page = ask(desk, "open-all", None, 200, **{"kind": "all", "form": every.FORM, **params, **more})
        rows += page["pulls"]
        totals.add(page["total"])
        after = page["next"]
        assert page["more"] == (after is not None)
        if after is None:
            [total] = totals
            return rows, total


def names(rows: list[Json]) -> list[tuple[str, int]]:
    return [(row["repo"], row["number"]) for row in rows]


def world(seed: CoveredSeed) -> SimpleNamespace:
    """A core repository with three open pull requests, one more core one the setting does not name with one, and two
    covered ones with three and two (and one ended), one of the two a release pull request of a repository without
    `staging`. They were opened alternately in both tables."""
    now = seed.now
    core = seed.repo("example-org/core", read_at=now, reconciled_at=now)
    other = seed.repo("example-org/other", read_at=now, reconciled_at=now)
    tool = seed.covered("example-org/tool")
    zoo = seed.covered("second-org/zoo")
    for number in (1, 2, 3):
        seed.pull(core, number, created_at=now - timedelta(hours=10 * number))
        seed.covered_pull(tool, number, created_at=now - timedelta(hours=10 * number + 5), draft=number == 2)
    seed.pull(other, 1, created_at=now - timedelta(hours=100))
    seed.covered_pull(zoo, 1, created_at=now - timedelta(hours=1), release=True, head="develop", base="main")
    seed.covered_pull(zoo, 2, created_at=now - timedelta(hours=200), mergeable="conflict", mergeable_current=True)
    seed.covered_pull(zoo, 3, state="closed", closed_at=now)
    return SimpleNamespace(core=core, other=other, tool=tool, zoo=zoo)


EVERY = {
    ("example-org/core", 1),
    ("example-org/core", 2),
    ("example-org/core", 3),
    ("example-org/other", 1),
    ("example-org/tool", 1),
    ("example-org/tool", 2),
    ("example-org/tool", 3),
    ("second-org/zoo", 2),
}
"""The open ones that count: the release pull request is none of them (ADR-1516 section 18)."""


def test_every_open_pull_request_of_an_owner_with_a_webhook_is_in_the_lists_and_the_counts(
    desk: Desk, seed: CoveredSeed
) -> None:
    world(seed)
    put(desk, ["Example-Org/Core"])
    found = get(desk, counts_path(desk))
    # the setting first, then the core repository it does not name, then the covered ones
    assert found["repos"] == [
        {"repo": "Example-Org/Core", "open": 3},
        {"repo": "example-org/other", "open": 1},
        {"repo": "example-org/tool", "open": 3},
        {"repo": "second-org/zoo", "open": 1},
    ]
    assert (found["total"], found["uncounted"]) == (8, 0)
    assert found["figures"]["all"]["no_task"] == 8  # none of them has a task
    assert (found["figures"]["feature"]["open"], found["figures"]["release"]["open"]) == (8, 1)
    assert found["counted_at"] == format_time(desk.hub.clock())
    rows, total = every_row(desk)
    assert {(repo.lower(), number) for repo, number in names(rows)} == EVERY
    assert total == len(rows) == found["total"]
    assert names(every_row(desk, kind="release")[0]) == [("second-org/zoo", 1)]  # listed where releases are
    zoo = next(row for row in rows if row["repo"] == "second-org/zoo" and row["number"] == 2)
    assert (zoo["state"], zoo["task"], zoo["task_hidden"]) == ("conflict", None, False)
    assert zoo["work"] == {**NOT_CORE, "overdue": False}
    listed = open_list(desk, repo="example-org/tool")
    assert (listed["open"], [row["number"] for row in listed["pulls"]]) == (3, [3, 2, 1])
    assert not any(row["ignored"] for row in listed["pulls"])


def test_an_organization_without_a_setting_shows_the_repositories_of_its_owners(desk: Desk, seed: CoveredSeed) -> None:
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    assert count(desk) == 1
    assert get(desk, counts_path(desk))["repos"] == [{"repo": "example-org/tool", "open": 1}]
    assert every_row(desk)[1] == 1


@pytest.mark.parametrize("sort", every.SORTS)
def test_the_pages_run_over_both_tables_in_one_order(desk: Desk, seed: CoveredSeed, sort: str) -> None:
    world(seed)
    put(desk, ["example-org/core"])
    whole, total = every_row(desk, sort=sort)
    assert total == len(EVERY)
    keys: dict[str, Any] = {
        "newest": lambda row: (row["created_at"], row["id"]),
        "oldest": lambda row: (row["created_at"], row["id"]),
        "changed": lambda row: (row["changed_at"], row["id"]),
        "state": lambda row: (-shown.STATES.index(row["state"]), row["created_at"], row["id"]),
    }
    assert whole == sorted(whole, key=keys[sort], reverse=sort != "oldest")
    for limit in ("1", "2", "4"):
        assert every_row(desk, sort=sort, limit=limit) == (whole, total)


def test_each_total_is_the_number_of_its_rows(desk: Desk, seed: CoveredSeed) -> None:
    world(seed)
    put(desk, ["example-org/core"])
    questions: list[dict[str, str]] = [{"kind": kind} for kind in every.KINDS]
    questions += [{"state": state} for state in shown.STATES] + [{"next": actor} for actor in shown.NEXT]
    questions += [{"repo": repo} for repo in ("example-org/core", "example-org/tool", "second-org/zoo")]
    questions += [{"person": "none"}, *({"age": age} for age in every.PAGE_AGES)]
    for question in questions:
        rows, total = every_row(desk, limit="2", **question)
        assert len(rows) == total, question


def test_a_pull_request_of_a_task_belongs_to_its_workgroup_and_person(desk: Desk, seed: CoveredSeed) -> None:
    task = seed.task(desk.scene.wg, str(desk.scene.writer.id))
    hidden = seed.id()
    seed.run(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)",
        {"id": hidden, "org": seed.org},
    )
    secret = seed.task(hidden, str(desk.scene.writer.id))
    tool = seed.covered("example-org/tool")
    seed.covered_pull(tool, 1, responsible_task=task)
    seed.covered_pull(tool, 2, responsible_task=secret)
    seed.covered_pull(tool, 3)
    count(desk)
    scope = {"wg": str(desk.scene.wg), "person": str(desk.scene.writer.id)}
    rows, total = every_row(desk, **scope)
    assert (names(rows), total) == ([("example-org/tool", 1)], 1)
    assert ask(desk, "open-counts", None, 200, form=every.FORM, **scope)["total"] == 1
    whole = {row["number"]: (row["task"], row["task_hidden"]) for row in every_row(desk)[0]}
    assert (whole[1][0]["id"], whole[2], whole[3]) == (task, (None, True), (None, False))
    stored = {row["number"]: row["task_hidden"] for row in ask(desk, "states")["pulls"]}
    assert stored == {1: False, 2: True, 3: False}


def test_a_repository_that_becomes_a_core_one_counts_once(desk: Desk, seed: CoveredSeed) -> None:
    """From the moment it is listed, also while the job `pulls.covered_repos` has not retired its covered row yet: every
    read holds it from one of the two tables, never from both."""
    tool = seed.covered("example-org/tool")
    lost = seed.covered("example-org/lost", state="not_installed")
    for number in (1, 2):
        seed.covered_pull(tool, number)

    def shows(open_ones: int) -> None:
        found = get(desk, counts_path(desk))
        assert (found["repos"], found["total"]) == ([{"repo": "example-org/tool", "open": open_ones}], open_ones)
        rows, total = every_row(desk)
        expected = [("example-org/tool", number) for number in range(1, open_ones + 1)]
        assert (sorted(names(rows)), total) == (expected, open_ones)

    count(desk)
    shows(2)
    core = seed.repo("example-org/tool", read_at=seed.now, reconciled_at=seed.now)
    seed.repo("example-org/lost", read_at=seed.now, reconciled_at=seed.now, read_error="not_installed")
    for number in (1, 2, 3):
        seed.pull(core, number)
    # the counts are what the last pass stored: until the next one, within seconds, the covered rows alone
    shows(2)
    for state in ("covered", "retired"):
        seed.run("UPDATE hub.covered_repo SET state = %(state)s WHERE id = %(id)s", {"state": state, "id": tool})
        for actor in (desk.scene.reader, desk.scene.admin):
            answer = ask(desk, "states", actor)
            pulls = [(row["number"], row["display_only"]) for row in answer["pulls"]]
            assert pulls == [(1, False), (2, False), (3, False)], state
            assert [one["repo"] for one in answer["repos"]] == ["example-org/lost", "example-org/tool"], state
        count(desk)
        shows(3)
        outside_pass(desk)
        unreadable = get(desk, counts_path(desk), actor=desk.scene.admin)["unreadable"]
        assert unreadable == [{"name": "example-org/lost", "reason": "not_installed"}], state
        seed.run("UPDATE hub.covered_repo SET state = 'retired' WHERE id = %(id)s", {"id": lost})


def test_the_setting_places_a_covered_repository(desk: Desk, seed: CoveredSeed) -> None:
    world(seed)
    put(desk, ["Second-Org/Zoo", "example-org/core"])
    found = get(desk, counts_path(desk))
    assert [(row["repo"], row["open"]) for row in found["repos"]] == [
        ("Second-Org/Zoo", 1),
        ("example-org/core", 3),
        ("example-org/other", 1),
        ("example-org/tool", 3),
    ]


def test_the_machine_is_never_asked_for_a_covered_pull_request(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.covered_pull(seed.covered("example-org/tool"), 1)

    def refuse(_connection: Any, pulls: Any, _now: Any) -> Any:
        raise AssertionError(f"asked for {pulls}")

    monkeypatch.setattr(nextstep, "read", refuse)
    assert count(desk) == 1
    assert every_row(desk)[1] == 1


def test_a_covered_row_is_worked_out_again_only_when_it_is_due(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = seed.covered("example-org/tool")
    opened = seed.now - timedelta(hours=30)  # its age class does not change within the test
    first, second = (seed.covered_pull(tool, number, created_at=opened) for number in (1, 2))
    worked: list[set[str]] = []
    keep = nextstore.keep_covered

    def noted(connection: Any, pulls: Any, now: Any) -> nextstore.Kept:
        worked.append({str(pull) for pull in pulls})
        return keep(connection, pulls, now)

    monkeypatch.setattr(nextstore, "keep_covered", noted)

    def passed() -> tuple[int, set[str]]:
        worked.clear()
        changed = count(desk)
        return changed, set().union(*worked)

    assert passed() == (2, {first, second})
    assert passed() == (0, set())
    desk.hub.clock.advance(5)
    seed.run(
        "UPDATE hub.covered_pull SET title = 'Another', draft = true, changed_at = %(at)s, read_at = %(at)s"
        " WHERE id = %(id)s",
        {"at": desk.hub.clock(), "id": first},
    )
    assert passed() == (1, {first})
    # the time alone: the one that changed a while later than the other is not due yet
    desk.hub.clock.advance(shown.AGE_SECONDS - 4)
    assert passed() == (0, {second})
    assert passed() == (0, set())
    desk.hub.clock.advance(5)
    assert passed() == (0, {first})


def test_a_covered_repository_the_hub_cannot_work_out_keeps_its_count_only_for_a_while(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a core repository (`shown.settle`): a row that cannot be worked out again is no present one for ever."""
    tool = seed.covered("example-org/tool")
    seed.covered_pull(tool, 1)
    count(desk)

    def fail(*_args: Any) -> Any:
        raise ValueError("invented")

    monkeypatch.setattr(nextstore, "keep_covered", fail)

    def after(seconds: float) -> Any:
        desk.hub.clock.advance(seconds)
        seed.run("UPDATE hub.covered_repo SET read_at = %(at)s, reconciled_at = %(at)s", {"at": desk.hub.clock()})
        count(desk)
        return get(desk, counts_path(desk))["repos"][0]["open"]

    assert after(shown.LATE_SECONDS) == 1
    assert after(shown.STALE_SECONDS) == 1
    assert after(5) is None


def test_what_the_hub_cannot_read_is_outside_the_totals_and_named_to_an_admin_only(
    desk: Desk, seed: CoveredSeed
) -> None:
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    for name, state in (("old", "archived"), ("closed", "not_installed"), ("secret", "forbidden"), ("gone", "retired")):
        seed.covered_pull(seed.covered(f"example-org/{name}", state=state), 1)
    # a core repository the setting does not name: refused by GitHub, and one whose first reconciliation runs
    seed.pull(seed.repo("example-org/refused", read_at=seed.now, reconciled_at=seed.now, read_error="forbidden"), 1)
    seed.pull(seed.repo("example-org/starting", read_at=seed.now), 1)
    count(desk)
    # before the job's first pass the answer names none: the request itself counts and lists no repository
    first = get(desk, counts_path(desk), actor=desk.scene.admin)
    assert {field: first[field] for field in shown.OUTSIDE} == {**NOBODY, "unreadable": [], "pending": []}
    outside_pass(desk)
    member, admin = get(desk, counts_path(desk)), get(desk, counts_path(desk), actor=desk.scene.admin)
    assert (member["total"], member["uncounted"], len(member["repos"])) == (1, 0, 1)
    assert (member["unreadable_total"], member["unreadable"]) == (4, None)
    assert admin["unreadable"] == [
        {"name": "example-org/closed", "reason": "not_installed"},
        {"name": "example-org/old", "reason": "archived"},
        {"name": "example-org/refused", "reason": "forbidden"},
        {"name": "example-org/secret", "reason": "forbidden"},
    ]
    left = ("unreadable", "pending")
    assert {k: v for k, v in member.items() if k not in left} == {k: v for k, v in admin.items() if k not in left}
    assert every_row(desk)[1] == 1
    # the states route says the same of them, on its first page
    for actor, counts in ((desk.scene.reader, member), (desk.scene.admin, admin)):
        said = ask(desk, "states", actor)
        assert {field: said[field] for field in shown.OUTSIDE} == {field: counts[field] for field in shown.OUTSIDE}
        assert [row["repo"] for row in said["pulls"]].count("example-org/tool") == 1
        assert not {"example-org/old", "example-org/closed"} & {row["repo"] for row in said["pulls"]}
    # a member reads the core repositories in the summary, too
    core = {"example-org/refused": "forbidden", "example-org/starting": None}
    found = {one["repo"]: one["read_error"] for one in ask(desk, "states")["repos"]}
    assert found == {**core, "example-org/tool": None}
    found = {one["repo"]: one["read_error"] for one in ask(desk, "states", actor=desk.scene.admin)["repos"]}
    assert found == {
        **core,
        "example-org/tool": None,
        "example-org/closed": "not_installed",
        "example-org/secret": "forbidden",
    }


def github_id_of(desk: Desk, name: str, unknown: int = 4711) -> int:
    """GitHub's ID of the repository as the hub's row of it keeps it, which GitHub's deliveries of it carry; `unknown`
    for a repository the hub has no row of, or none with an ID."""
    rows = desk.fleet.rows(f"SELECT github_id FROM hub.covered_repo WHERE full_name = '{name}' ORDER BY id LIMIT 1")
    return int(rows[0][0]) if rows and rows[0][0] is not None else unknown


def repository_delivery(
    desk: Desk, seed: CoveredSeed, hook: UUID, name: str, action: str, *, seq: int, github_id: int | None = None
) -> None:
    """A `repository` delivery of an owner webhook as `POST /v1/github/webhooks` stores it, received now. It carries
    GitHub's ID of the repository, which is the one the hub's row keeps unless `github_id` names another."""
    ident = github_id_of(desk, name) if github_id is None else github_id
    body = json.dumps({"action": action, "repository": {"id": ident, "full_name": name}}).encode()
    row = {"seq": seq, "delivery_id": f"told-{seq}", "hook_id": hook, "event": "repository", "action": action}
    stored = {"repository": name, "headers": Jsonb({}), "body": body, "size": len(body), "digest": b"\x00" * 32}
    seed.insert("github_delivery_raw", {**row, **stored, "received_at": desk.hub.clock()})


def wakes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs a delivery wakes from now on: `pulls.covered_created` (ADR-4675) and the course of the open pull
    requests (ADR-1516 section 17)."""
    woken: list[str] = []
    monkeypatch.setattr(created, "wake", lambda: woken.append("pulls.covered_created"))
    monkeypatch.setattr(frames, "wake", woken.append)
    return woken


def test_an_archived_repository_leaves_the_page_with_its_delivery_and_the_browsers_are_told(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4615 (the merge blocker): the archive state of a repository under the reader App changed only with
    the list of what the installations reach, every 300 s, and the minute job. The relay takes GitHub's `repository`
    delivery of the actions `archived` and `unarchived`: in the pass that relays it the repository's state, the stored
    row of the repositories outside the figures and the figures change, and the organization's browsers get the frame
    `pulls` of the live connection. No clock moves and no job with an interval runs between the delivery and the
    answers; the frame is sent after the commit, so the read it asks for finds all of it."""
    org = str(desk.scene.org)
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    seed.covered_pull(seed.covered("example-org/kept"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    before = get(desk, counts_path(desk), actor=desk.scene.admin)
    assert (before["total"], before["unreadable_total"], before["pending_total"]) == (2, 0, 0)
    context = desk.hub.app.state.hub
    sent: list[tuple[str, Any]] = []

    def answered(_audience: Any, frame: str, body: Any) -> None:
        """What a browser reads when the frame reaches it: the figures and the states, as they are at that moment."""
        counts = get(desk, counts_path(desk), actor=desk.scene.admin)
        states_now = ask(desk, "states", desk.scene.admin)
        sent.append((frame, {"body": body, "counts": counts, "states": states_now}))

    monkeypatch.setattr(frames, "publish", answered)
    woken = wakes(monkeypatch)

    repository_delivery(desk, seed, hook, "example-org/tool", "archived", seq=1)
    assert relay.drain(context) == 1
    # Review 1 of #4657 at `da769804`: the hub reads the repository no more, so the end a device reported of a pull
    # request the platform created there counts from now on, and not only with that job's timed pass
    assert sorted(woken) == [frames.COURSE, "pulls.covered_created"]
    [(frame, read)] = sent
    assert (frame, read["body"]) == ("pulls", {"org_id": org})
    counts, said = read["counts"], read["states"]
    assert (counts["total"], [one["repo"] for one in counts["repos"]]) == (1, ["example-org/kept"])
    named = [{"name": "example-org/tool", "reason": "archived"}]
    assert (counts["unreadable_total"], counts["unreadable"], counts["pending_total"]) == (1, named, 0)
    assert {row["repo"] for row in said["pulls"]} == {"example-org/kept"}
    assert {field: said[field] for field in shown.OUTSIDE} == {field: counts[field] for field in shown.OUTSIDE}
    assert get(desk, counts_path(desk))["unreadable_total"] == 1  # a member reads the number, without a name

    sent.clear()
    repository_delivery(desk, seed, hook, "example-org/tool", "unarchived", seq=2)
    assert relay.drain(context) == 1
    [(frame, read)] = sent
    assert (frame, read["body"]) == ("pulls", {"org_id": org})
    counts = read["counts"]
    # read anew at once, and counted again only with its next complete reconciliation: until then it is pending
    waiting = [{"name": "example-org/tool", "reason": "not_read_yet"}]
    assert (counts["unreadable_total"], counts["unreadable"]) == (0, [])
    assert (counts["pending_total"], counts["pending"], counts["total"]) == (1, waiting, 1)
    row = desk.fleet.rows(
        "SELECT state, archived, due_at, reconciled_at FROM hub.covered_repo WHERE full_name = 'example-org/tool'"
    )
    assert row == [("covered", False, desk.hub.clock(), None)]
    # a delivery that changes no state tells nobody
    sent.clear()
    repository_delivery(desk, seed, hook, "example-org/tool", "unarchived", seq=3)
    repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=4)
    assert relay.drain(context) == 2
    assert sent == []
    # the two that changed a state, and no other
    assert sorted(woken) == [frames.COURSE] * 2 + ["pulls.covered_created"] * 2


def test_a_late_delivery_of_the_repository_that_had_the_name_before_tells_nobody(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `da769804`: a name is not the repository. A late delivery of the repository that had this
    name before, with another GitHub ID, archives neither the one that has the name now nor tells anybody."""
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    sent: list[Any] = []
    monkeypatch.setattr(frames, "publish", lambda _audience, frame, body: sent.append((frame, body)))
    other = github_id_of(desk, "example-org/tool") + 5000
    repository_delivery(desk, seed, hook, "example-org/tool", "archived", seq=1, github_id=other)
    assert relay.drain(desk.hub.app.state.hub) == 1
    assert sent == []
    state = "SELECT state, archived FROM hub.covered_repo WHERE full_name = 'example-org/tool'"
    assert desk.fleet.rows(state) == [("covered", False)]
    assert get(desk, counts_path(desk), actor=desk.scene.admin)["unreadable_total"] == 0


def test_figures_another_settlement_held_are_settled_by_the_relay_s_next_pass(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `da769804` (rule E-105): while another settlement held the figures of the organization,
    the relay took that one for its own and sent the frame; the other one may have read before the delivery, so the
    page kept the older figures until the timed pass of `coordinator.next_steps`. The relay keeps such an
    organization (`relay.BEHIND`), begins its next pass itself and settles it there. Red before: nothing was kept,
    no pass was begun, and the figures stayed."""
    org = UUID(str(desk.scene.org))
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    seed.covered_pull(seed.covered("example-org/kept"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    context = desk.hub.app.state.hub
    sent: list[Any] = []
    woken: list[str] = []
    monkeypatch.setattr(relay, "BEHIND", {})
    monkeypatch.setattr(relay, "wake_job", woken.append)
    monkeypatch.setattr(nextstore, "_pause", lambda: None)
    monkeypatch.setattr(frames, "publish", lambda _audience, frame, body: sent.append((frame, body)))
    told = [("pulls", {"org_id": str(org)})]

    repository_delivery(desk, seed, hook, "example-org/tool", "archived", seq=1)
    with context.pool.connection() as other, shown.held(other, [org]):  # another settlement holds the figures
        relay.run_job(context)
        assert dict(relay.BEHIND) == {org: True}
        assert woken == [RELAY_JOB]  # the next pass is begun, without a timer
        assert sent == told  # the repository's state and the row of those outside the figures changed all the same
        assert get(desk, counts_path(desk), actor=desk.scene.admin)["unreadable_total"] == 1
        relay.run_job(context)  # held still: kept again
        assert (relay.BEHIND, woken, sent) == ({org: True}, [RELAY_JOB] * 2, told * 2)
    # Reviews of `e50980e8` and `54c571f6`: a settlement that fails keeps the organization too, as a whole (a lost
    # connection) or for the one organization; the job begins no pass for it, so a failure that stays is tried by the
    # timed pass and never in a loop, and no frame is sent for a try that settled nothing
    settle = nextstore.settle_between
    woken.clear()
    sent.clear()
    failures: list[Any] = [lambda _context, _orgs: 1 / 0, lambda _context, orgs: ([], list(orgs))]
    for failing in failures:
        monkeypatch.setattr(nextstore, "settle_between", failing)
        relay.run_job(context)
        assert (relay.BEHIND, woken, sent) == ({org: False}, [], [])
    monkeypatch.setattr(nextstore, "settle_between", settle)
    relay.run_job(context)  # no delivery waits: the pass settles what is behind
    assert (relay.BEHIND, woken, sent) == ({}, [], told)
    counts = get(desk, counts_path(desk), actor=desk.scene.admin)
    assert (counts["total"], [one["repo"] for one in counts["repos"]]) == (1, ["example-org/kept"])
    relay.run_job(context)  # nothing is behind: nobody is told again
    assert (woken, sent) == ([], told)


def test_a_delivery_only_the_timed_pass_handed_on_is_logged_as_a_lost_announcement(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review of #4657 (to-do 01a2ce21-1c18-7a07-908e-0300acd54a57, the hard rule of events, point 6): the relay's timed
    pass is the safety net of the announcement of a committed delivery, and it did not know whether a wake or the timer
    began it, so a delivery that reached the readers by the timer alone was logged nowhere. The runner counts the wakes
    of the job now, and the relay logs each such delivery by its `seq`. Red before: no line."""
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    context = desk.hub.app.state.hub
    monkeypatch.setattr(relay, "WATCH", relay._Watch())
    monkeypatch.setattr(relay, "BEHIND", {})
    caplog.set_level(logging.WARNING, logger="agent_hub.webhooks")
    stored = iter(range(1, 100))

    def delivered() -> int:
        """GitHub's delivery is stored and committed, as `POST /v1/github/webhooks` does it."""
        seq = next(stored)
        repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=seq)
        return seq

    def announced() -> None:
        """The announcement of the store transaction reaches this process (`agent_hub.stream.service`)."""
        hub_jobs.wake(RELAY_JOB)

    def lost() -> list[str]:
        """One pass of the job, and the deliveries it logged as lost."""
        caplog.clear()
        relay.run_job(context)
        return [line for line in caplog.messages if "handed on by the timed pass" in line]

    delivered()
    assert (lost(), lost()) == ([], [])  # stored before this process began: its first pass, no lost event
    # no announcement comes: the timed pass hands it on, and the pass after it says so
    seq = delivered()
    assert lost() == []
    [said] = lost()
    assert said == relay.LOST % seq  # by its number, never by a repository's name
    # the timed pass read while the announcement was on its way: the same instant, no lost event
    delivered()
    assert lost() == []  # and the delivery before is named once
    announced()
    assert (lost(), lost()) == ([], [])
    # announced as ever: the woken pass hands it on
    delivered()
    announced()
    assert (lost(), lost()) == ([], [])
    # a pass the job begins itself is no timed one: after a full pass, whatever it finds
    monkeypatch.setattr(relay, "PASS_LIMIT", 2)
    delivered()
    delivered()
    announced()
    wakes = hub_jobs.wakes(RELAY_JOB)
    assert lost() == []
    assert hub_jobs.wakes(RELAY_JOB) == wakes + 1  # full: the next pass is begun, without the timer
    delivered()
    assert (lost(), lost(), lost()) == ([], [], [])
    assert desk.fleet.rows("SELECT seq FROM hub.github_delivery_relay WHERE id = 1") == [(seq + 5,)]  # all handed on


def test_a_delivery_an_announced_pass_failed_at_is_no_lost_announcement(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 1 of #4914: the pass an announcement began failed at its delivery, the timer began the pass that handed
    it on, and the pass after that one logged the delivery as lost although its announcement came. What began a failed
    pass holds for the pass that follows it. A timed pass that fails leaves the next one timed, so a delivery no
    announcement told is still named. Red before: one line for the announced delivery."""
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    context, one = desk.hub.app.state.hub, relay.relay_one
    monkeypatch.setattr(relay, "WATCH", relay._Watch())
    monkeypatch.setattr(relay, "BEHIND", {})
    caplog.set_level(logging.WARNING, logger="agent_hub.webhooks")

    def passed(fails: int = 0) -> list[str]:
        """`fails` passes of the job that fail at their first delivery, then one that runs; what they logged as lost."""
        caplog.clear()
        monkeypatch.setattr(relay, "relay_one", lambda *_given, **_named: 1 / 0)
        for _pass in range(fails):
            with pytest.raises(ZeroDivisionError):
                relay.run_job(context)
        monkeypatch.setattr(relay, "relay_one", one)
        relay.run_job(context)
        return [line for line in caplog.messages if "handed on by the timed pass" in line]

    assert passed() == []  # the first pass of the process
    repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=1)
    hub_jobs.wake(RELAY_JOB)  # its announcement
    assert passed(fails=2) == []  # the woken pass and a timed one fail, the next timed one hands it on
    assert desk.fleet.rows("SELECT seq FROM hub.github_delivery_relay WHERE id = 1") == [(1,)]
    assert (passed(), passed()) == ([], [])
    # no announcement at all: the timed pass fails, the next one hands it on, and the one after names it
    repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=2)
    assert passed(fails=1) == []
    assert passed() == [relay.LOST % 2]


def test_a_delivery_an_announced_pass_left_to_another_relay_is_no_lost_announcement(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-7fe2-8955-b55e00d1515e): the pass an announcement began found another
    relay at work (`BUSY`) and ended without keeping that an announcement began it. When that other relay rolled back,
    the timer began the pass that handed the delivery on, and the pass after it logged the delivery as lost although
    its announcement came. What began a pass that ended so holds for the pass that follows it, as after a failure. A
    timed pass that ends so leaves the next one timed. Red before: one line for the announced delivery."""
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    context, one = desk.hub.app.state.hub, relay.relay_one
    monkeypatch.setattr(relay, "WATCH", relay._Watch())
    monkeypatch.setattr(relay, "BEHIND", {})
    caplog.set_level(logging.WARNING, logger="agent_hub.webhooks")

    def passed(held: int = 0) -> list[str]:
        """`held` passes of the job while another relay holds the lock and then rolls back, so it hands nothing on,
        then one pass that runs; what they logged as lost."""
        caplog.clear()
        monkeypatch.setattr(relay, "relay_one", lambda *_given, **_named: relay.BUSY)
        for _pass in range(held):
            relay.run_job(context)
        monkeypatch.setattr(relay, "relay_one", one)
        relay.run_job(context)
        return [line for line in caplog.messages if "handed on by the timed pass" in line]

    assert passed() == []  # the first pass of the process
    repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=1)
    hub_jobs.wake(RELAY_JOB)  # its announcement
    assert passed(held=2) == []  # the woken pass and a timed one find the other relay, the next timed one hands it on
    assert desk.fleet.rows("SELECT seq FROM hub.github_delivery_relay WHERE id = 1") == [(1,)]
    assert (passed(), passed()) == ([], [])
    # no announcement at all: the timed pass finds the other relay, the next one hands it on, the one after names it
    repository_delivery(desk, seed, hook, "example-org/tool", "edited", seq=2)
    assert passed(held=1) == []
    assert passed() == [relay.LOST % 2]


def test_an_organization_whose_settlement_fails_is_answered_beside_one_that_settles(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `54c571f6`: a settlement that failed without a lost connection was logged and its
    organization answered as settled, so the relay kept nothing. `settle_between` answers it as failed, beside an
    organization of the same call that settles."""
    org, failing = UUID(str(desk.scene.org)), uuid4()
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    count(desk)
    settle = shown.settle

    def settled(connection: Any, org_id: UUID, now: Any, **more: Any) -> Any:
        if org_id == failing:
            raise ValueError("invented")
        return settle(connection, org_id, now, **more)

    monkeypatch.setattr(shown, "settle", settled)
    assert nextstore.settle_between(desk.hub.app.state.hub, [org, failing]) == ([], [failing])


def test_a_repository_the_hub_has_not_read_completely_yet_is_named_with_the_reason(
    desk: Desk, seed: CoveredSeed
) -> None:
    """Its first complete read runs, fails or waits for GitHub's budget: it is in no figure, no list and no page, and
    never silently so. Nobody but an admin gets the name, everybody the number."""
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    started: Json = {"reconciled_at": None}
    failed = {**started, "read_failure": "unavailable"}
    for name, values in (("new", started), ("broken", failed), ("held", {**started, "read_failure": "rate_limited"})):
        seed.covered_pull(seed.covered(f"example-org/{name}", **values), 1)
    count(desk)
    outside_pass(desk)
    reasons = [
        {"name": "example-org/broken", "reason": "read_failing"},
        {"name": "example-org/held", "reason": "budget_pause"},
        {"name": "example-org/new", "reason": "not_read_yet"},
    ]
    for actor, expected in ((desk.scene.reader, None), (desk.scene.admin, reasons)):
        for found in (get(desk, counts_path(desk), actor=actor), ask(desk, "states", actor)):
            assert (found["pending_total"], found["pending"]) == (3, expected)
            assert found["unreadable_total"] == 0
            assert [one["repo"] for one in found["repos"]] == ["example-org/tool"]
        assert names(ask(desk, "states", actor)["pulls"]) == [("example-org/tool", 1)]
    found = get(desk, counts_path(desk))
    assert (found["total"], found["uncounted"], every_row(desk)[1]) == (1, 0, 1)
    # read completely, it counts, and nothing is pending any more
    seed.run("UPDATE hub.covered_repo SET reconciled_at = %(at)s, read_failure = NULL", {"at": seed.now})
    count(desk)
    outside_pass(desk)
    found = get(desk, counts_path(desk), actor=desk.scene.admin)
    assert (found["total"], found["pending_total"], found["pending"]) == (4, 0, [])


def test_a_failed_read_of_a_covered_repository_is_said_by_its_reader(desk: Desk, seed: CoveredSeed) -> None:
    for name, failure in (("fine", None), ("broken", "invalid_answer"), ("held", "rate_limited")):
        seed.covered_pull(seed.covered(f"example-org/{name}", read_failure=failure), 1)
    answer = ask(desk, "states")
    assert {one["repo"]: (one["reader"], one["read_error"], one["display_only"]) for one in answer["repos"]} == {
        "example-org/fine": ("ok", None, True),
        "example-org/broken": ("failing", None, True),
        "example-org/held": ("throttled", None, True),
    }
    assert len(answer["pulls"]) == 3  # each row as the hub last read it


def test_the_core_repositories_stay_the_ones_of_the_summary(desk: Desk, seed: CoveredSeed) -> None:
    """`repo overview`, the merge and the start of a check take `/pulls/summary` as the list of the core repositories,
    and a pull request of any other one is none of the hub's."""
    seed.pull(seed.repo("example-org/core", read_at=seed.now, reconciled_at=seed.now), 1)
    before = ask(desk, "summary")
    assert [repo["repo"] for repo in before["repos"]] == ["example-org/core"]
    seed.covered_pull(seed.covered("example-org/tool"), 1)
    count(desk)
    assert ask(desk, "summary") == before
    ask(desk, "example-org/tool/1", status=404)
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls")
    assert [(row["repo"], row["number"]) for row in response.json()["pulls"]] == [("example-org/core", 1)]


# ------------------------------------------------------------------------------------------------------- the history


def pass_of(desk: Desk) -> int:
    return history.run_job(SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))


READ_NOW = (
    "UPDATE hub.core_repo SET read_at = %(at)s",
    "UPDATE hub.covered_repo SET read_at = %(at)s, reconciled_at = CASE WHEN reconciled_at IS NOT NULL THEN %(at)s END",
)
"""Every repository is read now; a covered one that was reconciled is reconciled again, which is what its count's age
goes by."""


def next_slot(desk: Desk, seed: CoveredSeed) -> None:
    """The hub's clock into the next slot, every repository read there."""
    target = history.slot_of(desk.hub.clock()) + history.SLOT + timedelta(seconds=5)
    desk.hub.clock.advance((target - desk.hub.clock()).total_seconds())
    for statement in READ_NOW:
        seed.run(statement, {"at": desk.hub.clock()})


def last_minutes(desk: Desk, seed: CoveredSeed) -> None:
    """The hub's clock into the last minutes of the next slot, every repository read there."""
    next_slot(desk, seed)
    desk.hub.clock.advance(history.SLOT_SECONDS - history.LAST_TRY_SECONDS + 60)
    for statement in READ_NOW:
        seed.run(statement, {"at": desk.hub.clock()})


def drawn(desk: Desk) -> tuple[list[tuple[Any, str]], list[tuple[int, int]]]:
    """The points of the chart, and its coverage as the index of the slot with the number of repositories."""
    answer = ask(desk, "open-history", days="1")
    slots = [point["at"] for point in answer["points"]]
    return (
        [(point["open"], point["state"]) for point in answer["points"]],
        [(slots.index(one["slot"]), one["repos"]) for one in answer["coverage"]],
    )


def kept(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.fleet.rows("SELECT * FROM hub.core_pull_open_snapshot ORDER BY slot")


def test_the_history_counts_a_repository_from_its_time_on_and_marks_it(desk: Desk, seed: CoveredSeed) -> None:
    core = seed.repo("example-org/core", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(core, 1)
    put(desk, ["example-org/core"])
    assert pass_of(desk) == 1
    next_slot(desk, seed)
    assert pass_of(desk) == 1
    assert drawn(desk) == ([(1, "complete"), (1, "complete")], [(0, 1)])
    old = kept(desk)
    # a repository of the owner comes: found, but not reconciled yet, so the line goes on without it
    next_slot(desk, seed)
    tool = seed.covered("example-org/tool", reconciled_at=None, read_at=None)
    seed.covered_pull(tool, 1)
    seed.covered_pull(tool, 2)
    assert pass_of(desk) == 1
    next_slot(desk, seed)
    seed.run("UPDATE hub.covered_repo SET reconciled_at = %(at)s", {"at": desk.hub.clock()})
    assert pass_of(desk) == 1
    assert drawn(desk) == (
        [(1, "complete"), (1, "complete"), (1, "complete"), (3, "complete")],
        [(0, 1), (3, 2)],
    )
    assert kept(desk)[:2] == old


def test_a_covered_repository_without_a_current_read_leaves_a_slot_and_a_lost_one_every_later_one(
    desk: Desk, seed: CoveredSeed
) -> None:
    """One failed read among hundreds of repositories takes no slot from the others: the slot counts them, and its
    coverage says so."""
    core = seed.repo("example-org/core", read_at=seed.now, reconciled_at=seed.now)
    seed.pull(core, 1)
    tool = seed.covered("example-org/tool")
    seed.covered_pull(tool, 1)
    put(desk, ["example-org/core"])
    assert pass_of(desk) == 1
    next_slot(desk, seed)
    seed.run("UPDATE hub.covered_repo SET read_failure = 'unavailable' WHERE id = %(id)s", {"id": tool})
    assert pass_of(desk) == 0  # a later pass of the slot may still find it
    desk.hub.clock.advance(history.SLOT_SECONDS - history.LAST_TRY_SECONDS + 60)
    seed.run("UPDATE hub.core_repo SET read_at = %(at)s", {"at": desk.hub.clock()})
    assert pass_of(desk) == 1
    next_slot(desk, seed)
    seed.run("UPDATE hub.covered_repo SET read_failure = NULL, state = 'not_installed' WHERE id = %(id)s", {"id": tool})
    assert pass_of(desk) == 1
    assert drawn(desk) == ([(2, "complete"), (1, "complete"), (1, "complete")], [(0, 2), (1, 1)])
    [first, second, _third] = desk.fleet.rows(
        "SELECT repos, uncounted FROM hub.core_pull_open_snapshot ORDER BY slot",
    )
    assert (list(first[0]), first[1]) == (["example-org/core", "example-org/tool"], 0)
    assert (list(second[0]), second[1]) == (["example-org/core"], 0)


@pytest.mark.parametrize("covered", [False, True])
def test_a_core_repository_without_a_current_read_leaves_a_gap_as_before(
    desk: Desk, seed: CoveredSeed, covered: bool
) -> None:
    seed.pull(seed.repo("example-org/core", read_at=seed.now, reconciled_at=seed.now), 1)
    seed.repo(
        "example-org/other",
        read_at=seed.now,
        reconciled_at=seed.now,
        read_failure="unavailable",
        read_failure_at=seed.now,
    )
    if covered:
        seed.covered_pull(seed.covered("example-org/tool", read_failure="unavailable"), 1)
    put(desk, ["example-org/core", "example-org/other"])
    last_minutes(desk, seed)
    assert pass_of(desk) == 1
    [row] = desk.fleet.rows("SELECT total, uncounted, complete FROM hub.core_pull_open_snapshot")
    assert tuple(row) == (1, 1, False)


def test_no_current_read_at_all_is_no_count_of_zero(desk: Desk, seed: CoveredSeed) -> None:
    seed.covered_pull(seed.covered("example-org/tool", read_failure="unavailable"), 1)
    last_minutes(desk, seed)
    assert pass_of(desk) == 1
    [row] = desk.fleet.rows("SELECT total, uncounted, complete FROM hub.core_pull_open_snapshot")
    assert tuple(row) == (None, 1, False)


# -------------------------------------------------------------------------------------------------------- the states


def test_the_states_hold_every_open_pull_request_page_by_page(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    world(seed)
    extra = seed.repo("example-org/extra", read_at=seed.now, reconciled_at=seed.now, coordinated=False)
    seed.pull(extra, 1)
    gone = seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.pull(gone, 1)
    whole = ask(desk, "states")
    assert (whole["more"], whole["next"]) == (False, None)
    # a state and no count: the release pull request is here as well
    assert set(names(whole["pulls"])) == {*EVERY, ("second-org/zoo", 1), ("example-org/extra", 1)}
    # only a core repository's pull request is one the platform works on
    works = {repo for repo, _number in names([row for row in whole["pulls"] if not row["display_only"]])}
    assert works == {"example-org/core", "example-org/other"}
    assert [(one["repo"], one["reader"], one["read_error"], one["display_only"]) for one in whole["repos"]] == [
        ("example-org/core", "not_configured", None, False),
        ("example-org/extra", "not_configured", None, True),
        ("example-org/other", "not_configured", None, False),
        ("example-org/tool", "ok", None, True),
        ("second-org/zoo", "ok", None, True),
    ]
    assert {field: whole[field] for field in shown.OUTSIDE} == {**NOBODY, "unreadable": None, "pending": None}
    monkeypatch.setattr(states, "STATES_MAX", 3)
    rows: list[Json] = []
    after: str | None = None
    while True:
        page = ask(desk, "states", None, 200, **({} if after is None else {"after": after}))
        assert page["repos"] == (whole["repos"] if after is None else [])
        assert page["unreadable_total"] == page["pending_total"] == (0 if after is None else None)
        assert len(page["pulls"]) <= 3
        rows += page["pulls"]
        # the last one of a page ends before the next page is asked for: its place stays
        after = page["next"]
        if after is None:
            break
        for table in ("core_pull", "covered_pull"):
            seed.run(f"UPDATE hub.{table} SET state = 'closed', closed_at = now() WHERE id = %(id)s", {"id": after})
    assert rows == whole["pulls"]


def test_the_repositories_of_the_states_end_at_their_bound_with_the_core_ones_kept(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4615: `repos` holds at most `REPOS_MAX` repositories. Every coordinated core repository stays, the
    last other ones by name are left out, the answer is by name, and the pull requests of a repository that is left out
    are on the pages all the same."""
    world(seed)
    seed.pull(seed.repo("example-org/extra", read_at=seed.now, reconciled_at=seed.now, coordinated=False), 1)
    named = [one["repo"] for one in ask(desk, "states")["repos"]]
    assert named == ["example-org/core", "example-org/extra", "example-org/other", "example-org/tool", "second-org/zoo"]
    monkeypatch.setattr(states, "REPOS_MAX", 3)
    cut = ask(desk, "states")
    # the two coordinated ones first, then the first other one by name; the answer itself is by name
    assert [one["repo"] for one in cut["repos"]] == ["example-org/core", "example-org/extra", "example-org/other"]
    assert {repo for repo, _number in names(cut["pulls"])} == {*named}
    monkeypatch.setattr(states, "REPOS_MAX", 2)
    assert [one["repo"] for one in ask(desk, "states")["repos"]] == ["example-org/core", "example-org/other"]


def test_the_states_refuse_an_unknown_place_and_a_stranger(desk: Desk, seed: CoveredSeed) -> None:
    nothing: dict[str, object] = {"pulls": [], "repos": [], "next": None, "more": False, **NOBODY}
    assert ask(desk, "states") == {**nothing, "unreadable": None, "pending": None}
    assert ask(desk, "states", desk.scene.admin) == {**nothing, "unreadable": [], "pending": []}
    refused = {"error": "request_invalid", "detail": {"pointers": ["/after"]}}
    for after in (seed.id(), "x"):
        assert ask(desk, "states", status=400, after=after) == refused
    response = desk.scene.stranger.browser.get(pulls_path(desk, "states"), extensions=NOT_CONTRACT)
    assert response.status_code == 404


# The bars per responsible person over both tables (ADR-1516 section 16), against the count of `bars_support.check`.


def test_every_bar_age_and_kind_is_the_count_of_its_pull_requests_for_each_reader(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For two members and an admin who reads one workgroup more: they get different bars and the same total."""
    world, scene = bars_world(desk, seed, monkeypatch), desk.scene
    shared = (world.default, world.wg)
    everybody = (world.writer, world.admin, str(scene.reader.id))
    check(desk, scene.reader, world.pulls, shared, everybody)
    check(desk, scene.writer, world.pulls, shared, everybody)
    check(desk, scene.admin, world.pulls, (*shared, world.secret), everybody)
    member, admin = (bar(desk, "open-counts", actor) for actor in (scene.reader, scene.admin))
    assert people(member) != people(admin)
    assert (member["total"], persons.HIDDEN in people(admin)) == (admin["total"], False)


def test_a_figure_of_a_person_within_a_workgroup_stays_that_of_the_workgroup(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that was open during the deployment (`every.FORM_WG`), and a read of the present form with a `wg`."""
    world = bars_world(desk, seed, monkeypatch)

    def of(wg: str) -> int:
        return sum(pull.wg == wg and pull.person == world.writer and not pull.release for pull in world.pulls)

    for form in every.FORMS:
        for wg in (world.wg, world.default):
            found = bar(desk, "open-counts", wg=wg, person=world.writer, form=form)
            assert (found["total"], found["people"]) == (of(wg), None), form
    before = bar(desk, "open-counts", person=world.writer, form=every.FORM_WG)
    assert (before["total"], before["people"]) == (of(world.default), None)
    assert bar(desk, "open-counts", person=world.writer)["total"] == of(world.wg) + of(world.default)
    # neither group is a person of a workgroup, and a page from before knows no `hidden`
    refused = {"error": "request_invalid", "detail": {"pointers": ["/person"]}}
    routes: dict[str, dict[str, str]] = {"open-counts": {}, "open-list": {"repo": CORE}, "open-all": {}}
    for route, more in routes.items():
        for who in persons.GROUPS:
            assert bar(desk, route, status=400, wg=world.wg, person=who, **more) == refused, (route, who)
        assert bar(desk, route, status=400, person="hidden", form=every.FORM_WG, **more) == refused, route
        assert bar(desk, route, status=400, person="nobody", **more) == refused, route


def stored_reaches(desk: Desk) -> int:
    [(number,)] = desk.fleet.rows("SELECT count(DISTINCT reach) FROM hub.core_pull_person_figure")
    return int(number)


def test_a_changed_access_is_in_effect_at_once_and_names_no_figure_of_before(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """The entry of the membership log wakes the job that counts them; no pass of `coordinator.next_steps` runs after
    the change (KONZEPT E-105)."""
    world, reader = bars_world(desk, seed, monkeypatch), desk.scene.reader
    context, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    woken: list[str] = []
    monkeypatch.setattr(readers, "ASKED", readers.Asked())
    monkeypatch.setattr(readers, "wake", lambda name, after=0.0: woken.append(name))
    assert (readers.JOB in jobs.JOBS, readers.JOB.wakeable) == (True, True)
    reaches = stored_reaches(desk)
    row = {"wg": world.wg, "user": str(reader.id)}
    assert people(bar(desk, "open-counts"))[world.admin] > 0
    seed.run("UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %(wg)s AND user_id = %(user)s", row)
    # nobody read exactly the default workgroup before, so these figures are not counted yet
    found = bar(desk, "open-counts")
    assert (found["people"], found["total"]) == (None, sum(not pull.release for pull in world.pulls))
    one = bar(desk, "open-counts", person=world.admin)
    assert (one["people"], one["total"], one["figures"]) == (None, None, None)
    assert {entry["open"] for entry in one["repos"]} == {None}
    rows = bar(desk, "open-all", kind="all", person=world.admin)
    assert (rows["total"], rows["pulls"]) == (None, [])
    sent = len(sent_frames(published))
    [appended] = signals.SUBSCRIBERS["log.appended"]
    appended("log.appended", {"org_id": org, "seq": 1})
    assert woken == [readers.NAME]
    assert (readers.run_job(context), len(sent_frames(published))) == (1, sent + 1)
    check(desk, reader, world.pulls, (world.default,), (world.writer, world.admin))
    assert stored_reaches(desk) == reaches + 1
    # given back: the figures of the members who read the same workgroups are there already, those of the set nobody
    # reads any more go, and the page is told although it gains no figure
    seed.run("UPDATE hub.wg_access SET revoked_seq = NULL WHERE wg_id = %(wg)s AND user_id = %(user)s", row)
    check(desk, reader, world.pulls, (world.default, world.wg), (world.writer, world.admin))
    appended("log.appended", {"org_id": org, "seq": 2})
    assert (readers.run_job(context), len(sent_frames(published))) == (1, sent + 2)
    assert stored_reaches(desk) == reaches
    assert (readers.run_job(context), len(sent_frames(published))) == (0, sent + 2)  # nothing is asked for any more


def test_a_changed_access_is_counted_later_while_another_hub_holds_the_figures(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """It waits in no statement and forgets no organization; one without a page is not counted at all."""
    bars_world(desk, seed, monkeypatch)
    context, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    woken: list[float] = []
    monkeypatch.setattr(readers, "ASKED", readers.Asked())
    monkeypatch.setattr(readers, "wake", lambda _name, after=0.0: woken.append(after))
    monkeypatch.setattr(nextstore, "_pause", lambda: None)
    sent = len(sent_frames(published))
    readers.ask(org)
    with desk.hub.pool.connection() as other, shown.held(other, [org]):
        assert readers.run_job(context) == 0
    assert (woken, len(sent_frames(published))) == ([0.0, readers.AGAIN_SECONDS], sent)
    assert (readers.run_job(context), len(sent_frames(published))) == (1, sent + 1)
    readers.ask(UUID(seed.id()))
    assert (readers.run_job(context), len(sent_frames(published))) == (0, sent + 1)


def test_a_count_that_fails_waits_longer_each_time(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outage is not tried five times a second, and the first pass that counts ends the longer wait."""
    bars_world(desk, seed, monkeypatch)
    context, org = desk.hub.app.state.hub, UUID(str(desk.scene.org))
    woken: list[float] = []
    monkeypatch.setattr(readers, "ASKED", readers.Asked())
    monkeypatch.setattr(readers, "wake", lambda _name, after=0.0: woken.append(after))
    now = [0.0]
    monkeypatch.setattr(readers, "monotonic", lambda: now[0])

    def fail(*_args: Any) -> int:
        raise ValueError("invented")

    readers.ask(org)
    with monkeypatch.context() as patch:
        patch.setattr(shown, "refigure_persons", fail)
        for _ in range(10):
            assert readers.run_job(context) == 0
            now[0] += woken[-1]
    first = readers.AGAIN_SECONDS
    assert woken[:5] == [0.0, first, 2 * first, 4 * first, 8 * first]
    assert woken[-1] == readers.INTERVAL_SECONDS
    assert readers.ASKED.open(org)
    assert readers.run_job(context) == 1
    assert (readers.ASKED.open(org), len(woken)) == (False, 11)


def test_a_count_that_fails_keeps_its_wait_while_another_organization_is_held(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The short wait for the writer of one organization never tries a failing other one sooner."""
    context, failing, held = desk.hub.app.state.hub, UUID(str(desk.scene.org)), UUID(seed.id())
    tried: list[tuple[UUID, float]] = []
    woken: list[float] = []
    now, works = [0.0], [readers.FAILED]
    monkeypatch.setattr(readers, "ASKED", readers.Asked())
    monkeypatch.setattr(readers, "AGAIN_SECONDS", 0.25)  # its sums are exact numbers
    monkeypatch.setattr(readers, "monotonic", lambda: now[0])
    monkeypatch.setattr(readers, "wake", lambda _name, after=0.0: woken.append(after))
    monkeypatch.setattr(nextstore, "ORGS", f"SELECT unnest(ARRAY['{failing}', '{held}']::uuid[])")

    def count(_context: Any, org: UUID) -> str:
        tried.append((org, now[0]))
        return readers.HELD if org == held else works[0]

    monkeypatch.setattr(readers, "_count", count)
    readers.ask(failing)
    readers.ask(held)
    for _ in range(32):
        assert readers.run_job(context) == 0
        now[0] += 0.25
    assert [at for org, at in tried if org == failing] == [0.0, 0.25, 0.75, 1.75, 3.75, 7.75]
    assert len([at for org, at in tried if org == held]) == 32
    assert sorted(set(woken)) == [0.0, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0]
    # a new entry of its log counts it at once, and nothing is left of the failures
    works[0] = readers.COUNTED
    readers.ask(failing)
    assert readers.run_job(context) == 1
    assert (readers.ASKED.open(failing), readers.ASKED.open(held)) == (False, True)


def test_the_safety_net_logs_a_changed_access_whose_event_was_lost(
    desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """KONZEPT E-105 point 6; not one whose event is noted and only not counted yet, and nothing without a change."""
    world, org = bars_world(desk, seed, monkeypatch), UUID(str(desk.scene.org))
    monkeypatch.setattr(readers, "ASKED", readers.Asked())
    row = {"wg": world.wg, "user": str(desk.scene.reader.id)}

    def revoked(seq: str) -> None:
        seed.run(f"UPDATE hub.wg_access SET revoked_seq = {seq} WHERE wg_id = %(wg)s AND user_id = %(user)s", row)

    def lost() -> int:
        caplog.clear()
        with desk.hub.pool.connection() as connection, shown.held(connection, [org]), connection.transaction():
            shown.refigure(connection, org, desk.hub.clock())
        return caplog.text.count("event lost")

    assert lost() == 0
    revoked("granted_seq + 1")
    assert (lost(), lost()) == (1, 0)
    revoked("NULL")
    readers.ask(org)
    assert lost() == 0


def test_a_bar_goes_with_its_last_pull_request(desk: Desk, seed: CoveredSeed, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its figures are removed with the next pass, and the bar is gone rather than one of nothing."""
    world = bars_world(desk, seed, monkeypatch)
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
    assert persons.NOBODY not in people(bar(desk, "open-counts"))
