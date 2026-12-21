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

from typing import Any

import pytest

from agent_hub.merging import policy
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import HEAD, Engine, Writer, grant, pull, requests_path, set_pull
from tests.platform.hub.merging.test_executor import run, state
from tests.platform.hub.operations.support import Ops

FINISHED = 1893
"""The number of the incident's pull request; the scene's hub keeps it as `dfxswiss/agent` into `develop`."""
RELEASE = {"base_release": False, "head_release": False}


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def target(number: int = FINISHED, head: str = HEAD, repo: str = "DFXswiss/agent") -> dict[str, Any]:
    return {"repo": repo, "number": number, "head_sha": head}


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


def test_a_repeated_registration_answers_the_same_request(checkpoints: Checkpoints, ops: Ops) -> None:
    """The runner registers again after a lost answer: the hub answers the first request (its key is the operation's
    ID), nothing is asked twice."""
    session = finished(checkpoints, ops)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    body = ops.request(session, "github.merge", merge_release=RELEASE, merge_target=target())
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(1,)]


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
    session = finished(checkpoints, ops)
    assert grant(checkpoints, scene_.writer.id)[0] == 200
    assert error(scene_.admin.browser.put(f"/v1/orgs/{scene_.org}/merge-freeze", json={"frozen": True}))[0] == 200
    assert merge(ops, session)[1]["merge_request"] == {"error": "merge_outdated", "reason": "frozen"}
    assert error(scene_.admin.browser.put(f"/v1/orgs/{scene_.org}/merge-freeze", json={"frozen": False}))[0] == 200
    assert "merge_request" in merge(ops, session)[1]["merge_request"]
    assert merge(ops, session)[1]["merge_request"] == {"error": "merge_outdated", "reason": "duplicate"}
    assert merge(ops, session, merge_target=target(number=4711))[1]["merge_request"] == {"error": "not_found"}
    finished(checkpoints, ops, number=4712)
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
