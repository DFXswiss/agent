"""GST-04 with the central model relay (ADR-538 sections 3 and 3a): the guest's gateway reaches the provider only
through the relay with the session grant it opened with its boot key, and **no provider credential reaches the runner
or the VM** - the runner's provisioning carries ciphertext, the control process and the API process hold the grant
token only, the journal names neither, and only the relay's request to the provider carries the credential."""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import bootkey, gateway_credentials, relay_grant
from agent_guest import gateway as guest_gateway
from agent_guest.control import ControlContext
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, server
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN, ControlClient

from .conftest import OAUTH_TOKEN, OPUS, Api, all_journal_text, messages
from .test_gateway import wait_for_usage

EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
DEVICE = "01a269d0-0000-7000-8000-000000000003"
OWNER = "01a269d0-0000-7000-8000-000000000006"
SESSION_GRANT = "01a269d0-0000-7000-8000-000000000005"


def Boot() -> bootkey.BootKey:
    """A boot key of the guest's own class (`agent_guest.bootkey.BootKey`, step P3 part 1), with the library of the
    test environment: the boot key of this start (`ControlContext.boot_key`) is replaced by one the test knows, or
    stands for the key of an earlier start."""
    return bootkey.BootKey(hpke, X25519PrivateKey.generate(), InvalidTag)


@pytest.fixture
def relay() -> Iterator[tuple[books.Book, str]]:
    book = books.Book()
    found = server.Server(server.Relay(book, books.Reports()), "127.0.0.1", 0)
    found.start()
    yield book, f"http://127.0.0.1:{found.port}/relay/v1"
    found.stop()


def grant_for(boot_key: str, relay_url: str, session: str = SESSION_ID) -> tuple[grants.Issued, bytes]:
    token = secrets.token_bytes(32)
    issued = grants.issue(
        session_id=session,
        device_id=DEVICE,
        executor=EXECUTOR,
        boot_key=boot_key,
        family="claude",
        wire="anthropic-messages",
        relay=relay_url,
        now=datetime.now(UTC),
        token=token,
    )
    return issued, token


def relay_form(issued: grants.Issued) -> dict[str, Any]:
    """What the runner puts to the guest (`agent_runner.model.relay.form`)."""
    return {
        "relay": {"grant_id": issued.grant_id, "sealed": issued.sealed},
        "access": "subscription",
        "models_allowed": [{"model_id": OPUS, "context_window": 1_000_000}],
    }


def serve(book: books.Book, issued: grants.Issued, upstream: str, record: str | None = None) -> None:
    claude = families.FAMILIES["claude"]
    served = books.Served(
        session_id=SESSION_ID,
        grant_id=issued.grant_id,
        family=claude,
        seq=1,
        kind="subscription",
        owner_id=OWNER,
        injection=claude.kinds["subscription"],
        secret=families.Secret(OAUTH_TOKEN),
        upstream=upstream,
        record_id=record,
    )
    book.replace({issued.token_digest: (issued.grant_id, SESSION_ID)}, {SESSION_ID: served})


def credential_texts(guest: Guest) -> str:
    """Every credential the API processes of this test hold, as text: the gateways registered since the guest of the
    test was made (those of earlier tests of the same worker stay in the process-wide registry until collected)."""
    found = []
    for gateway in list(guest_gateway._GATEWAYS.values()):
        if any(gateway is known for known in guest.earlier):
            continue
        for session in gateway.store.sessions():
            held = gateway.store.lookup(session)
            assert held is not None
            credential = held[0]
            found.append(
                f"{credential.auth_header}={credential.auth_value} {credential.host} {credential.extra_headers}"
            )
    return "\n".join(found)


@dataclass
class Guest:
    """The guest of the test: its control process (with the working session) and its API port."""

    context: ControlContext
    control: ControlClient
    api: Api
    earlier: tuple[Any, ...] = ()  # held, so no gateway of the test can take the place of an earlier one


@pytest.fixture
def guest(context: ControlContext, control_client: ControlClient, session: Any, api: Api) -> Guest:
    del session  # the working session the provisioning names
    earlier = tuple(guest_gateway._GATEWAYS.values())
    return Guest(context, control_client, api, earlier)


def test_no_provider_credential_reaches_the_runner_or_the_vm(
    guest: Guest, start_double: Any, relay: tuple[books.Book, str]
) -> None:
    context, control_client, api = guest.context, guest.control, guest.api
    book, relay_url = relay
    boot = Boot()
    vars(context)["boot_key"] = boot
    double = start_double("subscription")
    issued, token = grant_for(boot.public_text, relay_url)
    serve(book, issued, double.url)
    body = relay_form(issued)
    # the runner carries ciphertext only: neither the provider's credential nor the grant token
    carried = json.dumps(body)
    assert OAUTH_TOKEN not in carried
    assert grants.bearer("Bearer " + base64.urlsafe_b64encode(token).rstrip(b"=").decode()) == token
    assert base64.urlsafe_b64encode(token).rstrip(b"=").decode() not in carried
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
    assert (reply.status, reply.json()) == (200, {"grant": "opened", "boot_key": boot.public_text}), reply.body
    answer = api.request("POST", "/model/v1/messages", messages(OPUS, stream=False))
    assert answer.status == 200, answer.body
    assert answer.json()["content"][0]["text"] == "Hello."
    # the VM holds the grant token, never the provider's credential
    held = credential_texts(guest)
    assert OAUTH_TOKEN not in held
    assert base64.urlsafe_b64encode(token).rstrip(b"=").decode() in held
    assert OAUTH_TOKEN not in all_journal_text(context)
    # the usage of the request is journaled as for every request
    assert '"model": "claude-opus-5-5"' in all_journal_text(context) or OPUS in all_journal_text(context)


def test_a_streamed_answer_comes_through_the_relay(
    guest: Guest, start_double: Any, relay: tuple[books.Book, str]
) -> None:
    context, control_client, api = guest.context, guest.control, guest.api
    book, relay_url = relay
    boot = Boot()
    vars(context)["boot_key"] = boot
    double = start_double("subscription")
    issued, _token = grant_for(boot.public_text, relay_url)
    serve(book, issued, double.url)
    assert control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", relay_form(issued)).status == 200
    answer = api.request("POST", "/model/v1/messages", messages(OPUS, stream=True))
    assert answer.status == 200
    assert b"message_stop" in answer.body


RECORD = "01a269d0-0000-7000-8000-0000000000a1"


@pytest.mark.parametrize(
    ("named", "expected"),
    [
        (RECORD, RECORD),  # the record whose credential served the request
        ("none", None),  # an access without a record
        (None, "absent"),  # an older relay names nothing: not known
        ("sub-1", "absent"),
        (RECORD.upper(), "absent"),
    ],
)
def test_the_usage_names_the_record_the_relay_named_and_the_program_never_sees_it(
    guest: Guest, start_double: Any, relay: tuple[books.Book, str], named: str | None, expected: str | None
) -> None:
    """Review 1 of #3329: the relay form of the first program (`/v1/messages`). The relay's header is the platform's
    own: the gateway takes it into the usage record when it is well formed and always keeps it back."""
    book, relay_url = relay
    boot = Boot()
    vars(guest.context)["boot_key"] = boot
    double = start_double("subscription")
    issued, _token = grant_for(boot.public_text, relay_url)
    serve(book, issued, double.url, named)
    put = guest.control.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", relay_form(issued))
    assert put.status == 200
    connection = guest.api.connection()
    connection.request(
        "POST",
        "/model/v1/messages",
        body=json.dumps(messages(OPUS)),
        headers={"Authorization": f"Bearer {SESSION_TOKEN}"},
    )
    answer = connection.getresponse()
    assert (answer.status, b"message_stop" in answer.read()) == (200, True)
    assert gateway_credentials.SUBSCRIPTION_HEADER not in {name.lower() for name, _value in answer.getheaders()}
    connection.close()
    [usage] = wait_for_usage(guest.context, 1)
    assert usage.get("subscription_id", "absent") == expected


def test_a_grant_for_an_earlier_boot_key_is_stale(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    _book, relay_url = relay
    boot = Boot()
    vars(context)["boot_key"] = boot
    issued, _token = grant_for(Boot().public_text, relay_url)
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", relay_form(issued))
    assert (reply.status, reply.json()) == (200, {"grant": "stale", "boot_key": boot.public_text})


def test_a_grant_of_another_session_is_refused(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    _book, relay_url = relay
    boot = Boot()
    vars(context)["boot_key"] = boot
    issued, _token = grant_for(boot.public_text, relay_url)
    other = "01a269d0-0000-7000-8000-0000000000dd"
    # a whole document of another session or of another grant, sealed under this session's info: it opens, but the
    # guest refuses it; a document that is no grant at all likewise
    for named_session, named_grant in ((other, issued.grant_id), (SESSION_ID, other), (None, None)):
        if named_session is None:
            plaintext = json.dumps({"x": 1}).encode()
        else:
            assert named_grant is not None
            plaintext = grants.document(
                grant_id=named_grant,
                session_id=named_session,
                device_id=DEVICE,
                executor=EXECUTOR,
                family="claude",
                wire="anthropic-messages",
                relay=relay_url,
                token=secrets.token_bytes(32),
                issued_at=datetime.now(UTC),
            )
        sealed = grants.seal(boot.public_text, SESSION_ID, plaintext)
        body = {**relay_form(issued), "relay": {"grant_id": issued.grant_id, "sealed": sealed}}
        reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
        assert reply.status == 400, (named_session, named_grant)
        assert reply.json()["detail"]["pointers"] == ["/relay/sealed"]


def test_the_gateway_adds_no_provider_header_to_a_relayed_session() -> None:
    token = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    grant = relay_grant.Grant(SESSION_GRANT, SESSION_ID, "https://relay.example/relay/v1", "anthropic-messages", token)
    policy = {"access": "subscription", "models_allowed": [{"model_id": OPUS, "context_window": 1_000_000}]}
    relayed = gateway_credentials.parse_credential(relay_grant.credential_body(grant, policy))
    headers = relayed.upstream_headers([("content-type", "application/json")])
    assert [name for name, _value in headers if name.lower() == "anthropic-beta"] == []
    assert headers[-1] == ("authorization", f"Bearer {token}")
    # a beta the client asked for itself goes on unchanged
    asked = relayed.upstream_headers([("anthropic-beta", "one-beta")])
    assert ("anthropic-beta", "one-beta") in asked


def test_the_boot_key_the_control_process_drew_opens_the_grant(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    """The key of this start of the control process (`bootkey.create`, `ControlContext.boot_key`, named in the session
    start answer) is the one a grant is sealed to: no key of the test stands in for it."""
    _book, relay_url = relay
    drawn = context.boot_key
    assert isinstance(drawn, bootkey.BootKey)
    issued, _token = grant_for(drawn.public_text, relay_url)
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", relay_form(issued))
    assert (reply.status, reply.json()) == (200, {"grant": "opened", "boot_key": drawn.public_text}), reply.body


def test_the_relay_form_carrying_a_secret_is_refused_by_the_contract(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    _book, relay_url = relay
    vars(context)["boot_key"] = Boot()
    issued, _token = grant_for(Boot().public_text, relay_url)
    body = {**relay_form(issued), "auth_value": f"Bearer {OAUTH_TOKEN}"}
    assert control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body).status == 400
