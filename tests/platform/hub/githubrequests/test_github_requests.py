"""U-HUB-githubrequests (ADR-5867): an agent with full access sends GitHub's REST API a request as its person's own
account. The hub admits only that agent, permits each request once, writes agent and person into the audit and tells the
person; it never holds what the request or the answer says.

Red on the old state: the hub knew no such kind of request and no permission for it, so an agent had nothing for what
GitHub offers its person beyond the named operations.

Attacks: the person's browser session, the agent of an ordinary session, a revoked agent before and after the creation,
another person's agent, a replayed and an altered request, a second permission, another account, a device the request is
not addressed to, an outcome without a permission."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.githubrequests import store
from agent_hub.personacts import rights
from agent_hub.requests import store as requests
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.githubrequests.support import KIND, PATH, SECRET, Requests
from tests.platform.hub.personacts.support import ACCOUNT, named, reason

SEND = (200, {"state": "send", "reason": None})
ENDED = (200, {"state": "ended", "reason": "permitted"})
FORGED = (400, 401, 403)
"""The refusals of an envelope whose signature, sender or form is not the signed-in one's."""


def notices(scene: Requests) -> list[str]:
    """The references of the account notices of this kind, oldest first."""
    found = scene.desk.rows(
        "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change'"
        " AND ref LIKE 'github_request:%%' ORDER BY created_at, id",
        scene.writer.id,
    )
    return [str(row[0]) for row in found]


def test_a_request_is_permitted_once_and_attributed_to_agent_and_person(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    assert notices(scene) == []  # the creation changes nothing at GitHub
    assert scene.permit(request) == SEND
    assert scene.permit(request) == ENDED  # a lost answer is never followed by a second sending
    assert scene.answer(request, "done") == (200, {})
    who = {
        "kind": "user",
        "person": scene.writer.id,
        "agent": scene.own.actor.id,
        "device": scene.device.id,
        "target": request,
    }
    empty = {"method": None, "path": None, "part": 1, "parts": 1, "outcome": None}
    assert scene.audit() == [
        {**who, "detail": {**empty, "event": "permitted", "method": "POST", "path": PATH}},
        {**who, "detail": {**empty, "event": "ended", "outcome": "done"}},
    ]
    assert notices(scene) == [f"github_request:{scene.own.actor.id}:{request}"]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_a_read_is_audited_and_tells_nobody(checkpoints: Checkpoints, method: str) -> None:
    scene = Requests(checkpoints)
    assert scene.permit(scene.created(), method=method) == SEND
    assert [row["detail"]["method"] for row in scene.audit()] == [method]
    assert notices(scene) == []


def test_the_hub_keeps_nothing_of_the_body(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    assert scene.permit(request) == SEND
    assert scene.answer(request, "act_refused") == (200, {})
    kept = json.dumps(scene.audit()) + str(
        scene.desk.rows("SELECT envelope::text FROM hub.device_request WHERE id = %s", request)
    )
    assert SECRET not in kept


def test_a_long_path_is_kept_whole(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    path = "/repos/dfxswiss/services/contents/" + "/".join(["directory"] * 100)
    assert scene.permit(scene.created(), method="GET", path=path) == SEND
    details = [row["detail"] for row in scene.audit()]
    assert "".join(detail["path"] for detail in details) == path
    assert [(detail["part"], detail["parts"]) for detail in details] == [
        (part, len(details)) for part in range(1, len(details) + 1)
    ]
    assert len(details) > 1


# --- who gains nothing ------------------------------------------------------------------------------------------------


def test_the_persons_browser_creates_none(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    by_person = scene.sealed(by=scene.writer)
    assert scene.create(by_person, client=scene.writer.browser)[:1] == (403,)
    # nor with the envelope its agent signed
    assert scene.create(client=scene.writer.browser)[0] in FORGED
    assert scene.desk.rows("SELECT count(*) FROM hub.device_request WHERE kind = %s", KIND) == [(0,)]


def test_the_agent_of_a_session_creates_none(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    scene.of_a_session()
    assert scene.create()[0] == 403
    assert scene.desk.rows("SELECT count(*) FROM hub.device_request WHERE kind = %s", KIND) == [(0,)]


def test_an_agent_that_became_a_sessions_gets_no_permission(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    envelope = scene.sealed()
    assert scene.create(envelope)[0] == 200
    scene.of_a_session()
    assert scene.permit(envelope["header"]["id"])[0] in (403, 404)
    assert scene.create(envelope)[0] == 403  # a repeat is judged anew
    assert (scene.audit(), notices(scene)) == ([], [])


def test_a_revocation_ends_it_at_once(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    envelope = scene.sealed()
    assert scene.create(envelope)[0] == 200
    scene.revoke()
    assert scene.permit(envelope["header"]["id"])[0] in (403, 404)
    assert scene.create(envelope)[0] == 401
    assert scene.create()[0] == 401
    assert (scene.audit(), notices(scene)) == ([], [])


def test_the_permission_itself_checks_the_agent(checkpoints: Checkpoints) -> None:
    """The revocation that came between the look at the request and the permission."""
    scene = Requests(checkpoints)
    request = scene.created()
    now = scene.hub.clock()
    with scene.hub.pool.connection() as connection:
        row = requests.asked_write(
            connection,
            scene.device_id,
            UUID(request),
            now,
            kinds=(KIND,),
            root_key=scene.hub.config.platform_root_key,
        )
    scene.revoke()
    sent = store.Sent("POST", PATH, ACCOUNT, scene.signature)
    with scene.hub.pool.connection() as connection:
        with pytest.raises(HubError, match="forbidden"):
            store.permit(connection, row, sent, now)
        connection.rollback()
    assert scene.audit() == []


def test_another_persons_agent_gains_nothing(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    other = own_agent(scene.hub, checkpoints.scene.reader, [])
    # the other agent sends the envelope the person's agent signed
    assert scene.create(client=other.actor.client)[0] in FORGED
    # and one of its own that names the person's agent as its sender
    forged = scene.sealed(signer=other.actor)
    assert scene.create(forged, client=other.actor.client)[0] in FORGED
    assert scene.create(forged)[0] in FORGED
    request = scene.created()
    view = other.actor.browser.get(f"/v1/device-requests/{request}")
    assert view.status_code == 404


def test_an_altered_request_is_another_one(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    envelope = scene.sealed()
    assert scene.create(envelope)[0] == 200
    assert scene.create(envelope)[1]["replayed"] is True
    again = scene.sealed(request_id=envelope["header"]["id"])  # the same ID with another content
    assert scene.create(again)[0] == 409
    altered = {**envelope, "header": {**envelope["header"], "id": scene.sealed()["header"]["id"]}}
    assert scene.create(altered)[0] in FORGED


def test_a_repeat_after_the_permission_sends_nothing(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    envelope = scene.sealed()
    request = envelope["header"]["id"]
    assert scene.create(envelope)[0] == 200
    assert scene.permit(request) == SEND
    assert scene.create(envelope)[1]["replayed"] is True
    assert scene.permit(request) == ENDED
    assert len(scene.audit()) == 1


def test_only_the_account_github_named_for_this_record(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    unconfirmed = (200, {"state": "ended", "reason": rights.UNCONFIRMED})
    assert scene.permit(request, account=ACCOUNT + 1) == unconfirmed
    before = scene.acts.connect_again(version=2)
    assert scene.permit(request, record=before) == unconfirmed
    assert scene.permit(request) == unconfirmed
    assert scene.audit() == []
    named(checkpoints, scene.writer.id, confirmed=True)
    assert scene.permit(request) == SEND


def test_the_executor_has_github_name_the_account_for_this_request(checkpoints: Checkpoints) -> None:
    """The executor's own proof serves the request it was asked for."""
    scene = Requests(checkpoints)
    request = scene.created()
    scene.acts.connect_again(version=2)
    assert scene.permit(request)[1]["reason"] == rights.UNCONFIRMED
    status, answer = scene.acts.prove(request)
    assert status == 200, answer
    assert scene.permit(request) == SEND


def test_only_the_addressed_executor_asks(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    assert scene.permit(request, device=checkpoints.outbox.device)[0] in (403, 404)
    assert scene.audit() == []


def test_a_device_that_is_no_executor_gets_none(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    assert scene.create(scene.sealed(to=checkpoints.outbox.device))[0] in (400, 403)


def test_an_executor_of_an_older_release_gets_none(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    scene.acts.announce(["central.requests"])
    status, body = scene.create()
    assert (status, body["error"]) == (409, "peer_outdated")


# --- the request and its outcome --------------------------------------------------------------------------------------


def test_an_outcome_needs_the_permission(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    status, body = scene.answer(request, "done")
    assert (status, body["error"]) == (400, "request_invalid")
    # a request that ended before the permission has none, and no row either
    assert scene.answer(request, None) == (200, {})
    assert scene.audit() == []


@pytest.mark.parametrize(("outcome", "final"), [("given", True), ("done", False)])
def test_an_outcome_of_another_kind_or_before_the_end_is_refused(
    checkpoints: Checkpoints, outcome: str, final: bool
) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    assert scene.permit(request) == SEND
    assert scene.answer(request, outcome, final=final)[0] == 400
    assert [row["detail"]["event"] for row in scene.audit()] == ["permitted"]


def test_requests_run_side_by_side_and_a_permitted_one_stays(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    first, second = scene.sealed(), scene.sealed()
    slots = [scene.sealed()["header"]["id"] for _ in range(2)]
    assert scene.create(first, slot=slots[0])[0] == 200
    assert scene.create(second, slot=slots[1])[0] == 200
    for envelope in (first, second):
        assert scene.permit(envelope["header"]["id"]) == SEND
    # the same place again: what GitHub may be carrying out is not replaced
    third = scene.sealed()
    assert scene.create(third, slot=slots[0])[0] == 200
    assert scene.sealer.state(first["header"]["id"]) in ("pending", "delivered")
    assert scene.answer(first["header"]["id"], "done") == (200, {})


def test_it_takes_no_follow_up(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    status, body = scene.create(scene.sealed(follows=request))
    assert (status, body["error"]) == (400, "params_invalid")


@pytest.mark.parametrize(
    "change", [{"method": "TRACE"}, {"path": "user"}, {"path": "/a b"}, {"path": "/" + "a" * 2048}]
)
def test_a_question_out_of_form_is_refused(checkpoints: Checkpoints, change: dict[str, Any]) -> None:
    scene = Requests(checkpoints)
    request = scene.created()
    assert scene.permit(request, **change)[0] == 400
    assert scene.audit() == []


def test_a_question_for_another_kind_is_refused(checkpoints: Checkpoints) -> None:
    scene = Requests(checkpoints)
    scene.acts.announce(["central.requests", KIND, "github.person_act"])
    other = scene.acts.check()
    answer = scene.permit(other)
    assert answer[0] in (400, 403, 404), reason(answer)
