"""U-HUB-merging (ADR-1905): a platform session's `github.merge` is the hub's merge request of the person it acts for,
end to end through the registration (`POST /v1/device/operations`, check H3d), the merge request (ADR-1660) and the
hub's one executor - on a real PostgreSQL, with the fake assessor and writer of the merge suites and no GitHub.

The incident of 2026-12-21: DFXswiss/agent#1893 stayed a draft with two clean reviews, signed commits and green light
checks, because the rules said that a person takes a finished draft out of draft and that a session never initiates a
merge; the hub refused every `github.merge` of a session with `rights_denied` (check H3d of ADR-1433). The owner removed
that rule. These tests replay a finished pull request of the shape of #1893 - same repository, into `develop`, no
auto-merge class and no merge order - and show that the session's request now reaches the hub's executor, which merges
exactly the pinned head once every condition holds, while every control that has nothing to do with the requester being
an agent still refuses: the person's grant, the release route, the freeze, a moved head, a pull request the hub does
not keep for the workgroup, the executor's assessment (draft, checks, protected path, change request), and an older
runner that would merge on the device itself."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.coordinator import noted
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.merging import policy, requests
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    ask,
    grant,
    pull,
    repo_id,
    requests_path,
    session_client,
    set_pull,
    switch_on,
)
from tests.platform.hub.merging.test_executor import automatic, run, state
from tests.platform.hub.operations.support import Ops

FINISHED = 1893
"""The number of the incident's pull request; the scene's hub keeps it as `dfxswiss/agent` into `develop`."""
RELEASE = {"base_release": False, "head_release": False}


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def link_tag(number: int) -> str:
    """A link tag of pull request `number` (the device computes it under the workgroup's key; the hub never can)."""
    return b64u_encode(hashlib.sha256(f"pull-{number}".encode()).digest())


def target(number: int = FINISHED, head: str = HEAD, repo: str = "DFXswiss/agent") -> dict[str, Any]:
    return {"repo": repo, "number": number, "head_sha": head, "pull": {"epoch": 1, "tag": link_tag(number)}}


def task_of(ops: Ops, session: str) -> str:
    return str(ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0])


def opt_out(checkpoints: Checkpoints, ops: Ops, session: str, number: int, setting: str = "off") -> None:
    """A person sets the link of pull request `number` of the session's task to `setting` (`hub.pr_link_auto_merge`)."""
    desk, task = ops.desk, task_of(ops, session)
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, now())"
        " ON CONFLICT DO NOTHING",
        desk.wg,
        link_tag(number),
        task,
        session,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, %s, '{}'::jsonb, %s, now()) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET setting ="
        " EXCLUDED.setting",
        desk.wg,
        link_tag(number),
        setting,
        checkpoints.scene.writer.id,
    )


def merge(ops: Ops, session: str, **fields: Any) -> tuple[str, dict[str, Any]]:
    """The session's `github.merge` as a current runner registers it; its operation ID and the hub's answer."""
    fields.setdefault("merge_release", RELEASE)
    fields.setdefault("merge_target", target())
    body = ops.request(session, "github.merge", **fields)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


def finished(checkpoints: Checkpoints, ops: Ops, number: int = FINISHED, **extra: Any) -> str:
    """A finished pull request linked to the task of a working session of the writer, the task owner; the session."""
    task, session = ops.session()
    pull(checkpoints, number, task=task, **extra)
    return session


def test_the_incident_a_session_asks_and_the_hub_merges_exactly_the_head(checkpoints: Checkpoints, ops: Ops) -> None:
    """Red on the old state (`denied`, `rights_denied`): the session's merge is accepted as the hub's merge request of
    the task owner under the owner's grant, pinned to the head; the executor writes once at that head (GitHub's
    expected head), the request ends `merged` with the merge commit, and a repeated pass writes nothing again. No auto
    merge class, no merge order and no person's click were needed - only the person's standing grant."""
    writer = checkpoints.scene.writer
    session = finished(checkpoints, ops)
    status, made = grant(checkpoints, writer.id)
    assert status == 200, made
    engine, written = Engine(), Writer()
    policy.configure(assessor=engine)
    operation, answer = merge(ops, session)
    assert answer["state"] == "accepted", answer
    request = answer["merge_request"]["merge_request"]
    assert (request["repo"], request["number"], request["base"], request["head_sha"]) == (
        "dfxswiss/agent",
        FINISHED,
        "develop",
        HEAD,
    )
    assert (request["actor_kind"], request["actor_id"], request["origin"], request["grant_id"]) == (
        "user",
        writer.id,
        "api",
        made["id"],
    )
    assert (request["state"], request["idempotency_key"]) == ("queued", operation)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert run(checkpoints, engine, written) == 1
    assert state(checkpoints, request["id"]) == ("merged", None, 0, "c" * 40)
    assert written.calls == [(request["id"], HEAD, "squash")]
    assert engine.seen[0].head_sha == HEAD
    assert run(checkpoints, engine, written) == 0
    listed = error(writer.browser.get(requests_path(checkpoints)))[1]["requests"]
    assert [(item["id"], item["state"]) for item in listed] == [(request["id"], "merged")]


def test_the_hubs_request_that_gives_way_to_a_session_is_noted(
    checkpoints: Checkpoints, ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: nothing noted the end of the hub's request. A refusal puts that request back, so nobody looks it up:
    red before too, where the lookup would have noted an end another transaction made meanwhile."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    looked_up: list[str] = []
    real = requests.note_ended

    def note_ended(pool: Any, request: UUID) -> None:
        looked_up.append(str(request))
        real(pool, request)

    monkeypatch.setattr(requests, "note_ended", note_ended)
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    hubs = automatic(checkpoints, FINISHED, Engine())

    def refuse(_row: Any) -> dict[str, Any]:
        raise HubError("conflict", detail={"reason": "duplicate"})

    with monkeypatch.context() as patched:
        patched.setattr(requests, "view", refuse)  # after the hub's request ended, before the savepoint is kept
        _operation, answer = merge(ops, session)
    assert answer["merge_request"] == {"error": "merge_outdated", "reason": "duplicate"}
    assert state(checkpoints, hubs)[:2] == ("queued", None)
    assert looked_up == []
    assert notes.take()[0] == []
    _operation, answer = merge(ops, session)
    assert answer["merge_request"]["merge_request"]["state"] == "queued"
    assert state(checkpoints, hubs)[:2] == ("cancelled", "superseded")
    assert looked_up == [str(hubs)]
    assert notes.take()[0] == [(UUID(repo_id(checkpoints)), FINISHED)]


def test_a_repeated_registration_answers_the_same_request(checkpoints: Checkpoints, ops: Ops) -> None:
    """The runner registers again after a lost answer: the hub answers the answer it pinned, nothing is asked twice."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    body = ops.request(session, "github.merge", merge_release=RELEASE, merge_target=target())
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(1,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_operation") == [(1,)]


def test_a_repeated_refusal_never_asks_after_a_later_grant(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review of f3570ce: the repetition of a registration whose merge was refused `no_grant` answers the pinned
    refusal, also once a grant arrived meanwhile; it never queues a request. Red on f3570ce, which asked anew."""
    session = finished(checkpoints, ops)
    body = ops.request(session, "github.merge", merge_release=RELEASE, merge_target=target())
    first = ops.register(body).json()
    assert first == {"state": "accepted", "merge_request": {"error": "rights_denied", "reason": "no_grant"}}
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    pinned = ops.desk.rows(
        "SELECT actor_id::text, repo, number, head_sha FROM hub.merge_operation WHERE operation_id = %s",
        body["operation_id"],
    )
    assert pinned == [(checkpoints.scene.writer.id, "dfxswiss/agent", FINISHED, HEAD)]


@pytest.mark.parametrize(
    "changed",
    [
        {"head_sha": "d" * 40},
        {"number": FINISHED + 1},
        {"pull": {"epoch": 1, "tag": link_tag(7)}},
        None,  # the target left out
    ],
)
def test_a_repetition_with_another_target_is_no_repetition(
    checkpoints: Checkpoints, ops: Ops, changed: dict[str, Any] | None
) -> None:
    """The same operation registered again with other merge parameters is `409 id_conflict`, and nothing is asked."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    body = ops.request(session, "github.merge", merge_release=RELEASE, merge_target=target())
    assert ops.register(body).json()["state"] == "accepted"
    if changed is None:
        body.pop("merge_target")
    else:
        body["merge_target"] = {**target(), **changed}
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(1,)]


def test_only_the_session_s_own_task_and_never_an_opted_out_link(checkpoints: Checkpoints, ops: Ops) -> None:
    """A session asks only for its own task's pull request: another task's of the workgroup is `not_found`. The
    person's opt-outs hold: a link set `off` is `opt_out`, the workgroup's switch off is `switch_off`; nothing is
    queued for either, and `on` or `inherit` asks as before."""
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id)[0] == 200
    pull(checkpoints, 4800)  # linked to another task of the workgroup
    session = finished(checkpoints, ops)
    assert merge(ops, session, merge_target=target(number=4800))[1]["merge_request"] == {"error": "not_found"}
    opt_out(checkpoints, ops, session, FINISHED)
    refused = {"error": "rights_denied", "reason": "opt_out"}
    assert merge(ops, session)[1]["merge_request"] == refused
    opt_out(checkpoints, ops, session, FINISHED, "inherit")
    switch_on(checkpoints, enabled=False)
    assert merge(ops, session)[1]["merge_request"] == {"error": "rights_denied", "reason": "switch_off"}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    switch_on(checkpoints)
    assert "merge_request" in merge(ops, session)[1]["merge_request"]


def involve(ops: Ops, task: str, session: str, number: int, role: str) -> None:
    """The row a device writes for the session's task when it touches pull request `number` with an operation of
    `role` (`hub.core_pull_task`, source `operation`)."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT %s, r.org_id, r.id, %s, %s, %s, %s, %s, 'operation', now() FROM hub.core_repo r"
        " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
        uuid7(),
        number,
        task,
        session,
        uuid7(),
        role,
        ops.desk.org,
    )


def test_a_read_or_a_comment_never_makes_another_task_s_pull_request_its_own(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """Review 2 of 1dc41ba: a session that only read, commented on, reviewed, updated or merged another task's pull
    request has a `core_pull_task` row of its task for it, but no such row makes the pull request its own: each alone
    answers `not_found` and queues nothing. A working role (here `pushed`) does, as for the responsible task. Red on
    1dc41ba, which queued the merge of another task's pull request after a `read`."""
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    session = finished(checkpoints, ops)
    task = task_of(ops, session)
    for number, role in enumerate(("read", "commented", "reviewed", "updated", "merged"), start=4801):
        pull(checkpoints, number)  # another task's pull request of the workgroup
        involve(ops, task, session, number, role)
        assert merge(ops, session, merge_target=target(number=number))[1]["merge_request"] == {"error": "not_found"}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    pull(checkpoints, 4810)
    involve(ops, task, session, 4810, "pushed")
    assert "merge_request" in merge(ops, session, merge_target=target(number=4810))[1]["merge_request"]


def test_the_owning_roles_are_the_working_roles_of_the_responsible_task() -> None:
    """`OWN` counts the roles by which `agent_hub.pulls.tasks` makes a task responsible, no more and no fewer."""
    assert requests.OWNING_ROLES == WORKING_ROLES


def test_an_opt_out_under_an_older_key_epoch_still_holds(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of b684213: a key rotation never re-tags a link, so the registration's link tag (computed under the
    workgroup's current key, epoch 2) does not name the row the person set `off` under epoch 1. The hub reads the
    opt-out from its own links of the pull request for the session's task (`core_pull_task` -> `pr_involvement` ->
    `pr_link_auto_merge`), whatever their epoch: `opt_out`, nothing queued. Red on b684213, which queued the request."""
    desk = ops.desk
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    session = finished(checkpoints, ops)
    task = task_of(ops, session)
    old = link_tag(FINISHED * 10)  # the link's tag under the key of epoch 1
    involvement, operation = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, now(), now())",
        involvement,
        desk.wg,
        old,
        task,
        session,
        "A" * 379,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT %s, r.org_id, r.id, %s, %s, %s, %s, 'created', 'operation', now() FROM hub.core_repo r"
        " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
        involvement,
        FINISHED,
        task,
        session,
        operation,
        desk.org,
    )
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        desk.wg,
        old,
        task,
        session,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'off', '{}'::jsonb, %s, now())",
        desk.wg,
        old,
        checkpoints.scene.writer.id,
    )
    newer = {**target(), "pull": {"epoch": 2, "tag": link_tag(FINISHED)}}
    refused = {"error": "rights_denied", "reason": "opt_out"}
    assert merge(ops, session, merge_target=newer)[1]["merge_request"] == refused
    assert desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_an_opt_out_of_another_task_s_link_of_the_pull_request_holds(checkpoints: Checkpoints, ops: Ops) -> None:
    """ADR-695 amendment of 2026-12-22 (Review 1 of #2085): an `off` holds for the pull request, so a link of another
    task the hub keeps for the same pull request, set `off`, refuses the session's `github.merge` with `opt_out` and
    queues nothing; taken back, the session asks as before. Red on the old state, which read only the links of the
    session's own task."""
    desk = ops.desk
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    session = finished(checkpoints, ops)
    other_task, other_session = ops.session()
    tag = link_tag(FINISHED * 11)  # the other task's link of the same pull request
    involvement = uuid7()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
        involvement,
        desk.wg,
        tag,
        other_task,
        other_session,
        "A" * 379,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT %s, r.org_id, r.id, %s, %s, %s, %s, 'pushed', 'operation', now() FROM hub.core_repo r"
        " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
        involvement,
        FINISHED,
        other_task,
        other_session,
        uuid7(),
        desk.org,
    )
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        desk.wg,
        tag,
        other_task,
        other_session,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'off', '{}'::jsonb, %s, now())",
        desk.wg,
        tag,
        checkpoints.scene.writer.id,
    )
    assert merge(ops, session)[1]["merge_request"] == {"error": "rights_denied", "reason": "opt_out"}
    assert desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    desk.execute("UPDATE hub.pr_link_auto_merge SET setting = 'inherit' WHERE tag = %s", tag)
    assert "merge_request" in merge(ops, session)[1]["merge_request"]


def test_a_session_s_agent_keeps_no_route_of_its_own(checkpoints: Checkpoints) -> None:
    """Review of f3570ce: the Agent API's merge request and its cancel stay refused to an agent acting as a session
    (`mode_needs_instruction`), so it gains no release, no other task's pull request and no cancel of another request;
    its one path is the operation `github.merge`."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 4900)
    assert grant(checkpoints, writer.id)[0] == 200
    agent = session_client(checkpoints, writer.id)
    assert ask(checkpoints, agent, 4900) == (403, {"error": "mode_needs_instruction"})
    assert ask(checkpoints, agent, 4900, base="main") == (403, {"error": "mode_needs_instruction"})
    status, made = ask(checkpoints, writer, 4900)
    assert status == 200, made
    cancel = f"{requests_path(checkpoints)}/{made['id']}/cancel"
    assert error(agent.post(cancel, json={})) == (403, {"error": "mode_needs_instruction"})


def test_without_the_person_s_grant_nothing_is_asked(checkpoints: Checkpoints, ops: Ops) -> None:
    """Asking is no right of its own: without a grant of the task owner the request is refused `no_grant`, also when
    another person holds one, and nothing is queued; the session cannot grant (the routes refuse it)."""
    scene_ = checkpoints.scene
    session = finished(checkpoints, ops)
    assert grant(checkpoints, scene_.admin.id)[0] == 200  # another person's grant covers nothing
    _operation, answer = merge(ops, session)
    assert answer == {"state": "accepted", "merge_request": {"error": "rights_denied", "reason": "no_grant"}}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


@pytest.mark.parametrize("base", ["staging", "main"])
def test_a_release_stays_on_its_own_route(checkpoints: Checkpoints, ops: Ops, base: str) -> None:
    """A release is never a session's `github.merge`: the device's facts refuse it before the hub asks anything (H3c),
    and where they did not (a base the hub keeps as a release), the hub refuses `release_pull`, whatever grant
    exists."""
    writer = checkpoints.scene.writer
    session = finished(checkpoints, ops, base=base)
    assert grant(checkpoints, writer.id, base=base, release=True)[0] == 200
    _operation, answer = merge(ops, session, merge_release={"base_release": True, "head_release": False})
    assert answer == {"state": "rejected", "error_code": "merge_release_base"}
    _operation, answer = merge(ops, session)
    assert answer == {"state": "accepted", "merge_request": {"error": "rights_denied", "reason": "release_pull"}}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_stale_head_is_refused_before_and_after_the_request(checkpoints: Checkpoints, ops: Ops) -> None:
    """The session names a head the hub's reader no longer keeps: refused `stale_head`, nothing queued. A head that
    moves after the request is refused by the executor before its write, and nothing is written."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    _operation, answer = merge(ops, session, merge_target=target(head="d" * 40))
    assert answer == {"state": "accepted", "merge_request": {"error": "merge_outdated", "reason": "stale_head"}}
    engine, written = Engine(), Writer()
    policy.configure(assessor=engine)
    _operation, answer = merge(ops, session)
    request = answer["merge_request"]["merge_request"]
    set_pull(checkpoints, FINISHED, head_sha="e" * 40)
    run(checkpoints, engine, written)
    assert state(checkpoints, request["id"])[:2] == ("refused", "stale_head")
    assert written.calls == []


@pytest.mark.parametrize(
    "refused", [("draft",), ("checks",), ("protected_path",), ("change_requested",), ("review2_missing",)]
)
def test_the_assessment_still_decides_the_head(checkpoints: Checkpoints, ops: Ops, refused: tuple[str, ...]) -> None:
    """The request authorizes asking, never the head: a draft, red checks, a protected path, a current change request or
    a missing Review 2 at the head refuse in the executor's assessment, and nothing is written."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    engine, written = Engine(refuse=refused), Writer()
    policy.configure(assessor=engine)
    _operation, answer = merge(ops, session)
    request = answer["merge_request"]["merge_request"]
    run(checkpoints, engine, written)
    assert state(checkpoints, request["id"])[:2] == ("refused", "assessment_failed")
    assert written.calls == []


def test_the_freeze_a_live_request_and_an_unkept_pull_request_refuse(checkpoints: Checkpoints, ops: Ops) -> None:
    """A frozen organization (`frozen`), a live request of the same pull request (`duplicate`), a pull request the hub
    keeps for no task of the workgroup (`not_found`) and one that is closed (`not_open`)."""
    scene_ = checkpoints.scene
    task, session = ops.session()
    pull(checkpoints, FINISHED, task=task)
    assert grant(checkpoints, scene_.writer.id)[0] == 200
    assert error(scene_.admin.browser.put(f"/v1/orgs/{scene_.org}/merge-freeze", json={"frozen": True}))[0] == 200
    assert merge(ops, session)[1]["merge_request"] == {"error": "merge_outdated", "reason": "frozen"}
    assert error(scene_.admin.browser.put(f"/v1/orgs/{scene_.org}/merge-freeze", json={"frozen": False}))[0] == 200
    assert "merge_request" in merge(ops, session)[1]["merge_request"]
    assert merge(ops, session)[1]["merge_request"] == {"error": "merge_outdated", "reason": "duplicate"}
    assert merge(ops, session, merge_target=target(number=4711))[1]["merge_request"] == {"error": "not_found"}
    pull(checkpoints, 4712, task=task)
    set_pull(checkpoints, 4712, state="closed")
    assert merge(ops, session, merge_target=target(number=4712))[1]["merge_request"] == {
        "error": "merge_outdated",
        "reason": "not_open",
    }
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(1,)]


def test_a_runner_before_the_change_never_merges_on_the_device(checkpoints: Checkpoints, ops: Ops) -> None:
    """A registration without `merge_target` comes from a runner whose executor would merge on the device: rejected
    `runner_outdated` (read as `rights_denied` by a device that does not know the code), nothing asked, nothing
    forwarded."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    operation, answer = merge(ops, session, merge_target=None)
    assert answer == {"state": "rejected", "error_code": "rights_denied"}
    assert ops.operation(operation)[:2] == ("rejected", "runner_outdated")
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_profile_without_the_merge_class_is_still_denied(checkpoints: Checkpoints, ops: Ops) -> None:
    """The session's rights profile still decides (H2b): a review session may not ask for a merge."""
    from psycopg.types.json import Jsonb  # noqa: PLC0415

    from agent_hub.profiles.model import BUILTIN  # noqa: PLC0415

    task, session = ops.session()
    pull(checkpoints, FINISHED, task=task)
    ops.desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", Jsonb(BUILTIN["review"].as_json()), task)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    _operation, answer = merge(ops, session)
    assert answer == {"state": "denied", "error_code": "rights_denied"}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
