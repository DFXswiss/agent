"""The parity cases of the steps the hub still keeps for the person (`route_parity_table.KEPT`, ADR-4749 section 4).

Each plays the target behaviour: the agent with full access takes the step with its own signature, and gets and leaves
what its person does. Until the hub opens the step the case is a strict expected failure, so the pull request that opens
it takes the row out of `KEPT`.

Where the person answers with a passkey, the agent has to answer with its own signature, which the hub does not know
yet. `OwnSignature` is the one place for it: the pull request that opens the first of these steps puts the agent's
signature there, and every case uses it.
"""

from __future__ import annotations

import secrets
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_core.signing import b64url_encode
from agent_hub.crypto.bundle import passkey_slot, seal_bundle
from agent_hub.crypto.ids import uuid7
from agent_hub.release import gate, text
from tests.platform.hub.agents import own
from tests.platform.hub.agents import test_orchestrator as orchestrator_suite
from tests.platform.hub.agents.route_parity_cases import case, lead
from tests.platform.hub.agents.route_parity_stage import Stage
from tests.platform.hub.agents.support import (
    Handover,
    TestAgent,
    certificate,
    gesture_client,
    handover,
    new_agent,
    stored_agent,
)
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials import test_rotate as rotate_suite
from tests.platform.hub.deploy.support import Bench
from tests.platform.hub.hostbridge import test_hostbridge as hostbridge_suite
from tests.platform.hub.mailboxes import test_writing as mailbox_suite
from tests.platform.hub.merging.support import VERSION, grant
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.personacts.support import Acts
from tests.platform.hub.release import support as release_suite
from tests.platform.hub.release.canary_support import Release
from tests.platform.hub.stepconfirm.test_step_confirmation import Appointment, Person, required, victim
from tests.platform.hub.stream import test_vnc_tunnel as screen_suite
from tests.platform.hub.subscriptions import test_org_kas as org_kas_suite
from tests.platform.hub.subscriptions import test_org_owned as org_owned_suite
from tests.platform.hub.tasks.support import Desk as Tasks
from tests.platform.hub.vault import test_telegram as telegram_suite
from tests.platform.hub.vault import test_vault as vault_suite

GENERATION = 2
"""The generation of a further agent: the stage's agent has the first."""


class OwnSignature:
    """How the one who acts answers where the hub asks for a gesture of the person: the person with a passkey, the
    agent with its own signature. The agent's half is a placeholder the hub refuses, of the form of the request, until
    the pull request that opens these steps puts the signature with the agent's own key here (module docstring)."""

    def __init__(self, stage: Stage) -> None:
        self.stage = stage
        self.key = Person(stage.hub, stage.person.id, stage.person.browser)
        """A passkey of the person, there on every side."""

    def assertion(self) -> dict[str, str]:
        """The answer to a fresh challenge."""
        if not self.stage.as_agent:
            return self.key.assertion()
        return {
            "ceremony_id": uuid7(),
            "credential_id": b64url_encode(secrets.token_bytes(16)),
            "authenticator_data": b64url_encode(secrets.token_bytes(37)),
            "client_data_json": b64url_encode(b'{"type":"webauthn.get"}'),
            "signature": b64url_encode(secrets.token_bytes(70)),
        }

    def approval(self, release: str, key: release_suite.Authenticator) -> str:
        """The signature over the text of a release: the person's with the approval passkey `key`."""
        signer = release_suite.Authenticator(key.rp, key.origin) if self.stage.as_agent else key
        return signer.approve(release)

    def signed_in(self, pairing: UUID) -> SignedClient:
        """The client that confirms the pairing: the person's fresh sign-in for exactly it, or the agent's own key."""
        if self.stage.as_agent:
            return self.stage.client
        return self.stage.also(gesture_client(self.stage.hub, UUID(self.stage.person.id), pairing))


# --- group A: agents, sign-in and keys --------------------------------------------------------------------------------


def _confirmation(stage: Stage, agent: TestAgent, by: Actor) -> Handover:
    """The confirmation of a further agent of the person, signed by `by`: the agent enters the log of each organization
    of the person, with its copies of the keys."""
    person, recipient = stage.person, own.agent_actor(stage.hub, agent)
    signed = certificate(agent, person.id, by.identity, GENERATION)
    batches = []
    for draft in (stage.scene.draft, stage.private):
        batch = own.add_batch(draft, person, agent, gen=GENERATION, cert=signed, signer=by.identity)
        batches.append({**batch, "wraps": [draft.wrap(by, *slot, recipient) for slot in own.readable(draft)]})
    wraps = [stage.desk.wrap(by, person, 1, recipient)]
    made = handover(agent, person.id, person.identity, gen=GENERATION, batches=batches, cred_wraps=wraps)
    made.body["cert"] = signed
    return made


@case("writer", session_refused=True)
def agent_connect(stage: Stage) -> None:
    agent = own.paired(stage.hub)
    made = _confirmation(stage, agent, stage.actor)
    OwnSignature(stage).signed_in(agent.agent_id).post("/v1/me/agents", json=made.body)


@case("writer", session_refused=True)
def agent_revoke(stage: Stage) -> None:
    """One agent, then every agent of the person."""
    client = stage.actor.browser
    client.delete(victim(stage.hub, stage.person.id))
    client.delete("/v1/me/agents")


@case("writer", session_refused=True)
def orchestrator_make(stage: Stage) -> None:
    """A session of the person's private organization made an orchestrator, and its handover."""
    suite, person, client = orchestrator_suite, stage.person, stage.actor.browser
    device = stage.world.device("platform")
    task, session = suite.insert_session(stage.hub, stage.private, person, device)
    scene = suite.Scene(stage.world, stage.desk.fleet, person, stage.private, device, task, session)
    client.post(scene.path, json={})
    agent = new_agent(stage.hub)
    keys = scene.device_client().post("/v1/device/orchestrator-pairings", json=suite.registration(scene, agent))
    assert keys.status_code == 200, keys.text
    made = _confirmation(stage, agent, person)
    confirmed = gesture_client(stage.hub, UUID(person.id), agent.agent_id).post("/v1/me/agents", json=made.body)
    assert confirmed.status_code == 200, confirmed.text
    body = suite.handover_body(scene, agent, made.secret, signer=stage.actor.identity)
    client.post(f"/v1/agent-pairings/{agent.agent_id}/orchestrator-handover", json=body)


@case("writer", session_refused=True)
def passkey_add(stage: Stage) -> None:
    client, signature = stage.actor.browser, OwnSignature(stage)
    asked = {"add": True, "assertion": signature.assertion()}
    begun = client.post("/v1/passkeys/register/begin", json=asked).json()
    made = signature.key.authenticator.create(begun["options"])
    client.post("/v1/passkeys/register/finish", json={"ceremony_id": begun["ceremony_id"], "credential": made})


@case("writer", session_refused=True)
def passkey_remove(stage: Stage) -> None:
    key = OwnSignature(stage).key
    stage.actor.browser.delete(f"/v1/passkeys/{b64url_encode(key.credential_id)}")


@case("writer", session_refused=True)
def recovery_begin(stage: Stage) -> None:
    stage.actor.browser.post("/v1/me/recovery/begin", json={})


@case("writer", session_refused=True)
def bundle_replace(stage: Stage) -> None:
    """The person's identity sealed for one of the person's passkeys."""
    person, slot = stage.person, passkey_slot(OwnSignature(stage).key.credential_id)
    sealed = seal_bundle(secrets.token_bytes(32), person.id, slot, person.identity)
    stage.actor.browser.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": sealed})


@case("writer", session_refused=True)
def credentials_rotate(stage: Stage) -> None:
    """The person's credential key replaced, with every record sealed again."""
    suite, desk, actor, person = rotate_suite, stage.desk, stage.actor, stage.person
    _writer, stored = suite._setup(desk)
    records = [
        desk.record(
            person,
            kind,
            version=record["header"]["version"] + 1,
            epoch=2,
            author=actor,
            record_id=record["header"]["id"],
            key=desk.key_only(person, 2),
        )
        for kind, record in sorted(stored.items())
    ]
    readers = [person, stage.agent, stage.scene.device, stage.scene.other_device]
    suite._rotate(actor, 2, [desk.wrap(actor, person, 2, reader) for reader in readers], records)


@case("admin", session_refused=True)
def admin_appoint(stage: Stage) -> None:
    Appointment(stage.checkpoints, "role", by=stage.actor).send(stage.actor.browser)


@case("admin", session_refused=True)
def admin_invite(stage: Stage) -> None:
    Appointment(stage.checkpoints, "invite", by=stage.actor).send(stage.actor.browser)


@case("admin", session_refused=True)
def organization_trust(stage: Stage) -> None:
    """The person confirms the membership log of the organization."""
    stage.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.trust')")
    draft = stage.scene.draft
    draft.add("trust", stage.actor, subject=stage.person.id)
    draft.post(stage.actor)


@case("writer", session_refused=True)
def step_confirm(stage: Stage) -> None:
    """The step another agent of the person asks for."""
    asking = stored_agent(stage.hub, UUID(stage.person.id)).client(stage.hub)
    ident = required(asking.delete(victim(stage.hub, stage.person.id)))
    proof = {"assertion": OwnSignature(stage).assertion()}
    stage.actor.browser.post(f"/v1/me/step-confirmations/{ident}/confirm", json=proof)


def _private(stage: Stage) -> vault_suite._Own:
    """The person's private organization as the suites of the vault take it, with a device of its own: a person has
    only one."""
    draft = stage.private
    return vault_suite._Own(draft, draft.default_wg, stage.desk.fleet.org_device(draft))


@case("writer", session_refused=True)
def message_confirm(stage: Stage) -> None:
    """A message a session of the person holds back until the person allows it."""
    suite, desk = telegram_suite, stage.desk
    scene = suite._scene(desk, _private(stage))
    assert suite._send(stage.person, scene.item, True).status_code == 200
    operation = suite._operation(desk, scene.session)
    held, _again = suite._held(suite._use(desk, scene.own.device, scene.item, scene.session, operation))
    assert held is not None
    suite._decide(stage.actor, scene.item, operation, True)


@case("writer", session_refused=True)
def session_confirm(stage: Stage) -> None:
    """A session that wants to use an SSH key of the person."""
    suite = vault_suite
    scene = suite._ssh(stage.desk, _private(stage))
    released = suite._vm(stage.person, scene.key, scene.task, minutes=60, confirm=True)
    assert released.status_code == 200, released.text
    suite._confirm(stage.actor, scene.key, scene.session)


@case("writer", session_refused=True)
def confirmation_settings(stage: Stage) -> None:
    """Whether the person is asked: per item in a work VM, per message and per mail."""
    private = _private(stage)
    ssh, telegram = vault_suite._ssh(stage.desk, private), telegram_suite._scene(stage.desk, private)
    mailbox = mailbox_suite._mailbox(stage.desk, stage.person, [stage.scene.wg])
    vault_suite._vm(stage.actor, ssh.token, ssh.task, minutes=60)
    telegram_suite._send(stage.actor, telegram.item, True)
    mailbox_suite._write(stage.actor, mailbox)


# --- group B: the approval of production ------------------------------------------------------------------------------


@case("writer", session_refused=True)
def release_approve(stage: Stage) -> None:
    """The approval of a release (as `Release.approved` prepares it), then its canary task, which needs it. Two keys
    have to approve and the admin's did already, so the hub knows the release on every side, and the canary waits for
    nothing but the approval of the one who acts."""
    suite, checkpoints, person, admin = release_suite, stage.checkpoints, stage.person, stage.scene.admin
    suite.scene_release(checkpoints)
    stage.desk.fleet.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE kind = 'org'")
    for approver in (admin, person):
        assert grant(checkpoints, approver.id, base="main", release=True)[0] == 200
    _mailbox, device = suite.configure_mailbox(checkpoints)
    release = suite.release_text(stage.hub.clock())
    seq, proposal = device.propose(release)
    first, key = (suite.enroll(checkpoints, approver.id) for approver in (admin, person))
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(gate, "REQUIRED", 2)
        status, kept = suite.approve(checkpoints, admin, device, first, release, seq=seq, proposal_sig=proposal)
        assert (status, kept["state"]) == (200, "open"), kept
        device.deliver(release, suite.fingerprint_of(key), person.id)
        suite.approve(
            checkpoints,
            stage.actor,
            device,
            key,
            release,
            seq=seq,
            proposal_sig=proposal,
            signature=OwnSignature(stage).approval(release, key),
            deliver=False,
        )
    stage.desk.fleet.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    canary = Release(checkpoints, text.request_id(release))
    stage.actor.browser.post("/v1/tasks", json=canary.body(stage.actor))


@case("writer", session_refused=True)
def approval_passkey(stage: Stage) -> None:
    """An approval key added and removed."""
    client, signature, base = stage.actor.browser, OwnSignature(stage), "/v1/me/approval-passkeys"
    begun = client.post(f"{base}/register/begin", json={"assertion": signature.assertion()}).json()
    made = signature.key.authenticator.create(begun["options"])
    client.post(f"{base}/register/finish", json={"ceremony_id": begun["ceremony_id"], "credential": made})
    client.delete(f"{base}/{made['id']}")


@case("writer", session_refused=True)
def deploy_target(stage: Stage) -> None:
    Bench(stage.desk).create(stage.actor)


@case("writer", session_refused=True)
def deploy_sign(stage: Stage) -> None:
    """The signature of a proposed deploy, sealed for the device."""
    bench = Bench(stage.desk)
    target, device = bench.created(stage.person)
    proposal, asked = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code < 300
    signed = bench.signature(target, device, asked)
    stage.actor.browser.post(f"/v1/deploy-targets/{target}/signatures", json=signed)


# --- group C: acts on GitHub with the person's own account ------------------------------------------------------------


@case("writer", session_refused=True)
def person_act(stage: Stage) -> None:
    """A merge with the person's account. The agent names the account and sends no sealed request, as its tool does: the
    hub takes one in the body only from the person's browser (ADR-3726)."""
    acts = Acts(stage.checkpoints, sealer=stage.desk)
    if stage.as_agent:
        acts.ask("merge", actor=stage.actor, request=None)
    else:
        acts.ask("merge", actor=stage.actor)


# --- group D: screens, bridges and secrets ----------------------------------------------------------------------------


@case("writer", session_refused=True)
def screen_pass(stage: Stage) -> None:
    request = screen_suite._open(stage.desk, stage.person, slot=uuid7())
    stage.actor.browser.post(f"/v1/vnc/{request}/passes", json={})


@case("writer", session_refused=True)
def screen_open(stage: Stage) -> None:
    desk, actor = stage.desk, stage.actor
    desk.send(actor, desk.request(actor, stage.scene.device, "vnc.open", body={"kind": "login", "id": uuid7()}))


@case("writer", session_refused=True, like="local")
def laptop_bridge(stage: Stage) -> None:
    """The program on the person's laptop: switched on, it takes a command of the person's task and answers it."""
    suite, desk, private = hostbridge_suite, stage.desk, stage.private
    device = desk.fleet.org_device(private)
    task = suite._task(desk, private.default_wg, stage.person)
    session = suite._session(desk, task, device.id)
    bridge = cast(Any, SimpleNamespace(actor=stage.actor))
    scene = suite.Scene(desk, stage.person, private, private.default_wg, device, bridge, task, session)
    assert scene.release().status_code == 200
    scene.switch(True)
    operation = scene.operation()
    assert scene.answered(operation) == {"outcome": "pending"}
    scene.poll()
    scene.answer(operation, answer=scene.envelope(operation))


@case("admin", session_refused=True)
def organization_login_shown(stage: Stage) -> None:
    """The organization's provider login, shown to the person who opened it."""
    org_owned_suite._first_key(stage.studio, stage.agent)
    record = org_kas_suite._stored(stage.studio)
    org_kas_suite._reveal(stage.actor, stage.studio, 1, record)


@case("admin", session_refused=True)
def organization_key_with_login(stage: Stage) -> None:
    """The organization's key replaced while its provider login is stored."""
    suite, studio, actor, scene = org_kas_suite, stage.studio, stage.actor, stage.scene
    org_owned_suite._first_key(studio, stage.agent)
    record = suite._stored(studio)
    again = suite._org_record(studio, record, 2, actor, epoch=2, body=suite.STORED_BODY)
    suite._rotate_as(studio, actor, 2, [scene.device, scene.other_device, stage.person, stage.agent], [again])


@case("writer")
def led_task(stage: Stage) -> None:
    """A task another orchestrator of the person leads, changed by the person beside it."""
    tasks, actor, ident = Tasks(stage.scene), stage.actor, new_id()
    assert tasks.create(stage.person, ident).status_code == 200
    lead(stage, ident)
    actor.browser.put(f"/v1/tasks/{ident}/fields", json={"urgency": "high"})
    tasks.prompt(actor, ident)
    actor.browser.post(f"/v1/tasks/{ident}/close", json={})
