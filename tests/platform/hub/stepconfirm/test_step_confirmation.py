"""U-HUB-stepconfirm (ADR-1750 gap G1, the decision of 2026-12-19): one requirement for both kinds of agent of a user.

End to end through the hub's HTTP app: while the feature `step_confirmation` is on, a local agent and the hosted
orchestrator of a user with a passkey are both refused a step of the person (`403 confirmation_required`), both
admitted exactly once after the person confirmed exactly that request with a fresh passkey assertion, and refused
again on its reuse, for another body, another target, after the expiry and after a decline; another user's
confirmation never admits; an agent of a session that is no hosted orchestrator keeps the refusal; no agent confirms;
with the switch off and for an account without a passkey the gate is as before. The step of these tests is the revoke
of another agent of the user (`DELETE /v1/me/agents/{agent_id}`, a route of `agents.scope.ORCHESTRATOR_EXCEPTIONS`).
"""

from __future__ import annotations

import json
import re
import secrets
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub import features
from agent_hub.agents import scope
from agent_hub.agents.routes import AgentConfirm
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.orgs import appoint, logs
from agent_hub.orgs import routes as org_routes
from agent_hub.stepconfirm import gate
from agent_hub.vault.routes import VmBody
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.auth.authenticator import FakeAuthenticator, FakeCredential, point_of
from tests.platform.hub.conftest import HubHarness, SignedClient, uuid7
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.events.explained import searches
from tests.platform.hub.invites.support import expires_in, package_of
from tests.platform.hub.merging.support import hosted_client, local_client, session_client
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.orgs.test_admit import Anchors
from tests.platform.hub.orgs.test_admit import _admit as add_admit
from tests.platform.hub.orgs.test_admit import _wraps as admit_wraps
from tests.platform.hub.walking import refused, walk

NO_CONTRACT = {"contract": False}
WITHOUT_STEP = Switches(features.LOCAL, frozenset(features.FEATURES) - {features.STEP_CONFIRMATION})
"""A hub with every feature on but `step_confirmation`."""


class Person:
    """The user `user_id` with a browser session and a passkey whose assertions the test signs."""

    def __init__(self, hub: HubHarness, user_id: str, browser: SignedClient) -> None:
        self.hub, self.user_id, self.browser = hub, user_id, browser
        public = hub.config.public
        self.authenticator = FakeAuthenticator(public.origin, public.rp_id)
        key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = secrets.token_bytes(16)
        self.authenticator.credentials[self.credential_id] = FakeCredential(
            self.credential_id, key, b"", secrets.token_bytes(32)
        )
        with hub.pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (self.credential_id, UUID(user_id), point_of(key), hub.clock(), hub.clock()),
            )

    def assertion(self) -> dict[str, str]:
        """A fresh assertion over the challenge of `POST /v1/me/recovery/begin`."""
        started = self.browser.post("/v1/me/recovery/begin", json={})
        assert started.status_code == 200, started.text
        body = started.json()
        signed = self.authenticator.get(self.credential_id, b64url_decode(body["challenge"]) or b"")
        return {
            "ceremony_id": body["ceremony_id"],
            "credential_id": b64url_encode(self.credential_id),
            "authenticator_data": b64url_encode(signed["authenticator_data"]),
            "client_data_json": b64url_encode(signed["client_data_json"]),
            "signature": b64url_encode(signed["signature"]),
        }

    def confirm(self, confirmation_id: str) -> Any:
        path = f"/v1/me/step-confirmations/{confirmation_id}/confirm"
        return self.browser.post(path, json={"assertion": self.assertion()})


def person(checkpoints: Checkpoints) -> Person:
    writer = checkpoints.scene.writer
    return Person(checkpoints.outbox.hub, writer.id, writer.browser)


def victim(hub: HubHarness, user: str) -> str:
    """The path of the step: revoking another agent of `user`."""
    return f"/v1/me/agents/{stored_agent(hub, UUID(user)).agent_id}"


def required(response: Any) -> str:
    """The confirmation a `403 confirmation_required` names."""
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["error"] == "confirmation_required", body
    assert set(body["detail"]) == {"confirmation_id", "expires_at"}
    return str(body["detail"]["confirmation_id"])


def rows(hub: HubHarness, query: str, *params: object) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_both_sides_are_admitted_once_after_the_persons_confirmation(checkpoints: Checkpoints, side: str) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = (local_client if side == "local" else hosted_client)(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    first = required(agent.delete(path))
    assert required(agent.delete(path)) == first  # the identical open request is named again
    listed = owner.browser.get("/v1/me/step-confirmations").json()["confirmations"]
    assert [(item["confirmation_id"], item["method"], item["route"], item["target"]) for item in listed] == [
        (first, "DELETE", "/v1/me/agents/{agent_id}", path)
    ]
    assert agent.get("/v1/me/step-confirmations").json()["confirmations"] == listed  # agents read the same list
    confirmed = owner.confirm(first)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["outcome"] == "confirmed"
    assert owner.browser.get("/v1/me/step-confirmations").json()["confirmations"] == []
    admitted = agent.delete(path)
    assert admitted.status_code == 200, admitted.text
    # single use: the repetition is refused again with a new confirmation
    assert required(agent.delete(path)) != first
    steps = rows(
        hub,
        "SELECT detail->>'step', agent_id IS NOT NULL FROM hub.audit WHERE action = %s AND target_id = %s ORDER BY seq",
        gate.AUDIT,
        first,
    )
    assert steps == [("requested", True), ("confirmed", False), ("used", True)]
    assert rows(hub, "SELECT used_at IS NOT NULL, proven_by FROM hub.step_confirmation WHERE id = %s", UUID(first)) == [
        (True, b64url_encode(owner.credential_id))
    ]


def test_the_confirmation_of_a_revoked_agent_admits_nothing(checkpoints: Checkpoints) -> None:
    """ADR-4880: a revocation ends the confirmations its agent has not used, also for a request that passed the hub's
    entry just before it."""
    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(hub, owner.user_id)))
    assert owner.confirm(ident).status_code == 200
    acting = agent.key.principal.attributes["agent_id"]
    bound = rows(hub, "SELECT method, target, request_sha256 FROM hub.step_confirmation WHERE id = %s", UUID(ident))[0]
    request = (hub.clock(), UUID(owner.user_id), acting, *bound, hub.clock())
    assert owner.browser.delete(f"/v1/me/agents/{acting}").status_code == 200
    assert rows(hub, gate._CONSUME, *request) == []
    with hub.pool.connection() as connection:  # the same request while the agent is active
        connection.execute(
            "UPDATE hub.agent SET state = 'active', revoked_at = NULL, revoked_reason = NULL, bundle_ct = %s"
            " WHERE id = %s",
            (bytes(64), acting),
        )
    assert rows(hub, gate._CONSUME, *request) == [(UUID(ident),)]


def test_another_body_or_target_is_not_admitted(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    path, other = victim(hub, owner.user_id), victim(hub, owner.user_id)
    ident = required(agent.delete(path))
    assert owner.confirm(ident).status_code == 200
    with_body = agent.request("DELETE", path, json={}, extensions=NO_CONTRACT)
    assert required(with_body) != ident
    assert required(agent.delete(other)) != ident
    assert agent.delete(path).status_code == 200  # the confirmed exact request still passes once


def test_the_person_sees_the_decisive_fields_of_the_body(checkpoints: Checkpoints) -> None:
    """What the body decides reaches the person's list before the passkey confirmation: a body that allows and one that
    refuses are two confirmations with different fields, and text of the body never leaves the hub."""
    owner = person(checkpoints)
    hub = owner.hub
    agent = hosted_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    allow = required(agent.request("DELETE", path, json={"allow": True, "note": "secret"}, extensions=NO_CONTRACT))
    refuse = required(agent.request("DELETE", path, json={"allow": False}, extensions=NO_CONTRACT))
    plain = required(agent.delete(path))
    answer = owner.browser.get("/v1/me/step-confirmations").json()
    listed = {item["confirmation_id"]: item["fields"] for item in answer["confirmations"]}
    assert listed == {allow: {"allow": True}, refuse: {"allow": False}, plain: {}}
    assert "secret" not in str(rows(hub, "SELECT fields FROM hub.step_confirmation WHERE id = %s", UUID(allow)))
    decided = owner.confirm(allow).json()
    assert decided["fields"] == {"allow": True}


def test_the_decisive_fields_are_the_safe_scalars_of_a_json_object_body() -> None:
    """Booleans, integers within the safe range, null and UUIDs of the top level, at most `FIELDS_MAX`; text, floats,
    nested values, odd names and a body that is no JSON object give none."""
    ident = "0193d5c4-8f00-7000-8000-000000000001"
    body = (
        b'{"allow": true, "minutes": 30, "task_id": null, "item": "' + ident.encode() + b'", "text": "x",'
        b' "rate": 1.5, "nested": {"a": 1}, "Upper": true, "big": 9007199254740992}'
    )
    assert gate.decisive(body) == {"allow": True, "minutes": 30, "task_id": None, "item": ident}
    many = "{" + ", ".join(f'"f{index}": true' for index in range(gate.FIELDS_MAX + 4)) + "}"
    assert list(gate.decisive(many.encode())) == [f"f{index}" for index in range(gate.FIELDS_MAX)]
    for other in (b"", b"[true]", b"not json", b"\xff", b"[" * 100_000):
        assert gate.decisive(other) == {}
    assert gate.Step.of("PUT", "/v1/x", b"/v1/x", b"", b'{"confirm": false}').fields == {"confirm": False}


REPO = Path(__file__).resolve().parents[4]
CONTRACTS = REPO / "contracts"
DECISIVE_TYPES = frozenset({"boolean", "integer", "null", "uuid"})


def _kinds(spec: object, base: Path) -> set[str]:
    """The kinds a contract property can take, its `$ref`s resolved: a JSON type, or `uuid` for the UUID text."""
    if not isinstance(spec, dict):
        return set()
    found: set[str] = set()
    ref = spec.get("$ref")
    if isinstance(ref, str):
        file, _, pointer = ref.partition("#")
        target = (base / file).resolve() if file else base
        name = pointer.rsplit("/", 1)[-1]
        if name == "uuid":
            found.add("uuid")
        else:
            document = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
            found |= _kinds(document.get("$defs", {}).get(name), target.parent)
    if isinstance(spec.get("type"), str):
        found.add(spec["type"])
    for key in ("anyOf", "oneOf"):
        for item in spec.get(key, []):
            found |= _kinds(item, base)
    return found


def _step_properties() -> dict[tuple[str, str], tuple[dict[str, set[str]], set[str]]]:
    """Each step of the person (and the trust entry) with a request contract: its properties' kinds, its required."""
    index = json.loads((CONTRACTS / "api" / "INDEX.json").read_text(encoding="utf-8"))
    requests = {(item["method"], item["path"]): item["request"] for item in index["endpoints"]}
    found = {}
    for step in [*scope.ORCHESTRATOR_EXCEPTIONS, ("POST", org_routes.LOG_ROUTE)]:
        request = requests.get(step)
        if request is None or step == gate.ACT:  # its confirmation shows the whole act, not decisive fields (`act`)
            continue
        path = CONTRACTS / request
        schema = json.loads(path.read_text(encoding="utf-8"))
        kinds = {name: _kinds(spec, path.parent) for name, spec in schema.get("properties", {}).items()}
        found[step] = (kinds, set(schema.get("required", [])))
    return found


def test_every_default_a_step_fills_in_is_shown_to_the_person() -> None:
    """For each step of the person (and the trust entry), every optional boolean or integer field of its request
    contract (also one declared through `$ref`) has its default in `gate.DEFAULTS`, so a field the agent leaves out
    still reaches the person's list; a new step or a new optional field is red here until it is named."""
    found: dict[tuple[str, str], set[str]] = {}
    for step, (kinds, required) in _step_properties().items():
        optional = {name for name, kind in kinds.items() if name not in required and kind & {"boolean", "integer"}}
        if optional:
            found[step] = optional
    assert found == {step: set(values) for step, values in gate.DEFAULTS.items()}
    assert dict(gate.DEFAULTS[("PUT", "/v1/vault/items/{id}/vm")]) == {
        "minutes": VmBody.model_fields["minutes"].default,
        "confirm": VmBody.model_fields["confirm"].default,
    }
    assert dict(gate.DEFAULTS[("POST", "/v1/me/agents")]) == {"gen": AgentConfirm.model_fields["gen"].default}
    assert dict(gate.DEFAULTS[("POST", org_routes.LOG_ROUTE)]) == {"session_vm_cpus": None}


def test_every_field_a_step_can_show_has_words_in_the_web_client() -> None:
    """Every decisive field a step of the person can show (a top-level property of its request contract that can be a
    boolean, an integer, null or a UUID) and every one the hub adds for a request that makes an admin (`appoint.SHOWN`)
    is named in the web client's `FIELD_WORDS` and has words in both catalogs, so the person never reads an internal
    name; a new field is red here until it has words."""
    decisive = {
        name
        for kinds, _required in _step_properties().values()
        for name, kind in kinds.items()
        if kind and kind <= DECISIVE_TYPES
    } | appoint.SHOWN
    source = (REPO / "web" / "src" / "core" / "account" / "stepConfirmations.ts").read_text(encoding="utf-8")
    listed = source.split("FIELD_WORDS", 1)[1].split("]);", 1)[0]
    words = set(re.findall(r"'([a-z_]+)'", listed))
    assert words == decisive
    for language in ("en", "de"):
        catalog = REPO / "web" / "src" / "core" / "i18n" / "lazy" / f"confirmations.{language}.json"
        keys = json.loads(catalog.read_text(encoding="utf-8"))
        assert {key.removeprefix("field.") for key in keys if key.startswith("field.")} == decisive, language


def test_a_field_the_agent_leaves_out_is_named_with_the_default_the_handler_takes() -> None:
    route = "/v1/vault/items/{id}/vm"
    ident = "0193d5c4-8f00-7000-8000-000000000001"
    sparse = gate.Step.of("PUT", route, b"/v1/vault/items/a/vm", b"", b'{"task_id": "' + ident.encode() + b'"}')
    assert sparse.fields == {"task_id": ident, "minutes": 480, "confirm": False}
    full = gate.Step.of("PUT", route, b"/v1/vault/items/a/vm", b"", b'{"task_id": null, "minutes": 5, "confirm": true}')
    assert full.fields == {"task_id": None, "minutes": 5, "confirm": True}
    assert gate.Step.of("PUT", route, b"/v1/vault/items/a/vm", b"", b"[]").fields == {}
    assert gate.decisive(b'{"a": true}', {"b": 1}) == {"a": True, "b": 1}


def test_an_expired_confirmation_admits_nothing(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = hosted_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    open_one = required(agent.delete(path))
    hub.clock.advance(gate.TTL.total_seconds() + 1)
    late = owner.confirm(open_one)
    assert (late.status_code, late.json()["error"]) == (409, "conflict")
    confirmed = required(agent.delete(path))
    assert confirmed != open_one
    assert owner.confirm(confirmed).status_code == 200
    hub.clock.advance(gate.TTL.total_seconds() + 1)
    assert required(agent.delete(path)) not in (open_one, confirmed)


@pytest.mark.parametrize("decider", ["person", "agent"])
def test_a_declined_request_is_refused_until_it_expires(checkpoints: Checkpoints, decider: str) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    ident = required(agent.delete(path))
    who = owner.browser if decider == "person" else agent
    declined = who.post(f"/v1/me/step-confirmations/{ident}/decline", json={})
    assert declined.status_code == 200, declined.text
    assert declined.json()["outcome"] == "declined"
    refused = agent.delete(path)
    assert refused.status_code == 403
    assert refused.json() == {"error": "forbidden", "detail": {"reason": "confirmation_declined"}}
    assert owner.confirm(ident).status_code == 409  # a decided one is never confirmed afterwards
    hub.clock.advance(gate.TTL.total_seconds() + 1)
    required(agent.delete(path))


def test_another_users_confirmation_never_admits(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    admin = checkpoints.scene.admin
    stranger = Person(hub, admin.id, admin.browser)
    agent = local_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    ident = required(agent.delete(path))
    foreign = stranger.confirm(ident)
    assert (foreign.status_code, foreign.json()["error"]) == (404, "not_found")
    assert stranger.browser.get("/v1/me/step-confirmations").json()["confirmations"] == []
    # the stranger's own agent's request on the same path, confirmed by the stranger, admits only that agent
    theirs = local_client(checkpoints, admin.id)
    own = required(theirs.delete(path))
    assert stranger.confirm(own).status_code == 200
    assert required(agent.delete(path)) == ident


def test_an_agent_of_a_session_that_is_no_hosted_orchestrator_keeps_the_refusal(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = session_client(checkpoints, owner.user_id)
    refused = agent.delete(victim(owner.hub, owner.user_id))
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert rows(owner.hub, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]


def test_no_agent_confirms_a_step(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = hosted_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(owner.hub, owner.user_id)))
    for client in (agent, local_client(checkpoints, owner.user_id)):
        tried = client.post(f"/v1/me/step-confirmations/{ident}/confirm", json={"assertion": owner.assertion()})
        assert (tried.status_code, tried.json()) == (403, {"error": "forbidden"})


def test_an_account_without_a_passkey_keeps_the_gate_as_before(checkpoints: Checkpoints) -> None:
    hub = checkpoints.outbox.hub
    user = str(uuid7(hub.clock()))
    local = stored_agent(hub, UUID(user)).client(hub)
    assert local.delete(victim(hub, user)).status_code == 200
    hosted = hosted_client(checkpoints, user)
    refused = hosted.delete(victim(hub, user))
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert rows(hub, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]


@pytest.mark.parametrize("switches", [WITHOUT_STEP], ids=["step-confirmation-off"])
def test_with_the_switch_off_the_gate_is_as_before(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    assert local_client(checkpoints, owner.user_id).delete(victim(hub, owner.user_id)).status_code == 200
    hosted = hosted_client(checkpoints, owner.user_id)
    refused = hosted.delete(victim(hub, owner.user_id))
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    gone = owner.browser.get("/v1/me/step-confirmations", extensions=NO_CONTRACT)
    assert gone.status_code == 404
    assert rows(hub, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]


def test_no_confirmation_is_spent_while_a_log_of_the_person_is_left_to_verify(checkpoints: Checkpoints) -> None:
    """The start of the hub left the membership logs out: the step is refused for now before its confirmation is
    consumed, and the same request passes once they are verified."""
    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    ident = required(agent.delete(path))
    assert owner.confirm(ident).status_code == 200
    logs.ORG_LOGS.clear()
    logs.LATER.begin(hub.pool, hub.config.platform_root_key)
    try:
        refused = agent.delete(path)
        assert (refused.status_code, refused.headers["retry-after"]) == (503, "1")
        assert rows(hub, "SELECT used_at FROM hub.step_confirmation WHERE id = %s", UUID(ident)) == [(None,)]
        deadline = time.monotonic() + 10
        while (admitted := agent.delete(path)).status_code == 503:
            assert time.monotonic() < deadline
            time.sleep(0.005)
        assert admitted.status_code == 200, admitted.text
    finally:
        logs.LATER.stop()


def test_a_log_that_cannot_be_read_does_not_hold_a_step_up_for_good(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step that needs no log passes although the platform log does not verify: it is refused for now only until
    `LATER_TRIES` attempts failed."""

    def damaged(*_args: object) -> None:
        raise logs.StoredLogInvalid("the stored platform log does not verify")

    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    path = victim(hub, owner.user_id)
    logs.ORG_LOGS.clear()
    monkeypatch.setattr(logs, "platform_state", damaged)
    logs.LATER.begin(hub.pool, hub.config.platform_root_key)
    try:
        deadline = time.monotonic() + 10
        refused = 0
        while (answer := agent.delete(path)).status_code == 503:
            refused += 1
            assert time.monotonic() < deadline
            time.sleep(0.005)
        assert refused >= logs.LATER_TRIES
        assert owner.confirm(required(answer)).status_code == 200
        assert agent.delete(path).status_code == 200
    finally:
        logs.LATER.stop()


TRUST = {"expected_seq": 0, "entries": [{"body": {"type": "trust"}}], "wraps": [], "events": []}
"""A batch of the org log with the person's confirmation of an organization (`org catch-up --trust`)."""


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_the_trust_of_an_organization_needs_the_persons_confirmation(
    checkpoints: Checkpoints, side: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v1/orgs/{org}/log` with a `trust` entry (`agent_hub.orgs.routes.post_log`): refused for both sides until
    the person confirmed exactly that batch, then admitted to the append once; a batch without one is not gated."""
    appended: list[object] = []

    def recorded(_context: Any, _org: Any, _appender: Any, body: Any) -> Any:
        appended.append(body)
        raise HubError("conflict")

    monkeypatch.setattr(org_routes, "_append", recorded)
    owner = person(checkpoints)
    agent = (local_client if side == "local" else hosted_client)(checkpoints, owner.user_id)
    path = f"/v1/orgs/{checkpoints.scene.org}/log"
    ident = required(agent.post(path, json=TRUST, extensions=NO_CONTRACT))
    assert appended == []
    listed = owner.browser.get("/v1/me/step-confirmations").json()["confirmations"]
    assert [(item["route"], item["target"]) for item in listed] == [("/v1/orgs/{org}/log", path)]
    other = dict(TRUST, entries=[{"body": {"type": "wg_rename"}}])
    agent.post(path, json=other, extensions=NO_CONTRACT)
    assert len(appended) == 1  # no trust entry: the batch goes on to the append without a confirmation
    appended.clear()
    assert owner.confirm(ident).status_code == 200
    admitted = agent.post(path, json=TRUST, extensions=NO_CONTRACT)
    assert (admitted.status_code, admitted.json()["error"]) == (409, "conflict")  # the recorded append's answer
    assert len(appended) == 1
    assert required(agent.post(path, json=TRUST, extensions=NO_CONTRACT)) != ident


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_org_catch_up_trust_end_to_end(checkpoints: Checkpoints, side: str) -> None:
    """`org catch-up --trust` end to end (ADR-082 section 9.1, ADR-1750 gap G1): the agent submits the person's signed
    `trust` entry of a real organization through `POST /v1/orgs/{org}/log`; the hub refuses it with
    `confirmation_required` and appends nothing, the person confirms exactly that batch with a passkey assertion, the
    agent's identical batch is then appended to the log once (`log.trust` audited, the confirmation `used`), and a
    further `trust` needs a confirmation of its own."""
    scene = checkpoints.scene
    admin = scene.admin
    owner = Person(checkpoints.outbox.hub, admin.id, admin.browser)
    hub = owner.hub
    with hub.pool.connection() as connection, connection.transaction():  # every runner of the org reads `trust`
        connection.execute("UPDATE hub.device SET features = array_append(features, 'log.trust')")
    agent = (local_client if side == "local" else hosted_client)(checkpoints, owner.user_id)
    draft = scene.draft
    head = draft.submitted
    draft.add("trust", admin, subject=admin.id)
    ident = required(draft.post(admin, client=agent))
    assert draft.submitted == head
    trusts = "SELECT count(*) FROM hub.membership_entry WHERE org_id = %s AND type = 'trust'"
    assert rows(hub, trusts, UUID(draft.id)) == [(0,)]
    assert owner.confirm(ident).status_code == 200
    appended = draft.post(admin, client=agent)
    assert appended.status_code == 200, appended.text
    assert draft.submitted == head + 1
    assert rows(hub, trusts, UUID(draft.id)) == [(1,)]
    trusted = rows(hub, "SELECT agent_id FROM hub.audit WHERE action = 'log.trust' AND actor_id = %s", UUID(admin.id))
    assert [agent_id is not None for (agent_id,) in trusted] == [True]  # appended once, by the agent for the person
    steps = rows(
        hub,
        "SELECT detail->>'step', detail->>'route' FROM hub.audit WHERE action = %s AND target_id = %s ORDER BY seq",
        gate.AUDIT,
        ident,
    )
    assert steps == [
        ("requested", "/v1/orgs/{org}/log"),
        ("confirmed", "/v1/orgs/{org}/log"),
        ("used", "/v1/orgs/{org}/log"),
    ]
    # a new agent of the same side: the append ends a session orchestrator in an organization that is not private
    # (`orchestrator.revoke_unfit`), and the scene's organization is a public one
    again = (local_client if side == "local" else hosted_client)(checkpoints, owner.user_id)
    draft.add("trust", admin, subject=admin.id)
    assert required(draft.post(admin, client=again)) != ident
    draft.drop_pending()


APPOINTING = ("invite", "admit", "role")
"""The three entries that make an admin of an organization (`agent_hub.orgs.appoint`)."""


class Appointment:
    """The scene's admin makes an admin with an entry of `kind`; `body` is the request, sent byte for byte again. `by`:
    the admin's agent with an identity of its own, which signs the entry itself (kinds `invite` and `role`)."""

    def __init__(self, checkpoints: Checkpoints, kind: str, role: str = "admin", *, by: Actor | None = None) -> None:
        scene = checkpoints.scene
        admin, draft = by or scene.admin, scene.draft
        self.draft, self.kind = draft, kind
        self.owner = Person(checkpoints.outbox.hub, scene.admin.id, scene.admin.browser)
        self.path = f"/v1/orgs/{draft.id}/{'invites' if kind == 'invite' else 'log'}"
        self.account: str | None = None
        if kind == "invite":
            found = draft.invite(admin, role=role, expires=expires_in(draft.world, 3600))
            self.body: dict[str, Any] = {
                "entry": draft.entries[-1],
                "package_ct": package_of(draft, found, [draft.default_wg]),
            }
            return
        wraps: list[dict[str, Any]] = []
        if kind == "admit":
            with self.owner.hub.pool.connection() as connection:  # every runner of the org reads `admit`
                connection.execute("UPDATE hub.device SET features = array_append(features, 'log.admit')")
            anchors = Anchors(draft.world)
            by_seq, seq = anchors.certify(admin), anchors.certify(scene.stranger)
            add_admit(draft, admin, by_seq, scene.stranger, seq, role=role)
            wraps = admit_wraps(draft, admin, scene.stranger)
            self.account = scene.stranger.id
        else:
            draft.add("role", admin, subject=scene.writer.id, role=role)
            self.account = scene.writer.id
        self.body = {"expected_seq": draft.submitted, "entries": draft.pending(), "wraps": wraps, "events": []}

    def send(self, client: Any) -> Any:
        return client.post(self.path, json=self.body)

    def appended(self) -> int:
        """How many entries of this request the organization's log holds."""
        query = "SELECT count(*) FROM hub.membership_entry WHERE org_id = %s AND seq >= %s"
        return int(rows(self.owner.hub, query, UUID(self.draft.id), self.draft.submitted)[0][0])


HUMAN_ONLY = {"error": "forbidden", "detail": {"reason": "human_only"}}


@pytest.mark.parametrize("kind", APPOINTING)
def test_the_hosted_orchestrator_makes_an_admin_with_the_persons_confirmation(
    checkpoints: Checkpoints, kind: str
) -> None:
    """An entry that makes an admin (ADR-1528 section 3, `orgs.routes.admin_gate`): the hosted orchestrator's request is
    refused and nothing appended until the person, who sees that it makes an admin and of which account, confirmed
    exactly it; then it is appended once."""
    made = Appointment(checkpoints, kind)
    agent = hosted_client(checkpoints, made.owner.user_id)
    ident = required(made.send(agent))
    assert required(made.send(agent)) == ident
    assert made.appended() == 0
    [listed] = made.owner.browser.get("/v1/me/step-confirmations").json()["confirmations"]
    assert (listed["confirmation_id"], listed["target"]) == (ident, made.path)
    fields = {name: listed["fields"][name] for name in appoint.SHOWN & set(listed["fields"])}
    assert fields == {"makes_admin": True} | ({} if made.account is None else {"account": made.account})
    assert made.owner.confirm(ident).status_code == 200
    response = made.send(agent)
    assert response.status_code == 200, response.text
    assert made.appended() == 1


@pytest.mark.parametrize("kind", APPOINTING)
def test_another_session_makes_no_admin_and_the_person_and_a_local_agent_as_before(
    checkpoints: Checkpoints, kind: str
) -> None:
    """An agent of a session that is no hosted orchestrator is refused (E-72); a local agent (for an invitation the
    browser session follows with one of its own) needs no confirmation, as before."""
    made = Appointment(checkpoints, kind)
    refused = made.send(session_client(checkpoints, made.owner.user_id))
    assert (refused.status_code, refused.json()) == (403, HUMAN_ONLY)
    assert made.appended() == 0
    response = made.send(local_client(checkpoints, made.owner.user_id))
    assert response.status_code == 200, response.text
    assert made.appended() == 1
    assert rows(made.owner.hub, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]


@pytest.mark.parametrize("kind", APPOINTING)
def test_the_browser_session_makes_an_admin_as_before(checkpoints: Checkpoints, kind: str) -> None:
    made = Appointment(checkpoints, kind)
    response = made.send(made.owner.browser)
    assert response.status_code == 200, response.text
    assert rows(made.owner.hub, "SELECT count(*) FROM hub.step_confirmation") == [(0,)]


@pytest.mark.parametrize("kind", ["invite", "admit"])
def test_a_session_still_adds_a_member(checkpoints: Checkpoints, kind: str) -> None:
    made = Appointment(checkpoints, kind, role="member")
    response = made.send(session_client(checkpoints, made.owner.user_id))
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("switches", [WITHOUT_STEP], ids=["step-confirmation-off"])
@pytest.mark.parametrize("kind", APPOINTING)
def test_without_a_possible_confirmation_the_hosted_orchestrator_makes_no_admin(
    checkpoints: Checkpoints, kind: str
) -> None:
    made = Appointment(checkpoints, kind)
    refused = made.send(hosted_client(checkpoints, made.owner.user_id))
    assert (refused.status_code, refused.json()) == (403, HUMAN_ONLY)
    assert made.appended() == 0
    assert made.send(local_client(checkpoints, made.owner.user_id)).status_code == 200


def test_one_confirmation_decides_one_admin() -> None:
    """A second admin or a `trust` entry in the batch and a subject that is no account ID are refused; an entry of any
    other shape makes no admin here (the log rules judge it)."""
    ident = "0193d5c4-8f00-7000-8000-000000000001"
    role = {"type": "role", "subject": ident, "role": "admin"}
    assert appoint.shown([{"type": "wg_rename"}, role]) == {"makes_admin": True, "account": ident}
    assert appoint.shown([{"type": "invite", "role": "admin"}]) == {"makes_admin": True}
    for bodies in ([], [None], [{"type": ["role"], "role": "admin"}], [dict(role, role="member")]):
        assert appoint.shown(cast(list[object], bodies)) is None
    for bodies, index in (
        ([role, role], 1),
        ([{"type": "trust"}, role], 0),
        ([{"type": "wg_rename"}, dict(role, subject="x")], 1),
    ):
        with pytest.raises(HubError) as refused:
            appoint.shown(cast(list[object], bodies))
        assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": [f"/entries/{index}"]})


def test_the_hosted_orchestrator_needs_no_more_than_a_local_agent(checkpoints: Checkpoints) -> None:
    """Parity: the same request of both sides needs the same one confirmation, and each its own."""
    owner = person(checkpoints)
    hub = owner.hub
    path = victim(hub, owner.user_id)
    local, hosted = local_client(checkpoints, owner.user_id), hosted_client(checkpoints, owner.user_id)
    mine, its = required(local.delete(path)), required(hosted.delete(path))
    assert mine != its  # bound to the agent: one agent's confirmation never admits the other
    assert owner.confirm(its).status_code == 200
    assert required(local.delete(path)) == mine
    assert hosted.delete(path).status_code == 200
    created = rows(hub, "SELECT expires_at - created_at FROM hub.step_confirmation WHERE id = %s", UUID(mine))
    assert created == [(timedelta(minutes=5),)]


def test_a_step_is_bound_to_its_query_and_a_target_too_long_is_refused() -> None:
    """The target a confirmation is bound to is the path with its query; one over `TARGET_BYTES` is refused before a
    row exists (`400 request_invalid`), so no confirmation is stored for a target the person could not read."""
    route = "/v1/me/agents/{agent_id}"
    plain = gate.Step.of("DELETE", route, b"/v1/me/agents/a", b"", b"")
    queried = gate.Step.of("DELETE", route, b"/v1/me/agents/a", b"all=1", b"")
    assert (plain.target, queried.target) == ("/v1/me/agents/a", "/v1/me/agents/a?all=1")
    other_body = gate.Step.of("DELETE", route, b"/x", b"", b"{}")
    assert plain.request_sha256 == queried.request_sha256 != other_body.request_sha256
    longest = b"/v1/me/agents/" + b"a" * (gate.TARGET_BYTES - len(b"/v1/me/agents/"))
    assert gate.Step.of("DELETE", route, longest, b"", b"").target == longest.decode()
    with pytest.raises(HubError) as refused:
        gate.Step.of("DELETE", route, longest + b"a", b"", b"")
    assert refused.value.code == "request_invalid"


def test_a_step_binds_the_path_as_the_agent_sent_it() -> None:
    """The target stays percent-encoded, as the agent sent it and as the contract's `target` names it (printable ASCII
    without the space); a path with other bytes is refused before a row exists, so the person never confirms a decoded
    path that differs from the request."""
    route = "/v1/passkeys/{credential_id}"
    assert gate.Step.of("DELETE", route, b"/v1/passkeys/a%20b", b"", b"").target == "/v1/passkeys/a%20b"
    for raw in (b"/v1/passkeys/a b", "/v1/passkeys/é".encode(), b"/v1/passkeys/a\x7f"):
        with pytest.raises(HubError) as refused:
            gate.Step.of("DELETE", route, raw, b"", b"")
        assert refused.value.code == "request_invalid"
    assert gate.raw_path({"raw_path": b"/v1/passkeys/a%20b?x=1", "path": "/v1/passkeys/a b"}) == b"/v1/passkeys/a%20b"
    assert gate.raw_path({"path": "/v1/passkeys/a"}) == b"/v1/passkeys/a"


def test_the_open_confirmations_are_read_by_pages(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path = "/v1/me/step-confirmations"
    assert walk(owner.browser, path, "confirmations", limit=2) == ([], {0})
    for _ in range(3):
        required(agent.delete(victim(owner.hub, owner.user_id)))
    whole = owner.browser.get(path).json()
    assert (len(whole["confirmations"]), sorted(whole)) == (3, ["confirmations", "cut"])
    for limit in (1, 2, 3):
        assert walk(owner.browser, path, "confirmations", limit=limit) == (whole["confirmations"], {3})
    assert refused(owner.browser, path, before="x") == ["/before"]
    assert refused(owner.browser, path, limit="0") == []


def test_the_open_confirmations_are_ordered_and_searched_by_the_hub(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LISTS-VIEWS: the order by the time they expire, and a search in the method, the route and the target of the
    person's own open ones."""
    owner, other = person(checkpoints), checkpoints.scene.reader.id
    targets = [victim(owner.hub, owner.user_id) for _ in range(3)]
    for target in targets:
        required(local_client(checkpoints, owner.user_id).delete(target))
        owner.hub.clock.advance(1)
    required(local_client(checkpoints, other).delete(victim(owner.hub, other)))
    path = "/v1/me/step-confirmations"

    def found(**query: str) -> list[str]:
        body = owner.browser.get(path, params=query).json()
        assert body["total"] == len(body["confirmations"])
        return [row["target"] for row in body["confirmations"]]

    def searched(client: Any, **body: Any) -> tuple[list[str], str | None]:
        page = client.post(f"{path}/search", json=body).json()
        assert "total" not in page  # a search names no number (E-101)
        return [row["target"] for row in page["confirmations"]], page["next_before"]

    whole = found(limit="50")
    assert len(whole) == 3
    assert found(sort="newest") == whole
    assert found(sort="oldest") == whole[::-1]
    # the method, whatever its case; the person's agents search the same list
    for client in (owner.browser, local_client(checkpoints, owner.user_id)):
        assert searched(client, q="delete") == (whole, None)
    assert searched(owner.browser, q=whole[1]) == ([whole[1]], None)
    assert searched(owner.browser, q="no such step") == ([], None)
    first, before = searched(owner.browser, q="delete", sort="oldest", limit=2)
    assert first == whole[:0:-1]
    assert searched(owner.browser, q="delete", sort="oldest", limit=2, before=before) == (whole[:1], None)
    assert walk(owner.browser, path, "confirmations", limit=2, sort="oldest")[1] == {3}
    assert refused(owner.browser, path, sort="target") == ["/sort"]
    assert refused(owner.browser, path, q="delete") == []  # the address takes no search text
    # a cursor of null is none: it would begin the list again. It is refused before any search statement
    made = searches(monkeypatch)
    for name, value in (("q", " "), ("before", before), ("before", None)):
        response = owner.browser.post(f"{path}/search", json={"q": "x", name: value}, extensions={"contract": False})
        assert (response.status_code, response.json()["detail"], made) == (400, {"pointers": [f"/{name}"]}, [])
    assert (searched(owner.browser, q="no such step"), len(made)) == (([], None), 1)
