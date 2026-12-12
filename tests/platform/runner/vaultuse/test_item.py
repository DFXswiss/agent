"""U-RUN-vault-item (ADR-101 decisions 2 and 4, ADR-904 stage S1b): one vault item for one use of one session
(`agent_runner.vaultuse.item`).

- the device asks the hub for the item with the session and the tool; the hub's refusals reach the session with their
  reason and the owner's remedy;
- the record is opened on the device only when its author is a writer of the collection, its signature verifies, the
  device holds the collection's key of its epoch and its fields fit its kind - otherwise nothing is used.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/vault/items/{id}/use`), verified org
logs and a real store."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.crypto import vault as vault_format
from agent_runner.operations.extensions import CheckFailed
from agent_runner.sync.http import HubRefusal
from agent_runner.vaultuse import item
from tests.platform.runner.credentials.kit import DEVICE, Env, kit_env, pid

from .kit import (
    ITEM,
    KEY,
    ORIGIN,
    PASSWORD,
    api_key_body,
    login_body,
    record,
    serve_use,
    store_key,
    use_answer,
    world_with_agent,
)

SESSION = pid("session/one")
KINDS = frozenset({"api_key", "login"})


def run(dsn: str, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, world_with_agent()) as env:
            await body(env)

    asyncio.run(main())


async def _use(env: Env) -> item.Opened:
    return await item.use(env.context, SESSION, ITEM, "web_request", KINDS)


async def _refused(env: Env) -> CheckFailed:
    with pytest.raises(CheckFailed) as refused:
        await _use(env)
    return refused.value


@pytest.mark.parametrize(
    ("scope", "author", "kind", "body"),
    [
        ("wg", "alice", "api_key", api_key_body()),
        ("org", "alice", "login", login_body()),
        ("cred", "alice", "api_key", api_key_body()),
        ("cred", "bot", "login", login_body()),
    ],
)
def test_the_item_of_a_writer_opens_for_one_use(
    store_dsn: str, scope: str, author: str, kind: str, body: dict[str, Any]
) -> None:
    async def run_it(env: Env) -> None:
        if scope == "cred":
            await env.add_ck()
        found = record(body, scope=scope, kind=kind, author=author)
        seen = serve_use(env.hub, [(200, use_answer(found))])
        opened = await _use(env)
        assert seen == [(ITEM, {"session_id": SESSION, "tool": "web_request"})]
        assert (opened.item_id, opened.scope, opened.kind, dict(opened.fields)) == (ITEM, scope, kind, body["fields"])
        assert KEY not in repr(opened)
        assert PASSWORD not in repr(opened)
        assert KEY not in env.log()
        assert PASSWORD not in env.log()

    run(store_dsn, run_it)


def test_a_reason_the_device_does_not_know_is_the_device_rule() -> None:
    refused = item._refusal(HubRefusal(403, "forbidden", {"reason": "other"}))
    assert (refused.code, refused.message) == ("rights_denied", item.CENTRAL)


def test_a_hub_out_of_reach_carries_its_retry_after() -> None:
    """Review of #921: a `429` or `5xx` keeps the hub's `Retry-After` seconds (the SSH forwarding holds for them)."""
    for status, after in ((429, 7), (503, 30), (502, None)):
        refused = item._refusal(HubRefusal(status, "rate_limited", retry_after=after))
        assert isinstance(refused, item.Unreachable)
        assert (refused.code, refused.message, refused.retry_after) == ("hub_unreachable", item.UNREACHABLE, after)


@pytest.mark.parametrize(
    ("reason", "message"),
    [*item.REASONS.items(), (None, item.CENTRAL)],
)
def test_the_hubs_refusal_names_its_reason(store_dsn: str, reason: str | None, message: str) -> None:
    async def run_it(env: Env) -> None:
        detail = {} if reason is None else {"detail": {"reason": reason}}
        serve_use(env.hub, [(403, {"error": "forbidden", **detail})])
        refused = await _refused(env)
        assert (refused.code, refused.message) == ("rights_denied", message)

    run(store_dsn, run_it)


@pytest.mark.parametrize(
    ("status", "error", "code", "message"),
    [
        (404, "not_found", "not_found", item.NOT_FOUND),
        (503, "unavailable", "hub_unreachable", item.UNREACHABLE),
        (429, "rate_limited", "hub_unreachable", item.UNREACHABLE),
        (400, "request_invalid", "upstream_error", item.REFUSED.format(code="request_invalid")),
    ],
)
def test_other_refusals_of_the_hub(store_dsn: str, status: int, error: str, code: str, message: str) -> None:
    async def run_it(env: Env) -> None:
        serve_use(env.hub, [(status, {"error": error})])
        refused = await _refused(env)
        assert (refused.code, refused.message) == (code, message)

    run(store_dsn, run_it)


def test_a_hub_that_cannot_be_reached(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run_it(env: Env) -> None:
        env.hub.tamper.insert(0, "bad_signature")  # an answer that does not verify: a transport error
        serve_use(env.hub, [(200, use_answer(record(api_key_body())))])
        assert (await _refused(env)).code == "hub_unreachable"
        monkeypatch.setattr(item, "runtime", lambda _context: None)  # not enrolled (yet)
        refused = await _refused(env)
        assert (refused.code, refused.message) == ("hub_unreachable", item.UNREACHABLE)

    run(store_dsn, run_it)


def test_an_item_of_another_kind_is_never_opened(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        found = record({"name": "Note", "fields": {"text": "x"}}, kind="secure_note")
        serve_use(env.hub, [(200, use_answer(found))])
        refused = await _refused(env)
        assert (refused.code, refused.message) == ("params_invalid", item.KIND.format(kind="secure_note"))

    run(store_dsn, run_it)


def _bad_answers() -> list[tuple[str, Callable[[], dict[str, Any]]]]:
    good = record(api_key_body())
    other = record(api_key_body(), item_id=pid("vault/item/two"))
    note = record({"name": "Note", "fields": {"text": "x"}}, kind="secure_note")
    tampered = {**good, "sig": record(api_key_body(), author="bob")["sig"]}
    return [
        ("another item", lambda: use_answer(other)),
        ("answer names another item", lambda: use_answer(good, id=pid("vault/item/two"))),
        ("answer names another scope", lambda: use_answer(good, scope="org", scope_id=pid("a/org"))),
        ("unknown kind of the answer", lambda: use_answer(note, kind="unknown")),
        ("kind beside the header", lambda: use_answer(good, kind="login")),
        (
            "no record header",
            lambda: use_answer(good) | {"record": {"header": 5, "ct": good["ct"], "sig": good["sig"]}},
        ),
        ("signature of another author", lambda: use_answer(tampered)),
        ("bob reads but does not write the org", lambda: use_answer(record(api_key_body(), scope="org", author="bob"))),
        ("a device is no author", lambda: use_answer(record(api_key_body(), author=DEVICE))),
        (
            "a device is no author of a personal item",
            lambda: use_answer(record(api_key_body(), scope="cred", author=DEVICE)),
        ),
        ("bob is no agent of alice", lambda: use_answer(record(api_key_body(), scope="cred", author="bob"))),
        ("unknown author", lambda: use_answer(record(api_key_body(), author="zed"))),
        ("epoch the log never had", lambda: use_answer(record(api_key_body(), epoch=2))),
        ("fields of another kind", lambda: use_answer(record({"name": "N", "fields": {"password": "p"}}))),
        ("fields beyond the kind", lambda: use_answer(record(api_key_body({"key": KEY, "x": "y"})))),
        ("empty field", lambda: use_answer(record(api_key_body({"key": ""})))),
        ("no object", lambda: use_answer(record([1]))),  # type: ignore[arg-type]
    ]


@pytest.mark.parametrize("case", [name for name, _answer in _bad_answers()])
def test_a_record_that_does_not_verify_or_fit_is_never_used(
    store_dsn: str, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = dict(_bad_answers())[case]()

    async def ask(*_args: Any, **_named: Any) -> dict[str, Any]:
        return answer  # the hub is not trusted (00 section 3 B2): also an answer outside its contract

    monkeypatch.setattr(item, "ask", ask)

    async def run_it(env: Env) -> None:
        refused = await _refused(env)
        assert (refused.code, refused.message) == ("not_found", item.UNUSABLE)

    run(store_dsn, run_it)


def test_without_the_key_of_the_collection_nothing_opens(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        serve_use(env.hub, [(200, use_answer(record(api_key_body(), scope="cred")))])  # no `CK` on the device
        assert (await _refused(env)).message == item.UNUSABLE

    run(store_dsn, run_it)


def test_a_record_sealed_under_another_key_does_not_open(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        found = record(api_key_body(), key=bytes(32))
        serve_use(env.hub, [(200, use_answer(found))])
        assert (await _refused(env)).message == item.UNUSABLE

    run(store_dsn, run_it)


def test_the_device_key_store_of_an_epoch(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        await store_key(env, "wg", 1)  # already there through the wrap: the same key again
        serve_use(env.hub, [(200, use_answer(record(api_key_body())))])
        assert (await _use(env)).kind == "api_key"

    run(store_dsn, run_it)


def test_the_writer_rules() -> None:
    assert item.valid_fields("api_key", {"key": "k", "header": "X", "url": ORIGIN})
    assert not item.valid_fields("api_key", {"header": "X"})
    assert not item.valid_fields("login", {"password": 5})
    assert not item.valid_fields("login", {"password": "x" * (item.MAX_FIELD + 1)})
    assert item.FIELDS.keys() <= set(vault_format.KINDS)
