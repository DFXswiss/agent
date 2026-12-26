"""U-HUB-workflows (ADR-906 section 1, work package WM-02): the configuration - workflows written whole with their
statuses and transitions, the resolutions of an organization, the workflow of a topic, their rights, bounds, audit
rows and the tasks the hub moves when a status goes (`agent_hub.workflows.store`, `agent_hub.workflows.routes`)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.stream.publish import MemoryPublisher
from agent_hub.workflows import moves, store
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames
from tests.platform.hub.workflows.support import (
    Flow,
    assign,
    audited,
    capture,
    fields,
    move,
    refusal,
    resolution,
    status,
    stored,
    topic,
)

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
LONG = "9" * 4400  # beyond the 4300 digits Python's int() converts


def _admin(desk: Desk) -> Any:
    return desk.scene.admin.browser


def _history(desk: Desk, table: str) -> int:
    return int(desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = %s", table)[0][0])


def _moved(desk: Desk) -> None:
    """The job moves what the change recorded (`agent_hub.workflows.moves`; the request moves no task)."""
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)
    while desk.rows("SELECT 1 FROM hub.topic_move WHERE state = 'running'"):
        moves.run(context)


# ------------------------------------------------------------------------------------------------------ workflows


def test_a_workflow_is_created_read_and_listed(desk: Desk) -> None:
    review, to_review = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(to_review, None, review, "assignee_required")]
    created = flow.put()
    assert created.status_code == 200, created.text
    workflow = created.json()["workflow"]
    assert (workflow["version"], workflow["live_statuses"], workflow["live_transitions"], workflow["topics"]) == (
        1,
        4,
        1,
        0,
    )
    assert workflow["created_by"] == desk.scene.admin.id
    assert [(row["status_id"], row["category"], row["category_default"]) for row in workflow["statuses"]] == [
        (flow.todo, "todo", True),
        (flow.doing, "inProgress", True),
        (flow.done, "completed", True),
        (review, "inProgress", False),
    ]
    assert workflow["transitions"] == [
        {
            "transition_id": to_review,
            "from_status_id": None,
            "to_status_id": review,
            "conditions": ["assignee_required"],
            "archived_at": None,
        }
    ]
    # every member reads, also one who only reads the workgroup
    assert flow.read() == workflow
    listed = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/workflows")
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"workflows": [{k: v for k, v in workflow.items() if k not in ("statuses", "transitions")}]}
    assert audited(desk, "workflow.put") == [
        ("user", desk.scene.admin.id, flow.id, {"version": 1, "statuses": 4, "transitions": 1, "created": True})
    ]
    assert len(audited(desk, "read.org.workflows")) == 1
    assert len(audited(desk, "read.org.workflow")) == 1


def test_only_an_admin_configures_and_only_a_member_reads(desk: Desk) -> None:
    flow = Flow(desk).saved()
    org, stranger, writer = desk.org, desk.scene.stranger.browser, desk.scene.writer.browser
    assert flow.put(desk.scene.writer).status_code == 403
    assert writer.post(f"/v1/orgs/{org}/workflows/{flow.id}/archive", json={}).status_code == 403
    assert writer.post(f"/v1/orgs/{org}/workflows/{flow.id}/unarchive", json={}).status_code == 403
    assert writer.put(f"/v1/orgs/{org}/resolutions/{new_id()}", json={"position": 0}).status_code == 403
    known, subject = resolution(desk), topic(desk)
    for verb in ("archive", "unarchive"):
        assert writer.post(f"/v1/orgs/{org}/resolutions/{known}/{verb}", json={}).status_code == 403
    assert writer.put(f"/v1/orgs/{org}/topics/{subject}/workflow", json={"workflow_id": flow.id}).status_code == 403
    assert assign(desk, subject, flow.id).status_code == 200
    # every read is a member's: a person outside the organization reads none of them, also not what exists
    for path in ("workflows", f"workflows/{flow.id}", "resolutions", "topics/work", f"topics/{subject}/work"):
        assert stranger.get(f"/v1/orgs/{org}/{path}").status_code in (403, 404), path
        assert writer.get(f"/v1/orgs/{org}/{path}").status_code == 200, path
    assert flow.read()["version"] == 1
    assert desk.rows("SELECT count(*) FROM hub.resolution WHERE archived_at IS NOT NULL")[0][0] == 0
    # an unknown workflow and a malformed ID are not found
    assert desk.scene.reader.browser.get(f"/v1/orgs/{org}/workflows/{new_id()}").status_code == 404
    assert desk.scene.reader.browser.get(f"/v1/orgs/{org}/workflows/x", **OFF_CONTRACT).status_code == 404
    assert _admin(desk).get(f"/v1/orgs/{org}/workflows?archived=no", **OFF_CONTRACT).status_code == 400


def test_a_workflow_of_another_organization_is_never_touched(desk: Desk) -> None:
    flow = Flow(desk).saved()
    other = desk.scene.world.public_org()
    theirs = other.founder.browser
    # the ID is taken: another organization cannot write under it, read it or archive it
    body = Flow(desk).body()
    assert refusal(theirs.put(f"/v1/orgs/{other.id}/workflows/{flow.id}", json=body))[:2] == (409, "id_conflict")
    assert theirs.get(f"/v1/orgs/{other.id}/workflows/{flow.id}").status_code == 404
    assert theirs.post(f"/v1/orgs/{other.id}/workflows/{flow.id}/archive", json={}).status_code == 404
    # a status or a transition ID that another workflow holds is taken as well
    second = Flow(desk, statuses=[status(flow.todo, "todo")])
    assert refusal(second.put())[:2] == (409, "id_conflict")
    used = Flow(desk, statuses=[status(new_id(), "todo")])
    used.transitions = [move(new_id(), None, used.statuses[3]["status_id"])]
    used.saved()
    third = Flow(desk)
    third.transitions = [move(used.transitions[0]["transition_id"], third.todo, third.doing)]
    assert refusal(third.put())[:2] == (409, "id_conflict")


def _bad_bodies() -> list[tuple[str, Any, list[str]]]:
    """`(name, change of a valid creating body, pointers)`."""
    extra, edge = new_id(), new_id()

    def two_defaults(flow: Flow) -> None:
        flow.statuses.append(status(new_id(), "todo", category_default=True))

    def no_default(flow: Flow) -> None:
        flow.statuses[0] = status(flow.todo, "todo")

    def twice(flow: Flow) -> None:
        flow.statuses.append(status(flow.todo, "todo"))

    def uuid4(flow: Flow) -> None:
        flow.statuses.append(status("7a0e0f0c-4b8f-4f0e-9d0a-3c2b1a0f9e8d", "todo"))

    def category(flow: Flow) -> None:
        flow.statuses.append(status(new_id(), "done"))

    def created_archived(flow: Flow) -> None:
        flow.statuses.append(status(new_id(), "todo", archived=True))

    def default_archived(flow: Flow) -> None:
        flow.statuses[0] = status(flow.todo, "todo", category_default=True, archived=True)

    def move_to_without_archive(flow: Flow) -> None:
        flow.statuses.append(status(new_id(), "todo", move_to=flow.todo))

    def target_unknown(flow: Flow) -> None:
        flow.transitions.append(move(edge, flow.todo, new_id()))

    def source_unknown(flow: Flow) -> None:
        flow.transitions.append(move(edge, new_id(), flow.todo))

    def loop(flow: Flow) -> None:
        flow.transitions.append(move(edge, flow.todo, flow.todo))

    def transition_twice(flow: Flow) -> None:
        flow.transitions += [move(edge, flow.todo, flow.doing), move(edge, flow.doing, flow.done)]

    def conditions_twice(flow: Flow) -> None:
        flow.transitions.append(move(edge, None, flow.done, "assignee_required", "assignee_required"))

    def created_archived_transition(flow: Flow) -> None:
        flow.transitions.append(move(edge, None, flow.done, archived=True))

    del extra
    return [
        ("two defaults of a category", two_defaults, ["/statuses"]),
        ("a category without a default", no_default, ["/statuses"]),
        ("a status twice", twice, ["/statuses"]),
        ("a status ID that is no UUIDv7", uuid4, ["/statuses"]),
        ("an unknown category", category, ["/statuses/3/category"]),
        ("a status created archived", created_archived, ["/statuses/3/archived"]),
        ("a default status archived", default_archived, ["/statuses/0/archived"]),
        ("move_to without an archive", move_to_without_archive, ["/statuses/3/move_to"]),
        ("a transition to no status", target_unknown, ["/transitions/0/to_status_id"]),
        ("a transition from no status", source_unknown, ["/transitions/0/from_status_id"]),
        ("a transition to its own status", loop, ["/transitions/0/to_status_id"]),
        ("a transition twice", transition_twice, ["/transitions"]),
        ("a condition twice", conditions_twice, ["/transitions/0/conditions"]),
        ("a transition created archived", created_archived_transition, ["/transitions/0/archived"]),
    ]


@pytest.mark.parametrize(
    ("change", "pointers"), [case[1:] for case in _bad_bodies()], ids=[c[0] for c in _bad_bodies()]
)
def test_a_workflow_out_of_form_is_refused(desk: Desk, change: Any, pointers: list[str]) -> None:
    flow = Flow(desk)
    change(flow)
    assert refusal(flow.put(**OFF_CONTRACT)) == (400, "request_invalid", {"pointers": pointers})
    assert desk.rows("SELECT count(*) FROM hub.workflow")[0][0] == 0


def test_the_form_of_the_request_is_checked(desk: Desk) -> None:
    flow = Flow(desk)
    path = f"/v1/orgs/{desk.org}/workflows/{flow.id}"
    for body in (
        {**flow.body(), "statuses": flow.statuses[:2]},
        {**flow.body(), "expected_version": -1},
        {**flow.body(), "expected_version": True},
        {**flow.body(), "name": "Support"},
        {**flow.body(), "statuses": [{**flow.statuses[0], "status_id": "x"}, *flow.statuses[1:]]},
        {**flow.body(), "statuses": [{**flow.statuses[0], "move_to": "x"}, *flow.statuses[1:]]},
        {**flow.body(), "transitions": [move("x", None, flow.done)]},
        {**flow.body(), "transitions": [move(new_id(), "x", flow.done)]},
        {**flow.body(), "transitions": [move(new_id(), None, "x")]},
        {**flow.body(), "transitions": [move(new_id(), None, flow.done, "blockers_done")]},
        {**flow.body(), "transitions": [move(new_id(), None, flow.done, *(["assignee_required"] * 9))]},
    ):
        response = _admin(desk).put(path, json=body, **OFF_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), body
    # the path's ID is a client-chosen UUIDv7
    other = "7a0e0f0c-4b8f-4f0e-9d0a-3c2b1a0f9e8d"
    assert _admin(desk).put(f"/v1/orgs/{desk.org}/workflows/{other}", json=flow.body()).status_code == 404
    assert desk.rows("SELECT count(*) FROM hub.workflow")[0][0] == 0


def test_a_workflow_is_edited_whole_and_by_version(desk: Desk) -> None:
    review, edge = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(edge, flow.todo, review)]
    flow.saved()
    # another change came first: the stored version is named and nothing changes
    stale = Flow(desk, id=flow.id, todo=flow.todo, doing=flow.doing, done=flow.done)
    assert refusal(stale.put()) == (409, "version_conflict", {"expected": 1})
    flow.version = 7
    assert refusal(flow.put()) == (409, "version_conflict", {"expected": 1})
    flow.version = 1
    # a new order and a new status: positions follow the list, the version rises, unchanged rows keep no history
    waiting = new_id()
    flow.statuses = [flow.statuses[3], *flow.statuses[:3], status(waiting, "todo")]
    flow.transitions[0]["conditions"] = ["assignee_required"]
    before = _history(desk, "workflow_status")
    flow.saved()
    found = flow.read()
    assert (found["version"], [row["status_id"] for row in found["statuses"]]) == (
        2,
        [review, flow.todo, flow.doing, flow.done, waiting],
    )
    assert found["transitions"][0]["conditions"] == ["assignee_required"]
    assert _history(desk, "workflow_status") == before + 4
    flow.saved()
    assert _history(desk, "workflow_status") == before + 4
    assert audited(desk, "workflow.put")[-1][3] == {"version": 3, "statuses": 5, "transitions": 1, "created": False}
    # set once: the category and the default flag of a status, the two ends of a transition
    for change, pointers in (
        (lambda: flow.statuses.__setitem__(0, status(review, "todo")), ["/statuses/0/category"]),
        (
            lambda: flow.statuses.__setitem__(0, status(review, "inProgress", category_default=True)),
            ["/statuses/0/category_default"],
        ),
        (lambda: flow.statuses.__setitem__(1, status(flow.todo, "todo")), ["/statuses/1/category_default"]),
        (
            # a stored default status is never archived either
            lambda: flow.statuses.__setitem__(1, status(flow.todo, "todo", category_default=True, archived=True)),
            ["/statuses/1/archived"],
        ),
        (
            lambda: flow.statuses.append(status(new_id(), "todo", category_default=True)),
            ["/statuses/5/category_default"],
        ),
        (
            lambda: flow.transitions.__setitem__(0, move(edge, flow.doing, review)),
            ["/transitions/0/from_status_id", "/transitions/0/to_status_id"],
        ),
        (lambda: flow.statuses.__delitem__(-1), ["/statuses"]),
        (lambda: flow.transitions.__delitem__(-1), ["/transitions"]),
    ):
        kept = ([dict(row) for row in flow.statuses], [dict(row) for row in flow.transitions])
        cast(Callable[[], object], change)()
        assert refusal(flow.put(**OFF_CONTRACT)) == (400, "request_invalid", {"pointers": pointers})
        flow.statuses, flow.transitions = kept
    assert flow.read()["version"] == 3


def test_two_live_transitions_of_one_pair_are_refused(desk: Desk) -> None:
    flow = Flow(desk)
    first, second = new_id(), new_id()
    flow.transitions = [move(first, flow.todo, flow.doing), move(second, flow.todo, flow.doing)]
    assert refusal(flow.put()) == (409, "conflict", {"reason": "exists"})
    # one from the status and one from every status are two pairs
    flow.transitions[1] = move(second, None, flow.doing)
    flow.saved()
    # an archived one beside a live one is no second live one; taking its archive back is
    flow.transitions[0]["archived"] = True
    third = new_id()
    flow.transitions.append(move(third, flow.todo, flow.doing))
    flow.saved()
    flow.transitions[0]["archived"] = False
    assert refusal(flow.put()) == (409, "conflict", {"reason": "exists"})
    assert [row["archived_at"] is None for row in flow.read()["transitions"]] == [False, True, True]


def test_a_status_that_goes_hands_its_tasks_over(desk: Desk, published: MemoryPublisher) -> None:
    review, waiting, parked = new_id(), new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress"), status(waiting, "inProgress"), status(parked, "todo")])
    into, out, across = new_id(), new_id(), new_id()
    flow.transitions = [move(into, None, review), move(out, review, flow.done), move(across, None, waiting)]
    flow.saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    first, second, third = capture(desk), capture(desk), capture(desk)
    for task in (first, second):
        assert fields(desk, task, {"topic_id": subject, "status_id": review}).status_code == 200
    assert fields(desk, third, {"topic_id": subject, "status_id": waiting}).status_code == 200
    published.clear()
    moved_before = len(audited(desk, "task.fields"))
    # `move_to` of another category, of the status itself, of an archived one and without an archive is refused
    for target in (parked, review, new_id()):
        flow.statuses[3] = status(review, "inProgress", archived=True, move_to=target)
        assert refusal(flow.put()) == (400, "request_invalid", {"pointers": ["/statuses/3/move_to"]})
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=waiting)
    answer = flow.put()
    assert answer.status_code == 200, answer.text
    # the answer names no task and no number of tasks; the job moves them (inventory V-PR2190-b)
    assert set(answer.json()) == {"workflow"}
    assert [stored(desk, task)[1] for task in (first, second)] == [review, review]
    _moved(desk)
    assert [stored(desk, task) for task in (first, second, third)] == [("inProgress", waiting, None)] * 3
    rows = audited(desk, "task.fields")[moved_before:]
    assert sorted(row[2] for row in rows) == sorted([first, second])
    assert {(row[0], row[1]) for row in rows} == {("user", desk.scene.admin.id)}
    assert {tuple(sorted(row[3].items())) for row in rows} == {
        (("cause", "status_archived"), ("from_status_id", review), ("status_id", waiting))
    }
    assert sorted(frame["task_id"] for frame in frames(published, "task")) == sorted([first, second])
    assert {frame["status_id"] for frame in frames(published, "task")} == {waiting}
    # the live transitions from and to the status went with it; the others stay
    found = flow.read()
    assert [row["archived_at"] is None for row in found["transitions"]] == [False, False, True]
    assert (found["live_statuses"], found["live_transitions"]) == (5, 1)
    # without `move_to` the default status of the category takes over: the row holds no own status
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.statuses[4] = status(waiting, "inProgress", archived=True)
    flow.transitions = [
        move(into, None, review, archived=True),
        move(out, review, flow.done, archived=True),
        move(across, None, waiting),
    ]
    flow.saved()
    _moved(desk)
    assert [stored(desk, task) for task in (first, second, third)] == [("inProgress", None, None)] * 3
    assert audited(desk, "task.fields")[-1][3] == {
        "status_id": None,
        "from_status_id": waiting,
        "cause": "status_archived",
    }
    assert [row["archived_at"] is None for row in flow.read()["transitions"]] == [False, False, False]
    # every overwritten status of a task is kept
    assert _history(desk, "task") >= 5


def test_an_archived_status_comes_back_but_nothing_leads_to_an_archived_one(desk: Desk) -> None:
    review, edge = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(edge, None, review)]
    flow.saved()
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.saved()
    assert flow.read()["transitions"][0]["archived_at"] is not None
    # the transition does not come back while its status is archived, and no new one leads there
    flow.transitions[0]["archived"] = False
    assert refusal(flow.put()) == (400, "request_invalid", {"pointers": ["/transitions/0/archived"]})
    flow.transitions = [move(edge, None, review, archived=True), move(new_id(), flow.todo, review)]
    assert refusal(flow.put()) == (400, "request_invalid", {"pointers": ["/transitions/1/archived"]})
    # an archived status has no tasks to hand over a second time: its stored successor (here the default status of
    # its category) is taken back as it was read, another one is refused
    flow.transitions = [move(edge, None, review, archived=True)]
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=flow.doing)
    assert flow.put().status_code == 200
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=flow.todo)
    assert refusal(flow.put()) == (400, "request_invalid", {"pointers": ["/statuses/3/move_to"]})
    # the status first, then its transition
    flow.statuses[3] = status(review, "inProgress")
    flow.saved()
    flow.transitions[0]["archived"] = False
    flow.saved()
    found = flow.read()
    assert (found["statuses"][3]["archived_at"], found["transitions"][0]["archived_at"]) == (None, None)


def test_the_bounds_of_a_workflow(desk: Desk) -> None:
    flow = Flow(desk, statuses=[status(new_id(), "todo") for _ in range(store.LIVE_STATUSES - 2)])
    assert refusal(flow.put()) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "workflow", "limit": 30, "used": 31}, "pointers": ["/statuses"]},
    )
    flow.statuses.pop()
    ids = [row["status_id"] for row in flow.statuses]
    pairs = [(source, target) for source in ids for target in ids if source != target][: store.LIVE_TRANSITIONS + 1]
    flow.transitions = [move(new_id(), source, target) for source, target in pairs]
    assert refusal(flow.put()) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "workflow", "limit": 200, "used": 201}, "pointers": ["/transitions"]},
    )
    flow.transitions.pop()
    flow.saved()
    found = flow.read()
    assert (found["live_statuses"], found["live_transitions"]) == (30, 200)
    # an archived object leaves room for a live one; the stored objects are the bound of the request's lists
    flow.transitions[0]["archived"] = True
    flow.transitions.append(move(new_id(), *pairs[-1]))
    flow.saved()
    assert flow.read()["live_transitions"] == 200
    many = {**flow.body(), "statuses": [*flow.statuses, *(status(new_id(), "todo") for _ in range(71))]}
    path = f"/v1/orgs/{desk.org}/workflows/{flow.id}"
    assert refusal(_admin(desk).put(path, json=many, **OFF_CONTRACT))[:2] == (400, "request_invalid")


def _stored_workflows(desk: Desk, live: int, archived: int) -> None:
    now = desk.hub.clock()
    for index in range(live + archived):
        desk.execute(
            "INSERT INTO hub.workflow (id, org_id, created_by, created_at, archived_at, archived_by)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            new_id(),
            desk.org,
            desk.scene.admin.id,
            now,
            now if index >= live else None,
            desk.scene.admin.id if index >= live else None,
        )


def test_the_bounds_of_the_workflows_of_an_organization(desk: Desk) -> None:
    flow = Flow(desk).saved()
    _stored_workflows(desk, store.LIVE_WORKFLOWS - 1, 0)
    assert refusal(Flow(desk).put()) == (413, "quota_exceeded", {"quota": {"scope": "org", "limit": 50, "used": 50}})
    path = f"/v1/orgs/{desk.org}/workflows/{flow.id}"
    assert _admin(desk).post(f"{path}/archive", json={}).status_code == 200
    other = Flow(desk).saved()
    # the archive of a workflow is not taken back beyond the live bound
    assert refusal(_admin(desk).post(f"{path}/unarchive", json={})) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "org", "limit": 50, "used": 50}},
    )
    listed = _admin(desk).get(f"/v1/orgs/{desk.org}/workflows").json()["workflows"]
    assert (len(listed), listed[0]["workflow_id"]) == (50, other.id)
    with_archived = _admin(desk).get(f"/v1/orgs/{desk.org}/workflows?archived=true").json()["workflows"]
    assert len(with_archived) == 51
    # stored workflows are bounded as well, archived ones included
    desk.execute("UPDATE hub.workflow SET archived_at = created_at, archived_by = created_by WHERE id <> %s", other.id)
    _stored_workflows(desk, 0, store.STORED_WORKFLOWS - 51)
    assert refusal(Flow(desk).put()) == (413, "quota_exceeded", {"quota": {"scope": "org", "limit": 200, "used": 200}})


def test_a_workflow_is_archived_only_while_no_topic_uses_it(desk: Desk) -> None:
    flow = Flow(desk).saved()
    subject = topic(desk)
    path = f"/v1/orgs/{desk.org}/workflows/{flow.id}"
    assert assign(desk, subject, flow.id).status_code == 200
    assert refusal(_admin(desk).post(f"{path}/archive", json={})) == (409, "conflict", {"reason": "in_use"})
    assert assign(desk, subject, None).status_code == 200
    archived = _admin(desk).post(f"{path}/archive", json={})
    assert archived.status_code == 200, archived.text
    assert (archived.json()["workflow"]["version"], archived.json()["workflow"]["archived_at"] is None) == (2, False)
    ((by,),) = desk.rows("SELECT archived_by FROM hub.workflow WHERE id = %s", flow.id)
    assert str(by) == desk.scene.admin.id
    # again changes nothing; an archived workflow is neither edited nor given to a topic, nor listed among the live
    assert _admin(desk).post(f"{path}/archive", json={}).json()["workflow"]["version"] == 2
    flow.version = 2
    assert refusal(flow.put()) == (409, "conflict", {"reason": "archived"})
    assert refusal(assign(desk, subject, flow.id)) == (400, "request_invalid", {"pointers": ["/workflow_id"]})
    assert _admin(desk).get(f"/v1/orgs/{desk.org}/workflows").json() == {"workflows": []}
    restored = _admin(desk).post(f"{path}/unarchive", json={})
    assert (restored.json()["workflow"]["version"], restored.json()["workflow"]["archived_at"]) == (3, None)
    assert _admin(desk).post(f"{path}/unarchive", json={}).json()["workflow"]["version"] == 3
    assert [row[3] for row in audited(desk, "workflow.archive")] == [{"version": 2}]
    assert [row[3] for row in audited(desk, "workflow.unarchive")] == [{"version": 3}]
    assert _admin(desk).post(f"/v1/orgs/{desk.org}/workflows/{new_id()}/archive", json={}).status_code == 404


# ---------------------------------------------------------------------------------------------------- resolutions


def test_the_resolutions_in_pages_with_their_total(desk: Desk) -> None:
    path, reader = f"/v1/orgs/{desk.org}/resolutions", desk.scene.reader.browser
    assert reader.get(path).json() == {"resolutions": [], "total": 0}
    last, *tied = resolution(desk, 5), resolution(desk, 1), resolution(desk, 1)
    order = [*sorted(tied), last]  # the ID decides between two at one position

    def ids(**params: str) -> tuple[list[str], int]:
        body = reader.get(path, params=params).json()
        return [row["resolution_id"] for row in body["resolutions"]], body["total"]

    assert ids() == (order, 3)
    assert ids(limit="1") == (order[:1], 3)
    assert ids(limit="2", after=order[0]) == (order[1:], 3)
    assert ids(after=order[2]) == ([], 3)
    assert _admin(desk).post(f"{path}/{last}/archive", json={}).status_code == 200
    assert ids(limit="1") == (order[:1], 2)
    assert ids(limit="1", after=order[1], archived="true") == ([last], 3)
    # a resolution the list does not hold: an unknown one, an archived one without `archived`, no ID
    for after in (new_id(), last):
        refused = reader.get(path, params={"after": after})
        assert refusal(refused) == (400, "request_invalid", {"pointers": ["/after"]})
    for after in ("x", ""):
        refused = reader.get(path, params={"after": after}, **OFF_CONTRACT)
        assert refusal(refused) == (400, "request_invalid", {"pointers": ["/after"]}), after
    for limit in ("0", "101", "x", "", LONG):
        refused = reader.get(path, params={"limit": limit}, **OFF_CONTRACT)
        assert refusal(refused)[:2] == (400, "request_invalid"), limit[:12]


def test_every_topic_of_an_organization(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`all=true`: the topics without an own workflow as well, each once however often it was renamed."""
    path, reader = f"/v1/orgs/{desk.org}/topics/work", desk.scene.reader.browser
    assert reader.get(path, params={"all": "true"}).json() == {"topics": [], "total": 0}
    flow = Flow(desk).saved()
    first, second, third = topic(desk), topic(desk), topic(desk)
    assert assign(desk, second, flow.id).status_code == 200
    writer = desk.scene.writer
    renamed = desk.scene.post(writer, desk.scene.org_event(writer, "topic.profile", ref=first))
    assert renamed.status_code == 200, renamed.text
    rows = [
        {"topic_id": found, "workflow_id": flow.id if found == second else None}
        for found in sorted((first, second, third), reverse=True)
    ]
    assert reader.get(path, params={"all": "true"}).json() == {"topics": rows, "total": 3}
    assert reader.get(path, params={"all": "true", "limit": "2"}).json() == {"topics": rows[:2], "total": 3}
    after = {"all": "true", "limit": "2", "before": rows[1]["topic_id"]}
    assert reader.get(path, params=after).json() == {"topics": rows[2:], "total": 3}
    beyond = {"all": "true", "before": rows[2]["topic_id"]}
    assert reader.get(path, params=beyond).json() == {"topics": [], "total": 3}
    assert reader.get(path).json()["total"] == 1  # without it only the topics with an own workflow
    for limit in ("0", "201", "x", "", LONG):
        refused = reader.get(path, params={"all": "true", "limit": limit}, **OFF_CONTRACT)
        assert refusal(refused)[:2] == (400, "request_invalid"), limit[:12]
    # the count ends at its bound, the pages go on
    with monkeypatch.context() as bounded:
        bounded.setattr(store, "TOPICS_TOTAL_MAX", 2)
        assert reader.get(path, params=after).json() == {"topics": rows[2:], "total": 2}
    beside = reader.get(path, params={"all": "true", "workflow": flow.id})
    assert refusal(beside) == (400, "request_invalid", {"pointers": ["/all"]})
    assert reader.get(f"{path}?all=false", **OFF_CONTRACT).status_code == 400
    # the topics of another organization are none of this one
    theirs = desk.scene.world.public_org()
    other = theirs.founder.browser.get(f"/v1/orgs/{theirs.id}/topics/work", params={"all": "true"})
    assert other.json() == {"topics": [], "total": 0}


def test_the_resolutions_of_an_organization(desk: Desk) -> None:
    org = desk.org
    wont, duplicate = resolution(desk, 2), resolution(desk, 1)
    listed = desk.scene.reader.browser.get(f"/v1/orgs/{org}/resolutions")
    assert listed.status_code == 200, listed.text
    assert [(row["resolution_id"], row["position"]) for row in listed.json()["resolutions"]] == [
        (duplicate, 1),
        (wont, 2),
    ]
    assert listed.json()["resolutions"][0]["created_by"] == desk.scene.admin.id
    # the stored position again changes nothing; a new one moves it
    resolution(desk, 2, wont)
    assert len(audited(desk, "resolution.put")) == 2
    resolution(desk, 0, wont)
    assert audited(desk, "resolution.put")[-1] == (
        "user",
        desk.scene.admin.id,
        wont,
        {"position": 0, "created": False},
    )
    path = f"/v1/orgs/{org}/resolutions/{wont}"
    archived = _admin(desk).post(f"{path}/archive", json={})
    assert archived.status_code == 200
    assert archived.json()["resolution"]["archived_at"] is not None
    assert _admin(desk).post(f"{path}/archive", json={}).json() == archived.json()
    assert [row["resolution_id"] for row in _admin(desk).get(f"/v1/orgs/{org}/resolutions").json()["resolutions"]] == [
        duplicate
    ]
    both = _admin(desk).get(f"/v1/orgs/{org}/resolutions?archived=true").json()["resolutions"]
    assert [row["resolution_id"] for row in both] == [wont, duplicate]
    restored = _admin(desk).post(f"{path}/unarchive", json={})
    assert restored.json()["resolution"]["archived_at"] is None
    assert _admin(desk).post(f"{path}/unarchive", json={}).json() == restored.json()
    assert (len(audited(desk, "resolution.archive")), len(audited(desk, "resolution.unarchive"))) == (1, 1)
    # refusals: the form, an ID that is no UUIDv7, an unknown one, one of another organization
    for body in ({}, {"position": -1}, {"position": "1"}, {"position": 10000}, {"position": 1, "name": "x"}):
        assert _admin(desk).put(path, json=body, **OFF_CONTRACT).status_code == 400
    uuid4 = "7a0e0f0c-4b8f-4f0e-9d0a-3c2b1a0f9e8d"
    assert _admin(desk).put(f"/v1/orgs/{org}/resolutions/{uuid4}", json={"position": 0}).status_code == 404
    assert _admin(desk).post(f"/v1/orgs/{org}/resolutions/{new_id()}/archive", json={}).status_code == 404
    assert _admin(desk).get(f"/v1/orgs/{org}/resolutions?archived=1", **OFF_CONTRACT).status_code == 400
    other = desk.scene.world.public_org()
    theirs = other.founder.browser
    assert refusal(theirs.put(f"/v1/orgs/{other.id}/resolutions/{wont}", json={"position": 0}))[:2] == (
        409,
        "id_conflict",
    )
    assert theirs.post(f"/v1/orgs/{other.id}/resolutions/{wont}/archive", json={}).status_code == 404


def test_the_bounds_of_the_resolutions(desk: Desk) -> None:
    found = [resolution(desk, index) for index in range(store.LIVE_RESOLUTIONS)]
    path = f"/v1/orgs/{desk.org}/resolutions"
    full = {"quota": {"scope": "org", "limit": 20, "used": 20}}
    assert refusal(_admin(desk).put(f"{path}/{new_id()}", json={"position": 0})) == (413, "quota_exceeded", full)
    # a stored one is still moved at the bound; an archived one leaves room and does not come back beyond the bound
    resolution(desk, 5, found[0])
    assert _admin(desk).post(f"{path}/{found[0]}/archive", json={}).status_code == 200
    resolution(desk, 0)
    assert refusal(_admin(desk).post(f"{path}/{found[0]}/unarchive", json={})) == (413, "quota_exceeded", full)
    now = desk.hub.clock()
    for _ in range(store.STORED_RESOLUTIONS - 21):
        desk.execute(
            "INSERT INTO hub.resolution (id, org_id, position, created_by, created_at, archived_at)"
            " VALUES (%s, %s, 0, %s, %s, %s)",
            new_id(),
            desk.org,
            desk.scene.admin.id,
            now,
            now,
        )
    desk.execute("UPDATE hub.resolution SET archived_at = created_at WHERE id = %s", found[1])
    assert refusal(_admin(desk).put(f"{path}/{new_id()}", json={"position": 0})) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "org", "limit": 100, "used": 100}},
    )
    assert len(_admin(desk).get(f"{path}?archived=true").json()["resolutions"]) == 100


# ------------------------------------------------------------------------------------------- the workflow of a topic


def test_what_the_hub_holds_about_a_topic(desk: Desk) -> None:
    flow, other = Flow(desk).saved(), Flow(desk).saved()
    first, second, third = topic(desk), topic(desk), topic(desk)
    reader, org = desk.scene.reader.browser, desk.org
    assert reader.get(f"/v1/orgs/{org}/topics/{first}/work").json() == {
        # keys: ADR-906 section 2 (WM-03); move_state: inventory V-PR2190-b
        "topic": {"topic_id": first, "workflow_id": None, "keys": None, "move_state": None}
    }
    assert reader.get(f"/v1/orgs/{org}/topics/{new_id()}/work").status_code == 404
    assert refusal(assign(desk, new_id(), flow.id))[:2] == (404, "not_found")
    for subject, workflow in ((first, flow.id), (second, flow.id), (third, other.id)):
        answer = assign(desk, subject, workflow)
        assert answer.json() == {"topic": {"topic_id": subject, "workflow_id": workflow}}
    assert reader.get(f"/v1/orgs/{org}/topics/{first}/work").json()["topic"]["workflow_id"] == flow.id
    assert audited(desk, "topic.workflow")[0] == (
        "user",
        desk.scene.admin.id,
        first,
        {"workflow_id": flow.id, "from_workflow_id": None},
    )
    # the same workflow again changes nothing
    assert assign(desk, first, flow.id).status_code == 200
    assert len(audited(desk, "topic.workflow")) == 3
    listed = reader.get(f"/v1/orgs/{org}/topics/work").json()
    assert ([row["topic_id"] for row in listed["topics"]], listed["total"]) == ([third, second, first], 3)
    page = reader.get(f"/v1/orgs/{org}/topics/work?workflow={flow.id}&limit=1").json()
    assert page == {"topics": [{"topic_id": second, "workflow_id": flow.id}], "total": 2}
    after = reader.get(f"/v1/orgs/{org}/topics/work?workflow={flow.id}&limit=1&before={second}").json()
    assert after == {"topics": [{"topic_id": first, "workflow_id": flow.id}], "total": 2}
    assert reader.get(f"/v1/orgs/{org}/topics/work?before={first}").json() == {"topics": [], "total": 3}
    assert flow.read()["topics"] == 2
    # a topic back on the built-in default workflow keeps its row and leaves the list
    assert assign(desk, second, None).json() == {"topic": {"topic_id": second, "workflow_id": None}}
    assert reader.get(f"/v1/orgs/{org}/topics/work").json()["total"] == 2
    assert audited(desk, "topic.workflow")[-1][3] == {"workflow_id": None, "from_workflow_id": flow.id}
    for query in ("workflow=x", "before=x", "limit=0", "limit=201", "limit=x"):
        assert reader.get(f"/v1/orgs/{org}/topics/work?{query}", **OFF_CONTRACT).status_code == 400, query
    # a workflow of another organization, an unknown one and a malformed one are no workflow of the request
    theirs = desk.scene.world.public_org()
    foreign = Flow(desk).body()
    foreign_id = new_id()
    assert theirs.founder.browser.put(f"/v1/orgs/{theirs.id}/workflows/{foreign_id}", json=foreign).status_code == 200
    for workflow in (foreign_id, new_id()):
        assert refusal(assign(desk, first, workflow)) == (400, "request_invalid", {"pointers": ["/workflow_id"]})
    assert refusal(assign(desk, first, "x", **OFF_CONTRACT)) == (400, "request_invalid", {"pointers": ["/workflow_id"]})
    assert refusal(assign(desk, first, None, {"x": new_id()}, **OFF_CONTRACT))[:2] == (400, "request_invalid")


def test_a_topic_given_another_workflow_hands_its_tasks_over(desk: Desk, published: MemoryPublisher) -> None:
    review, waiting, parked = new_id(), new_id(), new_id()
    old = Flow(desk, statuses=[status(review, "inProgress"), status(waiting, "inProgress"), status(parked, "todo")])
    old.transitions = [move(new_id(), None, target) for target in (review, waiting, parked)]
    old.saved()
    check, hold, gone = new_id(), new_id(), new_id()
    new = Flow(desk, statuses=[status(check, "inProgress"), status(hold, "todo"), status(gone, "inProgress")])
    new.saved()
    new.statuses[5] = status(gone, "inProgress", archived=True)
    new.saved()
    subject, elsewhere = topic(desk), topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    assert assign(desk, elsewhere, old.id).status_code == 200
    tasks = [capture(desk) for _ in range(5)]
    for task, target in zip(tasks, (review, waiting, parked, None, review), strict=True):
        body = {"topic_id": elsewhere if task == tasks[4] else subject}
        assert fields(desk, task, {**body, **({"status_id": target} if target else {})}).status_code == 200
    # a mapping leads from a status of the old workflow to a live status of the same category of the new one
    for mapping in ({review: hold}, {check: check}, {review: gone}, {review: new_id()}, {old.todo: parked}):
        assert refusal(assign(desk, subject, new.id, mapping)) == (400, "request_invalid", {"pointers": ["/mapping"]})
    assert refusal(assign(desk, subject, None, {review: old.doing})) == (
        400,
        "request_invalid",
        {"pointers": ["/mapping"]},
    )
    published.clear()
    written = len(audited(desk, "task.fields"))
    answer = assign(desk, subject, new.id, {review: check, parked: new.todo})
    assert answer.json() == {"topic": {"topic_id": subject, "workflow_id": new.id}}
    # the job moves the tasks (inventory V-PR2190-b); mapped to an own status, mapped to a default status (stored as
    # none), not mapped (the default), untouched
    assert stored(desk, tasks[0])[1] == review
    _moved(desk)
    assert [stored(desk, task) for task in tasks] == [
        ("inProgress", check, None),
        ("inProgress", None, None),
        ("todo", None, None),
        ("todo", None, None),
        ("inProgress", review, None),
    ]
    rows = {row[2]: row[3] for row in audited(desk, "task.fields")[written:]}
    assert rows == {
        tasks[0]: {"status_id": check, "from_status_id": review, "cause": "workflow_change"},
        tasks[1]: {"status_id": None, "from_status_id": waiting, "cause": "workflow_change"},
        tasks[2]: {"status_id": None, "from_status_id": parked, "cause": "workflow_change"},
    }
    assert sorted(frame["task_id"] for frame in frames(published, "task")) == sorted(tasks[:3])
    # back to the built-in default workflow: every own status goes, the categories stay
    assert assign(desk, subject, None).status_code == 200
    _moved(desk)
    assert stored(desk, tasks[0]) == ("inProgress", None, None)
    assert audited(desk, "task.fields")[-1][3] == {
        "status_id": None,
        "from_status_id": check,
        "cause": "workflow_change",
    }
