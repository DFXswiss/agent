"""U-RUN-mail-oauth (ADR-904 stage S2c): `mail.find` on a mailbox with the provider's own sign-in, on real paths -
the provider double's token endpoint over HTTPS with the runtime CA, the mail double's IMAPS with `AUTHENTICATE
XOAUTH2`, the connection to the checked address - and every failure mapped: a refused or revoked sign-in names the
remedy, a client the provider refuses, a provider out of form, too slow or unreachable, an address that is not public
or does not resolve,
and the store-back of a rotated refresh token with the hub's answers. No token, secret or refresh token appears in an
answer, audit row or log line."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

import pytest

from agent_doubles.mail.double import MailDouble
from agent_doubles.mail.oauth import ProviderDouble
from agent_runner.credentials import cache
from agent_runner.mail import executors, mailboxes, oauth, reader
from agent_runner.mail.executors import find
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubTransportError
from agent_runner.vaultuse import address as address_rule
from agent_runner.vaultuse import web
from tests.platform.runner.credentials.kit import ALICE, Env, kit_env

from .kit import WG, MailboxHub, OpEnv, operation_context, session

USER = "owner@example.org"
SECRET = "client-secret-double-9"
SENDER = "Sign-in <no-reply@mail.example.com>"
Body = Callable[[Env, MailboxHub, OpEnv], Awaitable[None]]


@pytest.fixture
def loopback_is_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """The doubles listen on the loopback address; the public-address rule is tested on its own below."""
    real = address_rule.public
    monkeypatch.setattr(address_rule, "public", lambda found: found == "127.0.0.1" or real(found))


@pytest.fixture
def provider(mail: Callable[[], MailDouble], loopback_is_public: None) -> Iterator[ProviderDouble]:
    double = mail()
    double.add_account(USER, "unused-password")
    double.deliver({"to": USER, "from": SENDER, "subject": "Your code", "text": "Code 424242"})
    started = ProviderDouble(double, USER, client_secret=SECRET).start()
    yield started
    started.stop()


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await body(env, MailboxHub(env.hub).install(), OpEnv(env))

    asyncio.run(main())


def oauth_body(provider: ProviderDouble, refresh: str | None = None, **oauth_fields: Any) -> dict[str, Any]:
    assert provider.mail.imaps is not None
    fields = {
        "token_url": provider.token_url,
        "client_id": provider.client_id,
        "client_secret": SECRET,
        "refresh_token": refresh or provider.issue_refresh(),
        "scope": "imap offline_access",
        **oauth_fields,
    }
    return {
        "imap_host": "127.0.0.1",
        "imap_port": provider.mail.imaps.port,
        "imap_user": USER,
        "email": USER,
        "name": "work",
        "oauth": {name: value for name, value in fields.items() if value is not None},
        "use": {"wgs": [WG]},
    }


async def _fails(env: Env, op_env: OpEnv, params: dict[str, Any]) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await find(operation_context(env, op_env, params))
    return failed.value


async def _opened(env: Env, record: dict[str, Any]) -> dict[str, Any]:
    return await cache._open(env.context, ALICE, "mailbox", record)


def _secrets_absent(env: Env, provider: ProviderDouble, *texts: object) -> None:
    """No client secret, refresh token or access token the doubles issued appears in `texts` or the device's log."""
    text = json.dumps(texts, default=str) + env.log()
    issued = [*provider._refresh, *provider.mail.store._bearers]
    assert issued
    assert SECRET not in text
    assert not [token for token in issued if token in text]


def test_find_signs_in_with_an_access_token_and_stores_the_rotated_refresh_token(
    store_dsn: str, provider: ProviderDouble
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        first = provider.issue_refresh()
        record_id = hub.add(oauth_body(provider, first))
        found = await find(operation_context(env, op_env, {"mailbox": "work", "body": True}))
        assert [message["text"] for message in found["messages"]] == ["Code 424242"]
        env.hub.check("ops/mail.find.result.json", found)
        (put,) = hub.puts
        assert (put["owner_id"], put["expected_version"], put["record"]["header"]["version"]) == (ALICE, 1, 2)
        assert put["record"]["header"]["author"] == env.context.identity.device.device_id
        stored = await _opened(env, hub.record(record_id))
        rotated = stored["oauth"]["refresh_token"]
        assert rotated != first
        assert provider.valid(rotated)
        assert not provider.valid(first)
        assert {key: value for key, value in stored.items() if key != "oauth"} == {
            key: value for key, value in oauth_body(provider, first).items() if key != "oauth"
        }
        assert provider.requests == ["refresh_token client_id client_secret grant_type refresh_token scope"]
        again = await find(operation_context(env, op_env, {"mailbox": "work"}))
        assert len(again["messages"]) == 1
        assert len(hub.puts) == 2
        journal = json.dumps(provider.mail.recorder.journal.records())
        assert '"AUTHENTICATE"' in journal
        assert "LOGIN" not in journal
        rows = op_env.audits()
        assert [row["detail"]["result"] for row in rows] == ["ok", "ok"]
        for row in rows:
            env.hub.check("audit/mail.read.json", row["detail"])
        assert "rotation_stored" in env.log()
        _secrets_absent(env, provider, found, rows)

    run(store_dsn, body)


def test_a_provider_that_keeps_the_refresh_token_writes_nothing_back(
    store_dsn: str, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider.rotate = False
    pinned: list[str] = []

    def factory(host: str, port: int, *, address: str, ssl_context: Any, timeout: float) -> Any:
        pinned.append(address)
        return reader.PinnedIMAP4_SSL(host, port, address=address, ssl_context=ssl_context, timeout=timeout)

    monkeypatch.setattr(executors, "pinned_factory", factory)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider, client_secret=None))
        provider.client_secret = None
        found = await find(operation_context(env, op_env, {"mailbox": "work", "wait_seconds": 1}))
        assert len(found["messages"]) == 1
        assert hub.puts == []
        assert provider.requests == ["refresh_token client_id grant_type refresh_token scope"]
        assert pinned == ["127.0.0.1"]

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("failure", "code", "retryable", "words"),
    [
        ("invalid_grant", "upstream_error", False, "signs in again with agent-platform mailbox signin --id"),
        ("invalid_client", "upstream_error", False, "refused the owner's client registration"),
        ("server_error", "upstream_error", True, "did not issue an access token"),
        ("malformed", "upstream_error", True, "did not issue an access token"),
        ("not_json", "upstream_error", True, "did not issue an access token"),
        ("huge", "upstream_error", True, "did not issue an access token"),
    ],
)
def test_every_answer_without_a_token_is_mapped_and_audited(  # noqa: PLR0917 - fixtures and parameters
    store_dsn: str, provider: ProviderDouble, failure: str, code: str, retryable: bool, words: str
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        record_id = hub.add(oauth_body(provider))
        provider.fail_next(failure)
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == (code, retryable)
        assert words in str(failed.message)
        if failure == "invalid_grant":
            assert record_id in str(failed.message)
        (row,) = op_env.audits()
        assert (row["detail"]["result"], row["detail"]["count"], row["target_id"]) == (code, 0, record_id)
        env.hub.check("audit/mail.read.json", row["detail"])
        assert hub.puts == []
        _secrets_absent(env, provider, row, failed.message)

    run(store_dsn, body)


def test_a_revoked_sign_in_tells_the_owner_to_sign_in_again(store_dsn: str, provider: ProviderDouble) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        provider.revoke()
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert failed.code == "upstream_error"
        assert not failed.retryable
        assert "no longer accepts its sign-in" in str(failed.message)

    run(store_dsn, body)


def test_a_slow_token_endpoint_is_a_timeout(
    store_dsn: str, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "TOKEN_TIMEOUT_S", 0.3)
    provider.slow_seconds = 1.0

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        provider.fail_next("slow")
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == ("timeout", True)
        assert op_env.audits()[0]["detail"]["result"] == "timeout"

    run(store_dsn, body)


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_an_unreachable_token_endpoint_and_a_bad_address_are_upstream_errors(
    store_dsn: str, provider: ProviderDouble
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider, token_url=f"https://127.0.0.1:{_closed_port()}/token"))
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == ("upstream_error", True)
        assert "could not be reached" in str(failed.message)
        hub.served.clear()
        record_id = hub.add(oauth_body(provider, token_url="http://127.0.0.1/token"))
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == ("upstream_error", False)
        assert f"--id {record_id}" in str(failed.message)
        assert "https" in str(failed.message)
        hub.served.clear()
        hub.add(oauth_body(provider, token_url="https://nothing.invalid/token"))
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == ("upstream_error", True)
        assert "could not be resolved" in str(failed.message)
        assert provider.requests == []

    run(store_dsn, body)


def test_an_address_that_is_not_public_is_refused_before_anything_is_sent(
    store_dsn: str, mail: Callable[[], MailDouble]
) -> None:
    double = mail()
    provider = ProviderDouble(double, USER).start()
    try:

        async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
            hub.add(oauth_body(provider, client_secret=None))
            failed = await _fails(env, op_env, {"mailbox": "work"})
            assert (failed.code, failed.retryable) == ("rights_denied", False)
            assert "not the public internet" in str(failed.message)
            (row,) = op_env.audits()
            assert row["detail"]["result"] == "rights_denied"
            env.hub.check("audit/mail.read.json", row["detail"])
            assert provider.requests == []

        run(store_dsn, body)
    finally:
        provider.stop()


def test_an_imap_host_that_is_not_public_is_refused(
    store_dsn: str, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    imaps = provider.mail.imaps
    assert imaps is not None

    async def resolve(host: str, port: int) -> list[str]:
        return ["192.0.2.7"] if port == imaps.port else [host]  # a documentation address: not public

    monkeypatch.setattr(web, "resolve", resolve)

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert failed.code == "rights_denied"
        assert provider.requests == []

    run(store_dsn, body)


def test_the_imap_server_refusing_the_token_is_a_refused_sign_in(store_dsn: str, provider: ProviderDouble) -> None:
    provider.user = "someone-else@example.org"

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.message) == ("upstream_error", executors.REFUSED)
        assert op_env.audits()[0]["detail"]["result"] == "upstream_error"

    run(store_dsn, body)


def test_the_token_request_goes_to_the_checked_address_not_a_second_resolution(
    store_dsn: str, mail: Callable[[], MailDouble], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #997: the token endpoint `localhost` is checked to resolve to `127.0.0.2`, where the provider
    listens; the system resolves `localhost` to `127.0.0.1` (nothing listens there on that port), so a request that
    resolved the host again would fail."""
    double = mail()
    double.add_account(USER, "unused-password")
    double.deliver({"to": USER, "from": SENDER, "subject": "Your code", "text": "Code 424242"})
    provider = ProviderDouble(double, USER, client_secret=SECRET, host="127.0.0.2").start()
    checked: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        checked.append(host)
        return ["127.0.0.2"] if host == "localhost" else [host]

    monkeypatch.setattr(web, "resolve", resolve)
    monkeypatch.setattr(address_rule, "public", lambda found: found.startswith("127.0.0."))
    try:

        async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
            port = urlsplit(provider.token_url).port
            hub.add(oauth_body(provider, token_url=f"https://localhost:{port}/token"))
            found = await find(operation_context(env, op_env, {"mailbox": "work"}))
            assert len(found["messages"]) == 1
            assert checked == ["localhost", "127.0.0.1"]
            assert len(provider.requests) == 1

        run(store_dsn, body)
    finally:
        provider.stop()


@pytest.mark.parametrize("missing", ["client_id", "refresh_token"])
def test_a_sign_in_without_its_client_or_refresh_token_is_a_clean_refusal(
    store_dsn: str, provider: ProviderDouble, missing: str
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        stored = oauth_body(provider)
        del stored["oauth"][missing]
        record_id = hub.add(stored)
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == ("upstream_error", False)
        assert failed.message == oauth.INCOMPLETE.format(id=record_id)
        assert provider.requests == []
        assert hub.uses == []

    run(store_dsn, body)


# --- the store-back of a rotated refresh token (`oauth.store`) ---


async def _mailbox(env: Env, hub: MailboxHub) -> mailboxes.Mailbox:
    return mailboxes.choose(await mailboxes.released(env.context, session()), "work")


def test_a_version_conflict_is_one_write_and_the_record_keeps_its_token(
    store_dsn: str, provider: ProviderDouble
) -> None:
    """Rule E-76 (CR-06): the device writes once and never decides on a second attempt; a conflicting change of the
    owner keeps the record as the owner wrote it (the residual of ADR-904 stage S2c)."""

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        first = provider.issue_refresh()
        record_id = hub.add(oauth_body(provider, first, scope=None))
        mailbox = await _mailbox(env, hub)
        hub.add({**oauth_body(provider, first, scope=None), "purpose": "renamed"}, record_id=record_id, version=2)
        assert not await oauth.store(env.context, mailbox, "01930070-0000-7000-8000-000000000070", "rt-new")
        assert [put["expected_version"] for put in hub.puts] == [1]
        assert "rotation_unsaved" in env.log()
        assert "code=version_conflict" in env.log()
        assert (await _opened(env, hub.record(record_id)))["oauth"]["refresh_token"] == first
        found = await find(operation_context(env, op_env, {"mailbox": record_id}))
        assert len(found["messages"]) == 1
        assert provider.requests[-1] == "refresh_token client_id client_secret grant_type refresh_token"

    run(store_dsn, body)


def test_a_store_back_the_hub_refuses_is_a_fact_line_and_the_read_goes_on(
    store_dsn: str, provider: ProviderDouble
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        hub.put_refusals.append((403, {"error": "forbidden"}))
        found = await find(operation_context(env, op_env, {"mailbox": "work"}))
        assert len(found["messages"]) == 1
        assert len(hub.puts) == 1
        assert "rotation_unsaved" in env.log()
        assert "code=forbidden" in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("refusal", "code", "retryable"),
    [
        ((403, {"error": "forbidden"}), "rights_denied", False),
        ((400, {"error": "request_invalid"}), "upstream_error", False),
        ((503, {"error": "unavailable"}), "hub_unreachable", True),
    ],
)
def test_the_hub_decides_the_use_before_anything_is_sent(
    store_dsn: str, provider: ProviderDouble, refusal: tuple[int, dict[str, Any]], code: str, retryable: bool
) -> None:
    """Rules E-62 and E-76: a platform runner device (or any device the hub does not name for the operation) is refused
    before the token request - visibly, `rights_denied` naming the central executor."""

    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        record_id = hub.add(oauth_body(provider))
        hub.use_refusals.append(refusal)
        failed = await _fails(env, op_env, {"mailbox": "work"})
        assert (failed.code, failed.retryable) == (code, retryable)
        if code == "rights_denied":
            assert failed.message == oauth.CENTRAL
        (asked,) = hub.uses
        assert (asked["owner_id"], asked["record_id"]) == (ALICE, record_id)
        assert provider.requests == []
        assert hub.puts == []
        (row,) = op_env.audits()
        assert row["detail"]["result"] == code
        env.hub.check("audit/mail.read.json", row["detail"])

    run(store_dsn, body)


def test_a_hub_out_of_reach_for_the_decision_is_hub_unreachable(
    store_dsn: str, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        mailbox = await _mailbox(env, hub)
        client = cache._sync(env.context).client
        original = client.request

        async def request(method: str, target: str, *args: Any, **kwargs: Any) -> Any:
            if target.endswith("/use"):
                raise HubTransportError("hub_unreachable")
            return await original(method, target, *args, **kwargs)

        monkeypatch.setattr(client, "request", request)
        with pytest.raises(OperationFailed) as failed:
            await oauth.access(env.context, mailbox, "01930070-0000-7000-8000-000000000078")
        assert (failed.value.code, failed.value.retryable, failed.value.message) == ("hub_unreachable", True, oauth.HUB)
        assert provider.requests == []

    run(store_dsn, body)


def test_a_device_without_the_owners_key_cannot_store(
    store_dsn: str, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: MailboxHub, op_env: OpEnv) -> None:
        hub.add(oauth_body(provider))
        mailbox = await _mailbox(env, hub)

        async def none(*_args: Any) -> None:
            return None

        monkeypatch.setattr(cache, "newest_epoch", none)
        assert not await oauth.store(env.context, mailbox, "01930070-0000-7000-8000-000000000075", "rt-v")
        assert "error=CredentialUnavailable" in env.log()
        assert hub.puts == []

    run(store_dsn, body)


# --- the reader's pinned connection and the XOAUTH2 response ---


def test_the_pinned_connection_goes_to_the_checked_address_with_the_host_as_server_name(
    provider: ProviderDouble,
) -> None:
    imaps = provider.mail.imaps
    assert imaps is not None
    token = "at-direct"
    provider.mail.store.grant_bearer(USER, token)
    server = reader.Server("localhost", imaps.port, USER, "", token=token, address="127.0.0.1")
    found = reader.find(server, reader.Query(folder="inbox"))
    assert [message.subject for message in found] == ["Your code"]
    assert reader.xoauth2("u", "t") == b"user=u\x01auth=Bearer t\x01\x01"
    assert "at-direct" not in repr(server)
