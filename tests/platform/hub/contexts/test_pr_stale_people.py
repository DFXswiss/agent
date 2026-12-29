"""U-HUB-contexts (contracts/changes/PR-STALE-BY-PERSON.md): the open pull requests older than 24 hours per responsible
person - `stale_people` of the first page of a workgroup's open list and `person_id` of every row of a list and of the
answer of a change of a link's person - by the hub's one rule (`agent_hub.contexts.store.responsible_sql`, which reuses
`agent_hub.tasks.people.PERSON_SQL`), behind the feature `pulls_stale_by_person`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from agent_hub.contexts import store
from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.db import snapshot
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import WK, Checkpoints, error, link_pass, stored_states

STALE = store.STALE_HOURS * 3600.0
BODY = "S" * 378 + "Q"
"""A sealed body of the contract's form (a person's link carries one; the hub only checks its form)."""


def tag(number: int) -> str:
    return context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", number)


def path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/pr-links"


def linked(
    checkpoints: Checkpoints,
    task: str,
    number: int,
    *,
    age: float = STALE + 60,
    session: str | None = None,
    outcome: str | None = None,
) -> str:
    """A link of `task` made `age` seconds before the hub's time - a person's, or with `session` a device's, which may
    carry an `outcome` -; its tag."""
    desk, found, now = checkpoints.outbox.desk, tag(number), checkpoints.outbox.hub.clock()
    ended = outcome
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at, outcome,"
        " outcome_at, outcome_seen_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s - make_interval(secs => %s), %s, %s, %s)",
        checkpoints.scene.wg,
        found,
        task,
        session,
        None if session else checkpoints.scene.writer.id,
        BODY,
        now,
        age,
        ended,
        None if ended is None else now,
        None if ended is None else now,
    )
    return found


def owner(checkpoints: Checkpoints, task: str) -> str:
    return str(checkpoints.outbox.desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])


def every_page(checkpoints: Checkpoints, limit: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The first page of the open list and every row of it, `limit` rows a page."""
    reader = checkpoints.scene.reader.browser
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    first: dict[str, Any] = {}
    stored_states(checkpoints)
    while True:
        query = {"state": "open", "limit": str(limit), **({"cursor": cursor} if cursor else {})}
        status, page = error(reader.get(path(checkpoints), params=query))
        assert status == 200
        if cursor is None:
            first = page
        else:
            assert "stale_people" not in page  # only the first page of the open list
        rows += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return first, rows


def put_person(checkpoints: Checkpoints, link: str, person: str | None) -> tuple[int, Any]:
    writer = checkpoints.scene.writer.browser
    return error(writer.put(f"{path(checkpoints)}/1/{link}/assignee", json={"assignee_id": person}))


def test_the_old_open_pull_requests_per_responsible_person(checkpoints: Checkpoints) -> None:
    """The person of a link is the one set for it, else its task's person, else who opened the task - an agent read as
    its user -, also for a closed task; only open links older than 24 hours count, the most first and then by the
    person's ID; the numbers add up to `counts.stale`, and the rows of the open list that are `stale` carry exactly the
    persons and numbers of `stale_people`, on one page as on many."""
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    (plain, session), *others = (checkpoints.outbox.session() for _ in range(4))
    assigned, by_agent, closed = (task for task, _session in others)
    opener = owner(checkpoints, plain)
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", scene.reader.id, assigned)
    # a task an agent opened counts for the agent's user (`PERSON_SQL`)
    agent_client(hub, UUID(scene.reader.id))
    agent = desk.rows("SELECT id FROM hub.agent WHERE user_id = %s", scene.reader.id)[0][0]
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", agent, by_agent)
    # the link of a closed task stays open and old and counts for that task's person
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", closed)
    own = linked(checkpoints, plain, 1)
    set_by_hand = linked(checkpoints, plain, 2)
    linked(checkpoints, assigned, 3)
    linked(checkpoints, by_agent, 4)
    linked(checkpoints, closed, 5)
    linked(checkpoints, plain, 6, age=STALE - 60)  # open, not yet a day old
    linked(checkpoints, plain, 7, session=session, outcome="merged")  # ended
    watched = linked(checkpoints, plain, 8)  # ended by its kept state
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'closed', now(), now())",
        scene.wg,
        watched,
    )
    # the answer of a change names the person now: the one set (a member who did not open the task), or again the task's
    hand = scene.reader.id if opener != scene.reader.id else scene.writer.id
    assert put_person(checkpoints, set_by_hand, hand) == (200, {"assignee_id": hand, "person_id": hand})
    assert put_person(checkpoints, own, hand)[1]["person_id"] == hand
    assert put_person(checkpoints, own, None) == (200, {"assignee_id": None, "person_id": opener})
    # `own`, the link set by hand, the assigned task's, the agent's task's and the closed task's link
    persons = Counter([opener, hand, scene.reader.id, scene.reader.id, owner(checkpoints, closed)])
    expected = [
        {"person_id": person, "count": count}
        for person, count in sorted(persons.items(), key=lambda item: (-item[1], item[0]))
    ]
    for limit in (200, 1):  # one page (the rows are every open link), and one row a page
        first, rows = every_page(checkpoints, limit)
        assert first["counts"]["open"] == 6
        assert first["counts"]["stale"] == sum(item["count"] for item in first["stale_people"]) == 5
        assert first["stale_people"] == expected
        # the rows the figure leads to: the stale ones of each person, exactly
        assert Counter(row["person_id"] for row in rows if row["stale"]) == persons
        assert {row["tag"]: row["person_id"] for row in rows}[set_by_hand] == hand
        # every row the answers show carries its body, also the first page's, read with every open link
        assert {row["sealed"] for row in rows} == {BODY}
    # the list of every link and a task's list carry the person on every row, and no breakdown
    for query in ({}, {"task": plain}):
        found = error(scene.reader.browser.get(path(checkpoints), params=query))[1]
        assert "stale_people" not in found
        assert {row["person_id"] for row in found["items"] if row["task_id"] == plain} == {opener, hand}


def test_the_breakdown_is_the_stored_figure_ordered_by_number_then_by_person(checkpoints: Checkpoints) -> None:
    """`stale_people` names the persons of the stored figures: the most first, a tie by the person's ID; a figure of 0
    is no entry (KONZEPT E-101: the rows of the table are answered as they stand)."""
    desk, wg = checkpoints.outbox.desk, UUID(checkpoints.scene.wg)
    a, b, c, gone = (uuid7(1_700_000_000_000 + number) for number in range(4))

    def people() -> Any:
        with checkpoints.outbox.hub.pool.connection() as connection:
            return store.people(connection, wg, store.Choice(state="open"), limit=None, open_too=False)

    assert people() == {"stale_people": []}
    for person, count in ((c, 2), (b, 1), (a, 1), (gone, 0)):
        desk.execute(
            "INSERT INTO hub.pr_link_figure (wg_id, person_id, age_hours, figure, links)"
            " VALUES (%s, %s, 24, 'open', %s)",
            wg,
            person,
            count,
        )
    assert people() == {
        "stale_people": [{"person_id": c, "count": 2}, {"person_id": a, "count": 1}, {"person_id": b, "count": 1}]
    }


class Interleaved:
    """A connection that runs `change` - a write committed elsewhere - right after its first read of the links, as a
    concurrent request would."""

    def __init__(self, connection: Any, change: Callable[[], object]) -> None:
        self.connection, self.change, self.done = connection, change, False

    def execute(self, query: Any, params: Any = None) -> Any:
        found = self.connection.execute(query, params)
        if not self.done and "FROM hub.pr_link_state" in str(query):
            self.done = True
            self.change()
        return found


def test_one_answer_is_the_state_of_one_moment(checkpoints: Checkpoints) -> None:
    """The rows of the first open page, `counts` and `stale_people` come from one snapshot, as the route reads them: a
    pass of the job that stores a changed person while the answer is built changes none of them, so a row and the
    breakdown never disagree within one answer, also when the page holds fewer rows than the workgroup has open
    links."""
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    task = checkpoints.outbox.session()[0]
    opener = owner(checkpoints, task)
    hand = scene.reader.id if opener != scene.reader.id else scene.writer.id
    newest = linked(checkpoints, task, 1)
    linked(checkpoints, task, 2, age=STALE + 120)

    def change() -> None:
        desk.execute("UPDATE hub.pr_link SET assignee_id = %s WHERE tag = %s", hand, newest)
        link_pass(checkpoints)

    stored_states(checkpoints)

    def work(connection: Any) -> dict[str, Any]:
        return store.list_links(
            cast(Any, Interleaved(connection, change)),
            UUID(scene.wg),
            task_id=None,
            cursor=None,
            limit=1,
            now=hub.clock(),
            online_seconds=60,
            choice=store.Choice(state="open"),
            by_person=True,
        )

    answer = snapshot.read(hub.pool, work)
    assert [(row["tag"], row["person_id"], row["sealed"]) for row in answer["items"]] == [(newest, opener, BODY)]
    assert (answer["counts"]["stale"], answer["stale_people"]) == (2, [{"person_id": opener, "count": 2}])
    # the change is there for the next answer
    assert every_page(checkpoints, 1)[0]["stale_people"] == sorted(
        [{"person_id": opener, "count": 1}, {"person_id": hand, "count": 1}], key=lambda item: item["person_id"]
    )


@switched_off
def test_with_the_switch_off_the_hub_answers_as_before(checkpoints: Checkpoints) -> None:
    """Off, no row carries `person_id`, the first page of the open list no `stale_people` (its `counts` stay), and the
    answer of a change of a link's person only `assignee_id`, and the link a person makes carries no `person_id`."""
    task = checkpoints.outbox.session()[0]
    link = linked(checkpoints, task, 1)
    first, rows = every_page(checkpoints, 200)
    assert "stale_people" not in first
    assert first["counts"]["stale"] == 1
    assert ["person_id" in row for row in rows] == [False]
    assert put_person(checkpoints, link, None) == (200, {"assignee_id": None})
    body = {"epoch": 1, "tag": tag(2), "sealed": BODY, "task_id": task}
    status, answer = error(checkpoints.scene.writer.browser.post(path(checkpoints), json=body))
    assert (status, "person_id" in answer["link"]) == (201, False)
