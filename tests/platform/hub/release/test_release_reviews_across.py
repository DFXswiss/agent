"""U-HUB-release (contracts/changes/LISTS-RELEASE-REVIEWS.md): `GET /v1/me/release-reviews`, the reviews of a release in
every organization of the person that keeps it and the workgroups of their grants for it
(`agent_hub.release.review_page.across`).

Each entry is what `GET /v1/orgs/{org}/release-reviews` answers there; which organizations and workgroups are named and
which are not; the order, the totals and the pages; and that the work does not grow with the organizations. The states
of a review: `test_release_reviews.py`.

Red on the old state: the hub does not know the route."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.release import review_page, totals
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import REPO, repo_id, set_pull
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.release.support import BASE, HEAD, NUMBER, Device, trusted
from tests.platform.hub.release.test_release_reviews import SECURITY, Page

PATH = "/v1/me/release-reviews"
EMPTY = {
    "reviews": [],
    "reviews_total": 0,
    "reviews_next_before": None,
    "places": [],
    "places_total": 0,
    "places_next_before": None,
}


@pytest.fixture
def page(checkpoints: Checkpoints) -> Page:
    return Page.opened(checkpoints)


def ask(page: Page, actor: Any = None, **query: Any) -> dict[str, Any]:
    """The answer after a pass of the job that counts the totals (`test_release_totals.py`: before it)."""
    totals.drain(page.desk.hub.app.state.hub)
    client = (actor or page.writer).browser
    status, body = error(client.get(PATH, params={"repo": REPO, "number": NUMBER, **query}))
    assert status == 200, body
    return dict(body)


def organization(page: Page, place: int, *, state: str = "open", member: bool = True) -> str:
    """Another organization that keeps the release pull request; by its ID it comes before the scene's one and in the
    order of `place`. `member`: the writer belongs to it."""
    org, desk = f"00000000-0000-7000-9000-{place:012d}", page.desk
    if member:
        desk.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user',"
            " 'member', 1)",
            *(org, page.writer.id),
        )
    repo = repo_id(page.checkpoints, org)
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Release: staging -> main', 'github-actions', false, %s, 'main', 'staging', %s, now(), now(), 'release',"
        " true, false, true, now(), 'reconcile')",
        *(new_id(), org, repo, NUMBER, state, HEAD),
    )
    for name, sha in (("main", BASE), ("staging", HEAD)):
        desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (%s, %s, %s, %s, now(), %s)",
            *(new_id(), org, repo, name, sha),
        )
    return org


def workgroup(page: Page, org: str, place: int, *, access: str = "write", archived: bool = False) -> str:
    """A workgroup of `org` in which the writer has a live release grant."""
    desk, person, wg = page.desk, page.writer.id, f"00000000-0000-7000-8000-{place:012d}"
    desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq, archived_seq) VALUES (%s, %s, false, 1, %s)",
        *(wg, org, 1 if archived else None),
    )
    desk.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, %s, 1)", wg, person, access
    )
    desk.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'main', true, %s, now())",
        *(new_id(), org, wg, person, desk.scene.admin.id),
    )
    return wg


def orgs(answer: dict[str, Any]) -> list[str]:
    return [item["org_id"] for item in answer["reviews"]]


def wgs(answer: dict[str, Any]) -> list[str]:
    return [item["wg_id"] for item in answer["places"]]


# ------------------------------------------------------------------------------------------------------- what it names


def test_an_entry_is_the_answer_of_its_organization(page: Page) -> None:
    page.start()
    org = str(page.desk.org)
    assert ask(page) == {
        "reviews": [{"org_id": org, **page.read()}],
        "reviews_total": 1,
        "reviews_next_before": None,
        "places": [{"org_id": org, "wg_id": str(page.desk.wg)}],
        "places_total": 1,
        "places_next_before": None,
    }


def test_every_organization_that_keeps_the_release_answers_for_itself(page: Page) -> None:
    """Those where it is open first, then by ID; the states, tasks and `start_in` of one are not those of another."""
    page.start()
    closed, first, second = organization(page, 1, state="closed"), organization(page, 2), organization(page, 3)
    wg = workgroup(page, second, 1)
    found = ask(page)
    assert (orgs(found), found["reviews_total"]) == ([first, second, str(page.desk.org), closed], 4)
    assert [item["open"] for item in found["reviews"]] == [True, True, True, False]
    assert [item["start_in"] for item in found["reviews"]] == [[], [wg], [page.desk.wg], []]
    states = [[review["state"] for review in item["reviews"]] for item in found["reviews"]]
    none = ["not_started", "not_started"]
    assert states == [none, none, ["running", "not_started"], none]
    assert [item["reviews"][0]["can_start"] for item in found["reviews"]] == [True, True, False, False]
    assert found["reviews"][2] == {"org_id": str(page.desk.org), **page.read()}


def test_a_running_review_of_each_organization_is_judged_by_its_own_task(page: Page) -> None:
    """One whose session failed is unfinished, the other runs on, although one statement reads both."""
    _task, failed = page.start()
    page.start(SECURITY)
    page.session_state(failed, "failed")
    other = organization(page, 1)
    page.desk.execute(
        "UPDATE hub.release_review_run SET org_id = %s, repo_id = %s WHERE type = %s",
        *(other, repo_id(page.checkpoints, other), SECURITY),
    )
    found = {item["org_id"]: [review["state"] for review in item["reviews"]] for item in ask(page)["reviews"]}
    assert found == {other: ["not_started", "running"], str(page.desk.org): ["unfinished", "not_started"]}


def test_only_organizations_of_the_person_that_keep_the_release_are_named(page: Page) -> None:
    organization(page, 1, member=False)
    left, paused, unlisted, fork, no_release = (organization(page, place) for place in range(2, 7))
    for place, org in enumerate((left, paused, unlisted, fork, no_release)):
        workgroup(page, org, place)
    desk = page.desk
    desk.execute("UPDATE hub.org_member SET removed_seq = 2 WHERE org_id = %s", left)
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE org_id = %s", paused)
    desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE org_id = %s", unlisted)
    desk.execute("UPDATE hub.core_pull SET release = false WHERE org_id = %s", no_release)
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'main', %s, true, now(), now())",
        *(repo_id(page.checkpoints, fork), NUMBER, fork, HEAD),
        Jsonb({"fork": True, "heavy_rows_v2": "success", "rules_files": "none"}),
    )
    found = ask(page)
    assert (orgs(found), found["reviews_total"]) == ([str(desk.org)], 1)
    assert (wgs(found), found["places_total"]) == ([page.desk.wg], 1)
    assert ask(page, desk.scene.stranger) == EMPTY


def test_a_task_is_named_only_where_the_person_reads_its_workgroup(page: Page) -> None:
    scene = page.desk.scene
    member = scene.world.user()
    scene.world.join(scene.draft, member)
    task, session = page.start()
    page.result(session, findings=2)
    [hidden], [shown] = ask(page, member)["reviews"], ask(page, scene.reader)["reviews"]
    assert (hidden["reviews"][0]["state"], hidden["reviews"][0]["findings"]) == ("failed", 2)
    assert (hidden["reviews"][0]["task"], hidden["reviews"][0]["record_id"]) == (None, None)
    assert shown["reviews"][0]["task"]["id"] == task
    assert ask(page, member)["places"] == ask(page, scene.reader)["places"] == []


def test_a_pull_request_that_is_no_release_answers_empty_lists(page: Page) -> None:
    assert ask(page, number=NUMBER + 1) == EMPTY
    assert ask(page, repo="DFXswiss/elsewhere") == EMPTY
    for part in review_page.PARTS:
        assert ask(page, number=NUMBER + 1, part=part) == {"part": part, part: [], "total": 0, "next_before": None}
    set_pull(page.checkpoints, NUMBER, base="develop")
    assert ask(page) == EMPTY


def test_a_closed_release_still_names_the_places(page: Page) -> None:
    set_pull(page.checkpoints, NUMBER, state="closed")
    found = ask(page)
    assert ([item["open"] for item in found["reviews"]], wgs(found)) == ([False], [page.desk.wg])


# ---------------------------------------------------------------------------------------------------------- the pages


def test_more_than_ten_organizations_come_page_by_page(page: Page) -> None:
    others = [organization(page, place) for place in range(11)]
    every = [*others, str(page.desk.org)]
    first = ask(page)
    assert (orgs(first), first["reviews_total"]) == (every[:10], 12)
    organization(page, 20, state="closed")  # behind the cursor, and one before it: none of the others is lost
    organization(page, 0xFFFF)
    page.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE org_id = %s", others[0])
    rest = ask(page, part="reviews", before=first["reviews_next_before"])
    assert set(every[10:]) < set(orgs(rest))
    assert (rest["part"], rest["total"], rest["next_before"]) == ("reviews", 14, None)
    assert orgs(rest)[-2:] == [others[0], f"00000000-0000-7000-9000-{20:012d}"]  # the closed ones last


def test_the_pages_of_a_smaller_limit_hold_every_entry_once(page: Page) -> None:
    every = [*(organization(page, place) for place in range(4)), str(page.desk.org)]
    seen: list[str] = []
    answer = ask(page, part="reviews", limit=2)
    for left in (3, 1, 0):
        seen += orgs(answer)
        assert (len(every) - len(seen), answer["total"]) == (left, 5)
        if left:
            answer = ask(page, part="reviews", limit=2, before=answer["next_before"])
    assert (seen, answer["next_before"]) == (every, None)


def test_the_places_of_all_organizations_are_one_list_with_the_bound_one_first(page: Page) -> None:
    other = organization(page, 1)
    places = [workgroup(page, (other, str(page.desk.org))[place % 2], place) for place in range(11)]
    every = [*places, str(page.desk.wg)]
    assert (wgs(ask(page)), ask(page)["places_total"]) == (every[:10], 12)
    Device(page.desk, UUID(places[10]))
    bound = Device(page.desk, UUID(str(page.desk.wg)))
    trusted(bound)
    order = [str(page.desk.wg), places[10], *places[:10]]
    first = ask(page)
    assert (wgs(first), first["places_total"]) == (order[:10], 12)
    assert first["places"][0] == {"org_id": str(page.desk.org), "wg_id": str(page.desk.wg)}
    assert first["places"][2] == {"org_id": other, "wg_id": places[0]}
    rest = ask(page, part="places", before=first["places_next_before"])
    assert rest == {
        "part": "places",
        "places": [{"org_id": (other, str(page.desk.org))[at % 2], "wg_id": places[at]} for at in (8, 9)],
        "total": 12,
        "next_before": None,
    }
    # the order of `start_in` within its organization is the same
    starts = {item["org_id"]: item["start_in"] for item in first["reviews"]}
    assert starts == {
        other: [places[10], *places[0:10:2]],
        str(page.desk.org): [str(page.desk.wg), *places[1:10:2]],
    }


def test_the_places_do_not_depend_on_the_page_of_the_reviews(page: Page) -> None:
    """The release action needs every workgroup of the person, also of an organization beyond the first page."""
    for place in range(3):
        workgroup(page, organization(page, place), place)
    found = ask(page, limit=1)
    assert (len(found["reviews"]), found["reviews_total"]) == (1, 4)
    assert (len(found["places"]), found["places_total"]) == (1, 4)
    assert len(wgs(ask(page, part="places"))) == 4


def test_a_place_is_a_workgroup_the_person_may_write(page: Page) -> None:
    workgroup(page, str(page.desk.org), 1, access="read")
    workgroup(page, str(page.desk.org), 2, archived=True)
    workgroup(page, new_id(), 3)  # of an organization that keeps no release
    found = ask(page)
    assert (wgs(found), found["places_total"]) == ([page.desk.wg], 1)


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"part": "checks"}, "/part"),
        ({"before": "MDE5MzAwMDM"}, "/part"),
        ({"part": "reviews", "before": "MDE5MzAwMDM"}, "/before"),
        ({"part": "reviews", "before": "!"}, "/before"),
        ({"part": "places", "before": review_page._cursor((3, UUID(int=1)))}, "/before"),
        ({"limit": "11"}, None),
        ({"limit": "0"}, None),
        ({"limit": "9" * 5000}, None),
        ({"repo": "agent"}, None),
        ({"number": "0"}, None),
    ],
)
def test_a_malformed_request_is_refused(page: Page, query: dict[str, str], pointer: str | None) -> None:
    params = {"repo": REPO, "number": str(NUMBER), **query}
    status, body = error(page.writer.browser.get(PATH, params=params, extensions=NOT_CONTRACT))
    assert (status, body["error"]) == (400, "request_invalid")
    if pointer is not None:
        assert body["detail"] == {"pointers": [pointer]}


# ----------------------------------------------------------------------------------------------------------- the work


class Counted:
    """A connection that counts its statements."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.count = connection, 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.count += 1
        return self.connection.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def statements(page: Page, actor: Any = None, **query: Any) -> int:
    context = page.desk.hub.app.state.hub
    asked = {"repo": REPO, "number": NUMBER, **query}
    with context.pool.connection() as connection:
        counted = Counted(connection)
        review_page.across(
            cast(Any, counted),
            UUID((actor or page.writer).id),
            page=review_page.Page(),
            now=context.clock(),
            switches=context.config.features,
            **asked,
        )
    return counted.count


def test_the_number_of_statements_does_not_grow_with_the_organizations(page: Page) -> None:
    page.start()
    one = statements(page)
    for place in range(12):
        workgroup(page, organization(page, place), place)
    page.desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s",
        page.desk.org,
        page.writer.id,
    )
    # the scene's organization, whose review runs, comes first
    page.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE org_id <> %s", page.desk.org)
    assert one == statements(page) <= 5
    assert statements(page, number=NUMBER + 1) == 1


def test_the_number_of_statements_does_not_grow_with_the_workgroups_the_person_may_not_read(page: Page) -> None:
    """Red on the old state: two more for each."""
    scene, desk = page.desk.scene, page.desk
    member = scene.world.user()
    scene.world.join(scene.draft, member)
    page.start()
    page.start(SECURITY)
    one = statements(page, member)
    hidden = new_id()
    desk.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 1)", hidden, desk.org)
    desk.execute("UPDATE hub.release_review_run SET wg_id = %s WHERE type = %s", hidden, SECURITY)
    assert one == statements(page, member) <= 5
    assert [review["task"] for review in ask(page, member)["reviews"][0]["reviews"]] == [None, None]
