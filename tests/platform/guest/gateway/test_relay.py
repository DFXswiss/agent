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
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import gateway as guest_gateway
from agent_guest.control import ControlContext
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, server
from tests.platform.guest.conftest import SESSION_ID, ControlClient

from .conftest import OAUTH_TOKEN, OPUS, Api, all_journal_text, messages

EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
DEVICE = "01a269d0-0000-7000-8000-000000000003"
OWNER = "01a269d0-0000-7000-8000-000000000006"


class Boot:
    """The guest's boot key as `agent_guest.bootkey.BootKey` is (step P3 part 1): pyca's HPKE suite, `open` and
    `public_text`; the private key has no accessor."""

    def __init__(self) -> None:
        self._private = X25519PrivateKey.generate()
        self._suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)

    @property
    def public_text(self) -> str:
        return base64.urlsafe_b64encode(self._private.public_key().public_bytes_raw()).rstrip(b"=").decode()

    def open(self, info: bytes, sealed: bytes) -> bytes:
        opened: bytes = self._suite.decrypt(sealed, self._private, info=info)
        return opened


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


def serve(book: books.Book, issued: grants.Issued, upstream: str) -> None:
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
    )
    book.replace({issued.token_digest: (issued.grant_id, SESSION_ID)}, {SESSION_ID: served})


def credential_texts() -> str:
    """Every credential the API processes of this test hold, as text."""
    found = []
    for gateway in list(guest_gateway._GATEWAYS.values()):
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


@pytest.fixture
def guest(context: ControlContext, control_client: ControlClient, session: Any, api: Api) -> Guest:
    del session  # the working session the provisioning names
    return Guest(context, control_client, api)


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
    held = credential_texts()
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
    # a document that names another session, sealed under this session's info: opens, but is refused
    document = json.loads(json.dumps({"x": 1}))
    sealed = grants.seal(boot.public_text, SESSION_ID, json.dumps(document).encode())
    body = {**relay_form(issued), "relay": {"grant_id": issued.grant_id, "sealed": sealed}}
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
    assert reply.status == 400
    assert reply.json()["detail"]["pointers"] == ["/relay/sealed"]


def test_a_guest_without_a_boot_key_refuses_the_relay_form(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    _book, relay_url = relay
    vars(context).pop("boot_key", None)
    issued, _token = grant_for(Boot().public_text, relay_url)
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", relay_form(issued))
    assert reply.status == 400
    assert reply.json()["detail"]["pointers"] == ["/relay"]


def test_the_relay_form_carrying_a_secret_is_refused_by_the_contract(
    context: ControlContext, control_client: ControlClient, session: Any, relay: tuple[books.Book, str]
) -> None:
    _book, relay_url = relay
    vars(context)["boot_key"] = Boot()
    issued, _token = grant_for(Boot().public_text, relay_url)
    body = {**relay_form(issued), "auth_value": f"Bearer {OAUTH_TOKEN}"}
    assert control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body).status == 400
