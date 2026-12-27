"""U-RUN-central (minted GitHub tokens; rule E-62, ADR-538 section 6 and section 7 item 5, step P4): once the hub says
the revocation runs centrally, a runner device hands the hashes of the GitHub tokens it minted sealed to the central
executors and forgets a row only when one of them kept it; a central executor keeps what was handed to it, confirms its
copy and revokes the token at GitHub on a disconnect exactly as the minting device did. Without the flag nothing
changes."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from agent_runner.central import minted as handed
from agent_runner.central.reconcile import STEPS
from agent_runner.credentials import cache, identities
from agent_runner.crypto import central as crypto
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_encode, canonical
from agent_runner.crypto.keys import ed25519_sign
from agent_runner.crypto.log import vectors as v
from agent_runner.github import revoke
from agent_runner.github.client import GitHubOptions
from agent_runner.orgs.book import book_for

from ..credentials.identity_kit import ORG_A, IdentityHub, identity_body
from ..credentials.kit import github_body, kit_env, make_record
from .kit import ALICE, DESIRED, DEVICE, OTHER, Env, MintedHub, central, head, pid, reverify, world_with_other

TOKEN = "minted-double-token-0123"
"""A token of the GitHub double (no real token form)."""
DIGEST = hashlib.sha256(TOKEN.encode()).hexdigest()
REF = crypto.minted_ref(DIGEST)
Json = dict[str, Any]


class GitHub:
    """A mock transport: records the requests and answers `202`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(202, json={})


class Rig:
    def __init__(self, env: Env, github: GitHub) -> None:
        self.env = env
        self.hub = MintedHub(env.hub).install()
        self.identities = IdentityHub(env.hub).install()
        self.github = github

    async def rows(self) -> list[tuple[Any, ...]]:
        return await self.env.rows("SELECT owner_id::text, token_sha256 FROM runner.github_minted ORDER BY 1, 2")

    def lines(self) -> list[str]:
        return [line for line in self.env.log().splitlines() if line.startswith("runner.central")]


Body = Callable[[Rig], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn, world=world_with_other()) as env:
            reverify(env)
            github = GitHub()
            env.context.github_options = GitHubOptions(wall=lambda: 0.0, transport=httpx.MockTransport(github))
            await body(Rig(env, github))

    asyncio.run(main())


def revocation(env: Env, *executors: str, **more: Any) -> Json:
    """The desired state whose flag names `revocation` (unless `functions` says otherwise)."""
    return central(env, *executors, **{"functions": ("revocation",), **more})


# -- a runner device ---------------------------------------------------------------------------------------------------


def test_without_the_flag_a_runner_device_keeps_its_rows(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        await revoke.remember(context, ALICE, TOKEN)
        for desired in (DESIRED, central(rig.env, OTHER), revocation(rig.env, OTHER, functions=("measurement",))):
            assert handed.hands(context, desired) is False
            await handed.hand_all(context, desired)
        assert handed.hands(context, revocation(rig.env, OTHER)) is True
        assert rig.hub.posts == []
        assert await rig.rows() == [(ALICE, DIGEST)]

    run(store_dsn, body)


def test_a_runner_device_hands_its_minted_tokens_over_and_forgets_them_when_kept(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        await revoke.remember(context, ALICE, TOKEN)
        desired = revocation(rig.env, OTHER)
        await handed.hand_all(context, desired)
        await handed.hand_all(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]  # kept until an executor kept it
        assert len(rig.hub.posts) == 2
        post = rig.hub.posts[0]
        assert (post["owner_id"], post["ref"]) == (ALICE, REF)
        [item] = post["items"]
        assert item["device"] == pid(OTHER)
        assert item["seq"] == book_for(context).platform_state.devices[pid(OTHER)]  # type: ignore[union-attr]
        fields = crypto.minted_fields(sender=pid(DEVICE), recipient=pid(OTHER), owner=ALICE, ref=REF)
        crypto.verify_minted(v.identity(DEVICE).sig_public(), fields, sealed=item["sealed"], sig=item["sig"])
        assert crypto.open_minted(v.identity(OTHER).kem, fields, sealed=item["sealed"]) == DIGEST
        assert rig.lines() == [f"runner.central minted_handing owner={ALICE} ref={REF} executors=1"]  # said once
        for secret in (TOKEN, DIGEST):
            assert secret not in rig.env.log()
            assert secret not in json.dumps(rig.hub.posts)
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "kept"}
        await handed.hand_all(context, desired)
        assert await rig.rows() == []
        assert rig.lines()[-1] == f"runner.central minted_handed_over owner={ALICE} ref={REF} outcome=kept"
        assert handed.memory_for(context).said == set()
        # a disconnect now revokes nothing here: the central executor holds it
        assert await revoke.revoke(context, ALICE, "github", {"token": TOKEN}) == "skipped"
        assert rig.github.requests == []

    run(store_dsn, body)


def test_a_refused_hand_over_keeps_the_row_and_the_device_still_revokes(store_dsn: str) -> None:
    """Review 1 of #1321: every executor refused its copy. The row is the device's only means to revoke the token, so
    it stays (the doctor keeps naming the table before the strip), the device says so once, and a later disconnect
    still revokes the token here."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
        await env.add_ck()
        await cache.fetch(context, ALICE, "github")
        await revoke.remember(context, ALICE, TOKEN)
        revoke.subscribe(context)
        rig.hub.answer = {"handed": True, "confirmed": False, "outcome": "refused"}
        desired = revocation(env, OTHER)
        await handed.hand_all(context, desired)
        await handed.hand_all(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]
        assert rig.lines() == [f"runner.central minted_refused owner={ALICE} ref={REF}"]  # said once
        # a hub that would call a refusal confirmed changes nothing either: only `kept` ends the row
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "refused"}
        await handed.hand_all(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]
        # "GitHub trennen": this device revokes the token itself
        del env.hub.records[(ALICE, "github")]
        assert await cache.fetch(context, ALICE, "github") is None
        (request,) = rig.github.requests
        assert json.loads(request.content) == {"credentials": [TOKEN]}
        assert await rig.rows() == []
        # once an executor kept a refused row after all, the refusal is forgotten with it
        await revoke.remember(context, ALICE, TOKEN)
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "kept"}
        await handed.hand_all(context, desired)
        assert await rig.rows() == []
        assert handed.memory_for(context).refused == set()

    run(store_dsn, body)


def test_the_hub_says_when_no_executor_of_the_owner_takes_the_revocation(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        await revoke.remember(context, ALICE, TOKEN)
        rig.hub.answer = {"handed": False, "confirmed": False, "outcome": None}
        await handed.hand_all(context, revocation(rig.env, OTHER))
        assert len(rig.hub.posts) == 1
        assert await rig.rows() == [(ALICE, DIGEST)]  # this device keeps revoking it itself
        assert rig.lines() == []

    run(store_dsn, body)


def test_a_hand_over_that_fails_keeps_the_row(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        await revoke.remember(context, ALICE, TOKEN)
        # no central executor this device confirms: the flag alone hands nothing over
        unconfirmed = revocation(
            rig.env, certificates=[{"cert": {"device": pid(OTHER), "seq": 0, "v": 1}, "sig": "A" * 86}]
        )
        await handed.hand_all(context, unconfirmed)
        assert rig.hub.posts == []
        desired = revocation(rig.env, OTHER)
        rig.hub.answer = (400, {"error": "params_invalid"})
        await handed.hand_all(context, desired)
        rig.hub.down = True
        await handed.hand_all(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]
        assert rig.lines() == [
            f"runner.central minted_waiting owner={ALICE} ref={REF} reason=no_executor",
            f"runner.central minted_failed owner={ALICE} ref={REF} error=HubRefusal code=params_invalid",
            f"runner.central minted_failed owner={ALICE} ref={REF} error=HubTransportError",
        ]
        # a row out of form is not sealed
        await handed.hand(context, desired, "not-an-owner", DIGEST)
        await handed.hand(context, desired, ALICE, "not-a-hash")
        assert rig.lines()[-2:] == [
            "runner.central minted_failed owner=not-an-owner code=header_invalid",
            f"runner.central minted_failed owner={ALICE} code=header_invalid",
        ]

    run(store_dsn, body)


def test_a_central_executor_never_hands_over(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        await revoke.remember(context, ALICE, TOKEN)
        desired = revocation(rig.env, DEVICE, OTHER)
        assert handed.hands(context, desired) is False
        await handed.hand_all(context, desired)
        assert rig.hub.posts == []
        assert await rig.rows() == [(ALICE, DIGEST)]

    run(store_dsn, body)


# -- a central executor ------------------------------------------------------------------------------------------------


def entry(digest: str = DIGEST, *, handover: str = "01930000-0000-7000-8000-0000000000a1", **changes: Any) -> Json:
    """One entry of `central.minted`: the hand-over of `sdev` for this device."""
    owner = changes.get("owner", ALICE)
    ref = changes.get("ref", crypto.minted_ref(digest))
    fields = crypto.minted_fields(
        sender=pid(changes.get("sender", OTHER)), recipient=pid(changes.get("recipient", DEVICE)), owner=owner, ref=ref
    )
    made = crypto.seal_minted(
        v.identity(changes.get("sealed_for", DEVICE)).kem_public(),
        v.identity(changes.get("signer", OTHER)).sig,
        fields,
        token_sha256=digest,
    )
    return {"handover_id": handover, "device_id": pid(OTHER), "owner_id": owner, "ref": ref, **made}


def foreign_hash(handover: str) -> Json:
    """An entry whose seal holds another hash than its reference names, signed by the sender."""
    fields = crypto.minted_fields(sender=pid(OTHER), recipient=pid(DEVICE), owner=ALICE, ref=REF)
    info = P + crypto.LABEL_MINTED + canonical(fields)
    sealed = b64u_encode(hpke.seal(v.identity(DEVICE).kem_public(), info, canonical({"token_sha256": "cd" * 32})))
    sig = b64u_encode(
        ed25519_sign(v.identity(OTHER).sig, P + crypto.LABEL_MINTED + canonical({**fields, "sealed": sealed}))
    )
    return {
        "handover_id": handover,
        "device_id": pid(OTHER),
        "owner_id": ALICE,
        "ref": REF,
        "sealed": sealed,
        "sig": sig,
    }


def test_a_central_executor_keeps_a_handed_token_and_revokes_it_on_a_disconnect(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
        await env.add_ck()
        revoke.subscribe(context)
        item = entry()
        desired = revocation(env, DEVICE, minted=[item])
        await handed.take(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]
        # the owner's GitHub record is cached, so a disconnect hands the token to the revocation
        assert [(row[0], row[1]) for row in await env.cache_rows() if row[1] == "github"] == [(ALICE, "github")]
        assert rig.lines() == [
            f"runner.central minted_taken handover={item['handover_id']} owner={ALICE} ref={REF}",
            f"runner.central minted_confirmed handover={item['handover_id']} owner={ALICE} outcome=kept",
        ]
        assert handed.memory_for(context).done == {item["handover_id"]}
        await handed.take(context, desired)  # listed again before the hub saw the confirmation: nothing more
        assert len(rig.hub.confirms) == 1
        await handed.take(context, revocation(env, DEVICE))
        assert handed.memory_for(context).done == set()
        # "GitHub trennen": the record is gone at the hub, and this executor revokes the token
        del env.hub.records[(ALICE, "github")]
        assert await cache.fetch(context, ALICE, "github") is None
        (request,) = rig.github.requests
        assert (request.method, request.url.path) == ("POST", "/credentials/revoke")
        assert json.loads(request.content) == {"credentials": [TOKEN]}
        assert f"runner.github github_revoke outcome=revoked owner={ALICE}" in env.log()
        assert await rig.rows() == []
        for secret in (TOKEN, DIGEST):
            assert secret not in env.log()

    run(store_dsn, body)


UNAVAILABLE = (503, {"error": "unavailable"})


def test_a_hand_over_whose_owner_record_was_not_read_is_not_confirmed(store_dsn: str) -> None:
    """Review 2 of #1321: `kept` only once the owner's GitHub record is in the cache, or the hub said there is none -
    else a later disconnect would revoke nothing here while the sender already dropped its row."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        item = entry()
        desired = revocation(env, DEVICE, minted=[item])
        waiting = f"runner.central minted_take_waiting handover={item['handover_id']} reason=record_unread"
        # the legacy record cannot be read (503 on every read)
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
        env.hub.get_refusals = [UNAVAILABLE] * 50
        await handed.take(context, desired)
        assert (rig.hub.confirms, rig.lines()[-1]) == ([], waiting)
        assert handed.memory_for(context).done == set()
        # the legacy kind answers 404, but the list of identity records cannot be read
        env.hub.get_refusals = []
        del env.hub.records[(ALICE, "github")]
        rig.identities.list_refusals[ALICE] = UNAVAILABLE
        await handed.take(context, desired)
        assert (rig.hub.confirms, rig.lines()[-1]) == ([], waiting)
        # the list names an identity record that cannot be fetched
        del rig.identities.list_refusals[ALICE]
        record = rig.identities.add(identity_body(token=TOKEN), owner=ALICE)
        rig.identities.refusals[record] = UNAVAILABLE
        await handed.take(context, desired)
        assert (rig.hub.confirms, rig.lines()[-1]) == ([], waiting)
        # read on a later reconcile: kept, and a disconnect revokes the token here
        del rig.identities.refusals[record]
        revoke.subscribe(context)
        await handed.take(context, desired)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]
        assert await rig.rows() == [(ALICE, DIGEST)]
        del rig.identities.served[record]
        assert await identities.sync_owner(context, ALICE) is True
        assert [json.loads(request.content) for request in rig.github.requests] == [{"credentials": [TOKEN]}]

    run(store_dsn, body)


def test_a_legacy_record_the_refresh_did_not_cache_is_read_once_more(store_dsn: str) -> None:
    """The real refresh fails once on every legacy kind (503): the check's own read of the `github` kind then caches
    the record, and the copy is kept."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
        env.hub.get_refusals = [UNAVAILABLE] * len(cache.KINDS)
        item = entry()
        await handed.take(context, revocation(env, DEVICE, minted=[item]))
        failed = f"runner.credentials refresh_failed owner={ALICE} kind=github error=HubRefusal code=unavailable"
        assert failed in env.log().splitlines()
        assert env.hub.get_refusals == []  # each legacy kind failed once in the refresh
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]
        assert [(row[0], row[1]) for row in await env.cache_rows() if row[1] == "github"] == [(ALICE, "github")]

    run(store_dsn, body)


OTHER_TOKEN = "minted-double-other-0456"
"""Another account's token of the same owner (no real token form)."""


def test_another_cached_record_of_the_owner_is_no_answer(store_dsn: str) -> None:
    """Review 1 of #1321 at 9cfb413: the owner has two identity records; the other one is cached, the token's own
    record answers 503. Nothing is confirmed until the token's record is read; then it is kept, and a disconnect of
    that account revokes the token here."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        rig.identities.add(identity_body(token=OTHER_TOKEN), owner=ALICE)
        own = rig.identities.add(identity_body(token=TOKEN), owner=ALICE)
        rig.identities.refusals[own] = UNAVAILABLE
        item = entry()
        desired = revocation(env, DEVICE, minted=[item])
        await handed.take(context, desired)
        await handed.take(context, desired)
        assert rig.hub.confirms == []
        waiting = f"runner.central minted_take_waiting handover={item['handover_id']} reason=record_unread"
        assert rig.lines()[-2:] == [waiting, waiting]
        del rig.identities.refusals[own]
        revoke.subscribe(context)
        await handed.take(context, desired)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]
        del rig.identities.served[own]
        assert await identities.sync_owner(context, ALICE) is True
        assert [json.loads(request.content) for request in rig.github.requests] == [{"credentials": [TOKEN]}]

    run(store_dsn, body)


def test_an_outdated_cached_version_with_another_token_is_no_answer(store_dsn: str) -> None:
    """The cached legacy record is an older version with another token, and its newer version (the handed token)
    cannot be read: nothing is confirmed; the newer version read at last is kept."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=OTHER_TOKEN))
        await cache.fetch(context, ALICE, "github")
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN), version=2)
        item = entry()
        desired = revocation(env, DEVICE, minted=[item])
        env.hub.get_refusals = [UNAVAILABLE] * (len(cache.KINDS) + 1)  # the refresh and the check's own read
        await handed.take(context, desired)
        assert rig.hub.confirms == []
        waiting = f"runner.central minted_take_waiting handover={item['handover_id']} reason=record_unread"
        assert rig.lines()[-1] == waiting
        await handed.take(context, desired)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]

    run(store_dsn, body)


def test_a_replaced_token_is_settled_once_every_record_was_read(store_dsn: str) -> None:
    """Review 1 of #1321 at 7a22904: a reconnect wrote the new token as the next version of the same record, so no
    record holds the handed token any more. While a listed identity record is outdated here (its newer version does
    not come), the copy waits; once every record the hub names is read completely, the copy is kept - the sender drops
    its row, and the hash kept here is harmless."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=OTHER_TOKEN), version=2)
        record = rig.identities.add(identity_body(token=OTHER_TOKEN), owner=ALICE)
        await identities.fetch(context, record)
        rig.identities.add(identity_body(token=OTHER_TOKEN), owner=ALICE, identity_id=record, version=2)
        rig.identities.refusals[record] = UNAVAILABLE  # the newer version is listed, but cannot be fetched
        item = entry()
        desired = revocation(env, DEVICE, minted=[item])
        await handed.take(context, desired)
        assert rig.hub.confirms == []
        del rig.identities.refusals[record]
        await handed.take(context, desired)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}]
        assert f"runner.central minted_taken handover={item['handover_id']} owner={ALICE} ref={REF}" in rig.lines()

    run(store_dsn, body)


def test_more_than_a_page_of_replaced_tokens_all_settle(store_dsn: str) -> None:
    """Nine hand-overs of tokens no record holds any more (one more than the hub lists at once): every one is kept, so
    none of them stays open and holds the executor's page."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        await env.add_ck()
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=OTHER_TOKEN))
        digests = [hashlib.sha256(f"replaced-token-{number}".encode()).hexdigest() for number in range(9)]
        items = [
            entry(digest, handover=f"01930000-0000-7000-8000-0000000003{number:02d}")
            for number, digest in enumerate(digests)
        ]
        await handed.take(context, revocation(env, DEVICE, minted=items[:8]))
        await handed.take(context, revocation(env, DEVICE, minted=items[8:]))
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"} for item in items]
        assert await rig.rows() == sorted((ALICE, digest) for digest in digests)

    run(store_dsn, body)


def test_a_cached_record_that_does_not_open_here_is_no_answer(store_dsn: str) -> None:
    """Without the owner's key a cached record does not open: the token cannot be checked, so nothing is confirmed -
    for a user's legacy record and for an organization's identity record."""

    async def body(rig: Rig) -> None:
        env, context = rig.env, rig.env.context
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
        rig.identities.add(identity_body(token=TOKEN), owner=ORG_A, kind="org")
        user = entry()
        org = entry(owner=ORG_A, handover="01930000-0000-7000-8000-0000000000a2")
        await handed.take(context, revocation(env, DEVICE, minted=[user, org]))
        assert rig.hub.confirms == []
        assert [line.rsplit(" ", 1)[-1] for line in rig.lines()[-2:]] == ["reason=record_unread"] * 2

    run(store_dsn, body)


def test_an_owner_without_any_github_record_is_kept_on_the_hubs_answer(store_dsn: str) -> None:
    """The hub answered `404` for the user's legacy kind and an empty list: nothing to cache, the copy is kept; for an
    organization of this device only the list counts (it has no legacy records)."""

    async def body(rig: Rig) -> None:
        context = rig.env.context
        user = entry()
        org = entry(owner=ORG_A, handover="01930000-0000-7000-8000-0000000000a2")
        await handed.take(context, revocation(rig.env, DEVICE, minted=[user, org]))
        assert rig.hub.confirms == [
            {"handover_id": user["handover_id"], "outcome": "kept"},
            {"handover_id": org["handover_id"], "outcome": "kept"},
        ]
        assert ORG_A in rig.identities.listed
        assert await rig.rows() == sorted([(ALICE, DIGEST), (ORG_A, DIGEST)])

    run(store_dsn, body)


def test_only_an_installation_a_valid_certificate_names_takes(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        item = entry()
        await handed.take(context, revocation(rig.env, OTHER, minted=[item]))
        assert (await rig.rows(), rig.hub.confirms) == ([], [])
        for broken in ({**item, "sealed": 7}, {**item, "handover_id": "x"}, {**item, "ref": None}, "text"):
            await handed.take(context, revocation(rig.env, DEVICE, minted=[broken]))
        await handed.take(context, revocation(rig.env, DEVICE, minted="x"))
        await handed.take(context, revocation(rig.env, DEVICE))  # a hub that lists nothing
        assert rig.lines() == ["runner.central minted_take_failed error=response_invalid"] * 4
        assert await rig.rows() == []

    run(store_dsn, body)


def test_a_hand_over_that_does_not_verify_is_confirmed_refused(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        refused = {
            "signed by another key": entry(signer="alice"),
            "sealed for another device": entry(sealed_for=OTHER),
            "another hash than named": foreign_hash("01930000-0000-7000-8000-0000000001ff"),
            "an owner that is no ID": {**entry(), "owner_id": "01930000-0000-4000-8000-000000000001"},
            "a reference out of form": {**entry(), "ref": "short"},
        }
        for number, (why, item) in enumerate(refused.items()):
            item["handover_id"] = f"01930000-0000-7000-8000-00000000010{number}"
            await handed.take(context, revocation(rig.env, DEVICE, minted=[item]))
            assert rig.hub.confirms[-1] == {"handover_id": item["handover_id"], "outcome": "refused"}, why
            assert rig.lines()[-2] == (
                f"runner.central minted_take_refused handover={item['handover_id']} owner={item['owner_id']}"
            ), why
        assert len(rig.hub.confirms) == len(refused)
        assert await rig.rows() == []
        # a sender this device's platform log does not know yet waits for the log
        stranger = {**entry(handover="01930000-0000-7000-8000-0000000002a0"), "device_id": pid("nobody")}
        await handed.take(context, revocation(rig.env, DEVICE, minted=[stranger]))
        assert rig.lines()[-1] == (
            f"runner.central minted_take_waiting handover={stranger['handover_id']} reason=sender_unknown"
        )
        assert len(rig.hub.confirms) == len(refused)

    run(store_dsn, body)


def test_a_hand_over_waits_while_the_platform_log_is_behind_the_hubs_head(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        resigned = entry(signer="alice", handover="01930000-0000-7000-8000-0000000002a1")
        await handed.take(context, revocation(rig.env, DEVICE, minted=[resigned], platform_head=head(rig.env) + 1))
        assert rig.hub.confirms == []
        assert rig.lines()[-1] == (
            f"runner.central minted_take_waiting handover={resigned['handover_id']} reason=log_behind"
        )
        # a sender this copy shows decertified: wait while behind, refused at the head
        rig.env.world.platform.add("device_decertify", device=pid(OTHER))
        reverify(rig.env)
        gone = entry(handover="01930000-0000-7000-8000-0000000002a2")
        await handed.take(context, revocation(rig.env, DEVICE, minted=[gone], platform_head=head(rig.env) + 3))
        assert rig.hub.confirms == []
        await handed.take(context, revocation(rig.env, DEVICE, minted=[gone]))
        assert rig.hub.confirms == [{"handover_id": gone["handover_id"], "outcome": "refused"}]
        assert await rig.rows() == []

    run(store_dsn, body)


def test_a_confirmation_the_hub_did_not_get_is_tried_again(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        item = entry()
        desired = revocation(rig.env, DEVICE, minted=[item])
        rig.hub.down = True
        await handed.take(context, desired)
        assert await rig.rows() == [(ALICE, DIGEST)]  # kept here already
        assert handed.memory_for(context).done == set()
        assert rig.lines()[-1] == (
            f"runner.central minted_confirm_failed handover={item['handover_id']} error=HubTransportError"
        )
        # Review 2 of #1321 at 47ca359: a refusal other than `not_found` (rate limit, unavailable) is retried as well
        rig.hub.down = False
        for status, code in ((503, "unavailable"), (429, "rate_limited")):
            rig.hub.confirm_answer = (status, {"error": code})
            await handed.take(context, desired)
            assert handed.memory_for(context).done == set(), code
            assert rig.lines()[-1] == (
                f"runner.central minted_confirm_failed handover={item['handover_id']} error=HubRefusal code={code}"
            )
        # the hub takes it with the next reconcile
        rig.hub.confirm_answer = (200, {})
        await handed.take(context, desired)
        assert handed.memory_for(context).done == {item["handover_id"]}
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "kept"}] * 3
        confirmed = f"runner.central minted_confirmed handover={item['handover_id']} owner={ALICE} outcome=kept"
        assert rig.lines()[-1] == confirmed
        assert await rig.rows() == [(ALICE, DIGEST)]

    run(store_dsn, body)


def test_a_hand_over_the_hub_no_longer_addresses_here_ends(store_dsn: str) -> None:
    """`404 not_found` on the confirmation: the hub no longer addresses the copy to this device, nothing is left to
    confirm."""

    async def body(rig: Rig) -> None:
        context = rig.env.context
        item = entry()
        rig.hub.confirm_answer = (404, {"error": "not_found"})
        await handed.take(context, revocation(rig.env, DEVICE, minted=[item]))
        assert handed.memory_for(context).done == {item["handover_id"]}
        assert rig.lines()[-1] == f"runner.central minted_confirm_refused handover={item['handover_id']} code=not_found"
        assert await rig.rows() == [(ALICE, DIGEST)]

    run(store_dsn, body)


# -- the reconcile step --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("acting", [False, True])
def test_the_reconcile_step_takes_and_hands_over(store_dsn: str, acting: bool) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        step, channel_step, builds_step, images_step, device_step, _operations_step = STEPS
        assert (step.order, step.name) == (72, "central_minted")
        assert (channel_step.order, channel_step.name) == (73, "central_channel")
        assert (builds_step.order, builds_step.name) == (74, "central_builds")
        assert (images_step.order, images_step.name) == (74, "central_images")
        assert (device_step.order, device_step.name) == (75, "central_device_builds")
        await revoke.remember(context, ALICE, TOKEN)
        await step.run(type("Run", (), {"context": context, "desired": None})())
        assert (rig.hub.posts, rig.hub.confirms) == ([], [])
        other = entry("cd" * 32)
        desired = revocation(rig.env, DEVICE, minted=[other]) if acting else revocation(rig.env, OTHER)
        await step.run(type("Run", (), {"context": context, "desired": desired})())
        if acting:  # a central executor takes and never hands over
            assert (len(rig.hub.posts), rig.hub.confirms) == (
                0,
                [{"handover_id": other["handover_id"], "outcome": "kept"}],
            )
            assert await rig.rows() == sorted([(ALICE, DIGEST), (ALICE, "cd" * 32)])
        else:
            assert (len(rig.hub.posts), rig.hub.confirms) == (1, [])

    run(store_dsn, body)


def test_the_revoke_store_helpers(store_dsn: str) -> None:
    async def body(rig: Rig) -> None:
        context = rig.env.context
        assert await revoke.minted(context) == []
        await revoke.keep_digest(context, ALICE, DIGEST)
        await revoke.keep_digest(context, ALICE, DIGEST)  # once
        assert await revoke.minted(context) == [(ALICE, DIGEST)]
        assert await revoke.drop_digest(context, ALICE, DIGEST) is True
        assert await revoke.drop_digest(context, ALICE, DIGEST) is False
        assert await revoke.minted(context) == []

    run(store_dsn, body)
