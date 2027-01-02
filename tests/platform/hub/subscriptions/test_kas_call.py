"""U-HUB-requests, ADR-4749 D6 (ADR-5505) on the base of ADR-4880: the device request `kas.call`, one call of the mail
provider a device makes for a sender whose computer reaches the hub alone.

The person's hosted orchestrator with full access sends it like the person and like the agent the person connected:
for the person's own login and for the organization's, to a device that holds the key. The request is audited with
the agent and the person, and the person is told. The agent of an ordinary session, a subagent's agent, the agent of
another person and a revoked agent send none, also not the request stored before; the revocation ends a stored one.
The KAS password travels sealed for the device and is in no row, audit detail, notification or log line of the hub."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from agent_hub.requests import store
from tests.platform.hub.agents.route_parity_stage import PROFILE, paired
from tests.platform.hub.agents.test_orchestrator import execute, insert_session
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.support import database_dump
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_kas import HUMAN_ONLY, LOGIN, PASSWORD, _in_session, _member_agent
from tests.platform.hub.subscriptions.test_org_kas_full_access import _hosted, _revoke, _told
from tests.platform.hub.subscriptions.test_org_owned import _first_key

Json = dict[str, Any]
KIND = "kas.call"
MAIL_PASSWORD = "CANARYmailpassword0123"
SECRETS = (PASSWORD, MAIL_PASSWORD)


def _sealed(studio: Studio, sender: Actor, *, org: bool, action: str = "mail_accounts", **header: Any) -> Json:
    """The sealed request of `sender` to the scene's device, which holds the organization's key."""
    body: Json = {"action": action, "login": LOGIN, "password": PASSWORD}
    if action == "set_password":
        body |= {"mail_login": "m0000001", "mail_password": MAIL_PASSWORD, "autologin": "N"}
    if org:
        body["owner"] = studio.org
    return studio.desk.request(sender, studio.scene.device, KIND, body=body, **header)


def _post(studio: Studio, sender: Actor, envelope: Json, *, org: bool) -> httpx.Response:
    posted: Json = {"envelope": envelope}
    if org:
        posted["org_id"] = studio.org
    return sender.browser.post("/v1/device-requests", json=posted)


def _send(studio: Studio, sender: Actor, *, org: bool, action: str = "mail_accounts") -> tuple[str, httpx.Response]:
    envelope = _sealed(studio, sender, org=org, action=action)
    return str(envelope["header"]["id"]), _post(studio, sender, envelope, org=org)


def _requests(studio: Studio) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT id::text, user_id::text, org_id::text, state FROM hub.device_request WHERE kind = %s"
        " ORDER BY created_at, id",
        KIND,
    )


def _audited(studio: Studio, request_id: str) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT actor_kind, actor_id::text, agent_id::text, detail FROM hub.audit"
        " WHERE action = 'device_request.pending' AND target_id = %s",
        request_id,
    )


def test_the_kind_is_one_the_hub_takes_and_names_an_organization_by_the_rule_of_its_key() -> None:
    assert store.KAS_CALL == KIND
    assert KIND in store.REQUEST_KINDS
    assert KIND in store.ORG_KINDS
    assert KIND not in store.CENTRAL_ONLY
    assert KIND not in store.ORG_SUBSCRIPTION_KINDS  # it authorizes no write of a record


@pytest.mark.parametrize("org", [False, True], ids=["own", "organization"])
def test_the_hosted_orchestrator_with_full_access_sends_the_call_like_its_person(
    desk: Any, caplog: pytest.LogCaptureFixture, org: bool
) -> None:
    """Stored for the person, audited with the agent and the person, the person told, the device served - and the
    password in no row, audit detail, notification or log line."""
    caplog.set_level(logging.DEBUG)
    studio = Studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _first_key(studio)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    listed, sent = _send(studio, hosted, org=org)
    assert sent.status_code == 200, sent.text
    expected_org = studio.org if org else None
    assert _requests(studio) == [(listed, admin.id, expected_org, "pending")]
    ((actor_kind, actor, agent, detail),) = _audited(studio, listed)
    assert (actor_kind, actor, agent) == ("user", admin.id, hosted.id)
    assert detail == {"kind": KIND, "error_code": None}
    assert _told(studio, admin) == [f"device_request:{hosted.id}:{device.id}"]
    assert desk.client(device).get(f"/v1/device/requests/{listed}").status_code == 200
    view = hosted.browser.get(f"/v1/device-requests/{listed}")
    assert (view.status_code, view.json()["device_id"], view.json()["org_id"]) == (200, device.id, expected_org)
    # the next call of the command: one open call per person and device, so it ends one still open before it
    changed, sent = _send(studio, hosted, org=org, action="set_password")
    assert sent.status_code == 200, sent.text
    assert len(_told(studio, admin)) == 2
    assert sorted((row[0], row[3]) for row in _requests(studio)) == sorted([(listed, "failed"), (changed, "pending")])
    # nothing of the login or of the new mailbox password is readable at the hub
    dump = "\n".join(database_dump(desk))
    audits = json.dumps(studio.rows("SELECT detail FROM hub.audit WHERE detail IS NOT NULL"), default=str)
    for secret in SECRETS:
        assert secret not in dump
        assert secret not in audits
        assert secret not in caplog.text
        assert secret not in sent.text
        assert secret not in json.dumps(_told(studio, admin))


def test_the_person_and_the_agent_the_person_connected_send_it_as_before(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    own, sent = _send(studio, admin, org=True)
    assert sent.status_code == 200, sent.text
    assert [(row[1], row[2]) for row in _audited(studio, own)] == [(admin.id, None)]
    assert _told(studio, admin) == []  # the person's own act needs no notice
    local = admin_agent(desk).actor
    by_agent, sent = _send(studio, local, org=True)
    assert sent.status_code == 200, sent.text
    assert [(row[1], row[2]) for row in _audited(studio, by_agent)] == [(admin.id, local.id)]
    assert len(_told(studio, admin)) == 1


@pytest.mark.parametrize("org", [False, True], ids=["own", "organization"])
def test_the_agent_of_an_ordinary_session_sends_none(desk: Any, org: bool) -> None:
    studio = Studio(desk)
    _first_key(studio)
    session = _in_session(studio, admin_agent(desk).actor)
    for action in ("mail_accounts", "set_password"):
        _request_id, refused = _send(studio, session, org=org, action=action)
        assert (refused.status_code, refused.json()) == (403, HUMAN_ONLY)
    assert _requests(studio) == []
    assert _told(studio, studio.scene.admin) == []
    # another kind of the same agent is judged as before: the refusal is of this act alone
    other = studio.desk.request(session, studio.scene.device, "mailbox.check", body={"note": "x"})
    assert _post(studio, session, other, org=False).json() != HUMAN_ONLY


def test_the_agent_of_a_subagent_sends_none(desk: Any) -> None:
    """A subagent runs in a child session of a task. The hosted orchestrator is the agent of the main session of its
    own task alone (the pairing refuses a child session, `not_main`), so a subagent's agent is the agent of an
    ordinary session - also while the person has a hosted orchestrator with full access."""
    studio = Studio(desk)
    admin, hub, world = studio.scene.admin, studio.hub, studio.desk.world
    _first_key(studio)
    private, platform = stored_org(world, admin, private=True), world.device("platform")
    orchestrating, _main = insert_session(hub, private, admin, platform)
    execute(hub, "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, orchestrating)
    task, parent = insert_session(hub, private, admin, platform)
    _task, child = insert_session(hub, private, admin, platform, parent=parent, task=task)
    agent = admin_agent(desk).actor
    paired(hub, agent.id, child)
    for org in (False, True):
        _request_id, refused = _send(studio, agent, org=org)
        assert (refused.status_code, refused.json()) == (403, HUMAN_ONLY)
    assert _requests(studio) == []


def test_the_agent_of_another_person_sends_none_for_this_person_or_the_organization(desk: Any) -> None:
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    other = _hosted(studio, scene.reader, _member_agent(desk, scene.reader))
    # the organization's login: the hosted orchestrator of a member that is no admin
    _request_id, refused = _send(studio, other, org=True)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"] == "forbidden"
    # a request that names the admin and is signed or sent by the other person's agent
    for envelope in (
        studio.desk.request(admin, scene.device, KIND, signer=other, body={"action": "mail_accounts"}),
        _sealed(studio, admin, org=False),
    ):
        response = _post(studio, other, envelope, org=False)
        assert response.status_code in {400, 403}, response.text
    assert _requests(studio) == []
    assert _told(studio, admin) == []


def test_a_revoked_agent_sends_none_and_its_stored_request_ends(desk: Any) -> None:
    studio = Studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _first_key(studio)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    envelope = _sealed(studio, hosted, org=True, action="set_password")
    request_id = str(envelope["header"]["id"])
    assert _post(studio, hosted, envelope, org=True).status_code == 200
    # the same request again is the same request, judged once more
    assert _post(studio, hosted, envelope, org=True).status_code == 200
    assert len(_requests(studio)) == 1
    _revoke(studio, hosted)
    # the revocation ends the request the agent sent: the device is served nothing of it any more
    assert [(row[0], row[3]) for row in _requests(studio)] == [(request_id, "failed")]
    assert desk.client(device).get(f"/v1/device/requests/{request_id}").status_code != 200
    attempts = [
        (envelope, True),
        (_sealed(studio, hosted, org=True), True),
        (_sealed(studio, hosted, org=False), False),
    ]
    for again, org in attempts:
        refused = _post(studio, hosted, again, org=org)
        assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert len(_requests(studio)) == 1


def test_an_altered_request_gains_nothing(desk: Any) -> None:
    """The envelope is signed over its header and sealed body: another kind, device or time in it, or another
    organization beside it, is refused, and nothing is stored."""
    studio = Studio(desk)
    admin, scene = studio.scene.admin, studio.scene
    _first_key(studio)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    envelope = _sealed(studio, hosted, org=True)
    for change in ({"kind": "mailbox.check"}, {"device": scene.other_device.id}):
        altered = {**envelope, "header": {**envelope["header"], **change}}
        assert _post(studio, hosted, altered, org=True).status_code in {400, 401, 403}
    assert _requests(studio) == []
    # the organization's request without its organization is the sender's own: the device decides by the sealed
    # body, the hub stores what the request says
    assert _post(studio, hosted, envelope, org=True).status_code == 200
    replayed_elsewhere = _post(studio, hosted, envelope, org=False)
    assert (replayed_elsewhere.status_code, replayed_elsewhere.json()["error"]) == (409, "id_conflict")
    assert len(_requests(studio)) == 1
