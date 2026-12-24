"""U-HUB-workflows (ADR-906 section 1, "A topic's identity"): a topic ref is unique only within its organization. The
browser creates a topic's ref, and a member of another organization may write a `topic.profile` with the same ref in
their own organization; what the hub holds about the topic of one organization - its workflow, the statuses its tasks
may take, the types it offers, its keys and its boards - is neither read nor changed through the other's topic, and
the hub refuses neither organization the ref (that would tell one organization that another uses it): each
organization's topic has its own row of `hub.topic_workflow`, keyed by `(org_id, topic_id)`, and a change of its
workflow is answered as for a ref no other organization uses. A board's figures count the tasks of its own
organization's topic only."""

from __future__ import annotations

from datetime import timedelta

from tests.platform.hub.boards.support import board_of, column, get, ok
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, refusal, status, stored, topic
from tests.platform.hub.workitems.support import keys, offer, start


def _other(desk: Desk) -> Desk:
    """A second organization of the same world with its own admin, writer and reader."""
    return Desk.build(desk.scene.world)


def _same_topic(other: Desk, ref: str) -> None:
    """The writer of `other` writes a topic with the ref of a topic of another organization, which it may know from a
    shared link, a screenshot or a former membership."""
    writer = other.scene.writer
    response = other.scene.post(writer, other.scene.org_event(writer, "topic.profile", ref=ref))
    assert response.status_code == 200, response.text


def _work(desk: Desk, subject: str) -> dict[str, object]:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work")
    assert response.status_code == 200, response.text
    return dict(response.json()["topic"])


def _in_topic(desk: Desk, subject: str) -> str:
    task = capture(desk)
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    return task


def test_the_workflow_of_a_topic_is_neither_read_nor_changed_through_another_organization(desk: Desk) -> None:
    ours = Flow(desk).saved()
    subject = topic(desk)
    assert assign(desk, subject, ours.id).status_code == 200
    other = _other(desk)
    _same_topic(other, subject)
    # the other organization reads its own topic: no workflow of its own yet
    assert _work(other, subject)["workflow_id"] is None
    theirs = Flow(other).saved()
    # their topic is their own: its change is answered as for a ref no other organization uses, never `409 in_use`,
    # which would tell them that another organization's topic holds the ref (invariant 2)
    answer = assign(other, subject, theirs.id)
    assert answer.status_code == 200, answer.text
    assert "in_use" not in answer.text
    assert _work(desk, subject)["workflow_id"] == ours.id
    assert _work(other, subject)["workflow_id"] == theirs.id
    rows = desk.rows(
        "SELECT org_id::text, workflow_id::text FROM hub.topic_workflow WHERE topic_id = %s ORDER BY org_id", subject
    )
    assert rows == sorted([(desk.org, ours.id), (other.org, theirs.id)])
    listed = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/work").json()
    assert listed == {"topics": [{"topic_id": subject, "workflow_id": ours.id}], "total": 1}
    assert ours.read()["topics"] == 1
    assert theirs.read()["topics"] == 1
    # their topic goes back to the built-in default workflow; ours keeps its own
    assert assign(other, subject, None).status_code == 200
    assert _work(desk, subject)["workflow_id"] == ours.id
    assert _work(other, subject)["workflow_id"] is None


def test_a_board_counts_the_tasks_of_its_own_organization_s_topic_only(desk: Desk) -> None:
    """The WIP count of a column is over every task of the board's topic (ADR-906 section 12, invariant 2, the
    exception of a bound) - of its own organization: tasks of another organization's topic with the same ref in the
    same category neither count nor mark the column over its limit."""
    subject = topic(desk)
    board, _found = board_of(desk, subject, column(new_id(), "todo", wip_max=2), column(new_id(), "inProgress"))
    ours = [_in_topic(desk, subject) for _ in range(2)]
    other = _other(desk)
    _same_topic(other, subject)
    for _ in range(3):
        _in_topic(other, subject)
    view = ok(get(desk, f"/boards/{board}/view"))
    first = view["columns"][0]
    assert (first["count"], first["wip_count"], first["over_limit"]) == (2, 2, False)
    assert sorted(card["task_id"] for card in first["cards"]) == sorted(ours)
    assert view["summary"]["by_category"]["todo"] == 2
    # their computed board counts their three tasks, none of ours
    theirs = ok(get(other, f"/boards/default-{subject}/view"))
    assert next((entry["count"], entry["wip_count"]) for entry in theirs["columns"]) == (3, 3)


def test_a_task_of_another_organization_takes_no_status_of_our_topic_s_workflow(desk: Desk) -> None:
    review = new_id()
    ours = Flow(desk, statuses=[status(review, "inProgress")]).saved()
    subject = topic(desk)
    assert assign(desk, subject, ours.id).status_code == 200
    other = _other(desk)
    _same_topic(other, subject)
    task = _in_topic(other, subject)
    # the task's topic uses the built-in default workflow in its organization: our status is none of it
    assert refusal(fields(other, task, {"status_id": review})) == (
        400,
        "request_invalid",
        {"pointers": ["/status_id"]},
    )
    # a writer that names it anyway (the previous hub code, a direct statement) leaves the row in a valid status
    other.execute("UPDATE hub.task SET status = 'inProgress', status_id = %s WHERE id = %s", review, task)
    assert stored(other, task) == ("inProgress", None, None)


def test_the_types_a_topic_offers_stay_with_its_organization(desk: Desk) -> None:
    subject = topic(desk)
    assert offer(desk, subject, [{"issue_type": "bug"}]).status_code == 200
    other = _other(desk)
    _same_topic(other, subject)
    read = other.scene.reader.browser.get(f"/v1/orgs/{other.org}/topics/{subject}/types").json()["topic"]
    assert (read["listed"], read["offered"]) == (False, 5)
    answer = offer(other, subject, [{"issue_type": "bug"}, {"issue_type": "story"}])
    assert answer.status_code == 200, answer.text
    assert answer.json()["topic"]["offered"] == 2
    ours = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/types").json()["topic"]
    assert (ours["listed"], [entry["issue_type"] for entry in ours["types"]]) == (True, ["bug"])


def test_the_keys_of_a_topic_stay_with_its_organization(desk: Desk) -> None:
    subject = topic(desk)
    first = _in_topic(desk, subject)
    assert start(desk, subject).status_code == 200
    assert keys(desk, first) == [(subject, 1, True)]
    other = _other(desk)
    _same_topic(other, subject)
    assert _work(other, subject)["keys"] is None
    # a task of the other organization's topic takes no number of ours
    theirs = _in_topic(other, subject)
    assert keys(other, theirs) == []
    started = start(other, subject)
    assert started.status_code == 200, started.text
    assert started.json()["keys"]["started_by"] == other.scene.admin.id
    assert keys(other, theirs) == [(subject, 1, True)]
    # each organization counts its own numbers
    assert keys(desk, _in_topic(desk, subject)) == [(subject, 2, True)]
    assert keys(other, _in_topic(other, subject)) == [(subject, 2, True)]
    assert _work(desk, subject)["keys"] == {
        "started_by": desk.scene.admin.id,
        "started_at": _work(desk, subject)["keys"]["started_at"],  # type: ignore[index]
        "adopted": 0,
    }


def test_a_start_of_keys_gives_no_number_a_kept_key_holds(desk: Desk) -> None:
    """The repair of migration `20261223193552_topic_per_org` ends a key the other organization's task was numbered with
    from our counter and keeps it as that organization's row (`test_topic_per_org_migration.py`), here inserted as the
    repair leaves it. The other organization's start of its topic's keys gives none of those numbers again: naming one
    is `400` at the item's number, and the tasks it numbers follow after the highest of them."""
    subject = topic(desk)
    other = _other(desk)
    _same_topic(other, subject)
    tasks = [_in_topic(other, subject) for _ in range(3)]
    # a day before the hub's clock, which gives the keys of the start below their time
    before = other.hub.clock() - timedelta(days=1)
    for task, number in ((tasks[0], 1), (tasks[1], 4)):
        other.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at, ended_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            subject,
            number,
            task,
            other.org,
            before,
            before,
        )
    named = start(other, subject, [{"task_id": tasks[2], "number": 4}])
    assert refusal(named) == (400, "request_invalid", {"pointers": ["/items/0/number"]})
    answer = start(other, subject, [{"task_id": tasks[2], "number": 2}])
    assert answer.status_code == 200, answer.text
    assert [keys(other, task) for task in tasks] == [
        [(subject, 1, False), (subject, 5, True)],
        [(subject, 4, False), (subject, 6, True)],
        [(subject, 2, True)],
    ]
    assert keys(other, _in_topic(other, subject)) == [(subject, 7, True)]


def test_the_boards_of_a_topic_stay_with_their_organization(desk: Desk) -> None:
    subject = topic(desk)
    board_of(desk, subject)
    other = _other(desk)
    _same_topic(other, subject)
    listed = ok(get(other, f"/topics/{subject}/boards"))
    assert (listed["live"], listed["archived"]) == (0, 0)
    assert [entry["board_id"] for entry in listed["boards"]] == [f"default-{subject}"]
    board, _found = board_of(other, subject)
    ((position,),) = other.rows("SELECT position FROM hub.board WHERE id = %s", board)
    assert position == 0
    ours = ok(get(desk, f"/topics/{subject}/boards"))
    assert (ours["live"], len(ours["boards"])) == (1, 1)
